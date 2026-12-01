"""Contratos de la API: validación de parámetros y utilidades de serialización.

Regla: montos monetarios -> string con 2 decimales ("154990.00"). Porcentajes, z-scores y conteos -> número.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

from fastapi import HTTPException

from app.core.config import CANALES, DIMENSIONES, SEGMENTOS
from app.core.money import formato

LOTE_RE = re.compile(r"^lote-[0-9a-f]{16}$")
_FORMULA = ("=", "+", "-", "@", "\t", "\r")


def error_422(campo: str, mensaje: str) -> HTTPException:
    return HTTPException(
        status_code=422, detail=[{"loc": ["query", campo], "msg": mensaje, "type": "value_error"}]
    )


def validar_canal(canal: str | None) -> str | None:
    if canal is None:
        return None
    if canal not in CANALES:
        raise error_422("canal", f"canal debe ser uno de {list(CANALES)}")
    return canal


def validar_segmento(segmento: str | None) -> str | None:
    if segmento is None:
        return None
    if segmento not in SEGMENTOS:
        raise error_422("segmento", f"segmento debe ser uno de {list(SEGMENTOS)}")
    return segmento


def validar_dimension(dimension: str | None) -> str | None:
    if dimension is None:
        return None
    if dimension not in DIMENSIONES:
        raise error_422("dimension", f"dimension debe ser uno de {list(DIMENSIONES)}")
    return dimension


def validar_rango(desde: date | None, hasta: date | None) -> None:
    if desde and hasta and desde > hasta:
        raise error_422("desde", "desde no puede ser posterior a hasta")


def validar_paginacion(limit: int, offset: int, maximo: int = 200) -> None:
    if not 1 <= limit <= maximo:
        raise error_422("limit", f"limit debe estar entre 1 y {maximo}")
    if offset < 0:
        raise error_422("offset", "offset no puede ser negativo")


def money(valor) -> str | None:
    return None if valor is None else formato(Decimal(str(valor)))


def neutralizar_celda(texto: str) -> str:
    """Anti CSV Formula Injection: prefija con ' los textos que Excel/LibreOffice interpretarían como fórmula."""
    return "'" + texto if texto.startswith(_FORMULA) else texto
