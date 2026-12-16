"""Reporte del cierre construido exclusivamente a partir de los contratos de los agentes."""
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
import re
from math import ceil
from pathlib import Path
from tempfile import NamedTemporaryFile

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.hyperlink import Hyperlink

from conciliacion.compras import ResultadoCompras
from conciliacion.contratos import ResultadoDocumentos
from conciliacion.imputacion import CIERRE
from conciliacion.pagos import ResultadoPagos

MONEDA = "$ #,##0.00"
CERO = Decimal(0)
TINTA, VERDE, CLARO = "16354B", "186556", "E3F2EC"
CABECERA = 5


def pesos(n):
    return f"{n:,.2f}".translate(str.maketrans(",.", ".,"))


def numero(clave):
    return f"{clave.tipo} {clave.punto_venta:04d}-{clave.numero:08d}"


def fondo(color):
    return PatternFill("solid", fgColor=color)


def nueva_hoja(wb, nombre, titulo, nota, columnas, anchos):
    ws = wb.create_sheet(nombre)
    ws.sheet_view.showGridLines = False
    ws.sheet_view.zoomScale = 85
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A3
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    ws.print_title_rows = "1:5"
    ws.oddFooter.right.text = "Página &P de &N"
    for fila, texto in [(2, titulo), (3, nota)]:
        ws.merge_cells(start_row=fila, start_column=1, end_row=fila, end_column=len(columnas))
        celda = ws.cell(fila, 1, texto)
        celda.font = Font(name="Calibri", size=16 if fila == 2 else 11, bold=fila == 2, color=TINTA)
        celda.alignment = Alignment(vertical="center", wrap_text=True)
    ws.row_dimensions[1].height = 7
    ws.row_dimensions[2].height = 29
    ws.row_dimensions[3].height = 32
    ws.row_dimensions[4].height = 5
    for col, ancho in enumerate(anchos, 1):
        ws.column_dimensions[get_column_letter(col)].width = ancho
    encabezados(ws, CABECERA, columnas)
    ws.freeze_panes = "A6"
    return ws


def encabezados(ws, fila, textos):
    for col, texto in enumerate(textos, 1):
        celda = ws.cell(fila, col, texto)
        celda.font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
        celda.fill = fondo(TINTA)
        celda.alignment = Alignment(vertical="center", wrap_text=True)
    ws.row_dimensions[fila].height = 32


def agregar(ws, valores, *, monedas=(), editable=(), total=False):
    fila = ws.max_row + 1
    alto = 21
    for col, valor in enumerate(valores, 1):
        celda = ws.cell(fila, col, valor)
        if isinstance(valor, str):
            celda.data_type = "s"
        color = "1454A1" if col in editable else TINTA
        celda.font = Font(name="Calibri", size=10, color=color, bold=total)
        celda.fill = fondo("E6EFFB" if col in editable else CLARO if total else "F4F7F8" if fila % 2 else "FFFFFF")
        celda.alignment = Alignment(vertical="center", wrap_text=isinstance(valor, str))
        if col in monedas:
            celda.number_format = MONEDA
        elif isinstance(valor, date):
            celda.number_format = "dd/mm/yyyy"
        if isinstance(valor, str):
            ancho = ws.column_dimensions[celda.column_letter].width
            lineas = sum(max(1, ceil(len(s) / (ancho * .86))) for s in valor.split("\n"))
            alto = max(alto, 15 * lineas + 5)
    ws.row_dimensions[fila].height = min(409, alto)
    return fila


def filtrar(ws, columnas):
    ws.auto_filter.ref = f"A{CABECERA}:{get_column_letter(columnas)}{max(CABECERA, ws.max_row)}"


def desplegable(ws, columna, opciones):
    lista = DataValidation(type="list", formula1='"' + ",".join(opciones) + '"', allow_blank=True)
    lista.showErrorMessage = True
    lista.errorTitle, lista.error = "Opción inválida", "Elegí una de las opciones de la lista."
    ws.add_data_validation(lista)
    lista.add(f"{columna}{CABECERA + 1}:{columna}{max(CABECERA + 1, ws.max_row)}")


