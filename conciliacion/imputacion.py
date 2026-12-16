"""Estrategias de identificación e imputación. Los importes bancarios aquí son positivos."""
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
import re

from .banco import Movimiento
from .compras import ResultadoCompras
from .contratos import ClaveComprobante
from .libro import CERO, nombre_base

CIERRE = date(2026, 11, 30)
FIN = date(2026, 12, 31)


@dataclass
class FacturaPago:
    clave: ClaveComprobante
    fecha: date
    origen: str
    evidencia: str
    estado_compra: str
    base_ars: Decimal
    base_imponible: Decimal | None
    moneda: str = "ARS"
    tasa: Decimal = Decimal(1)
    clave_documental_propuesta: ClaveComprobante | None = None
    importe_correcto: Decimal | None = None
    notas_ars: Decimal = CERO
    notas_diciembre_ars: Decimal = CERO
    banco_noviembre: Decimal = CERO
    retenido_noviembre: Decimal = CERO
    banco_diciembre: Decimal = CERO
    retenido_diciembre: Decimal = CERO
    cambio_noviembre: Decimal = CERO
    cambio_diciembre: Decimal = CERO

    @property
    def saldo_30_11(self) -> Decimal:
        if self.fecha > CIERRE:
            return CERO
        return self.base_ars + self.notas_ars + self.cambio_noviembre - self.banco_noviembre - self.retenido_noviembre

    @property
    def saldo_final(self) -> Decimal:
        return (self.base_ars + self.notas_ars + self.notas_diciembre_ars + self.cambio_noviembre
                + self.cambio_diciembre - self.banco_noviembre - self.retenido_noviembre
                - self.banco_diciembre - self.retenido_diciembre)

    def pendiente_en(self, moneda: str) -> Decimal:
        if moneda == "ARS":
            return self.saldo_final
        if moneda == self.moneda:
            return (self.saldo_final / self.tasa).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
        return CERO


class Beneficiarios:
    def __init__(self, compras: ResultadoCompras):
        self.nombres = defaultdict(set)
        self.alias = defaultdict(set)
        for p in compras.libro.proveedores:
            self.nombres[nombre_base(p.nombre)].add(p.cuit)
            if p.alias:
                self.alias[p.alias.strip().upper()].add(p.cuit)
        for c in compras.libro.asientos:
            self.nombres[nombre_base(c.proveedor)].add(c.clave.cuit_emisor)

    def identificar(self, m: Movimiento) -> str | None:
        concepto = " ".join(m.concepto.upper().split())
        explicito = re.search(r"\bCUIT\s*:?\s*(\d{2}-?\d{8}-?\d)\b", concepto)
        if explicito:
            return explicito[1].replace("-", "")
        if concepto.startswith("PAGO PROVEEDORES "):
            alias_txt = re.split(r"\s+OP[-\s]\d+", concepto.removeprefix("PAGO PROVEEDORES "))[0].strip().rstrip(".")
            encontrados = self.alias.get(alias_txt, set())
            if not encontrados and len(alias_txt) >= 8:
                encontrados = {c for a, cuits in self.alias.items() if a.startswith(alias_txt) for c in cuits}
        else:
            prefijo = re.match(
                r"^(?:TRANSF\.?\s*ENVIADA\s*A\s*|DEB\.?\s*TRANSF\.?\s*|TRANSF\.?\s*EXTERIOR/LOCAL\s*USD\s*|DEB\.?\s*AUT(?:OMATICO)?\.?\s*)",
                concepto,
            )
            if not prefijo:
                return None
            texto = re.split(r"\s+(?:OP|REF|FACT|FC)[-\s:]\d+", concepto[prefijo.end():])[0]
            nombre = nombre_base(texto)
            encontrados = self.nombres.get(nombre, set())
            if not encontrados and len(nombre) >= 8:
                encontrados = {c for n, cuits in self.nombres.items()
                               if n.startswith(nombre) or nombre.startswith(n) for c in cuits}
        return next(iter(encontrados)) if len(encontrados) == 1 else None


@dataclass
class Propuesta:
    regla: str
    asignaciones: list[tuple[FacturaPago, Decimal]] = field(default_factory=list)
    candidatos: list[ClaveComprobante] = field(default_factory=list)


ReglaPago = Callable[[Movimiento, Sequence[FacturaPago]], Propuesta | None]


