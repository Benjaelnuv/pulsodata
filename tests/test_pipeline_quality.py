"""Pipeline: idempotencia, calidad en 5 dimensiones, cuarentena y conciliación bronze == silver + cuarentena."""

from __future__ import annotations

import json
import re

import pytest

from app.core.config import FECHA_CORTE_DEFECTO
from app.core.db import GestorDuckDB
from app.pipeline import bronze, quality
from app.pipeline.runner import ejecutar

TIPOS_ANOMALIA = [
    "duplicado_exacto",
    "duplicado_timestamp",
    "rut_invalido",
    "monto_no_positivo",
    "total_inconsistente",
    "campo_obligatorio_nulo",
    "fecha_futura",
    "sku_inexistente",
]


def _lote(gestor) -> str:
    return gestor.consultar("SELECT batch_id FROM gold_calidad_lotes ORDER BY generado_en DESC LIMIT 1")[0][
        "batch_id"
    ]


# ----------------------------------------------------------- conciliación


@pytest.mark.parametrize("tabla", ["clientes", "productos", "transacciones"])
def test_conciliacion_bronze_igual_silver_mas_cuarentena(pipeline_memoria, tabla):
    _, resumen, _ = pipeline_memoria
    c = resumen["conciliacion"][tabla]
    assert c["bronze"] == c["silver"] + c["cuarentena"]


def test_conciliacion_en_bd_coincide_con_el_resumen(pipeline_memoria):
    gestor, resumen, _ = pipeline_memoria
    lote = _lote(gestor)
    silver_n = gestor.consultar("SELECT COUNT(*) AS n FROM silver_transacciones WHERE batch_id = ?", [lote])[
        0
    ]["n"]
    cuar_n = gestor.consultar(
        "SELECT COUNT(*) AS n FROM silver_quarantine WHERE batch_id = ? AND tabla = 'transacciones'", [lote]
    )[0]["n"]
    bronze_n = gestor.consultar("SELECT COUNT(*) AS n FROM bronze_transacciones WHERE batch_id = ?", [lote])[
        0
    ]["n"]
    assert bronze_n == silver_n + cuar_n == resumen["conciliacion"]["transacciones"]["bronze"]


# ----------------------------------------------------------- cero filas inválidas en Silver


def test_silver_no_contiene_ruts_invalidos_ni_sin_normalizar(pipeline_memoria):
    gestor, _, _ = pipeline_memoria
    patron = re.compile(r"^\d{7,8}-[0-9K]$")
    filas = gestor.consultar("SELECT rut FROM silver_transacciones WHERE batch_id = ?", [_lote(gestor)])
    assert filas and all(patron.match(f["rut"]) for f in filas)


def test_silver_total_es_cantidad_por_precio_sin_excepcion(pipeline_memoria):
    gestor, _, _ = pipeline_memoria
    malas = gestor.consultar(
        """SELECT COUNT(*) AS n FROM silver_transacciones WHERE batch_id = ?
                                AND total <> ROUND(cantidad * precio_unitario, 2)""",
        [_lote(gestor)],
    )[0]["n"]
    assert malas == 0


def test_silver_no_tiene_skus_inexistentes_ni_fechas_futuras_ni_montos_no_positivos(pipeline_memoria):
    gestor, _, _ = pipeline_memoria
    lote = _lote(gestor)
    sin_maestro = gestor.consultar(
        """SELECT COUNT(*) AS n FROM silver_transacciones t WHERE t.batch_id = ?
        AND NOT EXISTS (SELECT 1 FROM silver_productos p WHERE p.batch_id = t.batch_id AND p.sku = t.sku)""",
        [lote],
    )[0]["n"]
    futuras = gestor.consultar(
        "SELECT COUNT(*) AS n FROM silver_transacciones WHERE batch_id = ? "
        "AND fecha_local > DATE '2025-12-31'",
        [lote],
    )[0]["n"]
    no_positivos = gestor.consultar(
        "SELECT COUNT(*) AS n FROM silver_transacciones WHERE batch_id = ? "
        "AND (total <= 0 OR precio_unitario <= 0 OR cantidad <= 0)",
        [lote],
    )[0]["n"]
    assert sin_maestro == futuras == no_positivos == 0


