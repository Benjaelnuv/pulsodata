"""Capa Gold: métricas de negocio calculadas con SQL puro sobre Silver (DuckDB).

Todas las tablas gold se reconstruyen desde Silver del lote activo. El identificador de lote se valida
con una expresión regular antes de incrustarlo en SQL (nunca se concatena texto libre).
"""

from __future__ import annotations

import re
from datetime import date

import duckdb

_LOTE = re.compile(r"^lote-[0-9a-f]{16}$")


def _mitad_arriba(num: str, den: str) -> str:
    """Expresión SQL entera: round-half-up de num/den para num, den >= 0 (aritmética de centavos, sin DOUBLE)."""
    return f"((2 * ({num}) + ({den})) // (2 * ({den})))"


def _decimal_desde_entero(expr_centesimas: str, escala: int = 2) -> str:
    """Convierte un entero en unidades de 10^-escala a DECIMAL, sin pasar por punto flotante."""
    divisor = 10**escala
    return (
        f"CAST(printf('%s%d.%0{escala}d', CASE WHEN ({expr_centesimas}) < 0 THEN '-' ELSE '' END, "
        f"ABS({expr_centesimas}) // {divisor}, ABS({expr_centesimas}) % {divisor}) AS DECIMAL(14,{escala}))"
    )


def _ticket_sql(suma_expr: str, n_expr: str) -> str:
    """Ticket promedio exacto: suma en centavos / n con redondeo half-up a centavos."""
    centavos = f"CAST(ROUND({suma_expr} * 100, 0) AS BIGINT)"
    return _decimal_desde_entero(_mitad_arriba(centavos, f"CAST({n_expr} AS BIGINT)"))


def _lift_centesimas(ticket_c: str, ticket_mono_c: str) -> str:
    """Lift en centésimas de punto porcentual: (ticket - mono) / mono x 100, half-up con signo."""
    num = f"(({ticket_c}) - ({ticket_mono_c})) * 10000"
    return (
        f"CASE WHEN ({num}) >= 0 THEN {_mitad_arriba(num, ticket_mono_c)} "
        f"ELSE -{_mitad_arriba('(-(' + num + '))', ticket_mono_c)} END"
    )


def _lote_seguro(batch_id: str) -> str:
    if not _LOTE.match(batch_id):
        raise ValueError(f"batch_id inválido: {batch_id!r}")
    return batch_id


