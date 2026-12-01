"""Capa Silver: solo filas válidas, tipadas y normalizadas (America/Santiago, RUT, dinero exacto)."""

from __future__ import annotations

import duckdb

from app.core.timezone import naive_local
from app.pipeline.quality import Rechazo, payload_json


def crear_esquema(con: duckdb.DuckDBPyConnection) -> None:
    con.execute("""
        CREATE TABLE IF NOT EXISTS silver_clientes (
            batch_id VARCHAR NOT NULL, cliente_id VARCHAR NOT NULL, rut VARCHAR NOT NULL,
            nombre VARCHAR NOT NULL, region VARCHAR, fecha_alta DATE, bronze_row_id BIGINT NOT NULL)""")
    con.execute("""
        CREATE TABLE IF NOT EXISTS silver_productos (
            batch_id VARCHAR NOT NULL, sku VARCHAR NOT NULL, nombre VARCHAR NOT NULL, categoria VARCHAR,
            precio_lista DECIMAL(14,2) NOT NULL, bronze_row_id BIGINT NOT NULL)""")
    con.execute("""
        CREATE TABLE IF NOT EXISTS silver_transacciones (
            batch_id VARCHAR NOT NULL, tx_id VARCHAR NOT NULL, bronze_row_id BIGINT NOT NULL,
            cliente_id VARCHAR NOT NULL, rut VARCHAR NOT NULL, sku VARCHAR NOT NULL, canal VARCHAR NOT NULL,
            fecha_tx TIMESTAMP NOT NULL, fecha_local DATE NOT NULL, cantidad INTEGER NOT NULL,
            precio_unitario DECIMAL(14,2) NOT NULL, total DECIMAL(14,2) NOT NULL)""")
    con.execute("""
        CREATE TABLE IF NOT EXISTS silver_quarantine (
            batch_id VARCHAR NOT NULL, tabla VARCHAR NOT NULL, clave VARCHAR NOT NULL,
            bronze_row_id BIGINT NOT NULL, dimension VARCHAR NOT NULL, regla_fallida VARCHAR NOT NULL,
            motivo_legible VARCHAR NOT NULL, raw_payload VARCHAR NOT NULL)""")


def reemplazar_lote(
    con: duckdb.DuckDBPyConnection,
    batch_id: str,
    clientes: list[dict],
    productos: list[dict],
    transacciones: list[dict],
    cuarentena: list[Rechazo],
) -> None:
    """Escribe Silver y cuarentena de un lote. Idempotente: borra primero las filas de ese lote."""
    for tabla in ("silver_clientes", "silver_productos", "silver_transacciones", "silver_quarantine"):
        con.execute(f"DELETE FROM {tabla} WHERE batch_id = ?", [batch_id])
    con.executemany(
        "INSERT INTO silver_clientes VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (
                batch_id,
                c["cliente_id"],
                c["rut"],
                c["nombre"],
                c["region"],
                c["fecha_alta"],
                c["bronze_row_id"],
            )
            for c in clientes
        ],
    )
    con.executemany(
        "INSERT INTO silver_productos VALUES (?, ?, ?, ?, ?, ?)",
        [
            (batch_id, p["sku"], p["nombre"], p["categoria"], p["precio_lista"], p["bronze_row_id"])
            for p in productos
        ],
    )
    con.executemany(
        "INSERT INTO silver_transacciones VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                batch_id,
                t["tx_id"],
                t["bronze_row_id"],
                t["cliente_id"],
                t["rut"],
                t["sku"],
                t["canal"],
                naive_local(t["ts"]),
                t["fecha_local"],
                t["cantidad"],
                t["precio_unitario"],
                t["total"],
            )
            for t in transacciones
        ],
    )
    con.executemany(
        "INSERT INTO silver_quarantine VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (batch_id, r.tabla, r.clave, r.bronze_row_id, r.dimension, r.regla, r.motivo, payload_json(r))
            for r in cuarentena
        ],
    )