def por_cambio_implicito(m: Movimiento, facturas: Sequence[FacturaPago]) -> Propuesta | None:
    if m.moneda != "ARS":
        return None
    monto = -m.importe
    referencia = re.search(r"\b(\d{1,5})-(\d{6,8})\b", m.referencia)
    posibles = []
    for f in facturas:
        if f.moneda != "USD" or f.tasa <= 0 or abs(f.saldo_final - monto) <= Decimal("1.50"):
            continue
        if referencia and (f.clave.punto_venta, f.clave.numero) != tuple(map(int, referencia.groups())):
            continue
        dolares = f.pendiente_en("USD")
        if dolares > 0 and abs(monto / dolares - f.tasa) <= f.tasa * Decimal(".05"):
            posibles.append(f)
    if len(posibles) == 1:
        return Propuesta("cancelación USD a cambio implícito", [(posibles[0], monto)])
    if posibles:
        return Propuesta("varias facturas USD compatibles", candidatos=[f.clave for f in posibles])
    return None


def por_referencia(m: Movimiento, facturas: Sequence[FacturaPago]) -> Propuesta | None:
    ref = re.search(r"\b(\d{1,5})-(\d{6,8})\b", m.referencia)
    if not ref:
        return None
    posibles = [f for f in facturas if (f.clave.punto_venta, f.clave.numero) == (int(ref[1]), int(ref[2]))]
    monto = -m.importe
    if len(posibles) == 1:
        cambio = por_cambio_implicito(m, posibles)
        if cambio and cambio.asignaciones:
            return cambio
    if len(posibles) == 1 and posibles[0].pendiente_en(m.moneda) >= monto:
        return Propuesta("referencia bancaria", [(posibles[0], monto)])
    return Propuesta("referencia sin saldo compatible", candidatos=[f.clave for f in posibles])


def por_suma_exacta(m: Movimiento, facturas: Sequence[FacturaPago]) -> Propuesta | None:
    """Dos soluciones alcanzan para demostrar que una combinación es ambigua."""
    objetivo = -m.importe
    opciones: dict[Decimal, list[tuple[int, ...]]] = {CERO: [()]}
    for indice, factura in enumerate(facturas):
        monto = factura.pendiente_en(m.moneda)
        if not CERO < monto <= objetivo:
            continue
        nuevas = defaultdict(list)
        for acumulado, grupos in opciones.items():
            suma = acumulado + monto
            if suma <= objetivo:
                nuevas[suma].extend(g + (indice,) for g in grupos)
        for suma, grupos in nuevas.items():
            opciones[suma] = (opciones.get(suma, []) + grupos)[:2]
        if len(opciones) > 50_000:
            return None
    soluciones = opciones.get(objetivo, [])
    if len(soluciones) == 1:
        grupo = [facturas[i] for i in soluciones[0]]
        return Propuesta("saldo exacto" if len(grupo) == 1 else "suma exacta de saldos",
                         [(f, f.pendiente_en(m.moneda)) for f in grupo])
    if soluciones:
        indices = sorted({i for grupo in soluciones for i in grupo})
        return Propuesta("varias combinaciones exactas", candidatos=[facturas[i].clave for i in indices])
    return None


def por_pago_en_pesos_enteros(m: Movimiento, facturas: Sequence[FacturaPago]) -> Propuesta | None:
    monto = -m.importe
    if m.moneda != "ARS" or monto != monto.to_integral_value():
        return None
    posibles = [f for f in facturas if 0 < f.saldo_final - monto <= Decimal("1.50")]
    if len(posibles) == 1:
        return Propuesta("pago en pesos enteros con saldo de centavos", [(posibles[0], monto)])
    if posibles:
        return Propuesta("varios saldos próximos", candidatos=[f.clave for f in posibles])
    return None


def por_importe_correcto_comprobante(m: Movimiento, facturas: Sequence[FacturaPago]) -> Propuesta | None:
    monto = -m.importe
    if m.moneda != "ARS":
        return None
    posibles = [f for f in facturas if f.importe_correcto is not None
                and f.pendiente_en("ARS") == f.base_ars and f.importe_correcto == monto]
    if len(posibles) == 1:
        return Propuesta("importe correcto de comprobante mal sumado", [(posibles[0], monto)])
    return None


def por_pago_parcial_unico(m: Movimiento, facturas: Sequence[FacturaPago]) -> Propuesta | None:
    monto = -m.importe
    abiertas = [f for f in facturas if f.pendiente_en(m.moneda) > CERO]
    if len(abiertas) == 1 and CERO < monto < abiertas[0].pendiente_en(m.moneda):
        return Propuesta("pago parcial (único comprobante abierto)", [(abiertas[0], monto)])
    return None