def test_silver_tiene_tipos_decimal_exactos_y_nunca_float(pipeline_memoria):
    gestor, _, _ = pipeline_memoria
    tipos = gestor.consultar("""SELECT column_name, data_type FROM information_schema.columns
        WHERE table_name = 'silver_transacciones' AND column_name IN ('total', 'precio_unitario')""")
    assert {t["column_name"]: t["data_type"] for t in tipos} == {
        "total": "DECIMAL(14,2)",
        "precio_unitario": "DECIMAL(14,2)",
    }


# ----------------------------------------------------------- verificación contra el manifiesto


def _cuarentena_tx(gestor) -> dict[int, tuple[str, str]]:
    filas = gestor.consultar(
        "SELECT bronze_row_id, dimension, regla_fallida FROM silver_quarantine "
        "WHERE batch_id = ? AND tabla = 'transacciones'",
        [_lote(gestor)],
    )
    return {f["bronze_row_id"]: (f["dimension"], f["regla_fallida"]) for f in filas}


def test_cada_anomalia_del_manifiesto_cae_en_cuarentena_con_dimension_y_regla(pipeline_memoria):
    gestor, _, manifiesto = pipeline_memoria
    cuarentena = _cuarentena_tx(gestor)
    fallos = []
    for tipo, items in manifiesto["anomalias"].items():
        for it in items:
            if cuarentena.get(it["fila_csv"]) != (it["dimension"], it["regla"]):
                fallos.append((tipo, it["fila_csv"], cuarentena.get(it["fila_csv"])))
    assert fallos == []


def test_no_hay_falsos_positivos_en_cuarentena(pipeline_memoria):
    gestor, _, manifiesto = pipeline_memoria
    esperadas = {it["fila_csv"] for items in manifiesto["anomalias"].values() for it in items}
    assert set(_cuarentena_tx(gestor)) == esperadas


@pytest.mark.parametrize("tipo", TIPOS_ANOMALIA)
def test_tipo_de_anomalia_se_detecta_completo(pipeline_memoria, tipo):
    gestor, _, manifiesto = pipeline_memoria
    cuarentena = _cuarentena_tx(gestor)
    items = manifiesto["anomalias"][tipo]
    assert len(items) > 0
    assert all(cuarentena.get(it["fila_csv"]) == (it["dimension"], it["regla"]) for it in items)


def test_duplicado_con_otro_timestamp_conserva_la_version_mas_reciente(pipeline_memoria):
    gestor, _, manifiesto = pipeline_memoria
    lote = _lote(gestor)
    for it in manifiesto["anomalias"]["duplicado_timestamp"][:20]:
        original = gestor.consultar(
            "SELECT bronze_row_id FROM silver_transacciones WHERE batch_id = ? AND tx_id = ?",
            [lote, it["tx_id"]],
        )
        assert len(original) == 1 and original[0]["bronze_row_id"] != it["fila_csv"]


# ----------------------------------------------------------- idempotencia


def test_reingerir_el_mismo_lote_no_duplica_filas(pipeline_memoria, datos_crudos):
    gestor, resumen, _ = pipeline_memoria
    directorio, _ = datos_crudos
    antes = {
        t: gestor.consultar(f"SELECT COUNT(*) AS n FROM bronze_{t}")[0]["n"]
        for t in ("clientes", "productos", "transacciones")
    }
    segunda = ejecutar(gestor, directorio, FECHA_CORTE_DEFECTO)
    despues = {
        t: gestor.consultar(f"SELECT COUNT(*) AS n FROM bronze_{t}")[0]["n"]
        for t in ("clientes", "productos", "transacciones")
    }
    assert antes == despues
    assert segunda["lote_nuevo"] is False and segunda["batch_id"] == resumen["batch_id"]


def test_dos_ejecuciones_producen_conteos_y_totales_identicos(pipeline_memoria, datos_crudos):
    gestor, primera, _ = pipeline_memoria
    directorio, _ = datos_crudos
    segunda = ejecutar(gestor, directorio, FECHA_CORTE_DEFECTO)
    assert primera["conciliacion"] == segunda["conciliacion"]
    assert primera["calidad"] == segunda["calidad"]
    assert gestor.consultar("SELECT COUNT(*) AS n FROM gold_calidad_lotes")[0]["n"] == 1


# ----------------------------------------------------------- calidad y cuarentena


def test_score_global_es_validas_sobre_total(pipeline_memoria):
    _, resumen, _ = pipeline_memoria
    c = resumen["calidad"]
    assert c["filas_validas"] + c["filas_cuarentena"] == c["total_filas"]
    assert c["score_global_pct"] == round(100 * c["filas_validas"] / c["total_filas"], 2)