def nombres_proveedores(compras):
    nombres = {a.clave.cuit_emisor: a.proveedor for a in compras.libro.asientos}
    nombres.update({p.cuit: p.nombre for p in compras.libro.proveedores})
    return nombres


def por_proveedor(wb, pagos, nombres):
    campos = ["CUIT", "Razón social", "Deuda octubre", "Facturado noviembre", "Notas de crédito",
              "Pagado noviembre", "Retenciones noviembre", "Deuda al 30/11", "Pagado/Retenido diciembre",
              "Deuda al 31/12"]
    ws = nueva_hoja(wb, "Por proveedor", "Cuenta corriente por proveedor",
                    "Importes en ARS. Apertura al 31/10 y compras del cierre, con seguimiento de esas mismas obligaciones hasta el 31/12.",
                    campos, [18, 43, 22, 24, 22, 23, 21, 24, 24, 24])
    grupos = defaultdict(lambda: [CERO] * 8)
    for f in pagos.facturas:
        if f.fecha > CIERRE:
            continue
        valores = grupos[f.clave.cuit_emisor]
        valores[0 if f.origen == "Pendientes Octubre" else 1] += f.base_ars
        valores[2] += f.notas_ars
        valores[3] += f.banco_noviembre
        valores[4] += f.retenido_noviembre
        valores[5] += max(CERO, f.saldo_30_11)
        valores[6] += f.banco_diciembre + f.retenido_diciembre
        valores[7] += max(CERO, f.saldo_final)
    acumulado = [CERO] * 8
    for cuit, valores in sorted(grupos.items(), key=lambda p: (nombres.get(p[0], ""), p[0])):
        agregar(ws, [cuit, nombres.get(cuit, "Proveedor sin identificar"), *valores], monedas=range(3, 11))
        acumulado = [a + v for a, v in zip(acumulado, valores)]
    filtrar(ws, 10)
    agregar(ws, ["TOTAL", None, *acumulado], monedas=range(3, 11), total=True)
    for columna in range(3, 11):
        letra = get_column_letter(columna)
        ws.cell(ws.max_row, columna).value = f"=SUM({letra}6:{letra}{ws.max_row - 1})" if grupos else "=SUM(0)"
    wb["Resumen"]["B6"] = f"='Por proveedor'!H{ws.max_row}"
    wb["Resumen"]["B8"] = f"='Por proveedor'!J{ws.max_row}"
    if (acumulado[5], acumulado[7]) != (pagos.saldo_30_11, pagos.saldo_cierre_tras_diciembre):
        raise ValueError("El total por proveedor difiere del contrato de pagos.")


def coincidencia(estado):
    if estado == "conciliado":
        return "✅ Coincide"
    if estado in {"documento no aplicable", "documento de otro período", "saldo de apertura"}:
        return "⚫ " + estado.capitalize()
    if estado in {"a revisar", "identidad a confirmar"}:
        return "🟡 " + estado.capitalize()
    return "🔴 " + estado.capitalize()


def estado_pago(f, cierre):
    if f is None:
        return "⚫ No corresponde"
    if cierre and f.fecha > CIERRE:
        return "⚫ Posterior al cierre"
    saldo = f.saldo_30_11 if cierre else f.saldo_final
    if saldo < 0:
        return "🟡 Saldo a favor"
    if saldo == 0:
        return "✅ Pagada"
    if saldo < f.base_ars:
        return "🟠 Parcial"
    return "🔴 Impaga"


