"""Transcripción de una imagen. La interpretación contable ocurre fuera de esta skill."""
import base64
import hashlib
import io
import json
import os
import re
from collections.abc import Callable
from pathlib import Path
import tempfile
from statistics import median
from urllib.error import URLError
from urllib.request import Request, urlopen

from PIL import Image
from .contratos import Pagina
from .interpretacion import identificar, interpretar

CONSIGNA = (
    "Transcribe literalmente el comprobante, en orden de lectura y conservando "
    "etiquetas, cifras, puntuación y saltos de línea. Usa [ilegible] en campos "
    "tapados. No completes ni calcules valores. Devuelve solamente texto plano."
)


def solicitar(url: str, headers: dict, datos: dict) -> dict:
    peticion = Request(url, data=json.dumps(datos).encode(), headers={
        "Content-Type": "application/json", **headers,
    })
    with urlopen(peticion, timeout=30) as respuesta:
        return json.load(respuesta)


def transcribir_remoto(imagen: Image.Image, proveedor: str, modelo: str, clave: str) -> str:
    buffer = io.BytesIO()
    imagen.convert("RGB").save(buffer, "JPEG", quality=92)
    datos = base64.b64encode(buffer.getvalue()).decode()
    if proveedor == "gemini":
        respuesta = solicitar(
            f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent",
            {"x-goog-api-key": clave},
            {"contents": [{"parts": [{"text": CONSIGNA}, {"inline_data": {
                "mime_type": "image/jpeg", "data": datos}}]}],
             "generationConfig": {"temperature": 0}},
        )
        return "\n".join(p["text"] for p in respuesta["candidates"][0]["content"]["parts"]
                         if "text" in p and not p.get("thought"))
    respuesta = solicitar("https://api.openai.com/v1/responses", {"Authorization": f"Bearer {clave}"},
                          {"model": modelo, "store": False, "input": [{"role": "user", "content": [
                              {"type": "input_text", "text": CONSIGNA},
                              {"type": "input_image", "image_url": f"data:image/jpeg;base64,{datos}"}
                          ]}]})
    return "\n".join(p["text"] for item in respuesta["output"] for p in item.get("content", [])
                     if p["type"] == "output_text")


def lectura_valida(texto: str) -> bool:
    pagina = Pagina("validación visual", 1, "visual", texto)
    clave = identificar(pagina)
    if clave is None or "ilegible" in texto.casefold():
        return False
    comprobante = interpretar(clave, (pagina,))
    return not any(i.codigo in {"TOTAL_ILEGIBLE", "TOTALES_MULTIPLES", "FECHA_ILEGIBLE", "DESGLOSE_INCOMPLETO"}
                   for i in comprobante.incidencias)


def orden_cabecera(texto: str) -> int:
    compacto = re.sub(r"\s+", "", texto.casefold())
    cabecera = re.split(r"(?:importetotal|totalapagar|total:)", compacto, maxsplit=1)[0]
    return sum(palabra in cabecera for palabra in ("cuit", "factura", "puntodeventa"))


class ExtraccionVisual:
    def __init__(self, cache: Path, usar_ia: bool = False):
        self.cache = cache
        self.usar_ia = usar_ia
        self.motor = None
        self.motivo_offline = None

    def ocr(self, imagen: Image.Image) -> str:
        from rapidocr_onnxruntime import RapidOCR

        if self.motor is None:
            self.motor = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)
        if imagen.width > imagen.height:
            imagen = imagen.transpose(Image.Transpose.ROTATE_270)
        texto = self._leer_orientacion(imagen)
        puntaje = orden_cabecera(texto)
        if puntaje < 3:
            alternativa = self._leer_orientacion(imagen.transpose(Image.Transpose.ROTATE_180))
            if orden_cabecera(alternativa) > puntaje:
                return alternativa
        return texto

    def _leer_orientacion(self, imagen: Image.Image) -> str:
        lineas, _ = self.motor(imagen.convert("RGB"))
        if not lineas:
            return ""
        pendientes = [(b[1][1] - b[0][1]) / max(1, b[1][0] - b[0][0])
                      for b, _, _ in lineas]
        pendiente = median(pendientes)
        alto = median(abs(b[3][1] - b[0][1]) for b, _, _ in lineas)
        posiciones = []
        for caja, texto, _ in lineas:
            x = sum(p[0] for p in caja) / 4
            y = sum(p[1] for p in caja) / 4 - pendiente * x
            posiciones.append((y, x, texto))
        filas = []
        for y, x, texto in sorted(posiciones):
            if not filas or y - filas[-1][0] > alto * 0.6:
                filas.append((y, []))
            filas[-1][1].append((x, texto))
        return "\n".join(" ".join(t for _, t in sorted(celdas)) for _, celdas in filas)

    def extraer(self, imagen: Image.Image, hash_archivo: str, pagina: int,
                es_valido: Callable[[str], bool] = lectura_valida) -> tuple[str, str]:
        opciones = [("ocr", "rapidocr-1.4.4-orientacion-v3", "")]
        lectura_local = ""
        if self.usar_ia and not self.motivo_offline:
            for nombre, modelo in [("gemini", "gemini-2.5-flash"), ("openai", "gpt-4.1-mini")]:
                clave = os.getenv(f"{nombre.upper()}_API_KEY")
                if clave:
                    opciones.append((nombre, os.getenv(f"{nombre.upper()}_VISION_MODEL", modelo), clave))
            if len(opciones) == 1:
                self.motivo_offline = "Sin clave de API configurada; se mantiene el OCR local."
        for proveedor, modelo, clave in opciones:
            version = hashlib.sha256((modelo + CONSIGNA).encode()).hexdigest()[:16]
            ruta = self.cache / f"{hash_archivo}-{pagina}-{proveedor}-{version}.txt"
            if ruta.exists():
                texto = ruta.read_text(encoding="utf-8")
            elif proveedor == "ocr":
                texto = self.ocr(imagen)
            else:
                try:
                    texto = transcribir_remoto(imagen, proveedor, modelo, clave)
                except (URLError, TimeoutError, OSError, ValueError, KeyError, TypeError, IndexError) as error:
                    if getattr(error, "code", None) in (401, 403, 404, 429):
                        self.motivo_offline = f"{proveedor}: HTTP {error.code}. Se mantiene el OCR local para el lote."
                        break
                    continue
            if texto.strip() and not ruta.exists():
                self.cache.mkdir(parents=True, exist_ok=True)
                temporal_nombre = None
                try:
                    with tempfile.NamedTemporaryFile(dir=self.cache, delete=False, mode="w",
                                                     encoding="utf-8") as temporal:
                        temporal_nombre = temporal.name
                        temporal.write(texto)
                    os.replace(temporal_nombre, ruta)
                finally:
                    if temporal_nombre:
                        Path(temporal_nombre).unlink(missing_ok=True)
            if proveedor == "ocr":
                lectura_local = texto
            if texto.strip() and es_valido(texto):
                return texto, proveedor
        return lectura_local, "ocr"