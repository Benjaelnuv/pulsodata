"""Endpoints de PulsoData. Todas las lecturas usan el lote activo (el último procesado por el pipeline)."""

from __future__ import annotations

import csv
import io
import json
import threading
from datetime import date
from decimal import Decimal
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.templating import Jinja2Templates

from app.api.schemas import (
    money,
    neutralizar_celda,
    validar_canal,
    validar_dimension,
    validar_paginacion,
    validar_rango,
    validar_segmento,
)
from app.core.config import CANALES, FECHA_CORTE_DEFECTO, ruta_datos_crudos
from app.pipeline.runner import ejecutar

router = APIRouter()
plantillas = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
_lock_pipeline = threading.Lock()


def _db(request: Request):
    return request.app.state.gestor


def _lote_activo(request: Request) -> dict | None:
    filas = _db(request).consultar(
        "SELECT batch_id, generado_en, total_filas, filas_validas, filas_cuarentena, score_global_pct, fecha_corte "
        "FROM gold_calidad_lotes ORDER BY generado_en DESC LIMIT 1"
    )
    return filas[0] if filas else None


def _sin_datos() -> HTTPException:
    return HTTPException(
        status_code=409, detail="Aún no hay datos procesados: ejecute POST /api/pipeline/ejecutar"
    )


def _requiere_lote(request: Request) -> dict:
    lote = _lote_activo(request)
    if lote is None:
        raise _sin_datos()
    return lote


@router.get("/health")
def health(request: Request):
    try:
        lote = _lote_activo(request)
        _db(request).consultar("SELECT 1")
    except Exception as e:  # noqa: BLE001 - cualquier fallo de la base se reporta como 503
        raise HTTPException(
            status_code=503, detail=f"base de datos no disponible: {e.__class__.__name__}"
        ) from e
    if lote is None:
        return {"status": "ok", "base_de_datos": "ok", "ultimo_lote": None}
    return {
        "status": "ok",
        "base_de_datos": "ok",
        "ultimo_lote": {
            "batch_id": lote["batch_id"],
            "generado_en": lote["generado_en"].isoformat(),
            "fecha_corte": lote["fecha_corte"].isoformat(),
            "score_global_pct": float(lote["score_global_pct"]),
        },
    }


def _filtros_gold(desde: date | None, hasta: date | None, canal: str | None) -> tuple[str, list]:
    """Filtros sobre las tablas gold (ya son del lote activo, así que no llevan filtro de lote)."""
    condiciones, params = [], []
    if desde:
        condiciones.append("fecha >= ?")
        params.append(desde)
    if hasta:
        condiciones.append("fecha <= ?")
        params.append(hasta)
    if canal:
        condiciones.append("canal = ?")
        params.append(canal)
    return ("WHERE " + " AND ".join(condiciones)) if condiciones else "", params


@router.get("/api/resumen")
def resumen(request: Request, desde: date | None = None, hasta: date | None = None, canal: str | None = None):
    validar_canal(canal)
    validar_rango(desde, hasta)
    lote = _requiere_lote(request)
    db = _db(request)
    donde, params = _filtros_gold(desde, hasta, canal)
    total = db.consultar(
        "SELECT COALESCE(SUM(ingresos), 0) AS ingresos, COALESCE(SUM(transacciones), 0) AS transacciones "
        f"FROM gold_kpis_diarios {donde}",
        params,
    )[0]
    transacciones = int(total["transacciones"])
    ticket = (Decimal(total["ingresos"]) / transacciones) if transacciones else None
    # Clientes únicos no son sumables entre días: se cuentan directamente sobre Silver del lote
    donde_s, params_s = ["batch_id = ?"], [lote["batch_id"]]
    if desde:
        donde_s.append("fecha_local >= ?")
        params_s.append(desde)
    if hasta:
        donde_s.append("fecha_local <= ?")
        params_s.append(hasta)
    if canal:
        donde_s.append("canal = ?")
        params_s.append(canal)
    clientes = db.consultar(
        "SELECT COUNT(DISTINCT cliente_id) AS n FROM silver_transacciones WHERE " + " AND ".join(donde_s),
        params_s,
    )[0]["n"]
    por_canal = db.consultar(
        "SELECT canal, SUM(ingresos) AS ingresos, SUM(transacciones) AS transacciones "
        f"FROM gold_kpis_diarios {donde} GROUP BY canal ORDER BY canal",
        params,
    )
    serie = db.consultar(
        f"SELECT fecha, SUM(ingresos) AS ingresos FROM gold_kpis_diarios {donde} GROUP BY fecha ORDER BY fecha",
        params,
    )
    return {
        "lote": lote["batch_id"],
        "canal": canal or "todos",
        "ingresos": money(total["ingresos"]),
        "transacciones": transacciones,
        "ticket_promedio": money(ticket),
        "clientes_unicos": int(clientes),
        "por_canal": [
            {"canal": r["canal"], "ingresos": money(r["ingresos"]), "transacciones": int(r["transacciones"])}
            for r in por_canal
        ],
        "serie_diaria": [{"fecha": r["fecha"].isoformat(), "ingresos": money(r["ingresos"])} for r in serie],
    }


