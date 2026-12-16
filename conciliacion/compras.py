"""Conciliación documental. Cada cruce conserva todas sus filas y archivos de origen."""
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import re

from .contratos import ClaveComprobante, Comprobante, Incidencia, ResultadoDocumentos
from .interpretacion import normalizar
from .libro import Asiento, Libro, PERIODO, identificador, importe, leer_libro, nombre_base


@dataclass(frozen=True)
class Conversion:
    moneda: str
    tasa: Decimal
    fuente: str

    def a_pesos(self, valor: Decimal, tipo: str) -> Decimal:
        convertido = (valor * self.tasa).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return -abs(convertido) if tipo.startswith("NC ") else convertido


@dataclass(frozen=True)
class Diferencia:
    campo: str
    libro: Decimal
    comprobante_ars: Decimal

    @property
    def delta(self) -> Decimal:
        return self.libro - self.comprobante_ars


@dataclass
class CruceCompra:
    clave: ClaveComprobante
    asientos: list[Asiento]
    documentos: list[Comprobante]
    estado: str
    conversion: Conversion | None = None
    diferencias: list[Diferencia] = field(default_factory=list)
    incidencias: list[Incidencia] = field(default_factory=list)


@dataclass(frozen=True)
class AplicacionNota:
    nota: ClaveComprobante
    factura: ClaveComprobante
    origen_factura: str
    importe_ars: Decimal  # Con signo. Aplicar una sola vez al saldo de la factura.
    saldo_antes: Decimal
    saldo_despues: Decimal


@dataclass
class ResultadoCompras:
    libro: Libro
    cruces: list[CruceCompra]
    aplicaciones_notas: list[AplicacionNota]
    incidencias: list[Incidencia]


def conversion(doc: Comprobante, asiento: Asiento, libro: Libro) -> Conversion | None:
    if asiento.moneda != "ARS":
        return None
    if doc.moneda == "ARS":
        return Conversion("ARS", Decimal(1), "Moneda del comprobante")
    if doc.tipo_cambio is not None and doc.tipo_cambio > 0:
        return Conversion(doc.moneda, doc.tipo_cambio, f"Tipo de cambio impreso en {doc.paginas[0].archivo}")
    if doc.moneda == "USD" and doc.fecha:
        disponibles = [c for c in libro.cotizaciones if c.fecha <= doc.fecha]
        if disponibles:
            cot = max(disponibles, key=lambda c: c.fecha)
            return Conversion("USD", cot.vendedor, f"Cotizaciones BNA vendedor del {cot.fecha}")
    if doc.moneda == "EUR":
        formato = r"(\d+(?:\.\d{3})*,\d+|\d+(?:\.\d+)?)"
        obs = asiento.observaciones.strip()
        encontrado = re.search(r"\bTC\s*:?\s*" + formato + r"(?![\d.,])", obs, re.I) or re.fullmatch(formato, obs)
        if encontrado:
            valor = encontrado[1]
            tasa = importe(valor) if "," in valor else Decimal(valor)
            if tasa > 0:
                return Conversion("EUR", tasa, f"Noviembre!L{asiento.fila} (Observaciones)")
    return None


def comparar(cruce: CruceCompra, asiento: Asiento, doc: Comprobante, libro: Libro) -> None:
    m = asiento.importes
    ref = f"Noviembre fila {asiento.fila}, {asiento.clave}"
    if asiento.fecha != doc.fecha:
        cruce.incidencias.append(Incidencia("FECHAS_DISTINTAS", "advertencia",
            f"{ref}: fecha en libro {asiento.fecha}, en comprobante {doc.fecha}."))
    cruce.conversion = conversion(doc, asiento, libro)
    if cruce.conversion is None:
        cruce.incidencias.append(Incidencia("CONVERSION_PENDIENTE", "error",
            f"{ref}: sin conversión respaldada de {doc.moneda} a {asiento.moneda}."))
        return
    campos = [("total", m.total, doc.total_impreso),
              ("percepciones y otros tributos", m.percepciones, doc.otros_tributos or Decimal(0))]
    if cruce.conversion.fuente.endswith("(Observaciones)"):
        cruce.incidencias.append(Incidencia("COTIZACION_SIN_VERIFICAR", "advertencia",
            f"{ref}: {doc.moneda} a {cruce.conversion.tasa} ARS según {cruce.conversion.fuente}, sin cotización independiente."))
    if doc.clave.tipo == "FB":
        campos.append(("subtotal", m.neto + m.exento + m.iva, doc.subtotal))
        if m.iva:
            campos.extend([("neto gravado", m.neto, Decimal(0)), ("no gravado / exento", m.exento, doc.subtotal),
                           ("IVA", m.iva, Decimal(0))])
            cruce.incidencias.append(Incidencia("IVA_SIN_DISCRIMINAR", "advertencia",
                f"{ref}: IVA registrado {m.iva} ARS, el comprobante B sólo informa subtotal {doc.subtotal}."))
    elif doc.clave.tipo == "FC":
        campos.extend([("no gravado / exento", m.exento, doc.subtotal), ("IVA", m.iva, Decimal(0)),
                       ("neto gravado", m.neto, Decimal(0))])
    else:
        campos.extend([("neto gravado", m.neto, doc.neto_gravado), ("IVA", m.iva, doc.iva),
                       ("no gravado / exento", m.exento, Decimal(0))])
    for campo, registrado, impreso in campos:
        if impreso is None:
            continue
        esperado = cruce.conversion.a_pesos(impreso, doc.clave.tipo)
        if registrado != esperado:
            dif = Diferencia(campo, registrado, esperado)
            cruce.diferencias.append(dif)
            cruce.incidencias.append(Incidencia("DIFERENCIA_IMPORTE", "advertencia",
                f"{ref}, {campo}: libro {registrado}, comprobante {esperado}, diferencia {dif.delta} ARS."))


