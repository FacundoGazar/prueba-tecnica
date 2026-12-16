"""Conciliación de saldos de proveedores a noviembre y seguimiento a diciembre."""
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import re

from .banco import Extracto, Movimiento, Retencion, leer_extracto, leer_retenciones
from .compras import AplicacionNota, ResultadoCompras
from .contratos import ClaveComprobante, Incidencia
from .imputacion import (Beneficiarios, CIERRE, FIN, FacturaPago, Propuesta, ReglaPago,
                         por_cambio_implicito, por_importe_correcto_comprobante,
                         por_pago_en_pesos_enteros, por_pago_parcial_unico, por_referencia, por_suma_exacta)
from .libro import CERO, identificador


@dataclass(frozen=True)
class Imputacion:
    clave: ClaveComprobante
    fecha: date
    origen: str
    regla: str
    moneda: str
    monto: Decimal
    monto_ars: Decimal


@dataclass
class PagoBanco:
    movimiento: Movimiento
    cuit: str | None
    estado: str
    candidatos: list[ClaveComprobante] = field(default_factory=list)
    contrapartida: str | None = None


@dataclass
class ResultadoPagos:
    facturas: list[FacturaPago]
    pagos: list[PagoBanco]
    retenciones: list[Retencion]
    imputaciones: list[Imputacion]
    incidencias: list[Incidencia]
    movimientos_leidos: dict[str, int]
    aplicaciones_notas: list[AplicacionNota]
    debitos_por_moneda: dict[str, Decimal] = field(default_factory=dict)

    @property
    def saldo_30_11(self) -> Decimal:
        return sum((max(CERO, f.saldo_30_11) for f in self.facturas), CERO)

    @property
    def saldo_cierre_tras_diciembre(self) -> Decimal:
        return sum((max(CERO, f.saldo_final) for f in self.facturas if f.fecha <= CIERRE), CERO)


def preparar_facturas(compras: ResultadoCompras, incidencias: list[Incidencia]) -> list[FacturaPago]:
    facturas = [FacturaPago(a.clave, date(2026, 10, 31), "Pendientes Octubre",
                            f"Pendientes Octubre!{a.fila}: total menos pagado a cuenta",
                            "saldo de apertura", a.saldo, None) for a in compras.libro.pendientes_octubre]
    for c in compras.cruces:
        if c.clave.tipo.startswith("NC ") or c.estado == "documento no aplicable":
            continue
        if not c.asientos:
            doc = c.documentos[0]
            if not doc.fecha or doc.fecha > FIN or doc.clave.tipo.startswith("NC "):
                continue
            if doc.fecha < date(2026, 11, 1):
                continue
            if doc.moneda != "ARS" or doc.total_impreso is None:
                if c.estado == "sin registrar":
                    incidencias.append(Incidencia("SIN_REGISTRAR_SIN_VALUACION", "advertencia",
                        f"{c.clave}: comprobante en {doc.moneda} sin registrar en libro ni conversión ARS."))
                continue
            if c.estado not in {"sin registrar", "documento de otro período"}:
                continue
            facturas.append(FacturaPago(c.clave, doc.fecha, "Sólo comprobante", doc.paginas[0].archivo,
                                       c.estado, doc.total_impreso, doc.neto_gravado))
            continue
        a = c.asientos[0]
        if len({r.importes.total for r in c.asientos}) > 1:
            incidencias.append(Incidencia("DEUDA_EN_CONFLICTO", "error",
                f"{c.clave}: filas duplicadas con totales distintos; se toma importe de respaldo/menor fila como provisional."))
            doc_valido = c.documentos[0] if c.documentos and c.documentos[0].total_impreso is not None else None
            base_conf = (c.conversion.a_pesos(doc_valido.total_impreso, c.clave.tipo)
                         if doc_valido and c.conversion else min(r.importes.total for r in c.asientos))
            facturas.append(FacturaPago(c.clave, a.fecha, "Noviembre", f"Noviembre!{a.fila} (en conflicto)",
                                        "deuda en conflicto", base_conf, a.importes.neto))
            continue
        base, evidencia = a.importes.total, f"Noviembre!{a.fila}"
        moneda, tasa = "ARS", Decimal(1)
        importe_correcto = None
        if c.conversion and c.documentos and c.clave == c.documentos[0].clave:
            doc = c.documentos[0]
            moneda, tasa = c.conversion.moneda, c.conversion.tasa
            if doc.total_impreso is not None:
                base = c.conversion.a_pesos(doc.total_impreso, c.clave.tipo)
                evidencia = f"{doc.paginas[0].archivo}; {c.conversion.fuente}"
            if moneda == "ARS" and any(i.codigo == "CONTROL_COMPONENTES" for i in doc.incidencias):
                base_comp = doc.neto_gravado if doc.neto_gravado is not None else doc.subtotal
                if base_comp is not None:
                    suma_comp = base_comp + (doc.iva or CERO) + (doc.otros_tributos or CERO)
                    if suma_comp != base:
                        importe_correcto = suma_comp
        sugerida = c.documentos[0].clave if c.estado == "identidad a confirmar" else None
        facturas.append(FacturaPago(c.clave, a.fecha, "Noviembre", evidencia, c.estado,
                                    base, a.importes.neto, moneda, tasa, sugerida, importe_correcto))
    return facturas