def facturas(wb, compras, pagos, nombres):
    ws = nueva_hoja(wb, "Facturas y comprobantes", "Conciliación por comprobante",
                    "El importe corresponde al registro de origen. Cada fila del libro conserva su identidad; las copias y duplicados cuentan una sola vez en la deuda.",
                    ["Fecha", "Proveedor", "Comprobante", "Origen", "Importe ARS", "¿Coincide con el comprobante?",
                     "¿Está pagada? · 30/11", "Estado tras diciembre", "Método lectura", "Detalle",
                     "Saldo al 30/11", "Saldo al 31/12", "Archivo y páginas", "CUIT"],
                    [15, 35, 24, 26, 22, 31, 24, 24, 16, 78, 22, 22, 47, 18])
    obligaciones = {f.clave: f for f in pagos.facturas}
    notas = {n.nota: n for n in pagos.aplicaciones_notas}
    certificados = defaultdict(list)
    numeros_certificados = {r.certificado for r in pagos.retenciones}
    for i in pagos.imputaciones:
        if i.origen in numeros_certificados:
            certificados[i.clave].append(i.origen)
    for a in compras.libro.pendientes_octubre:
        f = obligaciones[a.clave]
        agregar(ws, [f.fecha, nombres.get(a.clave.cuit_emisor), numero(a.clave), f"Pendientes Octubre!{a.fila}",
                     a.saldo, coincidencia("saldo de apertura"), estado_pago(f, True), estado_pago(f, False), None,
                     f"Apertura al 31/10. Total $ {pesos(a.total)} menos pagado a cuenta $ {pesos(a.pagado_a_cuenta)}.",
                     f.saldo_30_11, f.saldo_final, None, a.clave.cuit_emisor], monedas=(5, 11, 12))
    for c in compras.cruces:
        doc = next(iter(c.documentos), None)
        metodos = ", ".join(sorted({p.metodo for d in c.documentos for p in d.paginas}))
        fuentes = "\n".join(f"{d.paginas[0].archivo} (pág. {', '.join(str(p.numero) for p in d.paginas)})"
                            for d in c.documentos)
        for indice, a in enumerate(c.asientos or [None]):
            f = obligaciones.get(c.clave) if indice == 0 else None
            monto = a.importes.total if a else doc.total_impreso if doc and doc.moneda == "ARS" else None
            info = [i.descripcion_determinista for i in c.incidencias]
            if c.conversion and c.conversion.moneda != "ARS":
                info.append(f"{doc.total_impreso} {doc.moneda} a {c.conversion.tasa} ARS. {c.conversion.fuente}.")
            if f:
                info.append(f"Base de deuda $ {pesos(f.base_ars)}. {f.evidencia}.")
                if f.notas_ars:
                    info.append(f"Notas de crédito aplicadas al cierre $ {pesos(f.notas_ars)}.")
                for mes, pagado, retenido in [("Noviembre", f.banco_noviembre, f.retenido_noviembre),
                                              ("Diciembre", f.banco_diciembre, f.retenido_diciembre)]:
                    if pagado or retenido:
                        info.append(f"{mes}: banco $ {pesos(pagado)}, retenciones $ {pesos(retenido)}.")
                if certificados[c.clave]:
                    info.append("Certificados " + ", ".join(certificados[c.clave]) + ".")
            estados = [estado_pago(f, True), estado_pago(f, False)]
            if c.clave in notas:
                estados = ["⚫ Nota aplicada"] * 2
                info.append(f"Aplicada a {numero(notas[c.clave].factura)} de {notas[c.clave].origen_factura}.")
            if indice:
                estados = ["⚫ Fila duplicada"] * 2
            agregar(ws, [a.fecha if a else doc.fecha, nombres.get(c.clave.cuit_emisor), numero(c.clave),
                         f"Noviembre!{a.fila}" if a else "Sólo comprobante", monto, coincidencia(c.estado),
                         *estados, metodos or None, "\n".join(dict.fromkeys(info)),
                         f.saldo_30_11 if f and f.fecha <= CIERRE else None, f.saldo_final if f else None,
                         fuentes or None, c.clave.cuit_emisor], monedas=(5, 11, 12))
    filtrar(ws, 14)


