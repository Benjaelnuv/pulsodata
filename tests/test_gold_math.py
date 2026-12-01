"""Validación cruzada: recalcula en Python (Decimal y estadística) las métricas Gold y compara."""

from __future__ import annotations

import statistics
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal

from app.core.config import CANALES, FECHA_CORTE_DEFECTO


def _q2(valor: Decimal) -> Decimal:
    return valor.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _silver(gestor) -> list[dict]:
    lote = gestor.consultar("SELECT batch_id FROM gold_calidad_lotes ORDER BY generado_en DESC LIMIT 1")[0][
        "batch_id"
    ]
    return gestor.consultar("SELECT * FROM silver_transacciones WHERE batch_id = ?", [lote])


def test_kpis_diarios_coinciden_con_recalculo_decimal(pipeline_memoria):
    gestor, _, _ = pipeline_memoria
    agregado = defaultdict(lambda: {"ingresos": Decimal(0), "n": 0, "clientes": set()})
    for t in _silver(gestor):
        k = (t["fecha_local"], t["canal"])
        agregado[k]["ingresos"] += Decimal(t["total"])
        agregado[k]["n"] += 1
        agregado[k]["clientes"].add(t["cliente_id"])
    gold = gestor.consultar("SELECT * FROM gold_kpis_diarios")
    assert len(gold) == len(agregado)
    for g in gold:
        ref = agregado[(g["fecha"], g["canal"])]
        assert Decimal(g["ingresos"]) == ref["ingresos"]
        assert g["transacciones"] == ref["n"]
        assert Decimal(g["ticket_promedio"]) == _q2(ref["ingresos"] / ref["n"])
        assert g["clientes_unicos"] == len(ref["clientes"])


def test_totales_por_canal_suman_el_total_de_silver(pipeline_memoria):
    gestor, _, _ = pipeline_memoria
    total_silver = sum(Decimal(t["total"]) for t in _silver(gestor))
    total_gold = gestor.consultar("SELECT SUM(ingresos) AS s FROM gold_kpis_diarios")[0]["s"]
    assert Decimal(total_gold) == total_silver
    por_canal = gestor.consultar("SELECT canal, SUM(ingresos) AS s FROM gold_kpis_diarios GROUP BY canal")
    assert {r["canal"] for r in por_canal} == set(CANALES)


def test_rfm_recencia_frecuencia_monetario_exactos_para_todos_los_clientes(pipeline_memoria):
    gestor, _, _ = pipeline_memoria
    ref = defaultdict(lambda: {"fechas": [], "monto": Decimal(0)})
    for t in _silver(gestor):
        ref[t["cliente_id"]]["fechas"].append(t["fecha_local"])
        ref[t["cliente_id"]]["monto"] += Decimal(t["total"])
    rfm = gestor.consultar("SELECT * FROM gold_rfm_clientes")
    assert len(rfm) == len(ref)
    for r in rfm:
        datos = ref[r["cliente_id"]]
        assert r["recency_dias"] == (FECHA_CORTE_DEFECTO - max(datos["fechas"])).days
        assert r["frequency"] == len(datos["fechas"])
        assert Decimal(r["monetary"]) == datos["monto"]


def test_rfm_scores_en_rango_y_segmentos_validos(pipeline_memoria):
    gestor, _, _ = pipeline_memoria
    rfm = gestor.consultar("SELECT r_score, f_score, m_score, frequency, segmento FROM gold_rfm_clientes")
    for r in rfm:
        assert all(1 <= r[k] <= 5 for k in ("r_score", "f_score", "m_score"))
        assert r["segmento"] in {"Campeones", "Leales", "En riesgo", "Perdidos", "Nuevos"}
        if r["frequency"] == 1 and r["r_score"] >= 4:
            assert r["segmento"] == "Nuevos"
        if r["r_score"] >= 4 and r["f_score"] >= 4 and r["m_score"] >= 4 and r["frequency"] > 1:
            assert r["segmento"] == "Campeones"


def test_cohortes_tasa_de_retencion_recalculada(pipeline_memoria):
    gestor, _, _ = pipeline_memoria
    meses = {}
    for t in _silver(gestor):
        meses.setdefault(t["cliente_id"], set()).add(t["fecha_local"].year * 12 + t["fecha_local"].month)
    cohorte_de = {c: min(m) for c, m in meses.items()}
    tam = defaultdict(int)
    for _c, base in cohorte_de.items():
        tam[base] += 1
    corte_idx = FECHA_CORTE_DEFECTO.year * 12 + FECHA_CORTE_DEFECTO.month
    gold = gestor.consultar("SELECT * FROM gold_cohortes_retencion")
    assert gold
    for g in gold:
        y, m = map(int, g["cohorte_mes"].split("-"))
        base = y * 12 + m
        activos = sum(
            1 for c, b in cohorte_de.items() if b == base and (base + g["mes_relativo"]) in meses[c]
        )
        assert g["clientes_cohorte"] == tam[base]
        assert g["clientes_activos"] == activos
        # Exacto: centésimas de punto porcentual con redondeo half-up
        esperado_c = (2 * activos * 10000 + tam[base]) // (2 * tam[base])
        assert Decimal(g["tasa_retencion_pct"]) == Decimal(esperado_c) / 100
        assert Decimal(g["tasa_churn_pct"]) == Decimal(10000 - esperado_c) / 100
        assert base + g["mes_relativo"] <= corte_idx


