"""Zona horaria del negocio: todo timestamp se interpreta y guarda en America/Santiago."""

from __future__ import annotations

from datetime import date, datetime

from app.core.config import ZONA_NEGOCIO


class TimestampInvalido(ValueError):
    """El texto no es un timestamp ISO-8601 interpretable."""


def parsear_timestamp(texto: str | None) -> datetime:
    """Acepta ISO-8601 con `Z`, con offset (`+00:00`, `-03:00`) o naive (se asume hora de Santiago).

    Devuelve un datetime aware en America/Santiago (respeta horario de verano e invierno).
    """
    if texto is None or not texto.strip():
        raise TimestampInvalido("timestamp vacío")
    try:
        dt = datetime.fromisoformat(texto.strip().replace("Z", "+00:00"))
    except ValueError as e:
        raise TimestampInvalido(f"timestamp no parseable: {texto!r}") from e
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZONA_NEGOCIO)
    return dt.astimezone(ZONA_NEGOCIO)


def fecha_local(dt: datetime) -> date:
    """Fecha calendario en la zona del negocio."""
    return dt.astimezone(ZONA_NEGOCIO).date()


def naive_local(dt: datetime) -> datetime:
    """Quita la zona (ya en Santiago) para almacenar TIMESTAMP sin zona en DuckDB."""
    return dt.astimezone(ZONA_NEGOCIO).replace(tzinfo=None)