def banco(wb, pagos, nombres):
    ws = nueva_hoja(wb, "Pagos del banco", "Pagos, devoluciones y certificados",
                    "Una fila por operación. Los débitos y créditos están en la moneda de la cuenta. Las imputaciones en ARS usan el cambio de la factura.",
                    ["Fecha", "Proveedor", "Moneda", "Débito", "Crédito", "Comprobante imputado", "Regla / estado",
                     "Imputado ARS", "Referencia del banco", "Concepto", "Operación", "Hoja y fila", "Candidatos / devolución", "Fecha valor"],
                    [15, 38, 23, 23, 23, 45, 42, 23, 26, 58, 19, 29, 48, 15])
    por_origen = defaultdict(list)
    for i in pagos.imputaciones:
        por_origen[i.origen].append(i)
    debitos_detalle = Counter()
    confirmados = Counter()
    for p in sorted(pagos.pagos, key=lambda p: (p.movimiento.fecha, p.movimiento.cuenta, p.movimiento.fila)):
        m = p.movimiento
        asignadas = por_origen[m.origen]
        debito = max(CERO, -m.importe)
        debitos_detalle[m.moneda] += debito
        distribuido = sum((i.monto for i in asignadas), CERO)
        if asignadas and distribuido != debito:
            raise ValueError(f"{m.origen}: imputaciones por {distribuido}, débito de {debito} {m.moneda}.")
        confirmados[m.moneda] += distribuido
        detalle = "\n".join(f"{numero(i.clave)} · {pesos(i.monto)} {i.moneda}" for i in asignadas)
        candidatos = "\n".join(str(clave) for clave in p.candidatos)
        agregar(ws, [m.fecha, nombres.get(p.cuit, p.cuit or "Sin identificar"), m.moneda, debito or None,
                     max(CERO, m.importe) or None, detalle or None, p.estado,
                     sum((i.monto_ars for i in asignadas), CERO) if asignadas else None,
                     m.referencia or None, m.concepto, m.operacion or None, m.origen,
                     p.contrapartida or candidatos or None, m.fecha_valor], monedas=(4, 5, 8))
    filtrar(ws, 14)
    encabezados(ws, ws.max_row + 2, ["Fecha", "Proveedor retenido", "Moneda", "Base imponible", "Retenido",
                                     "Factura imputada", "Imputación del certificado", "Certificado", "Impuesto", "Origen"])
    for r in pagos.retenciones:
        imputaciones = por_origen[r.certificado]
        agregar(ws, [r.fecha, nombres.get(r.cuit, r.cuit), "ARS", r.base, r.importe,
                     "\n".join(numero(i.clave) for i in imputaciones), "\n".join(i.regla for i in imputaciones)
                     or "Pendiente de imputación", r.certificado, r.impuesto, f"Retenciones CSV, fila {r.fila}"],
                monedas=(4, 5))
    encabezados(ws, ws.max_row + 2, ["Moneda", "Pagos a proveedores imputados", "Otros egresos¹",
                                     "Total débitos del banco", "Diferencia", "Débitos del detalle por revisar",
                                     "Débitos fuera del detalle"])
    for moneda, total in sorted(pagos.debitos_por_moneda.items()):
        por_revisar = debitos_detalle[moneda] - confirmados[moneda]
        fuera = total - debitos_detalle[moneda]
        otros = por_revisar + fuera
        diferencia = total - confirmados[moneda] - otros
        if min(por_revisar, fuera) < 0 or diferencia:
            raise ValueError(f"Los débitos del detalle exceden al extracto en {moneda}.")
        fila = agregar(ws, [moneda, confirmados[moneda], otros, total, diferencia, por_revisar, fuera],
                       monedas=range(2, 8), total=True)
        ws[f"C{fila}"] = f"=SUM(F{fila}:G{fila})"
        ws[f"E{fila}"] = f"=ROUND(D{fila}-SUM(B{fila}:C{fila}),2)"
    fin = ws.max_row + 1
    ws.merge_cells(start_row=fin, start_column=1, end_row=fin, end_column=8)
    ws.cell(fin, 1, "¹ Otros egresos incluyen los débitos por revisar más el total del extracto menos los débitos del detalle. Las devoluciones son créditos.").font = Font(italic=True, color=TINTA)


