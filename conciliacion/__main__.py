import argparse
from collections import Counter
from dataclasses import asdict
import json
import logging
from pathlib import Path

from orquestador import Configuracion, ejecutar
from .pagos import ResultadoPagos


def main() -> None:
    parser = argparse.ArgumentParser(description="Ingesta de documentos y conciliación de compras y pagos.")
    parser.add_argument("etapa", nargs="?", choices=["documentos", "compras", "pagos", "excel"], default="excel")
    parser.add_argument("--banco", type=Path, default=Path("data/banco/extracto_bancario.xlsx"))
    parser.add_argument("--retenciones", type=Path, default=Path("data/retenciones_practicadas.csv"))
    parser.add_argument("--libro", type=Path, default=Path("data/libro_compras.xlsx"))
    parser.add_argument("--documentos", type=Path, default=Path("data/facturas"))
    parser.add_argument("--cache", type=Path, default=Path(".cache-conciliacion"))
    parser.add_argument("--usar-ia", action="store_true", help="Permitir extracción remota si el OCR local falla.")
    parser.add_argument("--salida", type=Path, default=Path("salida"))
    parser.add_argument("--json", type=Path, help="Guardar los comprobantes e incidencias con su evidencia.")
    args = parser.parse_args()
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    config = Configuracion(documentos=args.documentos, libro=args.libro, banco=args.banco,
                           retenciones=args.retenciones, cache=args.cache, salida=args.salida, usar_ia=args.usar_ia)
    resultados = ejecutar(config, args.etapa, completo=True)
    resultado = resultados[args.etapa]
    if args.etapa == "pagos":
        incidencias = resultado.incidencias
        print(f"Saldo neto de facturas al 30/11: {resultado.saldo_30_11} ARS.")
        print(f"Saldo de esas facturas tras diciembre: {resultado.saldo_cierre_tras_diciembre} ARS.")
    elif args.etapa == "compras":
        incidencias = resultado.incidencias + [i for cruce in resultado.cruces for i in cruce.incidencias]
        print(f"{len(resultado.libro.asientos)} filas del libro, {len(resultado.cruces)} cruces.")
        for estado, cantidad in sorted(Counter(c.estado for c in resultado.cruces).items()):
            print(f"{estado}: {cantidad}")
    elif args.etapa == "documentos":
        incidencias = resultado.incidencias + [i for doc in resultado.comprobantes for i in doc.incidencias]
        print(f"{len(resultado.comprobantes)} comprobantes identificados. {len(incidencias)} incidencias.")
    else:
        incidencias = []
        print(f"Excel generado en {resultado}")
    for incidencia in incidencias:
        print(f"[{incidencia.codigo}] {incidencia.descripcion_determinista}")
    if args.json:
        datos = {"archivo": str(resultado)} if isinstance(resultado, Path) else asdict(resultado)
        if isinstance(resultado, ResultadoPagos):
            datos.update(saldo_30_11=resultado.saldo_30_11,
                         saldo_cierre_tras_diciembre=resultado.saldo_cierre_tras_diciembre)
            for fila, factura in zip(datos["facturas"], resultado.facturas):
                fila.update(saldo_30_11=factura.saldo_30_11, saldo_final=factura.saldo_final)
        if args.etapa == "excel":
            datos.update({nombre: asdict(valor) for nombre, valor in resultados.items() if nombre != "excel"})
            pagos = resultados["pagos"]
            datos["pagos"].update(saldo_30_11=pagos.saldo_30_11, saldo_cierre_tras_diciembre=pagos.saldo_cierre_tras_diciembre)
            for fila, factura in zip(datos["pagos"]["facturas"], pagos.facturas):
                fila.update(saldo_30_11=factura.saldo_30_11, saldo_final=factura.saldo_final)
        args.json.write_text(json.dumps(datos, ensure_ascii=False, indent=2, default=str),
                             encoding="utf-8")


if __name__ == "__main__":
    main()
