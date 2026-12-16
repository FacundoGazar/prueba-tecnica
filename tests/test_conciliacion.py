from datetime import date, timedelta
from decimal import Decimal as D
from pathlib import Path
import socket

import pytest
from openpyxl import Workbook, load_workbook

from conciliacion.banco import leer_banco, leer_retenciones
from conciliacion.contratos import Pagina, validar_cuit
from conciliacion.interpretacion import fecha_emision, identificar
from conciliacion.libro import proyectar_filas
from conciliacion.pagos import AgentePagos
from conciliacion.visual import orden_cabecera
from dataclasses import replace
from orquestador import Configuracion, ejecutar


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(socket.socket, "connect", lambda *args: pytest.fail("Conexión externa inesperada"))


@pytest.mark.parametrize("rotulo,tipo", [
    ("Factura A", "FA"), ("FB", "FB"), ("Factura C", "FC"),
    ("Nota de crédito A", "NC A"), ("ND A", "ND A")])
def test_clave_sin_codigo(rotulo, tipo):
    texto = f"CUIT 30633806129\n{rotulo} 0001-00013556\nCUIT 30-68675021-6"
    clave = identificar(Pagina("prueba", 1, "texto", texto))
    assert (clave.cuit_emisor, clave.tipo, clave.numero) == ("30686750216", tipo, 13556)


@pytest.mark.parametrize("texto", ["17-nov-2026", "17/nov/26", "2026-11-17", "17-11-2026"])
def test_fecha(texto):
    assert fecha_emision("Fecha: " + texto) == date(2026, 11, 17)


def test_orientacion_cuit_y_columnas(monkeypatch):
    assert orden_cabecera("LIMPIEZA TOTAL\nCUIT Factura Punto de Venta\nImporte Total") == 3
    monkeypatch.setenv("STRICT_CUIT_MOD11", "false")
    assert validar_cuit("30686750216").codigo == "CUIT_MOD11"
    monkeypatch.setenv("STRICT_CUIT_MOD11", "true")
    with pytest.raises(ValueError):
        validar_cuit("30686750216")
    with pytest.raises(ValueError):
        validar_cuit("123")
    hoja = Workbook().active
    hoja.title = "Cotizaciones"
    hoja.append(["Vendedor", "Fecha emisión", "Comprador"])
    hoja.append([3, date(2026, 11, 1), 2])
    assert list(proyectar_filas(hoja))[1][1] == (date(2026, 11, 1), 2, 3)


@pytest.fixture(scope="module")
def cierre(tmp_path_factory):
    config = Configuracion(salida=tmp_path_factory.mktemp("cierre"))
    return config, ejecutar(config, completo=True)


def test_compras_pagos_y_excel(cierre):
    _, resultados = cierre
    cruces = {c.clave.numero: c for c in resultados["compras"].cruces}
    assert cruces[7535].estado == "con diferencias"
    assert {d.campo for d in cruces[7535].diferencias} >= {"IVA", "neto gravado", "no gravado / exento"}
    assert any(d.delta == D("-21762.40") for d in cruces[12605].diferencias)
    assert any(i.codigo == "COTIZACION_SIN_VERIFICAR" for i in cruces[23154].incidencias)
    assert cruces[8951].documentos[0].total_impreso == D("1063020.91")
    assert any(i.codigo == "CONTROL_COMPONENTES" for i in cruces[8951].incidencias)
    pagos = resultados["pagos"]
    por_op = {p.movimiento.operacion: p for p in pagos.pagos}
    assert por_op["649861464"].estado == "asignado por importe único (sin CUIT)"
    assert por_op["643822543"].estado == "saldo exacto"
    assert any(f.saldo_final == D("-537611.37") for f in pagos.facturas)
    assert pagos.saldo_30_11 == sum(max(D(0), f.saldo_30_11) for f in pagos.facturas)
    wb = load_workbook(resultados["excel"])
    try:
        s = wb["Por proveedor"]
        assert s[f"H{s.max_row}"].value.startswith("=SUM(")
        assert s.auto_filter.ref.endswith(str(s.max_row - 1))
        cola = list(wb["Para revisar"].values)
        assert sum("00022981" in str(r) for r in cola if r[1] in {"LECTURA_FALLIDA", "SIN_RESPALDO"}) == 1
    finally:
        wb.close()


@pytest.mark.parametrize("dias", [-3, 3, 4])
def test_ventana_retenciones(cierre, dias):
    config, resultados = cierre
    certificados = [replace(r, fecha=r.fecha + timedelta(days=dias)) if not r.referencia else r
                    for r in leer_retenciones(config.retenciones)]
    agente = AgentePagos(lector_banco=leer_banco, lector_retenciones=lambda _: certificados)
    pagos = agente.ejecutar(resultados["compras"], config.banco, config.retenciones)
    clima = next(f for f in pagos.facturas if f.clave.numero == 20644)
    assert (clima.saldo_final == 0) == (abs(dias) <= 3)


def test_conservar_decisiones(cierre):
    from excel import generar_excel

    _, resultados = cierre
    ruta = resultados["excel"]
    wb = load_workbook(ruta)
    wb["Para revisar"]["G6"] = "Otra"
    wb["Para revisar"]["H6"] = "Verificado por el contador"
    wb["Ajustes"]["J6"] = "Firme"
    wb.save(ruta)
    wb.close()
    generar_excel(ruta, resultados["documentos"], resultados["compras"], resultados["pagos"])
    wb = load_workbook(ruta)
    try:
        assert wb["Para revisar"]["G6"].value == "Otra"
        assert wb["Para revisar"]["H6"].value == "Verificado por el contador"
        assert wb["Ajustes"]["J6"].value == "Firme"
    finally:
        wb.close()