def devoluciones(movimientos: list[Movimiento], incidencias: list[Incidencia]) -> dict[str, Movimiento]:
    por_op = defaultdict(list)
    for m in movimientos:
        if m.importe < 0 and m.operacion:
            por_op[m.cuenta, m.operacion].append(m)
    pares = {}
    for m in movimientos:
        if "DEVOLUCION TRANSF. RECHAZADA" not in m.concepto.upper():
            continue
        ref = re.search(r"\bOP\s+(\d+)", m.concepto)
        candidatos = [d for d in por_op[m.cuenta, ref[1]] if d.fecha <= m.fecha and d.importe == -m.importe] if ref else []
        if len(candidatos) == 1 and candidatos[0].origen not in pares:
            original = candidatos[0]
            pares[original.origen], pares[m.origen] = m, original
            incidencias.append(Incidencia("TRANSFERENCIA_RECHAZADA", "info",
                f"OP {original.operacion} por {m.importe} {m.moneda} del {original.fecha}, "
                f"devuelta el {m.fecha} en OP {m.operacion}. Excluida del pago efectivo."))
        else:
            incidencias.append(Incidencia("DEVOLUCION_SIN_PAREJA", "advertencia",
                f"{m.origen}: {m.concepto}, crédito {m.importe} {m.moneda}."))
    return pares


def es_pago(m: Movimiento) -> bool:
    return m.importe < 0 and m.concepto.upper().startswith((
        "TRF ", "TRANSF. ", "PAGO PROVEEDORES", "DEB. TRANSF", "CHEQUE CLEARING",
        "DEB. AUT.", "DEB. AUTOMATICO"))


