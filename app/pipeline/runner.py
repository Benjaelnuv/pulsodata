"""Orquestador del pipeline: Bronze -> calidad -> Silver -> Gold, con conciliación por lote."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, date, datetime
from pathlib import Path

from app.core.config import FECHA_CORTE_DEFECTO, ruta_base_datos, ruta_datos_crudos
from app.core.db import GestorDuckDB
from app.pipeline import bronze, gold, silver
from app.pipeline.quality import (
    Rechazo,
    Resultado,
    validar_clientes,
    validar_productos,
    validar_transacciones,
)

TABLAS_CALIDAD_DDL = (
    """CREATE TABLE IF NOT EXISTS gold_calidad_lotes (
        batch_id VARCHAR PRIMARY KEY, generado_en TIMESTAMP NOT NULL, total_filas BIGINT NOT NULL,
        filas_validas BIGINT NOT NULL, filas_cuarentena BIGINT NOT NULL, score_global_pct DECIMAL(5,2) NOT NULL,
        fecha_corte DATE NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS gold_calidad_dimensiones (
        batch_id VARCHAR NOT NULL, dimension VARCHAR NOT NULL, filas_fallidas BIGINT NOT NULL,
        score_pct DECIMAL(5,2) NOT NULL, PRIMARY KEY (batch_id, dimension))""",
    """CREATE TABLE IF NOT EXISTS gold_calidad_reglas (
        batch_id VARCHAR NOT NULL, dimension VARCHAR NOT NULL, regla VARCHAR NOT NULL,
        filas BIGINT NOT NULL, PRIMARY KEY (batch_id, regla))""",
)


class ErrorConciliacion(RuntimeError):
    """El invariante bronze == silver + cuarentena no se cumple: es un defecto del pipeline, no de los datos."""


def _filas(con, tabla: str, batch_id: str) -> list[dict]:
    cursor = con.execute(f"SELECT * FROM {tabla} WHERE batch_id = ? ORDER BY bronze_row_id", [batch_id])
    columnas = [d[0] for d in cursor.description]
    return [dict(zip(columnas, fila, strict=True)) for fila in cursor.fetchall()]


def _registrar_calidad(
    con, batch_id: str, corte: date, conteos: dict[str, dict], rechazos: list[Rechazo]
) -> dict:
    total = sum(c["bronze"] for c in conteos.values())
    validas = sum(c["silver"] for c in conteos.values())
    cuarentena = sum(c["cuarentena"] for c in conteos.values())
    score = round(100 * validas / total, 2) if total else 100.0
    for ddl in TABLAS_CALIDAD_DDL:
        con.execute(ddl)
    for tabla in ("gold_calidad_lotes", "gold_calidad_dimensiones", "gold_calidad_reglas"):
        con.execute(f"DELETE FROM {tabla} WHERE batch_id = ?", [batch_id])
    con.execute(
        "INSERT INTO gold_calidad_lotes VALUES (?, ?, ?, ?, ?, ?, ?)",
        [batch_id, datetime.now(UTC).replace(tzinfo=None), total, validas, cuarentena, score, corte],
    )
    from collections import Counter

    por_dim = Counter(r.dimension for r in rechazos)
    por_regla = Counter((r.dimension, r.regla) for r in rechazos)
    for dim in ("completitud", "unicidad", "consistencia", "validez", "oportunidad"):
        fallidas = por_dim.get(dim, 0)
        score_dim = round(100 * (1 - fallidas / total), 2) if total else 100.0
        con.execute(
            "INSERT INTO gold_calidad_dimensiones VALUES (?, ?, ?, ?)", [batch_id, dim, fallidas, score_dim]
        )
    for (dim, regla), n in sorted(por_regla.items()):
        con.execute("INSERT INTO gold_calidad_reglas VALUES (?, ?, ?, ?)", [batch_id, dim, regla, n])
    return {
        "total_filas": total,
        "filas_validas": validas,
        "filas_cuarentena": cuarentena,
        "score_global_pct": score,
    }


def ejecutar(gestor: GestorDuckDB, directorio: Path | None = None, corte: date | None = None) -> dict:
    """Ejecuta el pipeline completo para el lote presente en `directorio`. Idempotente y sin pérdida silenciosa."""
    directorio = directorio or ruta_datos_crudos()
    corte = corte or FECHA_CORTE_DEFECTO
    with gestor.conexion() as con:
        bronze.crear_esquema(con)
        silver.crear_esquema(con)
        lote = bronze.ingestar(con, directorio)

        res_cli: Resultado = validar_clientes(_filas(con, "bronze_clientes", lote.batch_id))
        res_prod: Resultado = validar_productos(_filas(con, "bronze_productos", lote.batch_id))
        res_tx: Resultado = validar_transacciones(
            _filas(con, "bronze_transacciones", lote.batch_id),
            {c["cliente_id"] for c in res_cli.validos},
            {p["sku"] for p in res_prod.validos},
            corte,
        )
        cuarentena = res_cli.rechazos + res_prod.rechazos + res_tx.rechazos
        silver.reemplazar_lote(
            con, lote.batch_id, res_cli.validos, res_prod.validos, res_tx.validos, cuarentena
        )

        # Conciliación por tabla: cada fila bronze termina exactamente en silver o en cuarentena
        conteos = {}
        for tabla, validos, rechazos in (
            ("clientes", res_cli.validos, res_cli.rechazos),
            ("productos", res_prod.validos, res_prod.rechazos),
            ("transacciones", res_tx.validos, res_tx.rechazos),
        ):
            bronze_n = lote.filas[tabla]
            cuar_n = len(rechazos)
            if bronze_n != len(validos) + cuar_n:
                raise ErrorConciliacion(
                    f"{tabla}: bronze={bronze_n} != silver={len(validos)} + cuarentena={cuar_n}"
                )
            conteos[tabla] = {"bronze": bronze_n, "silver": len(validos), "cuarentena": cuar_n}

        gold.construir(con, lote.batch_id, corte)
        calidad = _registrar_calidad(con, lote.batch_id, corte, conteos, cuarentena)

    return {
        "batch_id": lote.batch_id,
        "lote_nuevo": lote.nuevo,
        "fecha_corte": corte.isoformat(),
        "conciliacion": conteos,
        "calidad": calidad,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ejecuta el pipeline medallion de PulsoData")
    parser.add_argument("--db", type=Path, default=ruta_base_datos())
    parser.add_argument("--raw", type=Path, default=ruta_datos_crudos())
    parser.add_argument("--fecha-corte", type=date.fromisoformat, default=FECHA_CORTE_DEFECTO)
    args = parser.parse_args(argv)
    gestor = GestorDuckDB(args.db)
    try:
        resumen = ejecutar(gestor, args.raw, args.fecha_corte)
    finally:
        gestor.cerrar()
    print(json.dumps(resumen, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
