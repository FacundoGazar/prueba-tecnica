from collections import Counter, defaultdict
from dataclasses import replace
from datetime import date
from decimal import Decimal as D
from pathlib import Path

import pytest

from conciliacion.banco import leer_banco, leer_retenciones
from conciliacion.compras import AgenteCompras
from conciliacion.documentos import AgenteDocumentos
from conciliacion.imputacion import CIERRE, por_suma_exacta
from conciliacion.pagos import AgentePagos, aplicar_retenciones
from conciliacion.visual import ExtraccionVisual

DATA = Path(__file__).resolve().parents[1] / "data"
BANCO = DATA / "banco" / "extracto_bancario.xlsx"
RETENCIONES = DATA / "retenciones_practicadas.csv"


@pytest.fixture(scope="module")
def compras(tmp_path_factory):
    documentos = AgenteDocumentos(ExtraccionVisual(tmp_path_factory.mktemp("ocr-pagos")))
    return AgenteCompras().ejecutar(DATA / "libro_compras.xlsx", documentos.ejecutar(DATA / "facturas"))


@pytest.fixture(scope="module")
def pagos(compras):
    return AgentePagos().ejecutar(compras, BANCO, RETENCIONES)


def factura(r, numero):
    encontrada, = (f for f in r.facturas if f.clave.numero == numero)
    return encontrada


def movimiento(r, op):
    encontrado, = (p for p in r.pagos if p.movimiento.operacion == str(op))
    return encontrado


def test_integridad_de_los_extractos():
    movimientos = leer_banco(BANCO)
    assert Counter(m.moneda for m in movimientos) == {"ARS": 2890, "USD": 12}
    assert len({m.origen for m in movimientos}) == len(movimientos)
    saldos = {"ARS": D("185000000"), "USD": D("38500")}
    for m in movimientos:
        saldos[m.moneda] += m.importe
        assert m.saldo == saldos[m.moneda]
    reconstruido, = (m for m in movimientos if m.moneda == "ARS" and m.fila == 215)
    assert reconstruido.ultima_fila == 216
    assert "CUIT 30666807169" in reconstruido.concepto
    cheque, = (m for m in movimientos if m.operacion == "649861464")
    assert cheque.fecha == date(2026, 11, 16) and cheque.fecha_valor == date(2026, 11, 17)


def test_ferreteria_y_retenciones(pagos):
    f = factura(pagos, 13556)
    assert f.base_ars == D("1411984.85")
    assert f.banco_noviembre == D("1371142.32")
    assert f.retenido_noviembre == D("40842.53")
    assert f.saldo_30_11 == f.saldo_final == 0
    assert {i.origen for i in pagos.imputaciones if i.clave == f.clave} == {
        "Cuenta Corriente ARS!1171", "06207-00005670", "02960-00057128"}
    assert factura(pagos, 22007).retenido_noviembre == D("51021.14")


def test_certificados_sin_numero_y_posteriores_al_cierre(pagos):
    clima = factura(pagos, 20644)
    assert clima.retenido_noviembre == D("35070.66")
    assert clima.banco_noviembre == D("1177372.27")
    assert clima.saldo_30_11 == 0
    madera = factura(pagos, 10676)
    assert madera.saldo_30_11 == D("3013888.48") and madera.saldo_final == 0
    assert madera.retenido_noviembre == 0 and madera.retenido_diciembre == D("87178.59")


def test_rechazo_y_segundo_pago(pagos):
    f = factura(pagos, 14425)
    assert f.saldo_30_11 == D("2065733.67") and f.saldo_final == 0
    intento = movimiento(pagos, 737284486)
    devolucion = movimiento(pagos, 920027295)
    assert intento.contrapartida == devolucion.movimiento.origen
    assert devolucion.contrapartida == intento.movimiento.origen
    eventos = [i for i in pagos.imputaciones if i.clave == f.clave]
    assert [(i.fecha, i.origen) for i in eventos] == [(date(2026, 12, 4), movimiento(pagos, 686346080).movimiento.origen)]


def test_grupos_parciales_y_nota_despues_del_pago(pagos):
    lote = movimiento(pagos, 968024161)
    assert lote.estado == "suma exacta de saldos"
    assert {i.clave.numero for i in pagos.imputaciones if i.origen == lote.movimiento.origen} == {16291, 1505, 10564}
    f = factura(pagos, 6312)
    assert [i.monto for i in pagos.imputaciones if i.clave == f.clave] == [D("1441349.61"), D("960899.74")]
    assert f.saldo_30_11 == 0
    assert factura(pagos, 10555).saldo_30_11 == D("1358762")
    assert factura(pagos, 22557).saldo_30_11 == D("-537611.37")
    assert factura(pagos, 4411).saldo_30_11 == 0
    assert factura(pagos, 12335).saldo_30_11 == 0


