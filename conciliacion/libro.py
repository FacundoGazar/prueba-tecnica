"""Lectura de las cuatro hojas del libro. Los números de fila son los de Excel."""
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
import re

from openpyxl import load_workbook

from .contratos import ClaveComprobante, Incidencia, validar_cuit
from .interpretacion import normalizar

PERIODO = (2026, 11)
CERO = Decimal("0")


@dataclass(frozen=True)
class Importes:
    neto: Decimal
    exento: Decimal
    iva: Decimal
    percepciones: Decimal
    total: Decimal


@dataclass(frozen=True)
class Asiento:
    fila: int
    clave: ClaveComprobante
    fecha: date
    proveedor: str
    importes: Importes
    moneda: str
    observaciones: str
    cuit_original: str
    incidencias: tuple[Incidencia, ...]


@dataclass(frozen=True)
class Apertura:
    fila: int
    clave: ClaveComprobante
    total: Decimal
    pagado_a_cuenta: Decimal

    @property
    def saldo(self) -> Decimal:
        return self.total - self.pagado_a_cuenta


@dataclass(frozen=True)
class Proveedor:
    cuit: str
    nombre: str
    condicion_iva: str
    moneda: str
    alias: str | None


@dataclass(frozen=True)
class Cotizacion:
    fecha: date
    comprador: Decimal
    vendedor: Decimal


@dataclass
class Libro:
    asientos: list[Asiento] = field(default_factory=list)
    pendientes_octubre: list[Apertura] = field(default_factory=list)
    proveedores: list[Proveedor] = field(default_factory=list)
    cotizaciones: list[Cotizacion] = field(default_factory=list)
    incidencias: list[Incidencia] = field(default_factory=list)


def importe(valor) -> Decimal:
    if isinstance(valor, (int, float, Decimal)):
        return Decimal(str(valor))
    cadena = str(valor).strip().replace("$", "").strip()
    if cadena.startswith("(") and cadena.endswith(")"):
        cadena = "-" + cadena[1:-1]
    if not re.fullmatch(r"-?(?:\d+|\d{1,3}(?:\.\d{3})+)(?:,\d+)?", cadena):
        raise ValueError(f"importe inválido {valor!r}")
    return Decimal(cadena.replace(".", "").replace(",", "."))


def identificador(cuit, tipo, numero) -> ClaveComprobante:
    tipos = {
        "FACTURA A": "FA", "FACTURA B": "FB", "FACTURA C": "FC",
        "NOTA DE CREDITO A": "NC A", "NOTA DE CREDITO B": "NC B", "NOTA DE CREDITO C": "NC C",
        "NOTA DE DEBITO A": "ND A", "NOTA DE DEBITO B": "ND B", "NOTA DE DEBITO C": "ND C",
    }
    tipo = " ".join(normalizar(str(tipo)).upper().split())
    tipo = tipos.get(tipo, tipo)
    partes = re.fullmatch(r"(\d{1,5})\s*-\s*(\d{1,8})", str(numero).strip())
    if not partes or tipo not in {"FA", "FB", "FC", "NC A", "NC B", "NC C", "ND A", "ND B", "ND C"}:
        raise ValueError(f"identificación inválida {tipo} {numero}")
    return ClaveComprobante(str(cuit or "").replace("-", "").strip(), tipo, int(partes[1]), int(partes[2]))


def fecha_libro(valor, fila, avisos):
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    candidatos = []
    for formato in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y"):
        try:
            dia = datetime.strptime(str(valor), formato).date()
        except ValueError:
            continue
        if dia not in candidatos:
            candidatos.append(dia)
    if not candidatos:
        raise ValueError(f"fecha inválida {valor!r}")
    if len(candidatos) == 1:
        return candidatos[0]
    del_periodo = [d for d in candidatos if (d.year, d.month) == PERIODO]
    elegida = del_periodo[0] if del_periodo else candidatos[0]
    criterio = "por el período del libro" if del_periodo else "por convención día/mes/año"
    avisos.append(Incidencia("FECHA_AMBIGUA", "info",
        f"Noviembre fila {fila}: {valor!r} interpretada como {elegida} {criterio}."))
    return elegida


