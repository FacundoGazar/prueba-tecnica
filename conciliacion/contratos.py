from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Literal

Severidad = Literal["info", "advertencia", "error"]


@dataclass(frozen=True)
class Incidencia:
    codigo: str
    severidad: Severidad
    descripcion_determinista: str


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
