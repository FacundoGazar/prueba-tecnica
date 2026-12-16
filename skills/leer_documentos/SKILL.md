---
name: leer_documentos
description: Extrae comprobantes y conserva la evidencia por archivo y página.
necesita: []
produce: [documentos]
---

Agrupa páginas por CUIT emisor, tipo, punto de venta y número. Lee el texto embebido y aplica OCR local a imágenes. Con `--usar-ia`, permite transcripción remota si falla la validación del OCR. Registra archivos dañados y campos ilegibles.