def nombre_base(nombre: str) -> str:
    palabras = re.sub(r"[^a-z0-9]", "", normalizar(nombre))
    return re.sub(r"(?:srl|sa)$", "", palabras)


ESQUEMAS = {
    "Noviembre": "Fecha|Tipo|Número|CUIT|Proveedor|Neto|Exento|IVA|Percepciones|Total|Moneda|Observaciones",
    "Pendientes Octubre": "Fecha|Tipo|Número|CUIT|Proveedor|Total|Pagado|Saldo",
    "Cotizaciones": "Fecha|Comprador|Vendedor",
    "Proveedores": "CUIT|Proveedor|Condición IVA|Moneda|Alias",
    "Cuenta Corriente ARS": "Fecha|Fecha valor|Concepto|Referencia|Operación|Débito|Crédito|Saldo",
    "Caja de Ahorro USD": "Fecha|Concepto|Importe|Saldo",
}
SINONIMOS = {
    "Fecha": ["Fecha emisión", "Fecha de emisión", "Fecha operación"],
    "Tipo": ["Tipo Cbte", "Tipo comprobante"], "Número": ["Nro Comprobante", "Número comprobante", "Comprobante"],
    "CUIT": ["CUIT emisor", "CUIT proveedor"], "Proveedor": ["Razón Social"],
    "Neto": ["Neto gravado"], "Exento": ["No Gravado / Exento", "No gravado"],
    "Pagado": ["Pagado a cuenta"], "Moneda": ["Moneda habitual"], "Alias": ["Alias CBU"],
    "Concepto": ["Descripción", "Detalle"], "Referencia": ["Ref."], "Operación": ["Nro. Operación", "Nro operación"],
    "Débito": ["Débitos", "Debe"], "Crédito": ["Créditos", "Haber"], "Total": ["Importe total"],
}


def etiqueta(valor):
    return re.sub(r"[^a-z0-9]", "", normalizar(str(valor or "")))


def proyectar_filas(hoja):
    campos = ESQUEMAS[hoja.title].split("|")
    aliases = {etiqueta(alias): campo for campo in campos for alias in [campo, *SINONIMOS.get(campo, [])]}
    indices = None
    for numero, fila in enumerate(hoja.values, 1):
        columnas = {aliases[e]: i for i, v in enumerate(fila) if (e := etiqueta(v)) in aliases}
        if len(columnas) == len(campos):
            indices = [columnas[c] for c in campos]
            yield numero, tuple(campos), True
        elif indices is not None:
            yield numero, tuple(fila[i] for i in indices), False
        else:
            yield numero, (None,) * len(campos), False
    if indices is None:
        raise ValueError(f"{hoja.title}: no se encontraron los encabezados {campos}")


def filas(hoja, encabezado):
    for indice, valores, es_cabecera in proyectar_filas(hoja):
        if es_cabecera or not any(v is not None for v in valores):
            continue
        marca = next((v for v in valores if isinstance(v, str) and re.match(r"^(SUBTOTAL|TOTAL)\b", v.strip(), re.I)), None)
        if marca:
            if hoja.title != "Noviembre" or marca.strip().upper().startswith("SUBTOTAL"):
                continue
            valores = (None, None, None, None, marca.strip(), *valores[5:])
        yield indice, valores


def controlar_cuit(cuit, origen, incidencias, vistos: set[str] | None = None):
    limpio = str(cuit or "").replace("-", "").strip()
    aviso = validar_cuit(limpio, origen)
    if aviso:
        if vistos is not None:
            if limpio in vistos:
                return
            vistos.add(limpio)
        incidencias.append(aviso)