def ajustes(wb, compras, nombres):
    ws = nueva_hoja(wb, "Ajustes", "Ajustes propuestos al libro de compras",
                    "Sumar cada delta al registro original. Una celda vacía indica que la corrección requiere evidencia adicional o afecta sólo la identificación.",
                    ["Fila", "Comprobante", "Proveedor", "Motivo", "Delta Neto", "Delta Exento", "Delta IVA",
                     "Delta Percepciones", "Delta Total", "Estado"], [13, 24, 40, 77, 23, 20, 20, 22, 23, 19])
    for c in compras.cruces:
        nombre = nombres.get(c.clave.cuit_emisor, c.clave.cuit_emisor)

        def propuesta(fila, motivo, valores, estado):
            agregar(ws, [fila, numero(c.clave), nombre, motivo, *valores, estado],
                    monedas=range(5, 10), editable=(10,))

        if c.estado == "duplicado en libro":
            for a in c.asientos[1:]:
                m = a.importes
                propuesta(a.fila, f"Revertir la segunda registración tras verificar la fila {c.asientos[0].fila}.",
                          [-m.neto, -m.exento, -m.iva, -m.percepciones, -m.total], "A confirmar")
        elif c.estado == "con diferencias":
            campos = {"neto gravado": 0, "no gravado / exento": 1, "IVA": 2,
                      "percepciones y otros tributos": 3, "total": 4}
            deltas = [CERO] * 5
            for d in c.diferencias:
                if d.campo in campos:
                    deltas[campos[d.campo]] = -d.delta
            motivo = "Alinear con el comprobante en " + ", ".join(d.campo for d in c.diferencias) + "."
            estado = "A confirmar" if any(d.incidencias for d in c.documentos) or any(
                d.campo not in campos for d in c.diferencias) else "Firme"
            propuesta(c.asientos[0].fila, motivo, deltas, estado)
        elif c.estado == "sin registrar":
            d = c.documentos[0]
            signo = -1 if c.clave.tipo == "NC A" else 1
            valores = ([signo * (v or CERO) for v in (d.neto_gravado, d.subtotal, d.iva, d.otros_tributos, d.total_impreso)]
                       if d.moneda == "ARS" and d.total_impreso is not None and d.clave.tipo in {"FA", "NC A", "ND A"}
                       else [None] * 5)
            propuesta("Alta", f"Verificar el alta del comprobante recibido en {d.paginas[0].archivo}.",
                      valores, "A confirmar")
        elif c.asientos and c.estado != "conciliado":
            observaciones = [i.descripcion_determinista for i in c.incidencias if i.severidad != "info"]
            if observaciones:
                propuesta(c.asientos[0].fila, "\n".join(observaciones), [None] * 5, "A confirmar")
    filtrar(ws, 10)
    desplegable(ws, "J", ["Firme", "A confirmar"])