def construir(con: duckdb.DuckDBPyConnection, batch_id: str, corte: date) -> None:
    lote = _lote_seguro(batch_id)
    fecha_corte = f"DATE '{corte.isoformat()}'"
    con.execute(f"""
        CREATE OR REPLACE TEMP VIEW v_tx AS
        SELECT * FROM silver_transacciones WHERE batch_id = '{lote}'
    """)

    # --- KPIs diarios por canal
    con.execute(f"""
        CREATE OR REPLACE TABLE gold_kpis_diarios AS
        SELECT fecha_local AS fecha,
               canal,
               CAST(SUM(total) AS DECIMAL(14,2)) AS ingresos,
               CAST(COUNT(*) AS BIGINT) AS transacciones,
               {_ticket_sql("SUM(total)", "COUNT(*)")} AS ticket_promedio,
               CAST(COUNT(DISTINCT cliente_id) AS BIGINT) AS clientes_unicos
        FROM v_tx
        GROUP BY fecha_local, canal
        ORDER BY fecha, canal
    """)

    # --- RFM: recencia respecto al corte; scores por quintiles (1..5); segmento legible
    con.execute(f"""
        CREATE OR REPLACE TABLE gold_rfm_clientes AS
        WITH base AS (
            SELECT cliente_id,
                   CAST(DATE_DIFF('day', MAX(fecha_local), {fecha_corte}) AS INTEGER) AS recency_dias,
                   CAST(COUNT(*) AS INTEGER) AS frequency,
                   CAST(SUM(total) AS DECIMAL(14,2)) AS monetary
            FROM v_tx GROUP BY cliente_id
        ),
        scores AS (
            SELECT *,
                   6 - NTILE(5) OVER (ORDER BY recency_dias ASC) AS r_score,
                   NTILE(5) OVER (ORDER BY frequency ASC) AS f_score,
                   NTILE(5) OVER (ORDER BY monetary ASC) AS m_score
            FROM base
        )
        SELECT cliente_id, recency_dias, frequency, monetary,
               CAST(r_score AS INTEGER) AS r_score, CAST(f_score AS INTEGER) AS f_score,
               CAST(m_score AS INTEGER) AS m_score,
               CASE
                   WHEN frequency = 1 AND r_score >= 4 THEN 'Nuevos'
                   WHEN r_score >= 4 AND f_score >= 4 AND m_score >= 4 THEN 'Campeones'
                   WHEN f_score >= 4 OR (f_score >= 3 AND r_score >= 3) THEN 'Leales'
                   WHEN r_score <= 2 AND f_score >= 3 THEN 'En riesgo'
                   ELSE 'Perdidos'
               END AS segmento
        FROM scores
        ORDER BY cliente_id
    """)

    # --- Cohortes mensuales de primera compra y retención por mes relativo (0..11)
    con.execute(f"""
        CREATE OR REPLACE TABLE gold_cohortes_retencion AS
        WITH tx AS (
            SELECT cliente_id,
                   CAST(EXTRACT(year FROM fecha_local) AS INTEGER) * 12
                       + CAST(EXTRACT(month FROM fecha_local) AS INTEGER) AS mes_idx
            FROM v_tx
        ),
        corte AS (
            SELECT CAST(EXTRACT(year FROM {fecha_corte}) AS INTEGER) * 12
                       + CAST(EXTRACT(month FROM {fecha_corte}) AS INTEGER) AS corte_idx
        ),
        primera AS (SELECT cliente_id, MIN(mes_idx) AS cohorte_idx FROM tx GROUP BY cliente_id),
        tam AS (SELECT cohorte_idx, COUNT(*) AS clientes_cohorte FROM primera GROUP BY cohorte_idx),
        activos AS (
            SELECT p.cohorte_idx, t.mes_idx - p.cohorte_idx AS mes_relativo,
                   COUNT(DISTINCT t.cliente_id) AS clientes_activos
            FROM tx t JOIN primera p USING (cliente_id)
            WHERE t.mes_idx - p.cohorte_idx BETWEEN 0 AND 11
            GROUP BY p.cohorte_idx, t.mes_idx - p.cohorte_idx
        ),
        grilla AS (
            SELECT c.cohorte_idx, k.mes_relativo
            FROM tam c CROSS JOIN (SELECT UNNEST(RANGE(0, 12)) AS mes_relativo) k, corte
            WHERE c.cohorte_idx + k.mes_relativo <= corte.corte_idx
        )
        SELECT printf('%04d-%02d', (g.cohorte_idx - 1) // 12, g.cohorte_idx - ((g.cohorte_idx - 1) // 12) * 12)
                   AS cohorte_mes,
               CAST(g.mes_relativo AS INTEGER) AS mes_relativo,
               CAST(tam.clientes_cohorte AS INTEGER) AS clientes_cohorte,
               CAST(COALESCE(a.clientes_activos, 0) AS INTEGER) AS clientes_activos,
               {
        _decimal_desde_entero(
            _mitad_arriba("COALESCE(a.clientes_activos, 0) * 10000", "tam.clientes_cohorte")
        )
    }
                   AS tasa_retencion_pct,
               {
        _decimal_desde_entero(
            "10000 - " + _mitad_arriba("COALESCE(a.clientes_activos, 0) * 10000", "tam.clientes_cohorte")
        )
    }
                   AS tasa_churn_pct
        FROM grilla g
        JOIN tam ON tam.cohorte_idx = g.cohorte_idx
        LEFT JOIN activos a ON a.cohorte_idx = g.cohorte_idx AND a.mes_relativo = g.mes_relativo
        ORDER BY cohorte_mes, mes_relativo
    """)

    # --- Omnicanalidad: clientes agrupados por número de canales distintos usados
    con.execute(f"""
        CREATE OR REPLACE TABLE gold_cross_selling AS
        WITH cli AS (
            SELECT cliente_id,
                   COUNT(DISTINCT canal) AS n_canales,
                   COUNT(*) AS tx,
                   SUM(total) AS ingresos
            FROM v_tx GROUP BY cliente_id
        ),
        agg AS (
            SELECT n_canales,
                   CAST(COUNT(*) AS BIGINT) AS total_clientes,
                   SUM(ingresos) AS ingresos,
                   SUM(tx) AS transacciones
            FROM cli GROUP BY n_canales
        ),
        tickets AS (
            SELECT *, CAST(ROUND(ingresos * 100, 0) AS BIGINT) AS ingresos_c,
                   CAST(transacciones AS BIGINT) AS tx_n
            FROM agg
        ),
        tickets_c AS (
            SELECT *, {_mitad_arriba("ingresos_c", "tx_n")} AS ticket_c FROM tickets
        ),
        monocanal AS (SELECT ticket_c AS ticket_mono_c FROM tickets_c WHERE n_canales = 1)
        SELECT CAST(t.n_canales AS INTEGER) AS n_canales,
               t.total_clientes,
               CAST(t.ingresos AS DECIMAL(14,2)) AS ingresos,
               CAST(t.transacciones AS BIGINT) AS transacciones,
               {_decimal_desde_entero("t.ticket_c")} AS ticket_promedio,
               {_decimal_desde_entero(_lift_centesimas("t.ticket_c", "m.ticket_mono_c"))} AS lift_vs_monocanal_pct
        FROM tickets_c t CROSS JOIN monocanal m
        ORDER BY n_canales
    """)

    # --- Alertas: z-score del ingreso diario vs. los 30 días anteriores (por canal, días sin venta = 0)
    con.execute(f"""
        CREATE OR REPLACE TABLE gold_alertas_anomalias AS
        WITH inicio AS (SELECT MIN(fecha_local) AS f0 FROM v_tx),
        dias AS (
            SELECT CAST(d AS DATE) AS fecha
            FROM inicio, RANGE(inicio.f0, {fecha_corte} + 1, INTERVAL 1 DAY) AS r(d)
        ),
        canales AS (SELECT DISTINCT canal FROM v_tx),
        grilla AS (SELECT d.fecha, c.canal FROM dias d CROSS JOIN canales c),
        diario AS (
            SELECT g.fecha, g.canal, COALESCE(k.ingresos, CAST(0 AS DECIMAL(14,2))) AS ingresos
            FROM grilla g LEFT JOIN gold_kpis_diarios k ON k.fecha = g.fecha AND k.canal = g.canal
        ),
        ventana AS (
            SELECT fecha, canal, ingresos,
                   AVG(CAST(ingresos AS DOUBLE)) OVER w AS media,
                   STDDEV_SAMP(CAST(ingresos AS DOUBLE)) OVER w AS desv,
                   COUNT(*) OVER w AS n_historia
            FROM diario
            WINDOW w AS (PARTITION BY canal ORDER BY fecha ROWS BETWEEN 30 PRECEDING AND 1 PRECEDING)
        ),
        z AS (
            SELECT fecha, canal, ingresos, media, desv, n_historia,
                   (CAST(ingresos AS DOUBLE) - media) / desv AS z_score
            FROM ventana
            WHERE n_historia >= 14 AND desv > 0
        )
        SELECT fecha, canal, CAST(ingresos AS DECIMAL(14,2)) AS ingresos,
               ROUND(media, 2) AS media_movil, ROUND(desv, 2) AS desv_movil,
               ROUND(z_score, 4) AS z_score,
               CASE WHEN ABS(z_score) >= 3 THEN 'alta' ELSE 'media' END AS severidad,
               CASE WHEN z_score > 0 THEN 'pico' ELSE 'caida' END AS direccion
        FROM z
        WHERE ABS(z_score) >= 2.0
        ORDER BY fecha, canal
    """)
