# Prueba técnica: conciliación de compras y pagos

¡Gracias por tomarte el tiempo de hacer esta prueba!

> Todos los datos de este repo (empresas, CUITs, CAEs, importes, cotizaciones, movimientos bancarios) son **ficticios** y se generaron para esta prueba.

## El contexto

**Distribuidora Andina S.A.** tiene que cerrar el mes de noviembre de 2026. El equipo contable necesita saber:

1. Si lo registrado en el **libro de compras** se corresponde con los **comprobantes** recibidos de los proveedores.
2. **Qué se les pagó a los proveedores y qué queda pendiente**, según los movimientos del banco.

Hoy lo hacen a mano y les lleva días. Queremos automatizarlo.

## Qué te damos

```
data/
├── facturas/                      comprobantes recibidos de proveedores
├── libro_compras.xlsx             libro de compras y datos auxiliares
├── banco/extracto_bancario.xlsx   extracto bancario de noviembre y diciembre
└── retenciones_practicadas.csv    retenciones emitidas a proveedores
```

## Qué tenés que entregar

1. **Una solución construida como un sistema de agentes**, con un orquestador que coordina *skills*. Cómo la diseñás, qué skills definís y qué tecnologías usás, lo decidís vos.
2. **Un Excel con el resultado de la conciliación** en `salida/`. Lo va a usar el contador para cerrar el mes. El contenido, la estructura y el formato son decisión tuya.
3. **Un documento `DECISIONES.md`** que explique cómo correr la solución y las decisiones que tomaste.

## Reglas

- Lenguaje, frameworks y librerías: libres.
- Podés usar IA, tanto dentro de la solución como para programar. Si la usaste para programar, contanos cómo en `DECISIONES.md`.
- Tiene que poder ejecutarse con **un solo comando**.
- No subas API keys ni credenciales al repo.

## Plazo

Tenés tiempo hasta las **24 h del día de hoy** (el día en que recibiste la prueba).

## Cómo entregar

1. Subí tu solución a un **repositorio público** de GitHub. Incluí el código, `DECISIONES.md` y, en `salida/`, el Excel que generó tu solución.
2. Envianos el link del repositorio a **estudiopallaresyasociados@gmail.com** antes del plazo.

Vamos a revisar tu solución y después te contactamos para contarte si quedaste seleccionado/a.

¡Éxitos!
