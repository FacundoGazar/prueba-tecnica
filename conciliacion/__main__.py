import argparse
from dataclasses import asdict
import json
import logging
from pathlib import Path

from .documentos import AgenteDocumentos
from .visual import ExtraccionVisual


def main() -> None:
    parser = argparse.ArgumentParser(description="Extraer los comprobantes recibidos.")
    parser.add_argument("--documentos", type=Path, default=Path("data/facturas"))
    parser.add_argument("--cache", type=Path, default=Path(".cache-conciliacion"))
    parser.add_argument("--solo-local", action="store_true", help="Usar OCR local para las imágenes.")
    parser.add_argument("--json", type=Path, help="Guardar los comprobantes e incidencias con su evidencia.")
    args = parser.parse_args()
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    resultado = AgenteDocumentos(ExtraccionVisual(args.cache, args.solo_local)).ejecutar(args.documentos)
    incidencias = resultado.incidencias + [i for doc in resultado.comprobantes for i in doc.incidencias]
    print(f"{len(resultado.comprobantes)} comprobantes identificados. {len(incidencias)} incidencias.")
    for incidencia in incidencias:
        print(f"[{incidencia.codigo}] {incidencia.descripcion_determinista}")
    if args.json:
        args.json.write_text(json.dumps(asdict(resultado), ensure_ascii=False, indent=2, default=str),
                             encoding="utf-8")


if __name__ == "__main__":
    main()
