"""Lectura determinista de las etiquetas impresas en los comprobantes."""
import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal

from .contratos import ClaveComprobante, Comprobante, Incidencia, Pagina

TIPOS = {"01": "FA", "02": "ND A", "03": "NC A", "06": "FB", "07": "ND B", "08": "NC B", "11": "FC", "12": "ND C", "13": "NC C", "91": "REMITO"}
CUIT = r"c\.?u\.?i\.?t\.?\s*:?\s*(\d{2}-?\d{8}-?\d)\b"
DINERO = r"(\d+(?:[.,]\d{3})*[.,]\d{2})(?![\d.,])"


def normalizar(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", texto.lower())
                   if not unicodedata.combining(c))


def campo(patron: str, texto: str) -> str | None:
    match = re.search(patron, texto, re.MULTILINE)
    return match[1] if match else None


def identificar(pagina: Pagina) -> ClaveComprobante | None:
    texto = normalizar(pagina.texto)
    cuits = [c for c in re.findall(CUIT, texto) if c.replace("-", "") != "30633806129"]
    if not cuits:
        return None
    cuit = cuits[0]
    tipo = TIPOS.get(campo(r"cod\.?\s*(\d{2})", texto))
    punto = campo(r"punto\s*de\s*venta\s*:\s*(\d{1,5})", texto)
    numero = campo(r"comp\.?\s*nro\.?\s*:\s*(\d{1,8})", texto)
    sin_codigo = re.search(r"\b(factura|nota de credito|nota de debito|nc|nd|f)\s*([abc])\b", texto)
    if not tipo and sin_codigo:
        familia = {"factura": "F", "f": "F", "nota de credito": "NC ", "nc": "NC ",
                   "nota de debito": "ND ", "nd": "ND "}[sin_codigo[1]]
        tipo = familia + sin_codigo[2].upper()
    if not tipo and re.search(r"(?m)^[abc]\s*$", texto):
        letra = campo(r"^([abc])\s*$", texto).upper()
        for etiqueta, prefijo in [("nota de credito", "NC "), ("nota de debito", "ND "), ("factura", "F")]:
            if etiqueta in texto:
                tipo = prefijo + letra
                break
    if tipo and not punto:
        numero_completo = re.search(r"\b(\d{1,5})-(\d{8})\b", texto)
        if numero_completo:
            punto, numero = numero_completo.groups()
    if not punto:
        formato = re.search(r"(factura\s+a|fact\.\s*\(a\))\s+n[º°]\s*(?:a-)?(\d{1,5})-(\d{8})", texto)
        if formato:
            tipo, punto, numero = "FA", formato[2], formato[3]
            if formato[1].startswith("factura"):
                # Este diseño imprime los datos del emisor en el pie.
                cuit = campo(CUIT + r"\s*-\s*iva responsable", texto)
    if tipo and punto and numero and cuit:
        return ClaveComprobante(cuit.replace("-", ""), tipo, int(punto), int(numero))
    return None


def decimal_impreso(valor: str) -> Decimal:
    # En estos campos monetarios los dos últimos dígitos siempre son centavos.
    digitos = valor.replace(".", "").replace(",", "")
    return Decimal(digitos).scaleb(-2)


def importes(etiqueta: str, texto: str) -> list[Decimal]:
    patron = rf"(?:{etiqueta})[ \t]*:?\s*(?:ar\$|u\$s|us\$|ars|usd|eur|\$|s)?\s*{DINERO}"
    return [decimal_impreso(v) for v in re.findall(patron, texto, re.MULTILINE)]


def primer_importe(etiqueta: str, texto: str) -> Decimal | None:
    valores = importes(etiqueta, texto)
    return valores[0] if valores else None


