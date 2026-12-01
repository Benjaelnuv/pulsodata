"""Dinero exacto: `Decimal` con dos decimales y redondeo ROUND_HALF_UP. Prohibido usar float."""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CENTAVO = Decimal("0.01")
_MONTO = re.compile(r"^-?\d+(\.\d{1,2})?$")


class MontoInvalido(ValueError):
    pass


def dinero(valor: Decimal | int | str) -> Decimal:
    """Convierte a Decimal de 2 decimales. Los strings deben ser texto decimal exacto."""
    if isinstance(valor, float):
        raise TypeError("float prohibido para dinero: usar Decimal o str")
    if isinstance(valor, str):
        if not _MONTO.match(valor.strip()):
            raise MontoInvalido(f"monto inválido: {valor!r}")
        valor = valor.strip()
    try:
        return Decimal(valor).quantize(CENTAVO, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError) as e:
        raise MontoInvalido(f"monto inválido: {valor!r}") from e


def formato(valor: Decimal | int | str) -> str:
    """Texto JSON del contrato: siempre 2 decimales, p. ej. '154990.00'."""
    return str(dinero(valor))