@router.get("/api/calidad")
def calidad(request: Request):
    lote = _requiere_lote(request)
    dims = _db(request).consultar(
        "SELECT dimension, filas_fallidas, score_pct FROM gold_calidad_dimensiones WHERE batch_id = ? "
        "ORDER BY dimension",
        [lote["batch_id"]],
    )
    reglas = _db(request).consultar(
        "SELECT dimension, regla, filas FROM gold_calidad_reglas WHERE batch_id = ? ORDER BY dimension, regla",
        [lote["batch_id"]],
    )
    return {
        "lote": lote["batch_id"],
        "total_filas": int(lote["total_filas"]),
        "filas_validas": int(lote["filas_validas"]),
        "filas_cuarentena": int(lote["filas_cuarentena"]),
        "score_global_pct": float(lote["score_global_pct"]),
        "conciliacion_ok": int(lote["total_filas"])
        == int(lote["filas_validas"]) + int(lote["filas_cuarentena"]),
        "dimensiones": [
            {
                "dimension": d["dimension"],
                "filas_fallidas": int(d["filas_fallidas"]),
                "score_pct": float(d["score_pct"]),
            }
            for d in dims
        ],
        "reglas": [
            {"dimension": r["dimension"], "regla": r["regla"], "filas": int(r["filas"])} for r in reglas
        ],
    }


MONTOS_EN_PAYLOAD = ("total", "precio_unitario", "precio_lista")


def _payload_normalizado(raw: str) -> dict:
    """El payload crudo se muestra con el contrato monetario. Lo que no es un monto válido se deja tal cual."""
    datos = json.loads(raw)
    for clave in MONTOS_EN_PAYLOAD:
        if clave in datos:
            try:
                datos[clave] = money(datos[clave])
            except (ArithmeticError, ValueError, TypeError):
                pass  # no parseable: se conserva el texto original para que el problema sea visible
    return datos


@router.get("/api/calidad/cuarentena")
def cuarentena(request: Request, limit: int = 50, offset: int = 0, dimension: str | None = None):
    validar_paginacion(limit, offset)
    validar_dimension(dimension)
    lote = _requiere_lote(request)
    filtro = "batch_id = ?" + (" AND dimension = ?" if dimension else "")
    params = [lote["batch_id"]] + ([dimension] if dimension else [])
    total = _db(request).consultar(f"SELECT COUNT(*) AS n FROM silver_quarantine WHERE {filtro}", params)[0][
        "n"
    ]
    filas = _db(request).consultar(
        f"""SELECT tabla, clave, bronze_row_id, dimension, regla_fallida, motivo_legible, raw_payload
            FROM silver_quarantine WHERE {filtro} ORDER BY bronze_row_id LIMIT ? OFFSET ?""",
        [*params, limit, offset],
    )
    return {
        "total": int(total),
        "limit": limit,
        "offset": offset,
        "dimension": dimension,
        "items": [
            {
                "tabla": f["tabla"],
                "clave": f["clave"],
                "bronze_row_id": int(f["bronze_row_id"]),
                "dimension": f["dimension"],
                "regla_fallida": f["regla_fallida"],
                "motivo_legible": f["motivo_legible"],
                "raw_payload": _payload_normalizado(f["raw_payload"]),
            }
            for f in filas
        ],
    }


@router.get("/api/clientes/rfm")
def rfm(request: Request, segmento: str | None = None, limit: int = 100):
    validar_segmento(segmento)
    validar_paginacion(limit, 0, maximo=1000)
    _requiere_lote(request)
    conteos = _db(request).consultar(
        "SELECT segmento, COUNT(*) AS clientes FROM gold_rfm_clientes GROUP BY segmento ORDER BY segmento"
    )
    filtro = "WHERE segmento = ?" if segmento else ""
    clientes = _db(request).consultar(
        f"""SELECT cliente_id, recency_dias, frequency, monetary, r_score, f_score, m_score, segmento
            FROM gold_rfm_clientes {filtro} ORDER BY monetary DESC, cliente_id LIMIT ?""",
        ([segmento] if segmento else []) + [limit],
    )
    return {
        "segmento": segmento or "todos",
        "resumen_segmentos": [{"segmento": c["segmento"], "clientes": int(c["clientes"])} for c in conteos],
        "clientes": [
            {
                "cliente_id": c["cliente_id"],
                "recency_dias": int(c["recency_dias"]),
                "frequency": int(c["frequency"]),
                "monetary": money(c["monetary"]),
                "r_score": int(c["r_score"]),
                "f_score": int(c["f_score"]),
                "m_score": int(c["m_score"]),
                "segmento": c["segmento"],
            }
            for c in clientes
        ],
    }


