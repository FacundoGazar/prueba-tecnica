# Decisiones de Arquitectura y Criterios Contables

**Proyecto:** Conciliación de Compras y Pagos — Distribuidora Andina S.A.  
**Período de cierre:** Noviembre 2026 (con seguimiento de cancelaciones hasta el 31/12/2026)  
**CUIT Titular:** `30-63380612-9` (`30633806129`)

---

## 1. Arquitectura del Sistema

### 1.1 Orquestación basada en contratos tipados y descubrimiento declarativo
* **Descubrimiento dinámico (`skills/*/SKILL.md`):** Cada skill declara su interfaz en frontmatter YAML (`name`, `description`, `necesita`, `produce`). El orquestador (`orquestador.py`) valida los contratos, construye un grafo dirigido acíclico (`graphlib.TopologicalSorter`) y resuelve únicamente las etapas necesarias para alcanzar el objetivo solicitado (`documentos`, `compras`, `pagos` o `excel`).
* **Inmutabilidad y trazabilidad:** Los resultados entre etapas se intercambian mediante `dataclasses` tipadas (`ResultadoDocumentos`, `ResultadoCompras`, `ResultadoPagos`). Cada registro conserva su origen exacto (archivo y número de página, hoja y fila de Excel o línea de CSV).
* **Auditoría de ejecución:** Cada corrida genera `salida/bitacora.json` de forma atómica con marcas de tiempo UTC, conteo de comprobantes/cruces, saldos resultantes y resumen de alertas por código.

### 1.2 Estrategia Offline-First con fallback opcional a IA (`--usar-ia`)
* **Ejecución determinista por defecto:** El sistema se ejecuta 100 % offline sin dependencias de red ni consumo de tokens. Los PDFs digitales se leen con `pypdf`; los PDFs escaneados e imágenes (`.jpg`/`.jpeg`) se renderizan con `pypdfium2` (corrigiendo rotación EXIF y orientación de cabecera) y se procesan localmente mediante `rapidocr-onnxruntime` con reconstrucción de líneas por pendiente media.
* **Caché persistente por huella SHA-256:** Cada transcripción se almacena en `.cache-conciliacion/` indexada por `hash_archivo + pagina + proveedor + version_consigna`, garantizando reproducibilidad inmediata en ejecuciones posteriores.
* **Fallback multimodal opcional:** Al pasar `--usar-ia`, solo las páginas cuya lectura OCR local no supera la validación determinista (`lectura_valida`: CUIT emisor, tipo, punto de venta, número, fecha y cuadre de componentes) se envían a Gemini o OpenAI. Ante errores de cuota o autenticación (`HTTP 401/403/404/429`), el motor degrada automáticamente a OCR local sin interrumpir el lote.

---

## 2. Criterios Contables y de Conciliación Aplicados

### 2.1 Ingesta Documental y Validación de Comprobantes
* **Agrupación multipágina y duplicados en carpeta:** Las páginas pertenecientes a un mismo `(cuit_emisor, tipo, punto_venta, numero)` dentro de un archivo se consolidan en un único `Comprobante`. Si un mismo comprobante aparece en dos archivos distintos, se marca `CLAVE_REPETIDA_EN_ARCHIVOS` y se computa una sola vez en la cuenta corriente.
* **Archivos dañados o ilegibles:** Si un PDF/imagen falla al abrirse o carece de identificación legible (`LECTURA_FALLIDA` / `IDENTIDAD_ILEGIBLE`), se registra la incidencia conservando pistas extraídas del nombre de archivo para vincularlo con filas sin respaldo del libro.
* **Control de receptor (`30633806129`):** Todo comprobante emitido a un CUIT receptor distinto de Distribuidora Andina S.A. se clasifica como `documento no aplicable` (`RECEPTOR_A_REVISAR`) y se excluye del pasivo.
* **Remitos (Código 91):** Se clasifican como `documento no aplicable` (`REMITO`), ya que acreditan entrega física pero no constituyen obligación exigible.
* **Control aritmético interno:** Se verifica `Neto + IVA + Otros Tributos == Total Impreso` (o `Subtotal == Total` en facturas B/C). Si el proveedor cometió un error de suma en el comprobante original (`CONTROL_COMPONENTES`), se conserva el total registrado en el libro para no alterar unilateralmente la contabilidad y se habilita la imputación del pago por el importe correcto calculado.

### 2.2 Conciliación del Libro de Compras (`Noviembre` y `Pendientes Octubre`)
* **Normalización de fechas:** Las fechas ambiguas en formato texto se resuelven priorizando el período del cierre (`2026-11`) y dejando constancia informativa (`FECHA_AMBIGUA`).
* **Validación de CUIT:** Si una fila del libro tiene el CUIT vacío, se recupera automáticamente desde la hoja `Proveedores` cuando existe coincidencia unívoca de razón social normalizada (`CUIT_RECUPERADO`). Los dígitos verificadores Módulo 11 de datos sintéticos se registran como `info` deduplicada por CUIT salvo que `STRICT_CUIT_MOD11=true`.
* **Filas duplicadas en el libro:** Cuando una misma clave aparece registrada más de una vez con idéntico importe (`DUPLICADO_LIBRO`), se computa una única obligación en la deuda y se propone en la hoja `Ajustes` la reversión de la segunda fila. Si los importes difieren (`DEUDA_EN_CONFLICTO`), se toma como provisional el importe respaldado por el comprobante (o el menor registrado) y se marca como error a confirmar.
* **Identidad parcial (propuesta 1 a 1):** Si difiere únicamente el punto de venta o un dígito del CUIT respaldado por el maestro de proveedores, con coincidencia exacta de tipo, número, fecha, moneda e importe total, se vincula como `identidad a confirmar` (`IDENTIDAD_PROPUESTA`) sin sobreescribir automáticamente la clave del libro.
* **Comprobantes fuera de período:**
  * Emitidos en noviembre y ausentes del libro (`sin registrar`): se incorporan al pasivo exigible al 30/11 y se propone su alta en `Ajustes`.
  * Emitidos en diciembre (`OTRO_PERIODO`): no integran la deuda al 30/11, pero se listan para trazabilidad del corte.
