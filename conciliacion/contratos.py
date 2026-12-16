from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Literal
import os
import re

Severidad = Literal["info", "advertencia", "error"]


@dataclass(frozen=True)
class Incidencia:
    codigo: str
    severidad: Severidad
    descripcion_determinista: str


def validar_cuit(cuit: str, origen: str = "") -> Incidencia | None:
    if not re.fullmatch(r"[0-9]{11}", cuit):
        raise ValueError(f"{origen}: CUIT inválido {cuit!r}; se requieren 11 dígitos.")
    pesos = (5, 4, 3, 2, 7, 6, 5, 4, 3, 2)
    resto = sum(int(d) * p for d, p in zip(cuit[:10], pesos)) % 11
    if (11 - resto) % 11 == int(cuit[-1]):
        return None
    detalle = f"{origen}: dígito verificador incompatible con CUIT {cuit}."
    if os.getenv("STRICT_CUIT_MOD11", "false").strip().lower() == "true":
        raise ValueError(detalle)
    return Incidencia("CUIT_MOD11", "info", detalle)


@dataclass(frozen=True)
class ClaveComprobante:
    cuit_emisor: str
    tipo: str
    punto_venta: int
    numero: int

    def __str__(self) -> str:
        return f"{self.cuit_emisor} {self.tipo} {self.punto_venta:04d}-{self.numero:08d}"


@dataclass(frozen=True)
class Pagina:
    archivo: str
    numero: int
    metodo: str
    texto: str


@dataclass
class Comprobante:
    clave: ClaveComprobante
    paginas: tuple[Pagina, ...]
    cuit_receptor: str | None
    fecha: date | None
    moneda: str
    neto_gravado: Decimal | None
    subtotal: Decimal | None
    iva: Decimal | None
    otros_tributos: Decimal | None
    total_impreso: Decimal | None
    tipo_cambio: Decimal | None
    asociado: str | None
    cae: str | None
    incidencias: list[Incidencia] = field(default_factory=list)


@dataclass
class ResultadoDocumentos:
    comprobantes: list[Comprobante] = field(default_factory=list)
    incidencias: list[Incidencia] = field(default_factory=list)