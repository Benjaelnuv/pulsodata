"""Capa Bronze: ingesta cruda e inmutable, idempotente por lote (hash SHA-256 de los archivos)."""

from __future__ import annotations

import csv
import hashlib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import duckdb

ARCHIVOS = {"clientes": "clientes.csv", "productos": "productos.csv", "transacciones": "transacciones.csv"}
COLUMNAS = {
    "clientes": ["cliente_id", "rut", "nombre", "region", "fecha_alta"],
    "productos": ["sku", "nombre", "categoria", "precio_lista"],
    "transacciones": [
        "tx_id",
        "cliente_id",
        "rut",
        "sku",
        "canal",
        "fecha_tx",
        "cantidad",
        "precio_unitario",
        "total",
    ],
}


@dataclass
class LoteBronze:
    batch_id: str
    nuevo: bool
    filas: dict[str, int] = field(default_factory=dict)
    hashes: dict[str, str] = field(default_factory=dict)


def sha256_archivo(ruta: Path) -> str:
    h = hashlib.sha256()
    with ruta.open("rb") as fh:
        for bloque in iter(lambda: fh.read(65536), b""):
            h.update(bloque)
    return h.hexdigest()


def crear_esquema(con: duckdb.DuckDBPyConnection) -> None:
    con.execute("""
        CREATE TABLE IF NOT EXISTS bronze_control_lotes (
            batch_id VARCHAR PRIMARY KEY,
            ingested_at_utc TIMESTAMP NOT NULL,
            filas_clientes BIGINT NOT NULL,
            filas_productos BIGINT NOT NULL,
            filas_transacciones BIGINT NOT NULL
        )""")
    for tabla, columnas in COLUMNAS.items():
        cols_sql = ",\n            ".join(f"{c} VARCHAR" for c in columnas)
        con.execute(f"""
            CREATE TABLE IF NOT EXISTS bronze_{tabla} (
                batch_id VARCHAR NOT NULL,
                bronze_row_id BIGINT NOT NULL,
                source_file VARCHAR NOT NULL,
                file_sha256 VARCHAR NOT NULL,
                ingested_at_utc TIMESTAMP NOT NULL,
                {cols_sql},
                PRIMARY KEY (batch_id, bronze_row_id)
            )""")


def _leer_csv(ruta: Path, columnas: list[str]) -> list[dict[str, str]]:
    with ruta.open(newline="", encoding="utf-8") as fh:
        lector = csv.DictReader(fh)
        if lector.fieldnames is None or [c.strip() for c in lector.fieldnames] != columnas:
            raise ValueError(f"Encabezado inesperado en {ruta.name}: {lector.fieldnames}")
        return [{c: (v if v is not None else "") for c, v in fila.items()} for fila in lector]


def ingestar(con: duckdb.DuckDBPyConnection, directorio: Path) -> LoteBronze:
    """Carga los 3 archivos como un lote. Si el lote ya existe (mismos hashes), no escribe nada."""
    for nombre in ARCHIVOS.values():
        if not (directorio / nombre).exists():
            raise FileNotFoundError(f"Falta {nombre} en {directorio}. Ejecute scripts/generar_datos.py")
    hashes = {tabla: sha256_archivo(directorio / archivo) for tabla, archivo in ARCHIVOS.items()}
    firma = "|".join(f"{t}:{hashes[t]}" for t in sorted(hashes))
    batch_id = "lote-" + hashlib.sha256(firma.encode()).hexdigest()[:16]

    existente = con.execute(
        "SELECT filas_clientes, filas_productos, filas_transacciones FROM bronze_control_lotes "
        "WHERE batch_id = ?",
        [batch_id],
    ).fetchone()
    if existente:
        return LoteBronze(
            batch_id,
            nuevo=False,
            filas={"clientes": existente[0], "productos": existente[1], "transacciones": existente[2]},
            hashes=hashes,
        )

    ahora = datetime.now(UTC).replace(tzinfo=None)
    filas: dict[str, int] = {}
    con.execute("BEGIN TRANSACTION")
    try:
        for tabla, archivo in ARCHIVOS.items():
            columnas = COLUMNAS[tabla]
            registros = _leer_csv(directorio / archivo, columnas)
            datos = [
                (batch_id, i, archivo, hashes[tabla], ahora, *[r[c] for c in columnas])
                for i, r in enumerate(registros, start=1)
            ]
            placeholders = ", ".join("?" * (5 + len(columnas)))
            con.executemany(f"INSERT INTO bronze_{tabla} VALUES ({placeholders})", datos)
            filas[tabla] = len(registros)
        con.execute(
            "INSERT INTO bronze_control_lotes VALUES (?, ?, ?, ?, ?)",
            [batch_id, ahora, filas["clientes"], filas["productos"], filas["transacciones"]],
        )
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    return LoteBronze(batch_id, nuevo=True, filas=filas, hashes=hashes)
