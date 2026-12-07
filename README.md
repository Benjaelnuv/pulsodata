# PulsoData

![Estado](https://img.shields.io/badge/Estado-WIP%20%7C%20En%20desarrollo-D97706?style=for-the-badge)

> [!WARNING]
> **Proyecto en desarrollo (Work in Progress — WIP):** prototipo experimental en construcción activa, aún no apto para uso en producción. Algunas funcionalidades, migraciones y flujos de sincronización están sujetos a cambios o refactorización.

Plataforma de **ingeniería de datos, calidad de datos y customer analytics omnicanal** para una operación
chilena de retail, e-commerce y billetera digital. Procesa transacciones con arquitectura **Medallion**
(Bronze → Silver → Gold), valida la calidad en cinco dimensiones con cuarentena y conciliación exacta,
y publica métricas de negocio vía API y un panel web.

[![CI](https://github.com/Benjaelnuv/pulsodata/actions/workflows/ci.yml/badge.svg)](https://github.com/Benjaelnuv/pulsodata/actions/workflows/ci.yml)

Stack: **Python 3.11**, **DuckDB**, **FastAPI**, **Uvicorn**, **Jinja2**, **Chart.js** (CDN, sin build de Node).

---

## 1. Arquitectura

```mermaid
flowchart LR
    subgraph Fuentes["Fuentes (CSV)"]
        C[clientes.csv]
        P[productos.csv]
        T[transacciones.csv]
    end
    subgraph Pipeline["Pipeline medallion (DuckDB)"]
        B[(Bronze<br/>crudo, idempotente<br/>por SHA-256)]
        Q{{Calidad<br/>5 dimensiones}}
        S[(Silver<br/>tipado, normalizado)]
        X[(Cuarentena<br/>silver_quarantine)]
        G[(Gold<br/>KPIs, RFM, cohortes,<br/>omnicanal, alertas)]
    end
    subgraph Servicio["Servicio"]
        API[FastAPI<br/>/api/*]
        UI[Panel web<br/>Chart.js]
        CSV[Reporte CSV]
    end
    C & P & T --> B --> Q
    Q -- "válidas" --> S --> G
    Q -- "inválidas o duplicadas" --> X
    G --> API --> UI
    API --> CSV
```

**Flujo de datos:** cada lote se ingiere sin modificar (Bronze), se valida fila por fila (Calidad), las filas
válidas y tipadas pasan a Silver, las rechazadas a cuarentena con su motivo, y Gold calcula las métricas con SQL
puro sobre Silver. El pipeline nunca se cae por datos sucios: las filas malas se aíslan y se cuentan.

## 2. Calidad de datos

| Dimensión | Qué verifica | Ejemplos de reglas |
|---|---|---|
| **Completitud** | Campos obligatorios no nulos | `campo_obligatorio_nulo` |
| **Unicidad** | Una sola versión por `tx_id` | `tx_id_duplicado` (se conserva la más reciente) |
| **Consistencia** | Referencias y aritmética | `sku_inexistente`, `cliente_inexistente`, `total_inconsistente` (`total == cantidad × precio`) |
| **Validez** | Formato y rangos | `rut_invalido` (módulo 11, incluido K), `monto_no_positivo`, `canal_no_permitido`, `timestamp_invalido` |
| **Oportunidad** | Ninguna fecha posterior al corte | `fecha_futura` |

**Invariante de conciliación** (se verifica por tabla y por lote; si no se cumple, el pipeline falla):

```
filas_bronze  ==  filas_silver  +  filas_cuarentena
```

Cada fila termina en exactamente un destino. La prioridad de reglas es completitud > validez > consistencia >
oportunidad > unicidad, así que cada fila tiene una única razón de rechazo.

## 3. Métricas de negocio

- **KPIs diarios por canal:** ingresos, transacciones, ticket promedio y clientes únicos (en `America/Santiago`).
- **RFM:** recencia respecto a la fecha de corte, frecuencia y monto; scores de quintil 1–5 y segmentos
  `Campeones`, `Leales`, `En riesgo`, `Perdidos` y `Nuevos`.
- **Cohortes de retención:** mes de primera compra, retención y churn por mes relativo (0 a 11).
- **Omnicanalidad:** clientes según canales usados (1, 2 o 3), con ticket y *lift* frente a monocanal.
- **Alertas de anomalías:** z-score del ingreso diario contra los 30 días anteriores, por canal (días sin venta
  cuentan como 0). Se dispara con |z| ≥ 2; severidad `alta` si |z| ≥ 3.

## 4. Puesta en marcha (2 comandos)

```bash
python -m venv .venv && .venv/bin/pip install -r requirements.txt        # Windows: .venv\Scripts\pip
.venv/bin/python scripts/generar_datos.py && .venv/bin/python -m app.pipeline.runner
```

Después, levanta la API y abre el panel:

```bash
.venv/bin/uvicorn app.api.main:app --port 8000     # panel: http://127.0.0.1:8000/
```

Cero dependencias externas: no necesitas Docker ni servicios. El archivo DuckDB se crea en `data/pulsodata.duckdb`.

## 5. Ejemplos de salida (ejecución real)

Lote `lote-92c64c0625134a96`, fecha de corte 2025-12-31:

```json
{
  "conciliacion": {
    "clientes":      {"bronze": 3000,  "silver": 3000,  "cuarentena": 0},
    "productos":     {"bronze": 150,   "silver": 150,   "cuarentena": 0},
    "transacciones": {"bronze": 30318, "silver": 29078, "cuarentena": 1240}
  },
  "calidad": {"total_filas": 33468, "filas_validas": 32228, "filas_cuarentena": 1240, "score_global_pct": 96.29}
}
```

`GET /api/resumen`:

```json
{
  "ingresos": "1271047386.00",
  "transacciones": 29078,
  "ticket_promedio": "43711.65",
  "clientes_unicos": 2984,
  "por_canal": [
    {"canal": "billetera_digital", "ingresos": "308688222.00", "transacciones": 7126},
    {"canal": "ecommerce",         "ingresos": "426617443.00", "transacciones": 10106},
    {"canal": "tienda_fisica",     "ingresos": "535741721.00", "transacciones": 11846}
  ]
}
```

`GET /api/alertas` (los tres eventos marcados en el generador):

| Fecha | Canal | Dirección | z | Severidad |
|---|---|---|---|---|
| 2025-03-15 | ecommerce | pico | 11,60 | alta |
| 2025-07-10 | tienda_fisica | caída | −3,70 | alta |
| 2025-11-28 | billetera_digital | pico | 5,18 | alta |

Se generan 61 alertas en total (12 de severidad alta). Parte del resto es variabilidad estacional normal:
un umbral |z| ≥ 2 marca algo más de lo que un analista querría revisar, y es un parámetro explícito.

`GET /api/clientes/rfm` (distribución): Campeones 682 · Leales 839 · En riesgo 269 · Perdidos 1.184 · Nuevos 10.

`GET /api/calidad` (score por dimensión): completitud 99,40 % · consistencia 99,10 % · oportunidad 99,40 % ·
unicidad 99,28 % · validez 99,10 %.

## 6. Endpoints

| Método | Ruta | Descripción |
|---|---|---|
| GET | `/health` | Estado de la base y último lote |
| GET | `/api/resumen?desde=&hasta=&canal=` | KPIs, por canal y serie diaria |
| GET | `/api/calidad` | Score global, dimensiones y reglas |
| GET | `/api/calidad/cuarentena?limit=&offset=&dimension=` | Filas en cuarentena (paginado) |
| GET | `/api/clientes/rfm?segmento=&limit=` | Segmentos RFM y clientes |
| GET | `/api/clientes/cohortes` | Retención por cohorte |
| GET | `/api/clientes/omnicanal` | Clientes por número de canales |
| GET | `/api/alertas?canal=` | Anomalías del ingreso diario |
| POST | `/api/pipeline/ejecutar` | Ejecuta el pipeline (idempotente; 409 si ya hay una ejecución) |
| GET | `/api/exportes/reporte.csv?desde=&hasta=&canal=` | CSV con neutralización de fórmulas |
| GET | `/` | Panel web |

**Contratos de la API:**
- Montos monetarios: texto con dos decimales, p. ej. `"154990.00"`. Nunca `float`.
- Porcentajes, z-scores y conteos: números.
- Parámetros inválidos: `422` con el detalle del campo.
- CSV: los textos que empiezan con `=`, `+`, `-`, `@`, tabulación o retorno se prefijan con `'` (anti *CSV Formula Injection*); los montos negativos no se alteran.

## 7. Decisiones técnicas

- **Dinero exacto:** `Decimal` con `ROUND_HALF_UP` en Python y `DECIMAL(14,2)` en DuckDB. Los tickets y las
  tasas se calculan con aritmética entera sobre centavos: DuckDB resuelve `DECIMAL / INT` como `DOUBLE`, y eso
  perdía un centavo en el ticket del 2025-01 (`41.858,475`). La prueba de validación cruzada lo detectó.
- **Zona horaria:** todo timestamp se convierte a `America/Santiago` con `zoneinfo`. Acepta `Z`, offsets y
  hora local naive. Los días de corte se calculan en hora local, con el cambio de horario de verano e invierno.
- **Idempotencia:** el lote se identifica por el SHA-256 de sus archivos. Volver a ingerir el mismo lote no
  escribe nada, y reprocesarlo produce conteos y totales idénticos.
- **Concurrencia:** DuckDB permite un escritor por archivo. Un `RLock` serializa el acceso dentro del proceso,
  y `POST /api/pipeline/ejecutar` rechaza una segunda ejecución con `409`.
- **Gold en SQL puro:** las métricas son consultas DuckDB sobre Silver; no hay lógica de negocio en Python.

## 8. Pruebas

```bash
.venv/bin/pytest -q          # 124 pruebas
.venv/bin/ruff check app scripts tests
```

| Archivo | Qué prueba |
|---|---|
| `test_rut_tz.py` | RUT (incluido K), normalización, zona horaria en verano e invierno, dinero exacto |
| `test_pipeline_quality.py` | Conciliación bronze = silver + cuarentena, idempotencia, cada anomalía del manifiesto en su dimensión y regla, cero falsos positivos |
| `test_gold_math.py` | Recalculo independiente en Python (Decimal y estadística) de KPIs, RFM, cohortes, omnicanalidad, z-scores y calidad |
| `test_api_contracts.py` | Formato monetario, validación de parámetros, paginación, CSV y lock del pipeline |
| `test_smoke_http.py` | Todos los endpoints, panel HTML, pipeline por API y servidor uvicorn real |

El manifiesto de control (`data/raw/manifiesto_control.json`) se genera junto con los datos y **nunca** entra al
dato crudo: solo sirve para verificar que el pipeline encuentra exactamente lo que se inyectó.

## 9. Datos

El generador (`scripts/generar_datos.py`) es **determinista**: semilla 42 y fecha de corte fija (2025-12-31)
salvo que se indique otra con `--fecha-corte` o `--hoy`. Genera 12 meses de operación omnicanal con:

- 3.000 clientes con RUT válido (incluidos terminados en K), 150 productos y 3 canales.
- ~30.000 transacciones con estacionalidad mensual, clientes omnicanal y picos/caídas marcados a propósito.
- ~4 % de anomalías inyectadas en las 6 familias de error (duplicados exactos y con otro timestamp, RUT inválido,
  montos no positivos, inconsistencias aritméticas, campos nulos, fechas futuras y SKU inexistentes).
- Mezcla de formatos de timestamp (`Z`, `+00:00` y `-03:00` / `-04:00` según la fecha).

Los datos son **sintéticos**: no representan a clientes reales.

## 10. Límites conocidos

- **Un proceso por base DuckDB:** DuckDB admite un solo escritor por archivo. La API y el pipeline comparten
  conexión dentro del mismo proceso; ejecutar el pipeline desde otro proceso mientras la API está activa fallará.
- **Sin autenticación:** la API y el panel no tienen control de acceso. Pensado para uso local o demostración.
- **Alertas:** el z-score sobre ingresos diarios genera falsos positivos por estacionalidad; el umbral es configurable.
- **Un lote activo:** Silver y Gold reflejan el último lote procesado. El historial de calidad sí se conserva por lote.
- **Validación visual:** el panel se verificó con Chromium headless (sin errores de consola ni de red, KPIs y
  filtros comprobados). No se probó en navegadores móviles.

## 11. Estructura del repositorio

```
app/core/        configuración, conexión DuckDB, RUT, zona horaria, dinero
app/pipeline/    bronze.py · quality.py · silver.py · gold.py · runner.py
app/api/         main.py · routes.py · schemas.py · templates/index.html
scripts/         generar_datos.py
tests/           suite pytest (124 pruebas)
.github/workflows/ci.yml   CI: genera datos, corre el pipeline, ruff y pytest
```

## Licencia

MIT. Ver [LICENSE](LICENSE). Proyecto de **Benjamín Bustos**.
