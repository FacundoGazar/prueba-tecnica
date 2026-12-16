import hashlib
from contextlib import ExitStack
from pathlib import Path
from collections.abc import Iterator

import pypdfium2 as pdfium
from PIL import Image, ImageOps
from pypdf import PdfReader

from .contratos import Pagina
from .visual import ExtraccionVisual


def leer_paginas(archivo: Path, visual: ExtraccionVisual) -> Iterator[Pagina]:
    huella = hashlib.sha256(archivo.read_bytes()).hexdigest()
    if archivo.suffix.lower() in {".jpg", ".jpeg"}:
        with Image.open(archivo) as imagen:
            texto, metodo = visual.extraer(ImageOps.exif_transpose(imagen), huella, 1)
        yield Pagina(archivo.name, 1, metodo, texto)
        return
    with ExitStack() as recursos, archivo.open("rb") as datos:
        documento = None
        lector = PdfReader(datos)
        for numero, pagina in enumerate(lector.pages, 1):
            texto = pagina.extract_text()
            metodo = "texto"
            if len(texto.strip()) < 40:
                if documento is None:
                    documento = recursos.enter_context(pdfium.PdfDocument(archivo))
                imagen = documento[numero - 1].render(scale=2.5).to_pil().copy()
                texto, metodo = visual.extraer(imagen, huella, numero)
            yield Pagina(archivo.name, numero, metodo, texto)