SUGERENCIAS = {
    "DUPLICADO_LIBRO": "Revisar ambas filas y confirmar la reversión propuesta en Ajustes.",
    "CLAVE_REPETIDA_EN_ARCHIVOS": "Comparar las copias y conservar una sola obligación por comprobante.",
    "LECTURA_FALLIDA": "Solicitar una copia legible al proveedor y volver a procesar el archivo.",
    "SIN_RESPALDO": "Solicitar el comprobante y vincularlo con la fila del libro.",
    "SIN_REGISTRAR": "Verificar el período y aprobar el alta en Ajustes.",
    "TOTAL_ILEGIBLE": "Pedir el original para confirmar el total impreso.",
    "CONTROL_COMPONENTES": "Cotejar el total y sus componentes con el original.",
    "SUMA_LIBRO": "Recalcular la fila y comparar sus componentes con el original.",
    "DIFERENCIA_IMPORTE": "Verificar el delta propuesto en Ajustes antes de modificar el libro.",
    "CUIT_RECUPERADO": "Confirmar el CUIT con el comprobante y completar la fila del libro.",
    "IDENTIDAD_PROPUESTA": "Comparar CUIT, tipo, punto de venta y número antes de corregir la clave.",
    "IVA_SIN_DISCRIMINAR": "Validar el tratamiento del IVA con el comprobante B.",
    "FECHA_FUERA_PERIODO": "Confirmar el período de registración con el responsable del cierre.",
    "FECHA_AMBIGUA": "Verificar la fecha de emisión con el comprobante.",
    "REMITO": "Archivar como remito y verificar si corresponde solicitar la factura.",
    "RECEPTOR_A_REVISAR": "Confirmar el CUIT del destinatario antes de registrar la compra.",
    "OTRO_PERIODO": "Revisar el comprobante en el cierre del mes de emisión.",
    "TRANSFERENCIA_RECHAZADA": "Conservar el débito y la devolución como respaldo del rechazo.",
    "PAGO_SIN_IMPUTAR": "Solicitar orden de pago o constancia del beneficiario antes de imputar.",
    "SALDO_CENTAVOS": "Confirmar con el proveedor el tratamiento del remanente.",
    "SALDO_A_FAVOR": "Conciliar el crédito con el proveedor antes de aplicarlo a otra factura.",
    "SALDO_BANCO": "Cotejar los saldos de apertura y cierre con el extracto original.",
    "TOTAL_LIBRO": "Comparar la fila total con la suma de las registraciones del período.",
}


def incidencias_unicas(documentos, compras, pagos, nombres):
    resultado = {}
    contexto = {}
    for c in compras.cruces:
        for i in c.incidencias:
            contexto[i] = (nombres.get(c.clave.cuit_emisor, c.clave.cuit_emisor), numero(c.clave))
    for i in [*documentos.incidencias, *compras.incidencias, *contexto, *pagos.incidencias]:
        if i in resultado:
            continue
        proveedor, comprobante = contexto.get(i, ("", ""))
        if not proveedor:
            for c in compras.cruces:
                if str(c.clave) in i.descripcion_determinista:
                    proveedor, comprobante = nombres.get(c.clave.cuit_emisor, c.clave.cuit_emisor), numero(c.clave)
                    break
        if i.codigo in {"PAGO_SIN_IMPUTAR", "TRANSFERENCIA_RECHAZADA"}:
            for p in pagos.pagos:
                m = p.movimiento
                if m.origen + "," in i.descripcion_determinista or (m.operacion and f"OP {m.operacion} " in i.descripcion_determinista):
                    proveedor = nombres.get(p.cuit, p.cuit or "Sin identificar")
                    comprobante = "\n".join(numero(k) for k in p.candidatos)
                    break
        resultado[i] = (proveedor or None, comprobante or None)
    for error in documentos.incidencias:
        if error.codigo != "LECTURA_FALLIDA":
            continue
        archivo = error.descripcion_determinista.split(":", 1)[0]
        posible = re.search(r"\b(\d{1,5})-(\d{8})\b", archivo)
        if posible:
            pares = [(i, ctx) for i, ctx in resultado.items() if i.codigo == "SIN_RESPALDO"
                     and ctx[1] and ctx[1].endswith(f" {int(posible[1]):04d}-{posible[2]}")]
            if len(pares) == 1:
                falta, ctx = pares[0]
                resultado.pop(falta)
                resultado.pop(error, None)
                resultado[type(error)(error.codigo, error.severidad, error.descripcion_determinista +
                    " Posible vínculo por nombre de archivo. " + falta.descripcion_determinista)] = ctx
    return resultado