* **Facturas B con IVA discriminado en libro:** Si el libro discriminó IVA sobre una Factura B (`IVA_SIN_DISCRIMINAR`), se propone el ajuste de reclasificación entre `Neto`/`IVA` y `Exento/No Gravado` manteniendo intacto el total.
* **Conversión de moneda extranjera:**
  * `USD`: se utiliza el tipo de cambio impreso en el comprobante; en su defecto, la cotización BNA vendedor vigente a la fecha de emisión (`Cotizaciones`).
  * `EUR`: se utiliza la cotización informada en la columna `Observaciones` del libro (`COTIZACION_SIN_VERIFICAR` para validación del auditor).
* **Notas de Crédito (`NC A/B/C`):** Se vinculan exclusivamente con su factura asociada cuando la referencia es unívoca y ambos documentos están conciliados, reduciendo el saldo de la factura original en el corte correspondiente a la fecha de emisión de la nota.

### 2.3 Conciliación Bancaria, Retenciones y Saldos
* **Control de integridad bancaria por moneda:** Antes de imputar pagos, se verifica `Saldo Inicial + Movimientos == Saldo Final` en `Cuenta Corriente ARS` y `Caja de Ahorro USD` (`SALDO_BANCO`).
* **Transferencias rechazadas y devoluciones:** Los débitos emparejados con un crédito posterior de `DEVOLUCION TRANSF. RECHAZADA` por igual número de `OP` e importe (`TRANSFERENCIA_RECHAZADA`) se neutralizan y excluyen tanto de los pagos aplicados como de los egresos netos.
* **Cascada de imputación determinista (sin falsos positivos):**
  1. **Referencia explícita:** Número de comprobante en el campo referencia del banco.
  2. **Suma exacta única:** Cancelación exacta de 1 factura o combinación única de facturas abiertas del mismo proveedor (si existen 2 o más combinaciones posibles, se marca ambiguo y pasa a revisión).
  3. **Pago en pesos enteros:** Diferencia de redondeo $\le \$1{,}50$ sobre facturas en ARS (`SALDO_CENTAVOS`).
  4. **Importe correcto de comprobante mal sumado:** Pago exacto por `Neto + IVA` cuando el proveedor sumó mal el total impreso.
  5. **Cancelación en ARS de factura en USD:** Cuando el monto transferido en pesos equivale al saldo en dólares dentro de una banda de $\pm 5\%$ respecto del tipo de cambio de emisión (`DIFERENCIA_CAMBIO`).
  6. **Pago parcial único:** Cuando el proveedor tiene exactamente una factura abierta y el pago es menor a su saldo (`PAGO_PARCIAL`).
* **Retenciones practicadas (`retenciones_practicadas.csv`):** Se valida el cálculo `Base * Alícuota == Importe Retenido` y la ausencia de certificados duplicados. Se imputan por referencia explícita de comprobante o por coincidencia de CUIT, base imponible y transferencia bancaria neta (`Saldo - Retención`) dentro de una ventana de $\pm 3$ días.
* **Separación de cortes (`30/11/2026` vs `31/12/2026`):** El saldo al cierre de noviembre refleja exclusivamente las obligaciones de apertura (octubre) y compras de noviembre netas de notas de crédito, pagos y retenciones ocurridos hasta el 30/11. Los movimientos de diciembre sobre esa misma cohorte se muestran por separado para determinar el saldo remanente al 31/12.

---

## 3. Estructura del Entregable Excel (`salida/conciliacion_noviembre_2026.xlsx`)

El reporte genera 6 hojas formateadas con preservación de decisiones humanas entre re-ejecuciones (`conservar_decisiones`):
1. **Resumen:** KPIs de deuda al 30/11, cancelaciones en diciembre, deuda remanente al 31/12, cuadro de control de evolución entre cortes, distribución de cruces por estado e incidencias por severidad.
2. **Por proveedor:** Cuenta corriente consolidada por CUIT con fórmulas dinámicas de totales conciliadas contra el `Resumen`.
3. **Facturas y comprobantes:** Detalle fila por fila y archivo por archivo con estado documental, estado de pago al 30/11 y al 31/12, método de extracción (`texto`/`ocr`/`ia`) y trazabilidad completa.
4. **Pagos del banco:** Movimientos bancarios en moneda original y ARS, detalle de certificados de retención y cuadro de control de débitos por moneda.
5. **Ajustes:** Propuestas de asientos rectificativos (`Delta Neto`, `Delta Exento`, `Delta IVA`, `Delta Percepciones`, `Delta Total`) con columna desplegable editable (`Firme` / `A confirmar`).
6. **Para revisar:** Cola priorizada de incidencias (`1 · Error`, `2 · Advertencia`, `3 · Información`) con sugerencia de acción y columnas editables (`Decisión` y `Comentario`).