def aplicar_retenciones(dia: date, certificados: list[Retencion], pagos: list[PagoBanco],
                        resultado: ResultadoPagos, duplicados: set[str]) -> None:
    grupos = defaultdict(list)
    for r in certificados:
        if r.certificado in duplicados:
            resultado.incidencias.append(Incidencia("CERTIFICADO_DUPLICADO", "error",
                f"Fila {r.fila}: certificado {r.certificado} repetido, importe {r.importe} ARS."))
        else:
            grupos[r.cuit, r.referencia, r.base].append(r)
    for (cuit, referencia, base), grupo in grupos.items():
        monto = sum(r.importe for r in grupo)
        posibles = [f for f in resultado.facturas if f.clave.cuit_emisor == cuit and f.fecha <= dia
                    and f.saldo_final >= monto and f.base_imponible == base]
        if referencia:
            ref = re.fullmatch(r"(FACTURA\s+[ABC]|F[ABC]|ND\s+[ABC])\s+(?:N[º°]?\s*)?(\d+-\d+)", referencia.strip().upper())
            clave = identificador(cuit, *ref.groups()) if ref else None
            posibles = [f for f in posibles if f.clave == clave]
            regla = "certificado con referencia"
        else:
            def acredita_neto(f: FacturaPago) -> bool:
                transferencias = []
                for p in pagos:
                    m = p.movimiento
                    if (p.cuit != cuit or m.moneda != "ARS" or abs((m.fecha - dia).days) > 3
                            or m.fecha < f.fecha):
                        continue
                    usos = [i for i in resultado.imputaciones if i.origen == m.origen]
                    if any(i.clave != f.clave for i in usos):
                        continue
                    previo = sum((i.monto_ars for i in usos), CERO)
                    if -m.importe == f.saldo_final + previo - monto:
                        transferencias.append(p)
                if len(transferencias) != 1:
                    return False
                m = transferencias[0].movimiento
                ref = re.search(r"\b(\d{1,5})-(\d{6,8})\b", m.referencia)
                if ref:
                    return (int(ref[1]), int(ref[2])) == (f.clave.punto_venta, f.clave.numero)
                otras = [otra for otra in resultado.facturas if otra is not f
                         and otra.clave.cuit_emisor == cuit and otra.fecha <= dia]
                return por_suma_exacta(m, otras) is None

            posibles = [f for f in posibles if acredita_neto(f)]
            regla = "certificado por CUIT, base y transferencia neta dentro de tres días"
        if len(posibles) != 1 or any(r.importe <= 0 or
                (r.base * r.alicuota / 100).quantize(Decimal(".01"), rounding=ROUND_HALF_UP) != r.importe
                for r in grupo):
            resultado.incidencias.append(Incidencia("RETENCION_SIN_IMPUTAR", "advertencia",
                f"{dia}, CUIT {cuit}: certificados {', '.join(r.certificado for r in grupo)} por {monto} ARS."))
            continue
        factura = posibles[0]
        for r in grupo:
            resultado.imputaciones.append(Imputacion(factura.clave, dia, r.certificado, regla, "ARS", r.importe, r.importe))
        if dia <= CIERRE:
            factura.retenido_noviembre += monto
        else:
            factura.retenido_diciembre += monto


def revisar_pago(p: PagoBanco, facturas: list[FacturaPago], posibles: Sequence[FacturaPago], propuesta: Propuesta | None):
    m = p.movimiento
    monto = -m.importe
    if propuesta:
        p.estado, p.candidatos = propuesta.regla, propuesta.candidatos
        return
    if not p.cuit:
        p.estado = ("débito automático sin proveedor vinculado" if m.concepto.startswith("DEB. AUT")
                    else "beneficiario sin identificar")
        p.candidatos = [f.clave for f in facturas if f.fecha <= m.fecha and f.pendiente_en(m.moneda) == monto]
        return
    futuras = [f.clave for f in facturas if f.clave.cuit_emisor == p.cuit and f.fecha > m.fecha
               and f.pendiente_en(m.moneda) == monto]
    if futuras:
        p.estado, p.candidatos = "posible anticipo", futuras
        return
    canceladas = [f.clave for f in posibles if f.saldo_final == 0 and m.moneda == "ARS"
                  and f.banco_noviembre + f.banco_diciembre == monto]
    if canceladas:
        p.estado, p.candidatos = "posible pago repetido", canceladas
        return
    p.estado = "sin imputar"
    p.candidatos = [f.clave for f in posibles if abs(f.pendiente_en(m.moneda) - monto) <= Decimal(1)
                    and f.pendiente_en(m.moneda) > 0]
    for f in facturas:
        otra = f.clave_documental_propuesta
        if (otra and otra.cuit_emisor == p.cuit and f.clave.cuit_emisor != p.cuit
                and f.fecha <= m.fecha and f.pendiente_en(m.moneda) == monto):
            p.estado = "CUIT del libro a confirmar"
            p.candidatos.append(f.clave)