def leer_libro(ruta: Path) -> Libro:
    libro = Libro()
    cuits_vistos: set[str] = set()
    wb = load_workbook(ruta, read_only=True, data_only=True)
    try:
        for _, (cuit, nombre, condicion, moneda, alias) in filas(wb["Proveedores"], "CUIT"):
            controlar_cuit(cuit, "Proveedores", libro.incidencias, cuits_vistos)
            libro.proveedores.append(Proveedor(str(cuit).replace("-", ""), nombre, condicion, moneda, alias))
        for fila, (dia, compra, venta) in filas(wb["Cotizaciones"], "Fecha"):
            libro.cotizaciones.append(Cotizacion(fecha_libro(dia, fila, libro.incidencias), importe(compra), importe(venta)))
        for fila, valores in filas(wb["Pendientes Octubre"], "Fecha"):
            _, tipo, nro, cuit, _, total, pagado, saldo = valores
            controlar_cuit(cuit, f"Pendientes Octubre fila {fila}", libro.incidencias, cuits_vistos)
            apertura = Apertura(fila, identificador(cuit, tipo, nro), importe(total), importe(pagado or 0))
            libro.pendientes_octubre.append(apertura)
            if saldo is not None and importe(saldo) != apertura.saldo:
                libro.incidencias.append(Incidencia("SALDO_OCTUBRE", "advertencia",
                    f"Pendientes Octubre fila {fila}, {apertura.clave}: calculado {apertura.saldo}, celda {saldo}."))
        totales_declarados = []
        for fila, valores in filas(wb["Noviembre"], "Fecha"):
            dia, tipo, nro, cuit, proveedor, neto, exento, iva, perc, total, moneda, obs = valores
            if not tipo and not nro and str(proveedor).upper().startswith(("TOTAL", "SUBTOTAL")):
                if str(proveedor).upper().startswith("TOTAL"):
                    totales_declarados.append((fila, total))
                continue
            avisos = []
            try:
                fecha = fecha_libro(dia, fila, avisos)
                clave = identificador(cuit, tipo, nro)
                montos = Importes(importe(neto or 0), importe(exento or 0), importe(iva or 0),
                                  importe(perc or 0), importe(total))
            except ValueError as error:
                libro.incidencias.append(Incidencia("FILA_INVALIDA", "error", f"Noviembre fila {fila}: {error}"))
                continue
            if not clave.cuit_emisor:
                candidatos = [p.cuit for p in libro.proveedores if nombre_base(p.nombre) == nombre_base(proveedor)]
                if len(candidatos) == 1:
                    clave = identificador(candidatos[0], tipo, nro)
                    avisos.append(Incidencia("CUIT_RECUPERADO", "advertencia",
                        f"Noviembre fila {fila}: CUIT vacío para {nro}, maestro de proveedores indica {clave.cuit_emisor}."))
                else:
                    avisos.append(Incidencia("CUIT_FALTANTE", "error", f"Noviembre fila {fila}: falta CUIT para {nro}."))
            if clave.cuit_emisor:
                controlar_cuit(clave.cuit_emisor, f"Noviembre fila {fila}", libro.incidencias, cuits_vistos)
            else:
                libro.incidencias.extend(avisos)
                continue
            libro.asientos.append(Asiento(fila, clave, fecha, proveedor, montos, str(moneda or "").upper(),
                                          str(obs or ""), str(cuit or ""), tuple(avisos)))
        suma = sum((a.importes.total for a in libro.asientos), CERO)
        if len(totales_declarados) != 1 or totales_declarados[0][1] is None:
            libro.incidencias.append(Incidencia("TOTAL_LIBRO", "error",
                f"Noviembre: se requiere un total declarado para controlar los {suma} ARS de los asientos."))
        else:
            fila, total = totales_declarados[0]
            declarado = importe(total)
            if declarado != suma:
                libro.incidencias.append(Incidencia("TOTAL_LIBRO", "error",
                    f"Noviembre fila {fila}: total declarado {declarado}, suma de asientos {suma}, "
                    f"diferencia {suma - declarado} ARS."))
    finally:
        wb.close()
    return libro