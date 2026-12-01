"""Fixtures compartidas. Los datos se generan y el pipeline se ejecuta una sola vez por sesión de pruebas."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.core.config import FECHA_CORTE_DEFECTO
from app.core.db import GestorDuckDB
from app.pipeline.runner import ejecutar
from scripts.generar_datos import generar


@pytest.fixture(scope="session")
def datos_crudos(tmp_path_factory) -> tuple[Path, dict]:
    directorio = tmp_path_factory.mktemp("raw")
    manifiesto = generar(FECHA_CORTE_DEFECTO, directorio)
    return directorio, manifiesto


@pytest.fixture(scope="session")
def pipeline_memoria(datos_crudos):
    """Pipeline completo sobre DuckDB en memoria (para validación matemática y de calidad)."""
    directorio, manifiesto = datos_crudos
    gestor = GestorDuckDB(":memory:")
    resumen = ejecutar(gestor, directorio, FECHA_CORTE_DEFECTO)
    yield gestor, resumen, manifiesto
    gestor.cerrar()


@pytest.fixture(scope="session")
def base_archivo(datos_crudos, tmp_path_factory) -> tuple[Path, dict]:
    """Base DuckDB en archivo (para la API y el servidor real). Se cierra antes de usarla."""
    directorio, _ = datos_crudos
    ruta = tmp_path_factory.mktemp("db") / "pulsodata_test.duckdb"
    gestor = GestorDuckDB(ruta)
    resumen = ejecutar(gestor, directorio, FECHA_CORTE_DEFECTO)
    gestor.cerrar()
    return ruta, resumen


@pytest.fixture(scope="session")
def entorno_raw(datos_crudos):
    """Apunta PULSODATA_RAW al dataset de la sesión (alcance de sesión para usarlo desde fixtures de módulo)."""
    directorio, _ = datos_crudos
    anterior = os.environ.get("PULSODATA_RAW")
    os.environ["PULSODATA_RAW"] = str(directorio)
    yield directorio
    if anterior is None:
        os.environ.pop("PULSODATA_RAW", None)
    else:
        os.environ["PULSODATA_RAW"] = anterior
