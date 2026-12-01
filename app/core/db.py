"""Gestor de conexión a DuckDB con serialización por RLock.

DuckDB admite una sola conexión de escritura por archivo. Para que las lecturas de la API y la
ejecución del pipeline no se pisen dentro del mismo proceso, todas las operaciones pasan por un
único `RLock`: el pipeline lo mantiene durante todo el lote y las lecturas esperan su turno.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import duckdb


class GestorDuckDB:
    def __init__(self, ruta: str | Path = ":memory:") -> None:
        self._ruta = str(ruta)
        self._lock = threading.RLock()
        if self._ruta != ":memory:":
            Path(self._ruta).parent.mkdir(parents=True, exist_ok=True)
        self._con = duckdb.connect(self._ruta)

    @property
    def ruta(self) -> str:
        return self._ruta

    @contextmanager
    def conexion(self) -> Iterator[duckdb.DuckDBPyConnection]:
        """Acceso exclusivo a la conexión. Reentrante: el mismo hilo puede anidar bloques."""
        with self._lock:
            yield self._con

    def ejecutar(self, sql: str, params: list[Any] | None = None) -> None:
        with self.conexion() as con:
            con.execute(sql, params or [])

    def consultar(self, sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
        with self.conexion() as con:
            cursor = con.execute(sql, params or [])
            columnas = [d[0] for d in cursor.description]
            return [dict(zip(columnas, fila, strict=True)) for fila in cursor.fetchall()]

    def cerrar(self) -> None:
        with self._lock:
            self._con.close()