@router.get("/api/clientes/cohortes")
def cohortes(request: Request):
    _requiere_lote(request)
    filas = _db(request).consultar("SELECT * FROM gold_cohortes_retencion ORDER BY cohorte_mes, mes_relativo")
    return {
        "cohortes": [
            {
                "cohorte_mes": f["cohorte_mes"],
                "mes_relativo": int(f["mes_relativo"]),
                "clientes_cohorte": int(f["clientes_cohorte"]),
                "clientes_activos": int(f["clientes_activos"]),
                "tasa_retencion_pct": float(f["tasa_retencion_pct"]),
                "tasa_churn_pct": float(f["tasa_churn_pct"]),
            }
            for f in filas
        ]
    }


@router.get("/api/clientes/omnicanal")
def omnicanal(request: Request):
    _requiere_lote(request)
    filas = _db(request).consultar("SELECT * FROM gold_cross_selling ORDER BY n_canales")
    return {
        "segmentos_canales": [
            {
                "canales_usados": int(f["n_canales"]),
                "total_clientes": int(f["total_clientes"]),
                "ingresos": money(f["ingresos"]),
                "transacciones": int(f["transacciones"]),
                "ticket_promedio": money(f["ticket_promedio"]),
                "lift_vs_monocanal_pct": float(f["lift_vs_monocanal_pct"]),
            }
            for f in filas
        ]
    }


@router.get("/api/alertas")
def alertas(request: Request, canal: str | None = None):
    validar_canal(canal)
    _requiere_lote(request)
    filtro = "WHERE canal = ?" if canal else ""
    filas = _db(request).consultar(
        f"SELECT * FROM gold_alertas_anomalias {filtro} ORDER BY ABS(z_score) DESC, fecha",
        [canal] if canal else [],
    )
    return {
        "total": len(filas),
        "alertas": [
            {
                "fecha": f["fecha"].isoformat(),
                "canal": f["canal"],
                "ingresos": money(f["ingresos"]),
                "media_movil": money(f["media_movil"]),
                "desv_movil": money(f["desv_movil"]),
                "z_score": float(f["z_score"]),
                "severidad": f["severidad"],
                "direccion": f["direccion"],
            }
            for f in filas
        ],
    }


@router.post("/api/pipeline/ejecutar")
def ejecutar_pipeline(request: Request):
    """Ejecuta el pipeline sobre data/raw. Idempotente por lote; rechaza ejecuciones concurrentes (409)."""
    if not _lock_pipeline.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="ya hay una ejecución del pipeline en curso")
    try:
        if not (ruta_datos_crudos() / "transacciones.csv").exists():
            raise HTTPException(
                status_code=422, detail="no hay datos crudos: ejecute scripts/generar_datos.py"
            )
        return ejecutar(_db(request), ruta_datos_crudos(), FECHA_CORTE_DEFECTO)
    finally:
        _lock_pipeline.release()


@router.get("/api/exportes/reporte.csv")
def reporte_csv(
    request: Request, desde: date | None = None, hasta: date | None = None, canal: str | None = None
):
    validar_canal(canal)
    validar_rango(desde, hasta)
    _requiere_lote(request)
    donde, params = _filtros_gold(desde, hasta, canal)
    filas = _db(request).consultar(
        f"SELECT fecha, canal, ingresos, transacciones, ticket_promedio, clientes_unicos "
        f"FROM gold_kpis_diarios {donde} ORDER BY fecha, canal",
        params,
    )
    salida = io.StringIO()
    escritor = csv.writer(salida)
    escritor.writerow(["fecha", "canal", "ingresos", "transacciones", "ticket_promedio", "clientes_unicos"])
    for f in filas:
        escritor.writerow(
            [
                neutralizar_celda(f["fecha"].isoformat()),  # texto
                neutralizar_celda(f["canal"]),  # texto: aquí puede venir "=..." malicioso
                money(f["ingresos"]),
                int(f["transacciones"]),
                money(f["ticket_promedio"]),
                int(f["clientes_unicos"]),
            ]
        )
    return Response(
        content=salida.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="pulsodata_reporte.csv"'},
    )


@router.get("/", response_class=HTMLResponse)
def panel(request: Request):
    return plantillas.TemplateResponse(request, "index.html", {"canales": list(CANALES)})