def test_divisas_y_comprobantes_sin_asiento(pagos):
    for numero, usd in [(9799, "1785.96"), (18283, "1461.68")]:
        f = factura(pagos, numero)
        aplicacion, = [i for i in pagos.imputaciones if i.clave == f.clave]
        assert (aplicacion.moneda, aplicacion.monto, aplicacion.monto_ars) == ("USD", D(usd), f.base_ars)
        assert f.saldo_30_11 == 0
    eur = factura(pagos, 23154)
    assert (eur.moneda, eur.saldo_30_11, eur.saldo_final) == ("EUR", D("37007549.19"), 0)
    assert factura(pagos, 15880).saldo_30_11 == D("151181.03")
    assert factura(pagos, 15880).saldo_final == 0
    dic = factura(pagos, 1597)
    assert dic.fecha > CIERRE and dic.saldo_30_11 == 0 and dic.banco_diciembre == D("409623.71")


@pytest.mark.parametrize("op,estado,candidato", [
    (649861464, "beneficiario sin identificar", 15563),
    (272643740, "posible anticipo", 16824),
    (804948266, "posible pago repetido", 9693),
    (643822543, "CUIT del libro a confirmar", 2744),
])
def test_candidatos_sin_imputacion(pagos, op, estado, candidato):
    p = movimiento(pagos, op)
    assert p.estado == estado
    assert [c.numero for c in p.candidatos] == [candidato]
    assert not any(i.origen == p.movimiento.origen for i in pagos.imputaciones)


def test_centavos_factura_sin_respaldo_y_diferencia_impresa(pagos):
    assert factura(pagos, 19672).saldo_30_11 == D("0.66")
    assert factura(pagos, 23089).saldo_final == D("0.30")
    assert factura(pagos, 8951).saldo_final == D("100.00")
    assert factura(pagos, 22981).estado_compra == "sin respaldo legible"
    assert factura(pagos, 22981).saldo_30_11 == 0
    assert factura(pagos, 21242).saldo_final == 0  # Duplicado registrado una sola vez.


def test_conservacion_por_fuente_y_por_corte(pagos):
    aplicado = defaultdict(lambda: D(0))
    for i in pagos.imputaciones:
        aplicado[i.origen] += i.monto
    for p in pagos.pagos:
        if p.movimiento.origen in aplicado:
            assert aplicado[p.movimiento.origen] == -p.movimiento.importe
    for r in pagos.retenciones:
        assert aplicado[r.certificado] == r.importe
    assert pagos.saldo_30_11 == D("111867747.78")
    assert pagos.saldo_cierre_tras_diciembre == D("17891275.06")
    pagos_posteriores = sum(f.banco_diciembre + f.retenido_diciembre for f in pagos.facturas if f.fecha <= CIERRE)
    assert pagos.saldo_30_11 - pagos_posteriores == pagos.saldo_cierre_tras_diciembre


def test_suma_ambigua_y_certificado_duplicado(pagos, compras):
    f = replace(factura(pagos, 13556), base_ars=D(100), banco_noviembre=D(0), retenido_noviembre=D(0))
    m = replace(movimiento(pagos, 386356327).movimiento, importe=D(-100))
    propuesta = por_suma_exacta(m, [f, replace(f, base_ars=D(60)), replace(f, base_ars=D(40))])
    assert propuesta and not propuesta.asignaciones
    r = leer_retenciones(RETENCIONES)[0]
    agente = AgentePagos(lector_banco=lambda _: [], lector_retenciones=lambda _: [r, r])
    resultado = agente.ejecutar(compras, BANCO, RETENCIONES)
    assert not resultado.imputaciones
    assert {i.codigo for i in resultado.incidencias} == {"CERTIFICADO_DUPLICADO"}


def test_retencion_sin_referencia_exige_transferencia_inequivoca(pagos):
    clima = replace(factura(pagos, 20644), banco_noviembre=D(0), retenido_noviembre=D(0))
    pago = movimiento(pagos, 908065280)
    alternativa = replace(clima, clave=replace(clima.clave, numero=123),
                          base_ars=-pago.movimiento.importe, base_imponible=None)
    resultado = replace(pagos, facturas=[clima, alternativa], imputaciones=[], incidencias=[])
    certificados = [r for r in pagos.retenciones if r.cuit == clima.clave.cuit_emisor]
    aplicar_retenciones(pago.movimiento.fecha, certificados, [pago], resultado, set())
    assert clima.retenido_noviembre == 0 and not resultado.imputaciones
    assert resultado.incidencias[0].codigo == "RETENCION_SIN_IMPUTAR"
