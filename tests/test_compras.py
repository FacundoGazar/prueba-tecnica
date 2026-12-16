from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from conciliacion.compras import AgenteCompras, conversion, evaluar, propuestas
from conciliacion.documentos import AgenteDocumentos
from conciliacion.visual import ExtraccionVisual

DATA = Path(__file__).resolve().parents[1] / "data"
RUTA = DATA / "libro_compras.xlsx"


@pytest.fixture(scope="module")
def compras(tmp_path_factory):
    visual = ExtraccionVisual(tmp_path_factory.mktemp("ocr-compras"))
    documentos = AgenteDocumentos(visual).ejecutar(DATA / "facturas")
    return AgenteCompras().ejecutar(RUTA, documentos)


def por_fila(compras, numero):
    cruce, = (c for c in compras.cruces if any(a.fila == numero for a in c.asientos))
    return cruce


def test_cobertura_y_sentido_inverso(compras):
    filas = [a.fila for c in compras.cruces for a in c.asientos]
    assert sorted(filas) == [i for i in range(6, 70) if i != 48]
    # Control contra la fila TOTAL NOVIEMBRE del archivo fuente, antes de cualquier ajuste.
    assert sum(a.importes.total for a in compras.libro.asientos) == Decimal("146389011.45")
    assert sum(len(c.documentos) for c in compras.cruces) == 66
    assert [c.clave.numero for c in compras.cruces if c.estado == "sin registrar"] == [15880]
    assert {c.clave.numero for c in compras.cruces if c.estado == "sin respaldo legible"} == {22981, 23431}
    assert {c.clave.numero for c in compras.cruces if c.estado == "documento no aplicable"} == {2674, 23502}
    assert [c.clave.numero for c in compras.cruces if c.estado == "documento de otro período"] == [1597]
    assert any(i.codigo == "LECTURA_FALLIDA" for i in compras.incidencias)


def test_ferreteria_y_formatos_del_libro(compras):
    compra = por_fila(compras, 13)
    assert str(compra.clave) == "30686750216 FA 0001-00013556"
    assert compra.estado == "conciliado"
    assert compra.asientos[0].importes.total == Decimal("1411984.85")
    for fila in (20, 24, 36, 53, 56, 69):
        assert por_fila(compras, fila).estado == "conciliado"
    assert por_fila(compras, 24).asientos[0].fecha == date(2026, 11, 5)
    assert por_fila(compras, 36).asientos[0].fecha == date(2026, 11, 10)
    assert por_fila(compras, 6).estado == "a revisar"


def test_duplicados_copias_y_homonimos(compras):
    duplicado = por_fila(compras, 43)
    assert duplicado.estado == "duplicado en libro"
    assert [a.fila for a in duplicado.asientos] == [43, 44]
    assert len(duplicado.documentos) == 1
    for fila in (8, 17):
        c = por_fila(compras, fila)
        assert c.estado == "conciliado" and len(c.documentos) == 2
    c1, c2 = (por_fila(compras, i) for i in (66, 68))
    assert c1.clave.numero == c2.clave.numero == 24155
    assert c1.clave.cuit_emisor != c2.clave.cuit_emisor
    assert c1.estado == c2.estado == "conciliado"


def test_cuit_faltante_y_claves_con_errores(compras):
    registro = por_fila(compras, 35)
    assert registro.asientos[0].cuit_original == ""
    assert registro.documentos[0].clave == registro.clave
    assert [i.codigo for i in registro.incidencias] == ["CUIT_RECUPERADO"]
    for fila in (21, 62):
        c = por_fila(compras, fila)
        assert c.estado == "identidad a confirmar"
        assert c.clave != c.documentos[0].clave
        assert c.incidencias[-1].codigo == "IDENTIDAD_PROPUESTA"


@pytest.mark.parametrize("fila,campo,delta", [(37, "total", "360000"), (41, "IVA", "-0.02"),
                                             (58, "percepciones y otros tributos", "-21762.40")])
def test_diferencias_al_centavo(compras, fila, campo, delta):
    c = por_fila(compras, fila)
    assert c.estado == "con diferencias"
    assert any(d.campo == campo and d.delta == Decimal(delta) for d in c.diferencias)


def test_total_tapado_error_interno_e_iva_no_discriminado(compras):
    for fila, codigo in [(29, "TOTAL_ILEGIBLE"), (42, "SUMA_LIBRO"), (22, "IVA_SIN_DISCRIMINAR")]:
        c = por_fila(compras, fila)
        assert c.estado == ("con diferencias" if fila == 22 else "a revisar") and codigo in {i.codigo for i in c.incidencias}
    for fila in (14, 26, 47, 65):
        assert por_fila(compras, fila).estado == "conciliado"


@pytest.mark.parametrize("fila,moneda,tasa,fuente", [(30, "USD", "1406.25", "BNA vendedor del 2026-11-06"),
                                                    (33, "USD", "1449.03", "impreso"),
                                                    (67, "EUR", "1637.65", "Noviembre!L67")])
def test_conversiones(compras, fila, moneda, tasa, fuente):
    c = por_fila(compras, fila)
    assert c.estado == ("a revisar" if moneda == "EUR" else "conciliado")
    assert c.conversion.moneda == moneda and c.conversion.tasa == Decimal(tasa)
    assert fuente in c.conversion.fuente
    assert c.conversion.a_pesos(c.documentos[0].total_impreso, "FA") == c.asientos[0].importes.total


def test_apertura_y_neteo_una_vez(compras):
    aperturas = compras.libro.pendientes_octubre
    assert len(aperturas) == 32
    assert next(a.saldo for a in aperturas if a.fila == 23) == Decimal("1805083.20")
    aplicaciones = {n.nota.numero: n for n in compras.aplicaciones_notas}
    assert len(aplicaciones) == len(compras.aplicaciones_notas) == 4
    assert aplicaciones[3301].origen_factura == "Pendientes Octubre"
    assert aplicaciones[3301].saldo_despues == Decimal("2314288.61")
    assert aplicaciones[10047].saldo_despues == 0
    assert aplicaciones[10418].importe_ars == Decimal("-537611.37")
    assert aplicaciones[22251].saldo_despues == Decimal("616109.41")


def test_sin_cotizacion_y_copias_con_datos_distintos(compras):
    c = por_fila(compras, 30)
    assert conversion(c.documentos[0], c.asientos[0], replace(compras.libro, cotizaciones=[])) is None
    c = por_fila(compras, 67)
    assert conversion(c.documentos[0], replace(c.asientos[0], observaciones=""), compras.libro) is None
    c = por_fila(compras, 17)
    docs = [c.documentos[0], replace(c.documentos[1], total_impreso=Decimal("123"))]
    assert evaluar(c.clave, c.asientos, docs, compras.libro).estado == "revisar copias"


def test_estrategia_extensible_respeta_unicidad(compras):
    c, otro = (por_fila(compras, i) for i in (21, 62))
    filas = {c.clave: c.asientos}
    docs = {x.documentos[0].clave: x.documentos for x in (c, otro)}
    aceptar = lambda asiento, documento, libro: True
    assert propuestas(filas, docs, compras.libro, [aceptar]) == {}
    docs.pop(otro.documentos[0].clave)
    assert propuestas(filas, docs, compras.libro, []) == {}
    assert propuestas(filas, docs, compras.libro, [aceptar]) == {c.clave: c.documentos[0].clave}
    filas[otro.clave] = otro.asientos
    assert propuestas(filas, docs, compras.libro, [aceptar]) == {}