def fecha_emision(texto: str) -> date | None:
    texto = normalizar(texto)
    valor = campo(r"fecha\s*(?:de\s*emisi[o0]n)?\s*:?\s*(\d{1,4}[/-]\w+[/-]\d{2,4})", texto)
    if valor:
        partes = re.split(r"[/-]", valor)
        meses = "ene feb mar abr may jun jul ago sep oct nov dic".split()
        if partes[1].lower() in meses:
            partes[1] = str(1 + meses.index(partes[1].lower()))
        valor = "-".join(partes)
        for formato in ("%d-%m-%Y", "%Y-%m-%d", "%d-%m-%y"):
            try:
                return datetime.strptime(valor, formato).date()
            except ValueError:
                continue
    return None


def interpretar(clave: ClaveComprobante, paginas: tuple[Pagina, ...]) -> Comprobante:
    texto = normalizar("\n".join(p.texto for p in paginas))
    totales = importes(r"importe\s*total|total a pagar|^total\b", texto)
    alicuotas = importes(r"i\.?v\.?a\.?\s*\(?\s*\d+[.,]\d+\s*%\)?", texto)
    cuits = {c.replace("-", "") for c in re.findall(CUIT, texto)}
    receptores = cuits - {clave.cuit_emisor}
    documento = Comprobante(
        clave=clave, paginas=paginas, fecha=fecha_emision(texto),
        cuit_receptor=next(iter(receptores)) if len(receptores) == 1 else None,
        moneda=(campo(r"moneda:\s*([a-z]{3})", texto) or "ars").upper(),
        neto_gravado=primer_importe(r"importe\s*neto\s*gravado|base imponible|^neto\b", texto),
        subtotal=primer_importe(r"^sub-?total\b", texto),
        iva=sum(alicuotas, Decimal(0)) if alicuotas else None,
        otros_tributos=primer_importe(r"importe\s*otros\s*tributos", texto),
        total_impreso=totales[0] if len(totales) == 1 else None,
        tipo_cambio=primer_importe(r"tipo de cambio", texto),
        asociado=campo(r"comprobante asociado:\s*([^\n]+)", texto),
        cae=campo(r"c\.?a\.?e\.?\s*(?:n[º°]?)?\s*:?\s*(\d{14})\b", texto),
    )

    def observar(codigo: str, detalle: str) -> None:
        documento.incidencias.append(Incidencia(codigo, "advertencia", f"{clave}: {detalle}"))

    if clave.tipo == "REMITO":
        documento.incidencias.append(Incidencia("REMITO", "info", f"{clave}: remito sin importe facturado."))
        return documento
    if not documento.fecha:
        observar("FECHA_ILEGIBLE", "fecha de emisión sin identificar.")
    hojas = re.findall(r"hoja\s*(\d+)\s*/\s*(\d+)", texto)
    if hojas and {int(n) for n, _ in hojas} != set(range(1, max(int(m) for _, m in hojas) + 1)):
        observar("PAGINAS_INCOMPLETAS", f"numeración impresa {hojas}.")
    if len(totales) > 1:
        observar("TOTALES_MULTIPLES", f"se encontraron cierres por {totales}.")
    elif documento.total_impreso is None:
        observar("TOTAL_ILEGIBLE", "sin total impreso legible.")
    if clave.tipo in {"FA", "NC A", "ND A"} and (documento.neto_gravado is None or documento.iva is None):
        observar("DESGLOSE_INCOMPLETO", f"neto leído {documento.neto_gravado}, IVA leído {documento.iva}.")
    base = documento.neto_gravado if documento.neto_gravado is not None else documento.subtotal
    if base is not None and (documento.iva is not None or clave.tipo in {"FB", "FC"}):
        suma = base + (documento.iva or Decimal(0)) + (documento.otros_tributos or Decimal(0))
        if documento.total_impreso is None or suma != documento.total_impreso:
            observar("CONTROL_COMPONENTES", f"componentes {suma} {documento.moneda}, "
                     f"total impreso {documento.total_impreso if documento.total_impreso is not None else 'ilegible'}.")
    return documento