def test_las_cinco_dimensiones_estan_presentes(pipeline_memoria):
    gestor, _, _ = pipeline_memoria
    dims = {
        d["dimension"]
        for d in gestor.consultar(
            "SELECT dimension FROM gold_calidad_dimensiones WHERE batch_id = ?", [_lote(gestor)]
        )
    }
    assert dims == {"completitud", "unicidad", "consistencia", "validez", "oportunidad"}


def test_cada_fila_de_cuarentena_tiene_payload_json_y_motivo(pipeline_memoria):
    gestor, _, _ = pipeline_memoria
    filas = gestor.consultar(
        "SELECT raw_payload, motivo_legible, regla_fallida FROM silver_quarantine WHERE batch_id = ?",
        [_lote(gestor)],
    )
    assert filas
    for f in filas:
        assert isinstance(json.loads(f["raw_payload"]), dict)
        assert f["motivo_legible"] and f["regla_fallida"]


# ----------------------------------------------------------- reglas unitarias del validador


def _tx(**cambios) -> dict:
    base = {
        "bronze_row_id": "1",
        "tx_id": "TX1",
        "cliente_id": "C000001",
        "rut": "12.345.678-5",
        "sku": "SKU-0001",
        "canal": "ecommerce",
        "fecha_tx": "2025-03-05T14:00:00-03:00",
        "cantidad": "2",
        "precio_unitario": "1000",
        "total": "2000",
    }
    base.update(cambios)
    return base


CLIENTES = {"C000001"}
SKUS = {"SKU-0001"}


@pytest.mark.parametrize(
    "cambio,dimension,regla",
    [
        ({"tx_id": ""}, "completitud", "campo_obligatorio_nulo"),
        ({"rut": "12.345.678-4"}, "validez", "rut_invalido"),
        ({"canal": "marciano"}, "validez", "canal_no_permitido"),
        ({"cantidad": "0"}, "validez", "cantidad_no_positiva"),
        ({"total": "0", "precio_unitario": "0"}, "validez", "monto_no_positivo"),
        ({"cliente_id": "C999999"}, "consistencia", "cliente_inexistente"),
        ({"sku": "SKU-9999"}, "consistencia", "sku_inexistente"),
        ({"total": "2001"}, "consistencia", "total_inconsistente"),
        ({"fecha_tx": "2026-01-02T10:00:00-03:00"}, "oportunidad", "fecha_futura"),
    ],
)
def test_cada_regla_clasifica_su_dimension(cambio, dimension, regla):
    res = quality.validar_transacciones([_tx(**cambio)], CLIENTES, SKUS, FECHA_CORTE_DEFECTO)
    assert res.validos == []
    assert (res.rechazos[0].dimension, res.rechazos[0].regla) == (dimension, regla)


def test_fila_limpia_pasa_a_silver():
    res = quality.validar_transacciones([_tx()], CLIENTES, SKUS, FECHA_CORTE_DEFECTO)
    assert len(res.validos) == 1 and res.rechazos == []


def test_en_empate_de_fecha_gana_la_fila_de_menor_bronze_row_id():
    filas = [_tx(bronze_row_id="5"), _tx(bronze_row_id="2")]
    res = quality.validar_transacciones(filas, CLIENTES, SKUS, FECHA_CORTE_DEFECTO)
    assert [v["bronze_row_id"] for v in res.validos] == [2]
    assert res.rechazos[0].regla == "tx_id_duplicado" and res.rechazos[0].bronze_row_id == 5


def test_encabezado_inesperado_en_bronze_se_rechaza(tmp_path):
    (tmp_path / "clientes.csv").write_text("id,otra\n1,2\n", encoding="utf-8")
    (tmp_path / "productos.csv").write_text("sku,nombre,categoria,precio_lista\n", encoding="utf-8")
    (tmp_path / "transacciones.csv").write_text(
        "tx_id,cliente_id,rut,sku,canal,fecha_tx,cantidad,precio_unitario,total\n", encoding="utf-8"
    )
    gestor = GestorDuckDB(":memory:")
    with gestor.conexion() as con:
        bronze.crear_esquema(con)
    with pytest.raises(ValueError, match="Encabezado inesperado"):
        with gestor.conexion() as con:
            bronze.ingestar(con, tmp_path)
    gestor.cerrar()
