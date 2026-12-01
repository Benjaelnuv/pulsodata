"""Validador de calidad en 5 dimensiones y cuarentena. Ninguna fila se pierde en silencio.

Invariante de conciliación (por tabla y por lote):  bronze == silver + cuarentena
Prioridad de reglas: completitud > validez > consistencia > oportunidad > unicidad.
Cada fila cae en exactamente un destino: silver o cuarentena.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from app.core.config import CANALES
from app.core.money import MontoInvalido, dinero
from app.core.rut import RutInvalido, normalizar_rut
from app.core.timezone import TimestampInvalido, fecha_local, parsear_timestamp

_ENTERO_POSITIVO = re.compile(r"^\d+$")


@dataclass(frozen=True)
class Rechazo:
    tabla: str
    clave: str
    bronze_row_id: int
    dimension: str
    regla: str
    motivo: str
    payload: dict


@dataclass
class Resultado:
    validos: list[dict]
    rechazos: list[Rechazo]


def _vacio(valor: str | None) -> bool:
    return valor is None or valor.strip() == ""


def _rechazo(fila: dict, tabla: str, clave: str, dimension: str, regla: str, motivo: str) -> Rechazo:
    return Rechazo(
        tabla,
        clave,
        int(fila["bronze_row_id"]),
        dimension,
        regla,
        motivo,
        {
            k: v
            for k, v in fila.items()
            if k not in ("batch_id", "source_file", "file_sha256", "ingested_at_utc")
        },
    )


def validar_clientes(filas: list[dict]) -> Resultado:
    validos, rechazos = [], []
    vistos: dict[str, int] = {}
    for fila in sorted(filas, key=lambda f: int(f["bronze_row_id"])):
        cid = (fila.get("cliente_id") or "").strip()
        obligatorios = [("cliente_id", cid), ("rut", fila.get("rut")), ("nombre", fila.get("nombre"))]
        faltan = [n for n, v in obligatorios if _vacio(v)]
        if faltan:
            rechazos.append(
                _rechazo(
                    fila,
                    "clientes",
                    cid or "?",
                    "completitud",
                    "campo_obligatorio_nulo",
                    f"Campo obligatorio vacío: {faltan[0]}",
                )
            )
            continue
        try:
            rut = normalizar_rut(fila["rut"])
        except RutInvalido as e:
            rechazos.append(_rechazo(fila, "clientes", cid, "validez", "rut_invalido", str(e)))
            continue
        if cid in vistos:
            rechazos.append(
                _rechazo(
                    fila, "clientes", cid, "unicidad", "clave_duplicada", "cliente_id repetido en el maestro"
                )
            )
            continue
        vistos[cid] = int(fila["bronze_row_id"])
        validos.append(
            {
                "cliente_id": cid,
                "rut": rut,
                "nombre": fila["nombre"].strip(),
                "region": (fila.get("region") or "").strip(),
                "fecha_alta": date.fromisoformat(fila["fecha_alta"]),
                "bronze_row_id": int(fila["bronze_row_id"]),
            }
        )
    return Resultado(validos, rechazos)


def validar_productos(filas: list[dict]) -> Resultado:
    validos, rechazos = [], []
    vistos: set[str] = set()
    for fila in sorted(filas, key=lambda f: int(f["bronze_row_id"])):
        sku = (fila.get("sku") or "").strip()
        if _vacio(sku) or _vacio(fila.get("nombre")):
            rechazos.append(
                _rechazo(
                    fila,
                    "productos",
                    sku or "?",
                    "completitud",
                    "campo_obligatorio_nulo",
                    "SKU o nombre vacío",
                )
            )
            continue
        try:
            precio = dinero(fila["precio_lista"])
        except MontoInvalido as e:
            rechazos.append(_rechazo(fila, "productos", sku, "validez", "monto_invalido", str(e)))
            continue
        if precio <= 0:
            rechazos.append(
                _rechazo(
                    fila,
                    "productos",
                    sku,
                    "validez",
                    "monto_no_positivo",
                    "precio de lista debe ser mayor a cero",
                )
            )
            continue
        if sku in vistos:
            rechazos.append(
                _rechazo(fila, "productos", sku, "unicidad", "clave_duplicada", "SKU repetido en el maestro")
            )
            continue
        vistos.add(sku)
        validos.append(
            {
                "sku": sku,
                "nombre": fila["nombre"].strip(),
                "categoria": (fila.get("categoria") or "").strip(),
                "precio_lista": precio,
                "bronze_row_id": int(fila["bronze_row_id"]),
            }
        )
    return Resultado(validos, rechazos)


def _chequear_transaccion(fila: dict, clientes: set[str], skus: set[str], corte: date) -> tuple | dict:
    """Devuelve (dimension, regla, motivo) si falla; o un dict tipado si la fila es válida."""
    obligatorios = ["tx_id", "cliente_id", "sku", "canal", "fecha_tx"]
    for campo in obligatorios:
        if _vacio(fila.get(campo)):
            return ("completitud", "campo_obligatorio_nulo", f"Campo obligatorio vacío: {campo}")
    try:
        rut = normalizar_rut(fila.get("rut"))
    except RutInvalido as e:
        return ("validez", "rut_invalido", str(e))
    canal = fila["canal"].strip()
    if canal not in CANALES:
        return ("validez", "canal_no_permitido", f"Canal no permitido: {canal}")
    try:
        ts = parsear_timestamp(fila["fecha_tx"])
    except TimestampInvalido as e:
        return ("validez", "timestamp_invalido", str(e))
    cantidad_txt = fila.get("cantidad", "").strip()
    if not _ENTERO_POSITIVO.match(cantidad_txt) or int(cantidad_txt) <= 0:
        return ("validez", "cantidad_no_positiva", f"Cantidad no positiva: {cantidad_txt!r}")
    try:
        precio = dinero(fila["precio_unitario"])
        total = dinero(fila["total"])
    except MontoInvalido as e:
        return ("validez", "monto_invalido", str(e))
    if precio <= 0 or total <= 0:
        return ("validez", "monto_no_positivo", f"Monto no positivo (total={total}, precio={precio})")
    cliente = fila["cliente_id"].strip()
    if cliente not in clientes:
        return ("consistencia", "cliente_inexistente", f"Cliente {cliente} no existe en el maestro válido")
    sku = fila["sku"].strip()
    if sku not in skus:
        return ("consistencia", "sku_inexistente", f"SKU {sku} no existe en el maestro de productos")
    cantidad = int(cantidad_txt)
    if total != (Decimal(cantidad) * precio).quantize(Decimal("0.01")):
        return (
            "consistencia",
            "total_inconsistente",
            f"total {total} != cantidad {cantidad} x precio {precio}",
        )
    if fecha_local(ts) > corte:
        return (
            "oportunidad",
            "fecha_futura",
            f"Fecha {fecha_local(ts).isoformat()} posterior al corte {corte.isoformat()}",
        )
    return {
        "tx_id": fila["tx_id"].strip(),
        "cliente_id": cliente,
        "rut": rut,
        "sku": sku,
        "canal": canal,
        "ts": ts,
        "fecha_local": fecha_local(ts),
        "cantidad": cantidad,
        "precio_unitario": precio,
        "total": total,
        "bronze_row_id": int(fila["bronze_row_id"]),
    }


def validar_transacciones(
    filas: list[dict], clientes_validos: set[str], skus_validos: set[str], corte: date
) -> Resultado:
    validos: list[dict] = []
    rechazos: list[Rechazo] = []
    for fila in sorted(filas, key=lambda f: int(f["bronze_row_id"])):
        tx = (fila.get("tx_id") or "").strip() or "?"
        resultado = _chequear_transaccion(fila, clientes_validos, skus_validos, corte)
        if isinstance(resultado, tuple):
            dimension, regla, motivo = resultado
            rechazos.append(_rechazo(fila, "transacciones", tx, dimension, regla, motivo))
        else:
            validos.append(resultado)

    # Unicidad sobre las filas que ya pasaron las demás reglas: se conserva la versión más reciente.
    por_tx: dict[str, list[dict]] = {}
    for tx in validos:
        por_tx.setdefault(tx["tx_id"], []).append(tx)
    por_fila = {int(f["bronze_row_id"]): f for f in filas}
    canonicas: list[dict] = []
    for tx_id, grupo in por_tx.items():
        grupo.sort(key=lambda t: (-t["ts"].timestamp(), t["bronze_row_id"]))
        canonicas.append(grupo[0])
        for excedente in grupo[1:]:
            rechazos.append(
                _rechazo(
                    por_fila[excedente["bronze_row_id"]],
                    "transacciones",
                    tx_id,
                    "unicidad",
                    "tx_id_duplicado",
                    "tx_id repetido: se conserva la versión más reciente",
                )
            )
    canonicas.sort(key=lambda t: t["bronze_row_id"])
    return Resultado(canonicas, rechazos)


def payload_json(rechazo: Rechazo) -> str:
    return json.dumps(rechazo.payload, ensure_ascii=False, sort_keys=True)