Estrategia = Callable[[Asiento, Comprobante, Libro], bool]


def identidad_parcial(asiento: Asiento, doc: Comprobante, libro: Libro) -> bool:
    a, d = asiento.clave, doc.clave
    if (a.tipo, a.numero) != (d.tipo, d.numero):
        return False
    if doc.fecha != asiento.fecha or doc.total_impreso != asiento.importes.total or doc.moneda != asiento.moneda:
        return False
    if a.cuit_emisor == d.cuit_emisor:
        return a.punto_venta != d.punto_venta
    if a.punto_venta != d.punto_venta:
        return False
    titulares = {p.cuit for p in libro.proveedores if nombre_base(p.nombre) == nombre_base(asiento.proveedor)}
    if titulares == {d.cuit_emisor}:
        return True
    conocidos = {r.clave.cuit_emisor for r in libro.asientos
                 if r.proveedor == asiento.proveedor and r.clave.cuit_emisor != a.cuit_emisor}
    return (conocidos == {d.cuit_emisor} and len(a.cuit_emisor) == len(d.cuit_emisor) == 11
            and sum(x != y for x, y in zip(a.cuit_emisor, d.cuit_emisor)) == 1)


def propuestas(asientos, documentos, libro, estrategias):
    candidatas = defaultdict(set)
    inversas = defaultdict(set)
    for clave in asientos.keys() - documentos.keys():
        filas = asientos[clave]
        if len(filas) != 1:
            continue
        for alternativa in documentos.keys() - asientos.keys():
            doc = documentos[alternativa][0]
            if (len({firma(d) for d in documentos[alternativa]}) != 1 or doc.clave.tipo == "REMITO"
                    or any(i.codigo == "RECEPTOR_A_REVISAR" for i in doc.incidencias)):
                continue
            if any(regla(filas[0], doc, libro) for regla in estrategias):
                candidatas[clave].add(alternativa)
                inversas[alternativa].add(clave)
    return {clave: alternativa for clave, opciones in candidatas.items() if len(opciones) == 1
            for alternativa in opciones if len(inversas[alternativa]) == 1}


def firma(doc: Comprobante) -> tuple:
    return (doc.cuit_receptor, doc.fecha, doc.cae, doc.moneda, doc.tipo_cambio, doc.neto_gravado,
            doc.subtotal, doc.iva, doc.otros_tributos, doc.total_impreso, doc.asociado)


