"""Configuración central: rutas, zona horaria del negocio y catálogos de dominio."""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo

RAIZ = Path(__file__).resolve().parents[2]
ZONA_NEGOCIO = ZoneInfo("America/Santiago")

# Fecha de corte por defecto: fija para que el dataset sea reproducible.
FECHA_CORTE_DEFECTO = date(2025, 12, 31)
SEMILLA = 42

CANALES = ("tienda_fisica", "ecommerce", "billetera_digital")
DIMENSIONES = ("completitud", "unicidad", "consistencia", "validez", "oportunidad")
SEGMENTOS = ("Campeones", "Leales", "En riesgo", "Perdidos", "Nuevos")
TABLAS_CALIDAD = ("transacciones", "clientes", "productos")


def ruta_base_datos() -> Path:
    """Archivo DuckDB persistente. Se puede cambiar con PULSODATA_DB (útil en pruebas y despliegues)."""
    return Path(os.environ.get("PULSODATA_DB", RAIZ / "data" / "pulsodata.duckdb"))


def ruta_datos_crudos() -> Path:
    return Path(os.environ.get("PULSODATA_RAW", RAIZ / "data" / "raw"))
