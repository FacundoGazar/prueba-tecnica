from collections import defaultdict
from pathlib import Path

from .contratos import ClaveComprobante, Incidencia, Pagina, ResultadoDocumentos
from .interpretacion import identificar, interpretar
from .lectura import leer_paginas
from .visual import ExtraccionVisual


class AgenteDocumentos:
    def __init__(self, visual: ExtraccionVisual, cuit_titular: str = "30633806129"):
        self.visual = visual
        self.cuit_titular = cuit_titular

    def ejecutar(self, carpeta: Path) -> ResultadoDocumentos:
        resultado = ResultadoDocumentos()
        for archivo in sorted(carpeta.iterdir()):
            if archivo.suffix.lower() not in {".pdf", ".jpg", ".jpeg"}:
                continue
            grupos: dict[ClaveComprobante, list[Pagina]] = defaultdict(list)
            try:
                for pagina in leer_paginas(archivo, self.visual):
                    clave = identificar(pagina)
                    if clave is None:
                        resultado.incidencias.append(Incidencia("IDENTIDAD_ILEGIBLE", "error",
                            f"{archivo.name}, página {pagina.numero}: identificación incompleta."))
                    else:
                        grupos[clave].append(pagina)
            except Exception as error:
                resultado.incidencias.append(Incidencia("LECTURA_FALLIDA", "error",
                    f"{archivo.name}: lectura interrumpida ({type(error).__name__})."))
            for clave, paginas in grupos.items():
                documento = interpretar(clave, tuple(paginas))
                if documento.cuit_receptor != self.cuit_titular:
                    documento.incidencias.append(Incidencia("RECEPTOR_A_REVISAR", "error",
                        f"{clave}: receptor {documento.cuit_receptor or 'ilegible'}, "
                        f"titular esperado {self.cuit_titular}."))
                resultado.comprobantes.append(documento)
        archivos_por_clave: dict[ClaveComprobante, list[str]] = defaultdict(list)
        for documento in resultado.comprobantes:
            archivos_por_clave[documento.clave].append(documento.paginas[0].archivo)
        for clave, archivos in archivos_por_clave.items():
            if len(archivos) > 1:
                resultado.incidencias.append(Incidencia("CLAVE_REPETIDA_EN_ARCHIVOS", "advertencia",
                    f"{clave}: figura en {', '.join(archivos)}."))
        return resultado
