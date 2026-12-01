"""Aplicación FastAPI de PulsoData. Arranque: uvicorn app.api.main:app --port 8000"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.api.routes import router
from app.core.config import ruta_base_datos
from app.core.db import GestorDuckDB
from app.pipeline import bronze, silver


def crear_app(ruta_db: str | Path | None = None) -> FastAPI:
    """Fábrica. Con ruta_db=':memory:' se usa en pruebas."""

    @asynccontextmanager
    async def ciclo_de_vida(app: FastAPI) -> AsyncIterator[None]:
        gestor = GestorDuckDB(ruta_db or ruta_base_datos())
        # Esquema mínimo presente para que /health funcione antes de la primera ejecución
        with gestor.conexion() as con:
            bronze.crear_esquema(con)
            silver.crear_esquema(con)
            con.execute(
                "CREATE TABLE IF NOT EXISTS gold_calidad_lotes (batch_id VARCHAR PRIMARY KEY, "
                "generado_en TIMESTAMP NOT NULL, total_filas BIGINT NOT NULL, filas_validas BIGINT NOT NULL, "
                "filas_cuarentena BIGINT NOT NULL, score_global_pct DECIMAL(5,2) NOT NULL, "
                "fecha_corte DATE NOT NULL)"
            )
        app.state.gestor = gestor
        try:
            yield
        finally:
            gestor.cerrar()

    app = FastAPI(
        title="PulsoData API",
        version="1.0.0",
        description="Calidad de datos, RFM, cohortes y customer analytics omnicanal.",
        lifespan=ciclo_de_vida,
    )
    app.include_router(router)
    estaticos = Path(__file__).parent / "static"
    if estaticos.exists():
        app.mount("/static", StaticFiles(directory=str(estaticos)), name="static")
    return app


app = crear_app()