class AgentePagos:
    def __init__(self, reglas: Sequence[ReglaPago] = (
        por_referencia,
        por_suma_exacta,
        por_pago_en_pesos_enteros,
        por_importe_correcto_comprobante,
        por_cambio_implicito,
        por_pago_parcial_unico,
    ), lector_banco=leer_extracto, lector_retenciones=leer_retenciones):
        self.reglas = tuple(reglas)
        self.lector_banco = lector_banco
        self.lector_retenciones = lector_retenciones

    def ejecutar(self, compras: ResultadoCompras, banco: Path, retenciones: Path) -> ResultadoPagos:
        extracto = self.lector_banco(banco)
        if not isinstance(extracto, Extracto):
            extracto = Extracto(list(extracto), [])
        movimientos = [m for m in extracto.movimientos if date(2026, 11, 1) <= m.fecha <= FIN]
        certificados = [r for r in self.lector_retenciones(retenciones) if date(2026, 11, 1) <= r.fecha <= FIN]
        incidencias = list(extracto.incidencias)
        facturas = preparar_facturas(compras, incidencias)
        resultado = ResultadoPagos(facturas, [], certificados, [], incidencias,
                                   dict(Counter(m.moneda for m in movimientos)), compras.aplicaciones_notas)
        pares = devoluciones(movimientos, incidencias)
        for m in movimientos:
            if m.importe < 0 and m.origen not in pares:
                resultado.debitos_por_moneda[m.moneda] = resultado.debitos_por_moneda.get(m.moneda, CERO) - m.importe
        titulares = Beneficiarios(compras)
        pagos_dia = defaultdict(list)
        for m in movimientos:
            if m.origen in pares:
                otro = pares[m.origen]
                resultado.pagos.append(PagoBanco(m, titulares.identificar(m if m.importe < 0 else otro),
                    "transferencia rechazada" if m.importe < 0 else "devolución", contrapartida=otro.origen))
            elif es_pago(m):
                pago = PagoBanco(m, titulares.identificar(m), "pendiente")
                resultado.pagos.append(pago)
                pagos_dia[m.fecha].append(pago)
        por_fecha = defaultdict(list)
        for r in certificados:
            por_fecha[r.fecha].append(r)
        duplicados = {k for k, n in Counter(r.certificado for r in certificados).items() if n > 1}
        fechas_notas = {a.clave: a.fecha for a in compras.libro.asientos if a.clave.tipo.startswith("NC ")}
        notas = defaultdict(list)
        for nota in compras.aplicaciones_notas:
            notas[fechas_notas[nota.nota]].append(nota)
        por_clave = {f.clave: f for f in facturas}
        for dia in sorted(set(pagos_dia) | set(por_fecha) | set(notas)):
            for nota in notas[dia]:
                if nota.factura in por_clave and dia <= FIN:
                    f = por_clave[nota.factura]
                    if dia <= CIERRE:
                        f.notas_ars += nota.importe_ars
                    else:
                        f.notas_diciembre_ars += nota.importe_ars
            ventana = [p for fecha, grupo in pagos_dia.items() if abs((fecha - dia).days) <= 3 for p in grupo]
            inicio = len(resultado.imputaciones)
            aplicar_retenciones(dia, por_fecha[dia], ventana, resultado, duplicados)
            retenidas = {i.clave for i in resultado.imputaciones[inicio:]}
            for previo in ventana:
                m = previo.movimiento
                if (m.fecha < dia and any(f.clave in retenidas and f.clave.cuit_emisor == previo.cuit
                    and f.fecha <= m.fecha for f in facturas)
                    and not any(i.origen == m.origen for i in resultado.imputaciones)):
                    resultado.incidencias[:] = [i for i in resultado.incidencias if not (
                        i.codigo == "PAGO_SIN_IMPUTAR" and i.descripcion_determinista.startswith(m.origen + ","))]
                    previo.candidatos.clear()
                    self.imputar(previo, resultado)
            for p in pagos_dia[dia]:
                self.imputar(p, resultado)
        for f in facturas:
            if f.saldo_final < 0:
                incidencias.append(Incidencia("SALDO_A_FAVOR", "advertencia",
                    f"{f.clave}: saldo al 31/12 de {f.saldo_final} ARS; "
                    f"crédito a favor de Distribuidora Andina por {-f.saldo_final} ARS."))
        return resultado

    def imputar(self, p: PagoBanco, resultado: ResultadoPagos) -> None:
        m = p.movimiento
        disponibles = [f for f in resultado.facturas if f.fecha <= m.fecha and
                       (f.clave.cuit_emisor == p.cuit or (f.clave_documental_propuesta and
                        f.clave_documental_propuesta.cuit_emisor == p.cuit))]
        propuesta = None
        candidatos = []
        if p.cuit:
            for regla in self.reglas:
                intento = regla(m, disponibles)
                if intento:
                    propuesta = intento
                    candidatos.extend(intento.candidatos)
                if propuesta and propuesta.asignaciones:
                    break
        elif m.concepto.upper().startswith(("CHEQUE CLEARING", "DEB. AUT")):
            exactas = [f for f in resultado.facturas if f.fecha <= m.fecha and f.pendiente_en(m.moneda) == -m.importe]
            if len(exactas) == 1:
                propuesta = Propuesta("asignado por importe único (sin CUIT)", [(exactas[0], -m.importe)])
        if not propuesta or not propuesta.asignaciones:
            revisar_pago(p, resultado.facturas, disponibles, propuesta)
            p.candidatos = list(dict.fromkeys(p.candidatos + candidatos))
            sin_respaldo = any(f.estado_compra == "sin respaldo legible" and (f.clave in p.candidatos or
                (f in disponibles and f.pendiente_en(m.moneda) == -m.importe)) for f in resultado.facturas)
            candidatos_txt = ", ".join(map(str, p.candidatos)) or "ninguno"
            resultado.incidencias.append(Incidencia("PAGO_SIN_IMPUTAR", "error" if sin_respaldo else "advertencia",
                f"{m.origen}, OP {m.operacion or 'sin número'} del {m.fecha}, {-m.importe} {m.moneda}: "
                f"{p.estado}. Candidatos: {candidatos_txt}."))
            return
        for f, monto in propuesta.asignaciones:
            if propuesta.regla == "cancelación USD a cambio implícito":
                implicito = monto / f.pendiente_en("USD")
                diferencia = monto - f.saldo_final
                if m.fecha <= CIERRE:
                    f.cambio_noviembre += diferencia
                else:
                    f.cambio_diciembre += diferencia
                resultado.incidencias.append(Incidencia("DIFERENCIA_CAMBIO", "info",
                    f"{f.clave}: TC implícito {implicito:.4f}, emisión {f.tasa}; diferencia {diferencia} ARS."))
            pesos = monto if m.moneda == "ARS" else (monto * f.tasa).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
            if m.fecha <= CIERRE:
                f.banco_noviembre += pesos
            else:
                f.banco_diciembre += pesos
            resultado.imputaciones.append(Imputacion(f.clave, m.fecha, m.origen, propuesta.regla, m.moneda, monto, pesos))
            if propuesta.regla == "pago en pesos enteros con saldo de centavos":
                resultado.incidencias.append(Incidencia("SALDO_CENTAVOS", "info",
                    f"{f.clave}, OP {m.operacion}: pagado {pesos} ARS, resta {f.saldo_final} ARS."))
            elif propuesta.regla == "importe correcto de comprobante mal sumado":
                resultado.incidencias.append(Incidencia("DIFERENCIA_SUMA_PROVEEDOR", "advertencia",
                    f"{f.clave}, OP {m.operacion}: pagado {pesos} ARS (neto + IVA), resta {f.saldo_final} ARS por error de suma del proveedor."))
            elif propuesta.regla == "pago parcial (único comprobante abierto)":
                resultado.incidencias.append(Incidencia("PAGO_PARCIAL", "info",
                    f"{f.clave}, OP {m.operacion}: pago parcial por {pesos} ARS, resta {f.saldo_final} ARS."))
        p.estado = propuesta.regla