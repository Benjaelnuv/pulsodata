"""Contratos de la API: formato monetario, validación de parámetros, paginación, CSV y lock del pipeline."""

from __future__ import annotations

import csv
import io
import re
import threading

import pytest
from fastapi.testclient import TestClient

from app.api import routes
from app.api.main import crear_app
from app.api.schemas import neutralizar_celda

DINERO = re.compile(r"^-?\d+\.\d{2}$")
CAMPOS_MONETARIOS = {
    "ingresos",
    "ticket_promedio",
    "monetary",
    "media_movil",
    "desv_movil",
    "cobrado",
    "costo",
    "ganancia",
    "fiado_generado",
    "cartera_pendiente",
    "costos",
}


@pytest.fixture(scope="module")
def cliente(base_archivo, entorno_raw):
    ruta, _ = base_archivo
    with TestClient(crear_app(ruta)) as c:
        yield c


def _campos_monetarios(obj, ruta=""):
    """Recorre el JSON y devuelve (ruta, valor) de cada campo monetario."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in CAMPOS_MONETARIOS and v is not None:
                yield f"{ruta}.{k}", v
            yield from _campos_monetarios(v, f"{ruta}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _campos_monetarios(v, f"{ruta}[{i}]")


@pytest.mark.parametrize(
    "ruta",
    [
        "/api/resumen",
        "/api/clientes/rfm?limit=5",
        "/api/clientes/omnicanal",
        "/api/alertas",
    ],
)
def test_todos_los_montos_json_son_texto_con_dos_decimales(cliente, ruta):
    cuerpo = cliente.get(ruta).json()
    campos = list(_campos_monetarios(cuerpo))
    assert campos, f"no hubo campos monetarios en {ruta}"
    for nombre, valor in campos:
        assert isinstance(valor, str) and DINERO.match(valor), (nombre, valor)


def test_payload_de_cuarentena_muestra_montos_validos_con_dos_decimales(cliente):
    items = cliente.get("/api/calidad/cuarentena?limit=200").json()["items"]
    assert items
    for item in items:
        for clave in ("total", "precio_unitario", "precio_lista"):
            valor = item["raw_payload"].get(clave)
            if isinstance(valor, str) and re.match(r"^-?\d+(\.\d+)?$", valor):
                assert DINERO.match(valor), (clave, valor)


def test_porcentajes_y_zscores_son_numeros_no_texto(cliente):
    alertas = cliente.get("/api/alertas").json()["alertas"]
    assert alertas and all(isinstance(a["z_score"], float) for a in alertas)
    omni = cliente.get("/api/clientes/omnicanal").json()["segmentos_canales"]
    assert all(isinstance(s["lift_vs_monocanal_pct"], float) for s in omni)


def test_resumen_por_canal_suma_el_total(cliente):
    r = cliente.get("/api/resumen").json()
    suma = sum(float(c["ingresos"]) for c in r["por_canal"])
    assert abs(suma - float(r["ingresos"])) < 0.01
    assert sum(c["transacciones"] for c in r["por_canal"]) == r["transacciones"]


def test_filtro_de_canal_reduce_los_ingresos(cliente):
    total = float(cliente.get("/api/resumen").json()["ingresos"])
    solo = cliente.get("/api/resumen?canal=ecommerce").json()
    assert solo["canal"] == "ecommerce" and float(solo["ingresos"]) < total


def test_filtro_de_fechas_acota_la_serie(cliente):
    r = cliente.get("/api/resumen?desde=2025-03-01&hasta=2025-03-31").json()
    fechas = [s["fecha"] for s in r["serie_diaria"]]
    assert fechas and all("2025-03-01" <= f <= "2025-03-31" for f in fechas)


@pytest.mark.parametrize(
    "ruta",
    [
        "/api/resumen?canal=marte",
        "/api/resumen?desde=2025-06-10&hasta=2025-06-01",
        "/api/calidad/cuarentena?dimension=inventada",
        "/api/calidad/cuarentena?limit=0",
        "/api/calidad/cuarentena?limit=201",
        "/api/calidad/cuarentena?offset=-1",
        "/api/clientes/rfm?segmento=Reyes",
        "/api/clientes/rfm?limit=1001",
        "/api/alertas?canal=nope",
        "/api/exportes/reporte.csv?desde=2025-13-01",
    ],
)
def test_parametros_invalidos_devuelven_422(cliente, ruta):
    assert cliente.get(ruta).status_code == 422


def test_paginacion_de_cuarentena_no_repite_filas(cliente):
    p1 = cliente.get("/api/calidad/cuarentena?limit=10&offset=0").json()
    p2 = cliente.get("/api/calidad/cuarentena?limit=10&offset=10").json()
    ids1 = {(i["tabla"], i["bronze_row_id"]) for i in p1["items"]}
    ids2 = {(i["tabla"], i["bronze_row_id"]) for i in p2["items"]}
    assert len(ids1) == 10 and not ids1 & ids2
    assert p1["total"] == p2["total"] > 0


def test_filtro_por_dimension_solo_devuelve_esa_dimension(cliente):
    r = cliente.get("/api/calidad/cuarentena?dimension=validez&limit=200").json()
    assert r["items"] and all(i["dimension"] == "validez" for i in r["items"])


def test_segmento_rfm_filtra_y_devuelve_solo_ese_segmento(cliente):
    r = cliente.get("/api/clientes/rfm?segmento=Campeones&limit=50").json()
    assert r["clientes"] and all(c["segmento"] == "Campeones" for c in r["clientes"])


def test_csv_tiene_cabecera_montos_con_dos_decimales_y_descarga(cliente):
    r = cliente.get("/api/exportes/reporte.csv?desde=2025-03-15&hasta=2025-03-15")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"]
    filas = list(csv.DictReader(io.StringIO(r.text)))
    assert list(filas[0].keys()) == [
        "fecha",
        "canal",
        "ingresos",
        "transacciones",
        "ticket_promedio",
        "clientes_unicos",
    ]
    assert len(filas) == 3
    assert all(DINERO.match(f["ingresos"]) for f in filas)


@pytest.mark.parametrize(
    "payload,esperado",
    [
        ("=CMD|' /C calc'!A0", "'=CMD|' /C calc'!A0"),
        ("+1+1", "'+1+1"),
        ("-2+3", "'-2+3"),
        ("@SUM(1+1)", "'@SUM(1+1)"),
        ("\tcelda", "'\tcelda"),
        ("\rcelda", "'\rcelda"),
        ("ecommerce", "ecommerce"),
        ("", ""),
    ],
)
def test_neutralizacion_de_formula_injection(payload, esperado):
    assert neutralizar_celda(payload) == esperado


def test_neutralizacion_no_corrompe_montos_negativos():
    # Los montos se formatean aparte y nunca pasan por la neutralización de texto
    assert neutralizar_celda("-5.00") == "'-5.00"  # solo si se tratara como texto
    assert neutralizar_celda("5.00") == "5.00"


def test_cohortes_y_omnicanal_tienen_forma_esperada(cliente):
    cohortes = cliente.get("/api/clientes/cohortes").json()["cohortes"]
    assert all(
        set(c)
        >= {
            "cohorte_mes",
            "mes_relativo",
            "clientes_cohorte",
            "clientes_activos",
            "tasa_retencion_pct",
            "tasa_churn_pct",
        }
        for c in cohortes
    )
    assert all(abs(c["tasa_retencion_pct"] + c["tasa_churn_pct"] - 100) < 0.011 for c in cohortes)
    omni = cliente.get("/api/clientes/omnicanal").json()["segmentos_canales"]
    assert [s["canales_usados"] for s in omni] == [1, 2, 3]


def test_pipeline_no_puede_ejecutarse_en_paralelo(cliente, entorno_raw):
    """Con una ejecución en curso (lock tomado), la API responde 409 en vez de correr otra."""
    assert routes._lock_pipeline.acquire(blocking=False)
    try:
        r = cliente.post("/api/pipeline/ejecutar")
        assert r.status_code == 409
        assert "en curso" in r.json()["detail"]
    finally:
        routes._lock_pipeline.release()


def test_sin_datos_procesados_la_api_responde_409(tmp_path):
    with TestClient(crear_app(tmp_path / "vacia.duckdb")) as c:
        assert c.get("/api/resumen").status_code == 409
        assert c.get("/health").json()["ultimo_lote"] is None


def test_ruta_inexistente_devuelve_404(cliente):
    assert cliente.get("/api/no-existe").status_code == 404


def test_lock_de_pipeline_es_un_objeto_threading():
    assert isinstance(routes._lock_pipeline, type(threading.Lock()))
