"""Generador determinista de operación omnicanal chilena (Retail + E-commerce + Billetera Digital).

Uso:
    python scripts/generar_datos.py                      # fecha de corte fija (reproducible)
    python scripts/generar_datos.py --fecha-corte 2025-12-31
    python scripts/generar_datos.py --hoy                # fecha de corte = hoy en America/Santiago

Produce en data/raw/ (o PULSODATA_RAW):
    clientes.csv, productos.csv, transacciones.csv   -> datos crudos, sin ninguna columna de control
    manifiesto_control.json                          -> anomalías inyectadas, SOLO para verificación externa
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

from app.core.config import (  # noqa: E402
    FECHA_CORTE_DEFECTO,
    SEMILLA,
    ZONA_NEGOCIO,
    ruta_datos_crudos,
)
from app.core.rut import calcular_dv  # noqa: E402

N_CLIENTES = 3000
N_PRODUCTOS = 150
TX_NORMALES_OBJETIVO = 30_000
TASA_ANOMALIAS = 0.04
CANALES = ("tienda_fisica", "ecommerce", "billetera_digital")
PREFERENCIA_CANAL = (0.45, 0.35, 0.20)
DESCUENTO_CANAL = {"tienda_fisica": 1.0, "ecommerce": 0.95, "billetera_digital": 0.97}
ESTACIONALIDAD = {
    1: 0.90,
    2: 0.90,
    3: 1.00,
    4: 1.00,
    5: 1.00,
    6: 0.85,
    7: 0.95,
    8: 1.00,
    9: 1.05,
    10: 1.05,
    11: 1.10,
    12: 1.25,
}
# Picos y caídas marcados a propósito (fecha, canal, multiplicador o None para caída)
EVENTOS = (
    (date(2025, 3, 15), "ecommerce", 3.0),
    (date(2025, 7, 10), "tienda_fisica", 0.08),
    (date(2025, 11, 28), "billetera_digital", 2.5),
)
NOMBRES = [
    "Ana",
    "Pedro",
    "Rosa",
    "Javier",
    "Camila",
    "Matías",
    "Valentina",
    "Felipe",
    "Daniela",
    "Sebastián",
    "Francisca",
    "Diego",
    "Constanza",
    "Ignacio",
    "Paula",
    "Andrés",
    "Catalina",
    "Tomás",
    "Isidora",
    "Benjamín",
]
APELLIDOS = [
    "Soto",
    "Muñoz",
    "Rojas",
    "Díaz",
    "Pérez",
    "González",
    "Araya",
    "Tapia",
    "Silva",
    "Mella",
    "Vega",
    "Núñez",
    "Castro",
    "Fuentes",
    "Herrera",
    "Contreras",
]
REGIONES = [
    "Metropolitana",
    "Valparaíso",
    "Biobío",
    "Los Lagos",
    "Antofagasta",
    "Maule",
    "Araucanía",
    "Ñuble",
]
CATEGORIAS = ["Despensa", "Bebidas", "Hogar", "Electrónica", "Cuidado personal"]
TIPOS_FORMATO = ("offset_local", "utc_z", "utc_offset")


def _formatear_ts(dt: datetime, formato: str) -> str:
    if formato == "offset_local":
        return dt.astimezone(ZONA_NEGOCIO).isoformat(timespec="seconds")
    utc = dt.astimezone(UTC)
    if formato == "utc_z":
        return utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    return utc.isoformat(timespec="seconds")


def _rut_formateado(rnd: random.Random, cuerpo: int) -> str:
    dv = calcular_dv(str(cuerpo))
    texto = f"{cuerpo:,}".replace(",", ".") if rnd.random() < 0.6 else str(cuerpo)
    return f"{texto}-{dv}"


def _generar_maestros(rnd: random.Random) -> tuple[list[dict], list[dict]]:
    productos = []
    for i in range(1, N_PRODUCTOS + 1):
        productos.append(
            {
                "sku": f"SKU-{i:04d}",
                "nombre": f"Producto {i:03d}",
                "categoria": rnd.choice(CATEGORIAS),
                "precio_lista": str(rnd.randint(990, 62_000)),
            }
        )
    clientes = []
    cuerpos = rnd.sample(range(5_000_000, 25_000_000), N_CLIENTES)
    for i, cuerpo in enumerate(cuerpos, start=1):
        alta = date(2024, 6, 1) + timedelta(days=rnd.randint(0, 560))
        clientes.append(
            {
                "cliente_id": f"C{i:06d}",
                "rut": _rut_formateado(rnd, cuerpo),
                "nombre": f"{rnd.choice(NOMBRES)} {rnd.choice(APELLIDOS)}",
                "region": rnd.choice(REGIONES),
                "fecha_alta": alta.isoformat(),
            }
        )
    return clientes, productos


def _canales_cliente(rnd: random.Random) -> list[str]:
    principal = rnd.choices(CANALES, weights=PREFERENCIA_CANAL)[0]
    canales = [principal]
    if rnd.random() < 0.4:  # cliente omnicanal: usa 2 o 3 canales
        extra = [c for c in CANALES if c != principal]
        canales += rnd.sample(extra, rnd.choice([1, 2]))
    return canales


def _dias_periodo(fecha_corte: date) -> list[date]:
    inicio = fecha_corte - timedelta(days=364)
    return [inicio + timedelta(days=i) for i in range(365)]


def _generar_transacciones(
    rnd: random.Random, clientes: list[dict], productos: list[dict], fecha_corte: date
) -> list[dict]:
    dias = _dias_periodo(fecha_corte)
    pesos_dia = []
    for d in dias:
        peso_fin_semana = 1.2 if d.weekday() == 5 else 1.1 if d.weekday() == 6 else 1.0
        pesos_dia.append(ESTACIONALIDAD[d.month] * peso_fin_semana)
    escala = TX_NORMALES_OBJETIVO / sum(pesos_dia)

    canales_de = {c["cliente_id"]: _canales_cliente(rnd) for c in clientes}
    # Cola Pareto acotada: clientes recurrentes sin que uno solo concentre miles de compras al año
    pesos_cliente = [min(rnd.paretovariate(1.3), 12.0) for _ in clientes]
    pesos_producto = [rnd.uniform(0.2, 3.0) for _ in productos]
    precios = {p["sku"]: int(p["precio_lista"]) for p in productos}
    rut_de = {c["cliente_id"]: c["rut"] for c in clientes}

    filas: list[dict] = []
    contador = 0
    for dia, peso in zip(dias, pesos_dia, strict=True):
        mu = peso * escala
        n_dia = max(1, round(rnd.gauss(mu, mu**0.5)))
        inicio_dia = len(filas)
        for _ in range(n_dia):
            cliente = rnd.choices(clientes, weights=pesos_cliente)[0]
            canal = rnd.choice(canales_de[cliente["cliente_id"]])
            filas.append(_fila(rnd, dia, canal, cliente, productos, pesos_producto, precios, rut_de))
            contador += 1
        # Pico marcado: multiplica por `factor` las ventas del canal ese día (solo si factor > 1)
        evento = next((e for e in EVENTOS if e[0] == dia), None)
        if evento and evento[2] > 1:
            base_canal = sum(1 for f in filas[inicio_dia:] if f["canal"] == evento[1])
            for _ in range(round(base_canal * (evento[2] - 1))):
                cliente = rnd.choices(clientes, weights=pesos_cliente)[0]
                filas.append(_fila(rnd, dia, evento[1], cliente, productos, pesos_producto, precios, rut_de))
    # Caída marcada: se pierde la mayor parte de las ventas del canal ese día
    for dia, canal, factor in EVENTOS:
        if factor < 1 and dia in dias:
            filas = [
                f
                for f in filas
                if not (f["_dia"] == dia and f["canal"] == canal and rnd.random() < 1 - factor)
            ]
    for i, f in enumerate(filas, start=1):
        f["tx_id"] = f"TX{i:08d}"
    return filas


def _fila(rnd, dia, canal, cliente, productos, pesos_producto, precios, rut_de) -> dict:
    producto = rnd.choices(productos, weights=pesos_producto)[0]
    cantidad = rnd.choices([1, 2, 3], weights=[0.7, 0.2, 0.1])[0]
    precio = round(precios[producto["sku"]] * DESCUENTO_CANAL[canal])
    segundos = rnd.randint(8 * 3600, 22 * 3600 - 1)
    local = datetime(dia.year, dia.month, dia.day, tzinfo=ZONA_NEGOCIO) + timedelta(seconds=segundos)
    return {
        "_dia": dia,
        "_dt": local,
        "_formato": rnd.choices(TIPOS_FORMATO, weights=[0.6, 0.2, 0.2])[0],
        "cliente_id": cliente["cliente_id"],
        "rut": rut_de[cliente["cliente_id"]],
        "sku": producto["sku"],
        "canal": canal,
        "cantidad": str(cantidad),
        "precio_unitario": str(precio),
        "total": str(cantidad * precio),
    }


def _inyectar_anomalias(
    rnd: random.Random, filas: list[dict], productos: list[dict], fecha_corte: date
) -> dict[str, list[dict]]:
    """Muta o duplica filas normales. Cada anomalía toca una sola regla, para que el validador la clasifique."""
    n = len(filas)
    objetivo = int(n * TASA_ANOMALIAS)
    cuota = {
        "duplicado_exacto": objetivo // 10,
        "duplicado_timestamp": objetivo // 10,
        "rut_invalido": objetivo // 6,
        "monto_no_positivo": objetivo // 12,
        "total_inconsistente": objetivo // 12,
        "campo_obligatorio_nulo": objetivo // 6,
        "fecha_futura": objetivo // 6,
        "sku_inexistente": objetivo // 6,
    }
    indices = list(range(n))
    rnd.shuffle(indices)
    manifiesto: dict[str, list[dict]] = {k: [] for k in cuota}
    cursor = 0

    def tomar() -> int:
        nonlocal cursor
        idx = indices[cursor]
        cursor += 1
        return idx

    originales_dup = []
    for tipo in ("duplicado_exacto", "duplicado_timestamp"):
        for _ in range(cuota[tipo]):
            originales_dup.append((tipo, tomar()))
    for tipo, idx in originales_dup:
        base = dict(filas[idx])
        copia = {k: v for k, v in base.items()}
        if tipo == "duplicado_timestamp":
            copia["_dt"] = base["_dt"] - timedelta(
                minutes=5
            )  # más antigua: la canónica sigue siendo la original
        copia["_formato"] = base["_formato"]
        filas.append(copia)
        manifiesto[tipo].append(
            {
                "regla": "tx_id_duplicado",
                "dimension": "unicidad",
                "idx": len(filas) - 1,
                "original_tx_id": base["tx_id"],
            }
        )

    for _ in range(cuota["rut_invalido"]):
        idx = tomar()
        r = rnd.random()
        rut = filas[idx]["rut"]
        cuerpo, dv = rut.replace(".", "").split("-")
        if r < 0.5:
            otro = rnd.choice([d for d in "0123456789K" if d != dv])
            filas[idx]["rut"] = f"{cuerpo}-{otro}"
        elif r < 0.8:
            filas[idx]["rut"] = f"{cuerpo[:3]}/{cuerpo[3:]}#{dv}"
        else:
            filas[idx]["rut"] = ""
        manifiesto["rut_invalido"].append({"regla": "rut_invalido", "dimension": "validez", "idx": idx})

    for _ in range(cuota["monto_no_positivo"]):
        idx = tomar()
        filas[idx]["total"] = str(rnd.choice([0, -int(filas[idx]["total"])]))
        manifiesto["monto_no_positivo"].append(
            {"regla": "monto_no_positivo", "dimension": "validez", "idx": idx}
        )

    for _ in range(cuota["total_inconsistente"]):
        idx = tomar()
        filas[idx]["total"] = str(int(filas[idx]["total"]) + rnd.choice([100, 250, 990]))
        manifiesto["total_inconsistente"].append(
            {"regla": "total_inconsistente", "dimension": "consistencia", "idx": idx}
        )

    for _ in range(cuota["campo_obligatorio_nulo"]):
        idx = tomar()
        campo = rnd.choice(["cliente_id", "sku", "canal", "fecha"])
        if campo == "fecha":
            filas[idx]["_dt"] = None
        else:
            filas[idx][campo] = ""
        manifiesto["campo_obligatorio_nulo"].append(
            {"regla": "campo_obligatorio_nulo", "dimension": "completitud", "idx": idx, "campo": campo}
        )

    for _ in range(cuota["fecha_futura"]):
        idx = tomar()
        dias = rnd.randint(1, 30)
        filas[idx]["_dt"] = datetime(
            fecha_corte.year, fecha_corte.month, fecha_corte.day, 10, tzinfo=ZONA_NEGOCIO
        ) + timedelta(days=dias)
        manifiesto["fecha_futura"].append({"regla": "fecha_futura", "dimension": "oportunidad", "idx": idx})

    for _ in range(cuota["sku_inexistente"]):
        idx = tomar()
        filas[idx]["sku"] = f"SKU-{rnd.randint(9000, 9999)}"
        manifiesto["sku_inexistente"].append(
            {"regla": "sku_inexistente", "dimension": "consistencia", "idx": idx}
        )
    return manifiesto


def _escribir(ruta: Path, columnas: list[str], filas: list[dict]) -> None:
    with ruta.open("w", newline="", encoding="utf-8") as fh:
        escritor = csv.DictWriter(fh, fieldnames=columnas)
        escritor.writeheader()
        for f in filas:
            escritor.writerow({c: f.get(c, "") for c in columnas})


def generar(fecha_corte: date, salida: Path, semilla: int = SEMILLA) -> dict:
    rnd = random.Random(semilla)
    clientes, productos = _generar_maestros(rnd)
    filas = _generar_transacciones(rnd, clientes, productos, fecha_corte)
    n_normales = len(filas)  # noqa: F841 (referencia para el manifiesto)
    manifiesto_raw = _inyectar_anomalias(rnd, filas, productos, fecha_corte)

    # Serializa el timestamp de cada fila (formato mixto) y calcula el número de fila en el CSV
    salida.mkdir(parents=True, exist_ok=True)
    for f in filas:
        if f.get("_dt") is None:
            f["fecha_tx"] = ""
        else:
            f["fecha_tx"] = _formatear_ts(f["_dt"], f.get("_formato", "offset_local"))
    columnas_tx = [
        "tx_id",
        "cliente_id",
        "rut",
        "sku",
        "canal",
        "fecha_tx",
        "cantidad",
        "precio_unitario",
        "total",
    ]
    _escribir(salida / "transacciones.csv", columnas_tx, filas)
    _escribir(salida / "clientes.csv", ["cliente_id", "rut", "nombre", "region", "fecha_alta"], clientes)
    _escribir(salida / "productos.csv", ["sku", "nombre", "categoria", "precio_lista"], productos)

    # Manifiesto: números de fila 1-based tal como los leerá Bronze (bronze_row_id)
    anomalias = {}
    for tipo, items in manifiesto_raw.items():
        entradas = []
        for it in items:
            fila = filas[it["idx"]]
            entrada = {
                "fila_csv": it["idx"] + 1,
                "tx_id": fila["tx_id"],
                "regla": it["regla"],
                "dimension": it["dimension"],
            }
            if "original_tx_id" in it:
                entrada["tx_id_original"] = it["original_tx_id"]
            entradas.append(entrada)
        anomalias[tipo] = entradas
    manifiesto = {
        "fecha_corte": fecha_corte.isoformat(),
        "zona_horaria": "America/Santiago",
        "semilla": semilla,
        "tabla": "transacciones.csv",
        "total_filas": len(filas),
        "filas_normales_antes_de_anomalias": n_normales,
        "tasa_anomalias_pct": round(100 * sum(len(v) for v in anomalias.values()) / len(filas), 2),
        "anomalias": anomalias,
        "nota": "Archivo de control para verificación externa. No forma parte del dato crudo.",
    }
    (salida / "manifiesto_control.json").write_text(
        json.dumps(manifiesto, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return manifiesto


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Genera datos omnicanal reproducibles para PulsoData")
    grupo = parser.add_mutually_exclusive_group()
    grupo.add_argument("--fecha-corte", type=date.fromisoformat, help="Fecha de corte YYYY-MM-DD")
    grupo.add_argument("--hoy", action="store_true", help="Usar la fecha actual en America/Santiago")
    parser.add_argument(
        "--salida", type=Path, default=None, help="Directorio de salida (por defecto data/raw)"
    )
    args = parser.parse_args(argv)
    if args.hoy:
        corte = datetime.now(ZONA_NEGOCIO).date()
    else:
        corte = args.fecha_corte or FECHA_CORTE_DEFECTO
    salida = args.salida or ruta_datos_crudos()
    manifiesto = generar(corte, salida)
    print(
        f"Datos generados en {salida}: {manifiesto['total_filas']} transacciones, "
        f"{manifiesto['tasa_anomalias_pct']}% anomalías inyectadas, fecha de corte {corte.isoformat()}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