def evaluar(clave, filas, docs, libro) -> CruceCompra:
    cruce = CruceCompra(clave, filas, docs, "conciliado")
    for asiento in filas:
        cruce.incidencias.extend(asiento.incidencias)
        m = asiento.importes
        suma = m.neto + m.exento + m.iva + m.percepciones
        if suma != m.total:
            cruce.incidencias.append(Incidencia("SUMA_LIBRO", "advertencia",
                f"{clave}, fila {asiento.fila}: componentes {suma}, total registrado {m.total} ARS."))
        if (asiento.fecha.year, asiento.fecha.month) != PERIODO:
            cruce.incidencias.append(Incidencia("FECHA_FUERA_PERIODO", "advertencia",
                f"{clave}, fila {asiento.fila}: emitido el {asiento.fecha}, registrado en Noviembre."))
    for doc in docs:
        cruce.incidencias.extend(doc.incidencias)
    if len(filas) > 1:
        detalle = ", ".join(f"fila {a.fila} por {a.importes.total}" for a in filas)
        cruce.incidencias.append(Incidencia("DUPLICADO_LIBRO", "error", f"{clave}: {detalle} ARS."))
    if len({firma(d) for d in docs}) > 1:
        cruce.incidencias.append(Incidencia("COPIAS_EN_CONFLICTO", "error",
            f"{clave}: discrepan los comprobantes {', '.join(d.paginas[0].archivo for d in docs)}."))
        cruce.estado = "revisar copias"
        return cruce
    if not docs:
        cruce.estado = "sin respaldo legible"
        cruce.incidencias.append(Incidencia("SIN_RESPALDO", "error",
            f"{clave}: sin comprobante legible para las filas {[a.fila for a in filas]}."))
        return cruce
    doc = docs[0]
    if doc.clave.tipo == "REMITO" or any(i.codigo == "RECEPTOR_A_REVISAR" for i in doc.incidencias):
        cruce.estado = "documento no aplicable"
        return cruce
    if not filas:
        if doc.fecha and (doc.fecha.year, doc.fecha.month) != PERIODO:
            cruce.estado = "documento de otro período"
            cruce.incidencias.append(Incidencia("OTRO_PERIODO", "info", f"{clave}: emitido el {doc.fecha}."))
        else:
            cruce.estado = "sin registrar"
            cruce.incidencias.append(Incidencia("SIN_REGISTRAR", "advertencia",
                f"{clave}: {doc.total_impreso} {doc.moneda} en {doc.paginas[0].archivo}, ausente de Noviembre."))
        return cruce
    if doc.clave != clave:
        cruce.incidencias.append(Incidencia("IDENTIDAD_PROPUESTA", "advertencia",
            f"Fila {filas[0].fila}: libro {clave}, posible comprobante {doc.clave} por "
            f"{doc.total_impreso} {doc.moneda} del {doc.fecha}. Requiere confirmación."))
    for asiento in filas:
        comparar(cruce, asiento, doc, libro)
    if len(filas) > 1:
        cruce.estado = "duplicado en libro"
    elif doc.clave != clave:
        cruce.estado = "identidad a confirmar"
    elif cruce.diferencias:
        cruce.estado = "con diferencias"
    elif any(i.severidad != "info" for i in cruce.incidencias):
        cruce.estado = "a revisar"
    return cruce


def vincular_notas(libro: Libro, cruces: list[CruceCompra]) -> list[AplicacionNota]:
    origenes = defaultdict(list)
    saldos = {}
    for fila in libro.asientos:
        origenes[fila.clave].append("Noviembre")
        saldos[fila.clave] = fila.importes.total
    for pendiente in libro.pendientes_octubre:
        origenes[pendiente.clave].append("Pendientes Octubre")
        saldos[pendiente.clave] = pendiente.saldo
    notas = []
    for c in cruces:
        if not c.clave.tipo.startswith("NC ") or not c.asientos:
            continue
        referencia = normalizar(c.documentos[0].asociado or "") if c.documentos else ""
        match = re.fullmatch(r"(factura [abc]|f[abc])\s*(?:n[º°]?\s*)?(\d+-\d+)", referencia)
        factura = identificador(c.clave.cuit_emisor, *match.groups()) if match else None
        if (factura and len(origenes[factura]) == 1 and c.estado == "conciliado"
                and c.asientos[0].importes.total < 0):
            importe_nota = c.asientos[0].importes.total
            anterior = saldos[factura]
            saldos[factura] += importe_nota
            notas.append(AplicacionNota(c.clave, factura, origenes[factura][0], importe_nota,
                                        anterior, saldos[factura]))
        else:
            c.incidencias.append(Incidencia("NC_SIN_APLICAR", "advertencia",
                f"{c.clave}: revisar aplicación por {c.asientos[0].importes.total} ARS a {c.documentos[0].asociado if c.documentos else None}."))
            if c.estado == "conciliado":
                c.estado = "a revisar"
    return notas


class AgenteCompras:
    def __init__(self, estrategias: Sequence[Estrategia] = (identidad_parcial,)):
        self.estrategias = tuple(estrategias)

    def ejecutar(self, ruta: Path, documentos: ResultadoDocumentos) -> ResultadoCompras:
        libro = leer_libro(ruta)
        filas = defaultdict(list)
        fuentes = defaultdict(list)
        for asiento in libro.asientos:
            filas[asiento.clave].append(asiento)
        for doc in documentos.comprobantes:
            fuentes[doc.clave].append(doc)
        sugeridas = propuestas(filas, fuentes, libro, self.estrategias)
        cruces = [evaluar(clave, grupo, fuentes.get(sugeridas.get(clave, clave), []), libro)
                  for clave, grupo in filas.items()]
        referenciadas = set(filas) | set(sugeridas.values())
        cruces.extend(evaluar(clave, [], docs, libro) for clave, docs in fuentes.items() if clave not in referenciadas)
        notas = vincular_notas(libro, cruces)
        return ResultadoCompras(libro, cruces, notas, libro.incidencias + documentos.incidencias)