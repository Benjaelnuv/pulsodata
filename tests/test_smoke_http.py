"""Smoke test HTTP: todos los endpoints responden con su estructura, el panel HTML referencia la API real,
y el servidor uvicorn arranca de verdad en un puerto temporal."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.main import crear_app

RAIZ = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def cliente(base_archivo, entorno_raw):
    ruta, _ = base_archivo
    with TestClient(crear_app(ruta)) as c:
        yield c


def test_health_reporta_base_y_ultimo_lote(cliente):
    cuerpo = cliente.get("/health").json()
    assert cuerpo["status"] == "ok" and cuerpo["base_de_datos"] == "ok"
    assert cuerpo["ultimo_lote"]["batch_id"].startswith("lote-")
    assert cuerpo["ultimo_lote"]["fecha_corte"] == "2025-12-31"


@pytest.mark.parametrize(
    "ruta,claves",
    [
        (
            "/api/resumen",
            {
                "lote",
                "ingresos",
                "transacciones",
                "ticket_promedio",
                "clientes_unicos",
                "por_canal",
                "serie_diaria",
            },
        ),
        ("/api/calidad", {"score_global_pct", "dimensiones", "reglas", "conciliacion_ok"}),
        ("/api/calidad/cuarentena?limit=3", {"total", "items", "limit", "offset"}),
        ("/api/clientes/rfm?limit=3", {"resumen_segmentos", "clientes"}),
        ("/api/clientes/cohortes", {"cohortes"}),
        ("/api/clientes/omnicanal", {"segmentos_canales"}),
        ("/api/alertas", {"total", "alertas"}),
    ],
)
def test_endpoint_responde_200_con_su_estructura(cliente, ruta, claves):
    r = cliente.get(ruta)
    assert r.status_code == 200, r.text
    assert claves <= set(r.json())


def test_calidad_reporta_conciliacion_ok(cliente):
    cuerpo = cliente.get("/api/calidad").json()
    assert cuerpo["conciliacion_ok"] is True
    assert cuerpo["total_filas"] == cuerpo["filas_validas"] + cuerpo["filas_cuarentena"]


def test_panel_html_consume_los_endpoints_reales(cliente):
    r = cliente.get("/")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    html = r.text
    assert "<!doctype html>" in html.lower() and "</html>" in html
    for ruta in (
        "/api/resumen",
        "/api/calidad",
        "/api/calidad/cuarentena",
        "/api/clientes/rfm",
        "/api/clientes/cohortes",
        "/api/clientes/omnicanal",
        "/api/alertas",
        "/api/exportes/reporte.csv",
    ):
        assert ruta in html, ruta
    assert "chart.umd" in html  # Chart.js por CDN, sin build de Node


def test_panel_no_tiene_datos_hardcodeados(cliente):
    html = cliente.get("/").text
    assert "154990" not in html and "1.794.867" not in html


def test_pipeline_por_api_es_idempotente_sobre_el_mismo_lote(cliente, entorno_raw, datos_crudos):
    _, manifiesto = datos_crudos
    anomalias = sum(len(v) for v in manifiesto["anomalias"].values())
    r = cliente.post("/api/pipeline/ejecutar")
    assert r.status_code == 200, r.text
    cuerpo = r.json()
    assert cuerpo["lote_nuevo"] is False
    assert cuerpo["calidad"]["filas_cuarentena"] == anomalias


def _puerto_libre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_servidor_uvicorn_real_responde_health_y_panel(base_archivo, tmp_path):
    """Arranca uvicorn como proceso aparte sobre una copia de la base (DuckDB no admite dos procesos a la vez)."""
    origen, _ = base_archivo
    copia = tmp_path / "pulsodata_uvicorn.duckdb"
    copia.write_bytes(origen.read_bytes())
    puerto = _puerto_libre()
    entorno = {**os.environ, "PULSODATA_DB": str(copia)}
    proceso = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.api.main:app", "--host", "127.0.0.1", "--port", str(puerto)],
        cwd=RAIZ,
        env=entorno,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    try:
        base = f"http://127.0.0.1:{puerto}"
        listo = False
        for _ in range(100):
            try:
                if httpx.get(f"{base}/health", timeout=1).status_code == 200:
                    listo = True
                    break
            except httpx.HTTPError:
                time.sleep(0.1)
        assert listo, "uvicorn no respondió /health"
        assert httpx.get(f"{base}/", timeout=5).status_code == 200
        assert httpx.get(f"{base}/api/calidad", timeout=5).json()["conciliacion_ok"] is True
    finally:
        proceso.terminate()
        try:
            proceso.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proceso.kill()
            proceso.wait()
    assert proceso.returncode is not None