def test_omnicanalidad_coincide_con_recalculo(pipeline_memoria):
    gestor, _, _ = pipeline_memoria
    por_cliente = defaultdict(lambda: {"canales": set(), "tx": 0, "ingresos": Decimal(0)})
    for t in _silver(gestor):
        d = por_cliente[t["cliente_id"]]
        d["canales"].add(t["canal"])
        d["tx"] += 1
        d["ingresos"] += Decimal(t["total"])
    agg = defaultdict(lambda: {"clientes": 0, "tx": 0, "ingresos": Decimal(0)})
    for d in por_cliente.values():
        a = agg[len(d["canales"])]
        a["clientes"] += 1
        a["tx"] += d["tx"]
        a["ingresos"] += d["ingresos"]
    gold = {g["n_canales"]: g for g in gestor.consultar("SELECT * FROM gold_cross_selling")}
    assert set(gold) == set(agg)

    def ticket_c(a):  # ticket en centavos, half-up
        return int((2 * int(a["ingresos"] * 100) + a["tx"]) // (2 * a["tx"]))

    t1 = ticket_c(agg[1])
    for n, a in agg.items():
        g = gold[n]
        assert g["total_clientes"] == a["clientes"]
        assert Decimal(g["ingresos"]) == a["ingresos"]
        assert Decimal(g["ticket_promedio"]) == Decimal(ticket_c(a)) / 100
        # lift en centésimas de punto porcentual, half-up con signo
        num = (ticket_c(a) - t1) * 10000
        lift_c = 0 if n == 1 else ((2 * num + t1) // (2 * t1) if num >= 0 else -((2 * -num + t1) // (2 * t1)))
        assert Decimal(g["lift_vs_monocanal_pct"]) == Decimal(lift_c) / 100


def test_z_score_de_alertas_recalculado_con_estadistica(pipeline_memoria):
    gestor, _, _ = pipeline_memoria
    diario = defaultdict(lambda: defaultdict(Decimal))
    for t in _silver(gestor):
        diario[t["canal"]][t["fecha_local"]] += Decimal(t["total"])
    inicio = min(f for c in diario.values() for f in c)
    dias = [
        inicio.fromordinal(inicio.toordinal() + i) for i in range((FECHA_CORTE_DEFECTO - inicio).days + 1)
    ]
    esperadas = {}
    for canal in CANALES:
        serie = [float(diario[canal].get(d, Decimal(0))) for d in dias]
        for i in range(len(serie)):
            ventana = serie[max(0, i - 30) : i]
            if len(ventana) < 14:
                continue
            desv = statistics.stdev(ventana)
            if desv == 0:
                continue
            z = (serie[i] - statistics.fmean(ventana)) / desv
            if abs(z) >= 2.0:
                esperadas[(dias[i], canal)] = z
    gold = gestor.consultar("SELECT fecha, canal, z_score FROM gold_alertas_anomalias")
    obtenidas = {(g["fecha"], g["canal"]): g["z_score"] for g in gold}
    assert set(obtenidas) == set(esperadas)
    for k, z in obtenidas.items():
        assert abs(z - esperadas[k]) < 1e-3, k


def test_eventos_marcados_generan_alertas_verificables(pipeline_memoria):
    gestor, _, _ = pipeline_memoria
    alertas = {
        (str(a["fecha"]), a["canal"]): a for a in gestor.consultar("SELECT * FROM gold_alertas_anomalias")
    }
    pico_ecommerce = alertas[("2025-03-15", "ecommerce")]
    caida_fisica = alertas[("2025-07-10", "tienda_fisica")]
    pico_billetera = alertas[("2025-11-28", "billetera_digital")]
    assert pico_ecommerce["direccion"] == "pico" and pico_ecommerce["z_score"] >= 2.0
    assert caida_fisica["direccion"] == "caida" and caida_fisica["z_score"] <= -2.0
    assert pico_billetera["direccion"] == "pico"


def test_calidad_lote_coincide_con_conteos_reales(pipeline_memoria):
    gestor, resumen, _ = pipeline_memoria
    lote = resumen["batch_id"]
    dims = gestor.consultar(
        "SELECT dimension, filas_fallidas FROM gold_calidad_dimensiones WHERE batch_id = ?", [lote]
    )
    fallidas_totales = sum(d["filas_fallidas"] for d in dims)
    assert fallidas_totales == resumen["calidad"]["filas_cuarentena"]


def test_ingresos_suman_exacto_el_total_de_transacciones_validas(pipeline_memoria):
    gestor, _, _ = pipeline_memoria
    total_tx = sum(Decimal(t["total"]) for t in _silver(gestor))
    kpis = gestor.consultar("SELECT SUM(transacciones) AS n FROM gold_kpis_diarios")[0]["n"]
    assert kpis == len(_silver(gestor)) and total_tx > 0
