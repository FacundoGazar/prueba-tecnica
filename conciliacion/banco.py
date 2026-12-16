"""Adaptadores del extracto por cuenta y del archivo de certificados."""
import csv
import logging
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
import re
from typing import Callable

from openpyxl import load_workbook

from .contratos import Incidencia, validar_cuit
from .libro import controlar_cuit, importe, proyectar_filas


@dataclass
class Movimiento:
    cuenta: str
    fila: int
    fecha: date
    fecha_valor: date
    concepto: str
    referencia: str
    operacion: str
    moneda: str
    importe: Decimal  # Débito negativo y crédito positivo.
    saldo: Decimal
    ultima_fila: int

    @property
    def origen(self) -> str:
        return f"{self.cuenta}!{self.fila}"


@dataclass(frozen=True)
class Retencion:
    fila: int
    fecha: date
    certificado: str
    cuit: str
    impuesto: str
    base: Decimal
    alicuota: Decimal
    importe: Decimal
    referencia: str


def fecha_banco(valor) -> date:
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    for formato in ("%d/%m/%y", "%d/%m/%Y"):
        try:
            return datetime.strptime(str(valor), formato).date()
        except ValueError:
            continue
    raise ValueError(f"Fecha bancaria inválida: {valor!r}")


def cuenta_ars(hoja) -> list[Movimiento]:
    movimientos = []
    anterior = None
    leyendo = False
    for fila, valores in enumerate(hoja.values, 1):
        dia, valor, concepto, ref, op, debito, credito, saldo = valores
        if dia == "Fecha":
            leyendo, anterior = True, None
        elif leyendo and dia is not None:
            fecha = fecha_banco(dia)
            anterior = Movimiento(hoja.title, fila, fecha, fecha_banco(valor or dia), str(concepto or ""),
                                  str(ref or ""), str(op or ""), "ARS",
                                  importe(credito or 0) - importe(debito or 0), importe(saldo), fila)
            movimientos.append(anterior)
        elif anterior and concepto and saldo is None:
            # El banco corta a mitad de palabra. Preservar los espacios originales.
            anterior.concepto += concepto
            anterior.ultima_fila = fila
        else:
            anterior = None
    return movimientos


def cuenta_usd(hoja) -> list[Movimiento]:
    movimientos = []
    leyendo = False
    for fila, (dia, texto, monto, saldo) in enumerate(hoja.values, 1):
        if dia == "Fecha":
            leyendo = True
        elif leyendo and dia and monto is not None:
            fecha = fecha_banco(dia)
            movimientos.append(Movimiento(hoja.title, fila, fecha, fecha, texto, "", "", "USD",
                                          importe(monto), importe(saldo), fila))
    return movimientos


LECTORES = {"Cuenta Corriente ARS": cuenta_ars, "Caja de Ahorro USD": cuenta_usd}


@dataclass
class Extracto:
    movimientos: list[Movimiento]
    incidencias: list[Incidencia]


def auditar_cuenta(hoja, movimientos: list[Movimiento]) -> list[Incidencia]:
    inicial = None
    final = movimientos[-1].saldo if movimientos else None
    for fila in hoja.values:
        etiquetas = {str(c).strip().upper() for c in fila[:-1] if c is not None}
        if etiquetas & {"SALDO ANTERIOR", "SALDO INICIAL"} and inicial is None and fila[-1] is not None:
            inicial = importe(fila[-1])
        if "SALDO FINAL" in etiquetas and fila[-1] is not None:
            final = importe(fila[-1])
    if inicial is None or final is None:
        return [Incidencia("SALDO_BANCO", "error", f"{hoja.title}: falta un saldo de apertura o de cierre.")]
    neto = sum((m.importe for m in movimientos), Decimal(0))
    diferencia = inicial + neto - final
    if diferencia:
        return [Incidencia("SALDO_BANCO", "error", f"{hoja.title}: apertura {inicial}, movimientos {neto}, "
                           f"cierre informado {final}, diferencia {diferencia}.")]
    return []


def leer_extracto(ruta: Path, lectores: dict[str, Callable] | None = None) -> Extracto:
    wb = load_workbook(ruta, data_only=True, read_only=True)
    resultado = Extracto([], [])
    cuits_vistos: set[str] = set()
    try:
        for nombre, lector in (LECTORES if lectores is None else lectores).items():
            hoja = wb[nombre]
            if nombre in LECTORES:
                class VistaCuenta:
                    title = nombre
                    values = [v if cabecera or not any(isinstance(x, str) and
                              re.match(r"^(?:SUBTOTAL|TOTAL)\b", x.strip(), re.I) for x in v)
                              else (None,) * len(v) for _, v, cabecera in proyectar_filas(hoja)]
                hoja = VistaCuenta()
            movimientos = lector(hoja)
            for m in movimientos:
                for cuit in re.findall(r"\bCUIT\s*:?\s*(\d{2}-?\d{8}-?\d)\b", m.concepto, re.I):
                    controlar_cuit(cuit, m.origen, resultado.incidencias, cuits_vistos)
            resultado.movimientos.extend(movimientos)
            resultado.incidencias.extend(auditar_cuenta(hoja, movimientos))
        return resultado
    finally:
        wb.close()


def leer_banco(ruta: Path, lectores: dict[str, Callable] | None = None) -> list[Movimiento]:
    return leer_extracto(ruta, lectores).movimientos


def leer_retenciones(ruta: Path) -> list[Retencion]:
    with ruta.open(encoding="cp1252", newline="") as archivo:
        certificados = [Retencion(fila, fecha_banco(r["Fecha"]), r["Nro Certificado"].strip(),
                          r["CUIT Retenido"].replace("-", ""), r["Impuesto"], importe(r["Base Imponible"]),
                          importe(r["Alícuota"].rstrip("%")), importe(r["Importe Retenido"]),
                          r["Comprobantes"].strip())
                for fila, r in enumerate(csv.DictReader(archivo, delimiter=";"), 2)]
    for r in certificados:
        aviso = validar_cuit(r.cuit, f"Certificado {r.certificado}")
        if aviso:
            logging.getLogger(__name__).warning("%s: %s", aviso.codigo, aviso.descripcion_determinista)
    return certificados