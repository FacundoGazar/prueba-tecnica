"""Descubrimiento de skills y ejecución por dependencias entre contratos tipados."""
from dataclasses import dataclass
from collections import Counter
from typing import get_type_hints
from datetime import datetime, timezone
from graphlib import TopologicalSorter
import json
from pathlib import Path
import tempfile

import yaml

from conciliacion.compras import AgenteCompras, ResultadoCompras
from conciliacion.contratos import ResultadoDocumentos
from conciliacion.documentos import AgenteDocumentos
from conciliacion.pagos import AgentePagos, ResultadoPagos
from conciliacion.visual import ExtraccionVisual


@dataclass(frozen=True)
class Configuracion:
    documentos: Path = Path("data/facturas")
    libro: Path = Path("data/libro_compras.xlsx")
    banco: Path = Path("data/banco/extracto_bancario.xlsx")
    retenciones: Path = Path("data/retenciones_practicadas.csv")
    cache: Path = Path(".cache-conciliacion")
    salida: Path = Path("salida")
    skills: Path = Path(__file__).resolve().parent / "skills"
    usar_ia: bool = False


@dataclass(frozen=True)
class Skill:
    nombre: str
    necesita: tuple[str, ...]
    produce: str


def descubrir(carpeta: Path) -> dict[str, Skill]:
    productos = {}
    for archivo in sorted(carpeta.glob("*/SKILL.md")):
        lineas = archivo.read_text(encoding="utf-8").splitlines()
        if not lineas or lineas[0] != "---" or "---" not in lineas[1:]:
            raise ValueError(f"{archivo}: falta frontmatter YAML")
        datos = yaml.safe_load("\n".join(lineas[1:lineas.index("---", 1)]))
        necesita, produce = datos["necesita"], datos["produce"]
        if (datos["name"] != archivo.parent.name or not datos["description"]
                or not isinstance(necesita, list) or not isinstance(produce, list) or len(produce) != 1
                or not all(isinstance(c, str) and c for c in necesita + produce)):
            raise ValueError(f"{archivo}: contrato de skill inválido")
        producto, = produce
        if producto in productos:
            raise ValueError(f"Dos skills producen el contrato {producto!r}")
        productos[producto] = Skill(datos["name"], tuple(necesita), producto)
    return productos


def ordenar(skills: dict[str, Skill], objetivo: str) -> list[Skill]:
    grafo = {producto: s.necesita for producto, s in skills.items()}
    faltan = ({objetivo} | {c for entradas in grafo.values() for c in entradas}) - skills.keys()
    if faltan:
        raise ValueError(f"Contratos sin productor: {', '.join(sorted(faltan))}")
    orden = list(TopologicalSorter(grafo).static_order())
    necesarios = {objetivo}
    for producto in reversed(orden):
        if producto in necesarios:
            necesarios.update(grafo[producto])
    return [skills[p] for p in orden if p in necesarios]


REGISTRO = {}


def skill(funcion):
    if funcion.__name__ in REGISTRO:
        raise ValueError(f"Skill repetida: {funcion.__name__}")
    REGISTRO[funcion.__name__] = funcion
    return funcion


@skill
def leer_documentos(config: Configuracion) -> ResultadoDocumentos:
    return AgenteDocumentos(ExtraccionVisual(config.cache, usar_ia=config.usar_ia)).ejecutar(config.documentos)


@skill
def conciliar_compras(config: Configuracion, documentos: ResultadoDocumentos) -> ResultadoCompras:
    return AgenteCompras().ejecutar(config.libro, documentos)


@skill
def conciliar_pagos(config: Configuracion, compras: ResultadoCompras) -> ResultadoPagos:
    return AgentePagos().ejecutar(compras, config.banco, config.retenciones)


@skill
def generar_excel(config: Configuracion, documentos: ResultadoDocumentos, compras: ResultadoCompras,
                  pagos: ResultadoPagos) -> Path:
    from excel import generar_excel as escribir
    ruta = config.salida / "conciliacion_noviembre_2026.xlsx"
    escribir(ruta=ruta, documentos=documentos, compras=compras, pagos=pagos)
    if not ruta.is_file():
        raise RuntimeError(f"El generador no produjo {ruta}")
    return ruta


def ahora() -> str:
    return datetime.now(timezone.utc).isoformat()


def ejecutar(config: Configuracion, objetivo: str = "excel", *, completo=False):
    config.salida.mkdir(parents=True, exist_ok=True)
    bitacora = {"inicio_utc": ahora(), "objetivo": objetivo, "usar_ia": config.usar_ia,
                "estado": "error", "etapas": []}
    resultados = {}
    try:
        for skill_item in ordenar(descubrir(config.skills), objetivo):
            etapa = {"skill": skill_item.nombre, "inicio_utc": ahora(), "estado": "error"}
            bitacora["etapas"].append(etapa)
            try:
                entradas = {c: resultados[c] for c in skill_item.necesita}
                funcion = REGISTRO[skill_item.nombre]
                valor = funcion(config, **entradas)
                if not isinstance(valor, get_type_hints(funcion)["return"]):
                    raise TypeError(f"{skill_item.nombre} devolvió un contrato incompatible con {skill_item.produce}")
                resultados[skill_item.produce] = valor
                etapa.update(estado="completa", producto=skill_item.produce)
                alertas = list(getattr(valor, "incidencias", []))
                if isinstance(valor, ResultadoCompras):
                    alertas.extend(i for c in valor.cruces for i in c.incidencias)
                elif isinstance(valor, ResultadoDocumentos):
                    alertas.extend(i for d in valor.comprobantes for i in d.incidencias)
                etapa["alertas"] = dict(Counter(i.codigo for i in alertas))
                if isinstance(valor, ResultadoDocumentos):
                    etapa["comprobantes"] = len(valor.comprobantes)
                elif isinstance(valor, ResultadoCompras):
                    etapa["cruces"] = len(valor.cruces)
                elif isinstance(valor, ResultadoPagos):
                    etapa["saldo_30_11_ars"] = str(valor.saldo_30_11)
                    etapa["saldo_tras_diciembre_ars"] = str(valor.saldo_cierre_tras_diciembre)
                elif isinstance(valor, Path):
                    etapa["archivo"] = str(valor)
            finally:
                etapa["fin_utc"] = ahora()
        bitacora["estado"] = "completa"
        return resultados if completo else resultados[objetivo]
    except Exception as error:
        bitacora["error"] = {"tipo": type(error).__name__, "mensaje": str(error)}
        raise
    finally:
        bitacora["fin_utc"] = ahora()
        temporal_nombre = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=config.salida, delete=False) as temporal:
                temporal_nombre = temporal.name
                json.dump(bitacora, temporal, ensure_ascii=False, indent=2)
            Path(temporal_nombre).replace(config.salida / "bitacora.json")
        finally:
            if temporal_nombre:
                Path(temporal_nombre).unlink(missing_ok=True)