def revision(wb, incidencias):
    ws = nueva_hoja(wb, "Para revisar", "Revisión del cierre",
                    "Atender primero los errores. Registrar la decisión y su fundamento en las dos columnas editables.",
                    ["Prioridad", "Código", "Proveedor", "Comprobante", "Qué pasa", "Sugerencia", "Decisión", "Comentario"],
                    [22, 31, 36, 24, 76, 54, 24, 45])
    prioridades = {"error": "1 · Error", "advertencia": "2 · Advertencia", "info": "3 · Información"}
    for i, (proveedor, comprobante) in sorted(incidencias.items(), key=lambda par: (
            prioridades[par[0].severidad], par[1][0] or "", par[0].codigo, par[0].descripcion_determinista)):
        agregar(ws, [prioridades[i.severidad], i.codigo, proveedor, comprobante, i.descripcion_determinista,
                     SUGERENCIAS.get(i.codigo, "Contrastar la incidencia con su fuente y documentar la decisión."),
                     None, None], editable=(7, 8))
    filtrar(ws, 8)
    desplegable(ws, "G", ["Aceptar sugerencia", "Rechazar", "Otra"])


def resumen(wb, compras, pagos, incidencias):
    ws = nueva_hoja(wb, "Resumen", "Distribuidora Andina S.A.   |   Cierre de noviembre 2026",
                    "Deuda exigible de proveedores en pesos argentinos. Seguimiento de los comprobantes del cierre hasta el 31 de diciembre.",
                    ["Indicador", "Importe ARS", "Alcance"], [49, 27, 80])
    inicial = pagos.saldo_30_11
    remanente = pagos.saldo_cierre_tras_diciembre
    agregar(ws, ["Deuda al 30/11/2026", inicial, "Suma de saldos exigibles positivos. Los créditos a favor se muestran por factura."],
            monedas=(2,), total=True)
    cohorte = [f for f in pagos.facturas if f.fecha <= CIERRE]
    cancelado = sum((f.banco_diciembre + f.retenido_diciembre for f in cohorte), CERO)
    agregar(ws, ["Cancelado en diciembre", cancelado, "Transferencias y certificados imputados a facturas del cierre."], monedas=(2,))
    agregar(ws, ["Deuda del cierre tras diciembre", remanente, "Saldo al 31/12 de las mismas obligaciones."], monedas=(2,), total=True)

    notas_posteriores = sum((f.notas_diciembre_ars for f in cohorte), CERO)
    if notas_posteriores:
        agregar(ws, ["Notas aplicadas en diciembre", notas_posteriores, "Afectan el saldo final del cierre."], monedas=(2,))
    cambio = sum((f.cambio_diciembre for f in cohorte), CERO)
    creditos = sum((min(CERO, f.saldo_30_11) - min(CERO, f.saldo_final) for f in cohorte), CERO)
    if cambio or creditos:
        agregar(ws, ["Cambio y variación de créditos a favor", cambio + creditos, "Ajuste entre cortes."], monedas=(2,))
    if inicial - cancelado + notas_posteriores + cambio + creditos != remanente:
        raise ValueError("El movimiento de la deuda entre cortes no cierra.")
    filtrar(ws, 3)
    encabezados(ws, ws.max_row + 2, ["Estado documental", "Cruces", "Unidad de conteo"])
    estados = Counter(c.estado for c in compras.cruces)
    for pos, (estado, cantidad) in enumerate(sorted(estados.items(), key=lambda par: (-par[1], par[0]))):
        agregar(ws, [estado.capitalize(), cantidad,
                     "Un cruce puede reunir varias páginas, copias o filas duplicadas." if pos == 0 else None])
    encabezados(ws, ws.max_row + 2, ["Severidad", "Incidencias", "Acción"])
    acciones = {"error": "Resolver antes de confirmar el cierre.", "advertencia": "Validar el caso y registrar la decisión.",
                "info": "Consultar el criterio y conservar el respaldo."}
    conteo = Counter(i.severidad for i in incidencias)
    for nivel in acciones:
        agregar(ws, [nivel.capitalize(), conteo[nivel], acciones[nivel]])
    encabezados(ws, ws.max_row + 2, ["Guía de lectura", None, "Qué consultar"])
    for hoja, uso in [
        ("Por proveedor", "Revisá el saldo neto por CUIT y cuánto se canceló después del cierre."),
        ("Facturas y comprobantes", "Filtrá por proveedor para comparar el estado documental y el de pago en ambos cortes."),
        ("Pagos del banco", "Buscá la operación o el certificado. Los controles de débitos están al pie, separados por moneda."),
        ("Ajustes", "Los deltas se suman al libro. Confirmá las propuestas que requieren respaldo adicional."),
        ("Para revisar", "Filtrá por prioridad y completá Decisión y Comentario.")]:
        fila = agregar(ws, [hoja, None, uso])
        celda = ws.cell(fila, 1)
        celda.hyperlink = Hyperlink(ref=celda.coordinate, location=f"'{hoja}'!A1", display=hoja)
        celda.font = Font(name="Calibri", size=10, bold=True, underline="single", color=VERDE)
    ws.sheet_properties.tabColor = VERDE


