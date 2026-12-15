import argparse
from collections import Counter
from dataclasses import asdict
import json
import logging
from pathlib import Path

from .documentos import AgenteDocumentos
from .compras import AgenteCompras
from .visual import ExtraccionVisual


def main() -> None:
    parser = argparse.ArgumentParser(description="Ingesta de documentos y conciliación de compras.")
    parser.add_argument("etapa", nargs="?", choices=["documentos", "compras"], default="documentos")
    parser.add_argument("--libro", type=Path, default=Path("data/libro_compras.xlsx"))
    parser.add_argument("--documentos", type=Path, default=Path("data/facturas"))
    parser.add_argument("--cache", type=Path, default=Path(".cache-conciliacion"))
    parser.add_argument("--solo-local", action="store_true", help="Usar OCR local para las imágenes.")
    parser.add_argument("--json", type=Path, help="Guardar los comprobantes e incidencias con su evidencia.")
    args = parser.parse_args()
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    documentos = AgenteDocumentos(ExtraccionVisual(args.cache, args.solo_local)).ejecutar(args.documentos)
    if args.etapa == "compras":
        resultado = AgenteCompras().ejecutar(args.libro, documentos)
        incidencias = resultado.incidencias + [i for cruce in resultado.cruces for i in cruce.incidencias]
        print(f"{len(resultado.libro.asientos)} filas del libro, {len(documentos.comprobantes)} "
              f"comprobantes identificados, {len(resultado.cruces)} cruces.")
        for estado, cantidad in sorted(Counter(c.estado for c in resultado.cruces).items()):
            print(f"{estado}: {cantidad}")
    else:
        resultado = documentos
        incidencias = documentos.incidencias + [i for doc in documentos.comprobantes for i in doc.incidencias]
        print(f"{len(documentos.comprobantes)} comprobantes identificados. {len(incidencias)} incidencias.")
    for incidencia in incidencias:
        print(f"[{incidencia.codigo}] {incidencia.descripcion_determinista}")
    if args.json:
        args.json.write_text(json.dumps(asdict(resultado), ensure_ascii=False, indent=2, default=str),
                             encoding="utf-8")


if __name__ == "__main__":
    main()
