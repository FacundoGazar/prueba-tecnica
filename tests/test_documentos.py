from decimal import Decimal
from pathlib import Path

from PIL import Image
import pytest

from conciliacion.documentos import AgenteDocumentos
from conciliacion.visual import ExtraccionVisual

FACTURAS = Path(__file__).resolve().parents[1] / "data" / "facturas"


@pytest.fixture(scope="module")
def lote(tmp_path_factory):
    agente = AgenteDocumentos(ExtraccionVisual(tmp_path_factory.mktemp("ocr")))
    return agente.ejecutar(FACTURAS)


def documentos(lote, archivo):
    return [d for d in lote.comprobantes if d.paginas[0].archivo == archivo]


def test_ferreteria_agrupa_paginas_y_lee_el_cierre(lote):
    doc, = documentos(lote, "FIR_factura_13556.pdf")
    assert [p.numero for p in doc.paginas] == [1, 2]
    assert str(doc.clave) == "30686750216 FA 0001-00013556"
    assert (doc.neto_gravado, doc.iva, doc.total_impreso) == tuple(
        map(Decimal, ("1166929.63", "245055.22", "1411984.85")))
    assert not doc.incidencias


def test_transportes_tiene_dos_facturas(lote):
    docs = documentos(lote, "transportes_andinos_nov.pdf")
    assert [(d.clave.numero, d.total_impreso) for d in docs] == [
        (11285, Decimal("937971.37")), (20220, Decimal("323363.92"))]


def test_homonimos_y_copias(lote):
    docs = [d for d in lote.comprobantes if d.clave.numero == 24155]
    assert len({d.clave.cuit_emisor for d in docs}) == 2
    repetidos = [i for i in lote.incidencias if i.codigo == "CLAVE_REPETIDA_EN_ARCHIVOS"]
    assert len(repetidos) == 2
    assert all("24155" not in i.descripcion_determinista for i in repetidos)


def test_cobertura_incluye_archivo_truncado(lote):
    fallos = [i for i in lote.incidencias if i.codigo == "LECTURA_FALLIDA"]
    assert len(fallos) == 1 and "0004-00022981.pdf" in fallos[0].descripcion_determinista
    leidos = {p.archivo for d in lote.comprobantes for p in d.paginas}
    assert {p.name for p in FACTURAS.iterdir()} - leidos == {"Factura A 0004-00022981.pdf"}


def test_total_tapado_conserva_evidencia(lote):
    doc, = documentos(lote, "scan_8755.pdf")
    assert doc.total_impreso is None
    assert doc.neto_gravado + doc.iva == Decimal("747697.83")
    assert "TOTAL_ILEGIBLE" in {i.codigo for i in doc.incidencias}


@pytest.mark.parametrize("archivo,total", [
    ("IMG_20261125_112339.jpg", "176409.63"),
    ("scan_1608.pdf", "885693.49"),
    ("scan_2241.pdf", "2359066.81"),
    ("scan_5987.pdf", "634821.65"),
    ("scan_6691.pdf", "1316961.44"),
    ("scan_6956.pdf", "1452153.62"),
])
def test_ocr_local_sobre_los_originales(lote, archivo, total):
    doc, = documentos(lote, archivo)
    assert doc.paginas[0].metodo == "ocr"
    assert doc.total_impreso == Decimal(total)
    assert not doc.incidencias


@pytest.mark.parametrize("archivo,moneda,total", [
    ("EMC-A000500016795.pdf", "ARS", "9927787.48"),
    ("Factura A 0001-00012396.pdf", "ARS", "881059.16"),
    ("nubesoft_invoice_18283.pdf", "USD", "1461.68"),
    ("instrumental_fact_23154.pdf", "EUR", "22597.96"),
])
def test_formatos_y_monedas(lote, archivo, moneda, total):
    doc, = documentos(lote, archivo)
    assert (doc.moneda, doc.total_impreso) == (moneda, Decimal(total))
    assert doc.fecha and doc.cae and not doc.incidencias


def test_notas_tributos_y_validaciones(lote):
    nota, = documentos(lote, "envases_litoral_10418.pdf")
    assert nota.clave.tipo == "NC A" and "0004-00022557" in nota.asociado
    combustibles, = documentos(lote, "FC_0002-00022007.pdf")
    assert combustibles.otros_tributos == Decimal("87464.82")
    usd, = documentos(lote, "nubesoft_invoice_18283.pdf")
    assert usd.tipo_cambio == Decimal("1449.03")
    for archivo, codigo in [("FIR_23502.pdf", "REMITO"), ("FC_0002-00002674.pdf", "RECEPTOR_A_REVISAR"),
                            ("servicios_fact_8951.pdf", "CONTROL_COMPONENTES")]:
        doc, = documentos(lote, archivo)
        assert codigo in {i.codigo for i in doc.incidencias}


@pytest.mark.parametrize("proveedor", ["openai", "gemini"])
def test_skill_visual_cache_por_fuente_y_fallback(tmp_path, monkeypatch, proveedor):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv(proveedor.upper() + "_API_KEY", "simulada")
    img = Image.new("RGB", (16, 16))
    skill = ExtraccionVisual(tmp_path, usar_ia=True)
    llamadas = []
    def respuesta(url, headers, datos):
        llamadas.append(url)
        if len(llamadas) > 1:
            raise TimeoutError
        if proveedor == "openai":
            return {"output": [{"content": [{"type": "output_text", "text": "lectura"}]}]}
        return {"candidates": [{"content": {"parts": [{"text": "lectura"}]}}]}
    monkeypatch.setattr("conciliacion.visual.solicitar", respuesta)
    monkeypatch.setattr(skill, "ocr", lambda imagen: "local")
    valida = lambda texto: texto == "lectura"
    assert skill.extraer(img, "hash1", 1, valida) == ("lectura", proveedor)
    assert skill.extraer(img, "hash1", 1, valida) == ("lectura", proveedor)
    assert len(llamadas) == 1
    assert skill.extraer(img, "hash2", 1, valida) == ("local", "ocr")


@pytest.mark.parametrize("usar_ia,es_valido", [(False, False), (False, True), (True, True)])
def test_ocr_primero_incluso_con_claves(tmp_path, monkeypatch, usar_ia, es_valido):
    monkeypatch.setenv("OPENAI_API_KEY", "simulada")
    monkeypatch.setenv("GEMINI_API_KEY", "simulada")
    monkeypatch.setattr("conciliacion.visual.transcribir_remoto", lambda *a: pytest.fail("Red inesperada"))
    skill = ExtraccionVisual(tmp_path, usar_ia)
    monkeypatch.setattr(skill, "ocr", lambda imagen: "local")
    assert skill.extraer(Image.new("RGB", (2, 2)), "hash", 1, lambda texto: es_valido) == ("local", "ocr")


def test_pdf_con_texto_evade_la_skill_visual(tmp_path, monkeypatch):
    from conciliacion.lectura import leer_paginas

    visual = ExtraccionVisual(tmp_path)
    monkeypatch.setattr(visual, "extraer", lambda *args: pytest.fail("Llamada visual inesperada"))
    paginas = list(leer_paginas(FACTURAS / "FIR_factura_13556.pdf", visual))
    assert [p.metodo for p in paginas] == ["texto", "texto"]