def conservar_decisiones(anterior, nuevo):
    """Trasladar sólo decisiones con la misma evidencia e importes de origen."""
    def identidad(celdas):
        return tuple(Decimal(str(c.value)) if isinstance(c.value, (int, float, Decimal)) else c.value for c in celdas)

    for titulo, fijas, editables in [("Ajustes", 9, 1), ("Para revisar", 6, 2)]:
        if titulo not in anterior:
            continue
        decisiones = {}
        for fila in anterior[titulo].iter_rows(min_row=CABECERA + 1, max_col=fijas + editables):
            valores = [c.value for c in fila[fijas:]]
            if any(v is not None for v in valores):
                decisiones[identidad(fila[:fijas])] = valores
        for fila in nuevo[titulo].iter_rows(min_row=CABECERA + 1, max_col=fijas + editables):
            guardado = decisiones.get(identidad(fila[:fijas]))
            if guardado is not None:
                for celda, valor in zip(fila[fijas:], guardado):
                    celda.value = valor
                    if isinstance(valor, str):
                        celda.data_type = "s"


def generar_excel(ruta: Path, documentos: ResultadoDocumentos, compras: ResultadoCompras, pagos: ResultadoPagos) -> Path:
    """Guardar las seis vistas de cierre mediante reemplazo atómico en el mismo directorio."""
    ruta = Path(ruta)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    nombres = nombres_proveedores(compras)
    incidencias = incidencias_unicas(documentos, compras, pagos, nombres)
    wb = Workbook()
    wb.remove(wb.active)
    wb.properties.title = "Conciliación de compras y pagos · Noviembre de 2026"
    wb.properties.subject = "Distribuidora Andina S.A."
    temporal = None
    try:
        resumen(wb, compras, pagos, incidencias)
        por_proveedor(wb, pagos, nombres)
        facturas(wb, compras, pagos, nombres)
        banco(wb, pagos, nombres)
        ajustes(wb, compras, nombres)
        revision(wb, incidencias)
        if ruta.exists():
            anterior = load_workbook(ruta, read_only=True, data_only=False)
            try:
                conservar_decisiones(anterior, wb)
            finally:
                anterior.close()
        with NamedTemporaryFile(dir=ruta.parent, suffix=".xlsx", delete=False) as archivo:
            temporal = Path(archivo.name)
        wb.save(temporal)
        temporal.replace(ruta)
    finally:
        wb.close()
        if temporal is not None:
            temporal.unlink(missing_ok=True)
    return ruta
