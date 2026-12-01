"""RUT chileno: cálculo de dígito verificador (módulo 11) y normalización a `12345678-9`."""

from __future__ import annotations

import re

_FORMATO = re.compile(r"^(\d{7,8})-?([0-9Kk])$")


class RutInvalido(ValueError):
    """El texto no es un RUT chileno válido."""


def calcular_dv(cuerpo: str) -> str:
    """Dígito verificador: series 2..7 de derecha a izquierda; 11 -> '0', 10 -> 'K'."""
    suma = 0
    factor = 2
    for digito in reversed(cuerpo):
        suma += int(digito) * factor
        factor = factor + 1 if factor < 7 else 2
    resto = 11 - (suma % 11)
    if resto == 11:
        return "0"
    if resto == 10:
        return "K"
    return str(resto)


def normalizar_rut(texto: str | None) -> str:
    """Devuelve el RUT como `12345678-9` (sin puntos, guion, K mayúscula). Lanza RutInvalido si no es válido."""
    if texto is None:
        raise RutInvalido("RUT vacío")
    limpio = texto.strip().replace(".", "").replace(" ", "")
    coincidencia = _FORMATO.match(limpio)
    if coincidencia is None:
        raise RutInvalido(f"formato de RUT inválido: {texto!r}")
    cuerpo, dv = coincidencia.group(1), coincidencia.group(2).upper()
    if calcular_dv(cuerpo) != dv:
        raise RutInvalido(f"dígito verificador incorrecto en {texto!r}")
    return f"{cuerpo}-{dv}"


def rut_valido(texto: str | None) -> bool:
    try:
        normalizar_rut(texto)
    except RutInvalido:
        return False
    return True
