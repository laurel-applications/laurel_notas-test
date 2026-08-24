import os
import re
from datetime import date, datetime
from typing import Any, Optional

import pymysql
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from dotenv import load_dotenv

load_dotenv()

app = FastAPI(
    title="Reporte Finanzas",
    description="Endpoint que consulta un reporte breve de ingresos y egresos",
    version="1.0.0",
)

DB_CONFIG = {
    "host": os.getenv("DB_HOST"),
    "database": os.getenv("DB_NAME"),
    "user": os.getenv("DB_USER"),
    "password": os.getenv("DB_PASWORD") or os.getenv("DB_PASSWORD"),
    "port": int(os.getenv("DB_PORT", "3306")),
    "charset": os.getenv("DB_CHARSET", "utf8mb4"),
    "cursorclass": pymysql.cursors.DictCursor,
}

DATE_HINTS = ("fecha", "date", "created_at", "fecha_registro", "fecha_creacion")
AMOUNT_HINTS = ("monto", "valor", "cantidad", "total", "importe", "precio", "amount")
TYPE_HINTS = ("tipo", "type", "clase", "categoria_tipo", "naturaleza")
CATEGORY_HINTS = ("categoria", "category", "rubro", "concepto", "descripcion")
ID_HINTS = ("id", "codigo", "pk")

INCOME_KEYWORDS = ("ingreso", "income", "entrada", "cobro", "venta", "recibo")
EXPENSE_KEYWORDS = ("egreso", "gasto", "expense", "salida", "pago", "compra")


class ReportResponse(BaseModel):
    database: str
    generated_at: str
    tables_analizadas: list[str]
    resumen: dict[str, Any]
    detalle_por_tabla: list[dict[str, Any]]
    por_mes: list[dict[str, Any]]
    por_categoria: list[dict[str, Any]]


def get_connection() -> pymysql.connections.Connection:
    try:
        return pymysql.connect(**DB_CONFIG)
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"No se pudo conectar a la base de datos: {exc}",
        ) from exc


def fetch_all(sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall()
    finally:
        conn.close()


def list_tables() -> list[str]:
    rows = fetch_all(
        "SELECT TABLE_NAME AS name FROM information_schema.TABLES "
        "WHERE TABLE_SCHEMA = %s AND TABLE_TYPE = 'BASE TABLE' ORDER BY TABLE_NAME",
        (DB_CONFIG["database"],),
    )
    return [r["name"] for r in rows]


def get_columns(table: str) -> list[dict[str, Any]]:
    return fetch_all(
        "SELECT COLUMN_NAME AS name, DATA_TYPE AS type "
        "FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s "
        "ORDER BY ORDINAL_POSITION",
        (DB_CONFIG["database"], table),
    )


def pick_column(columns: list[dict[str, Any]], hints: tuple[str, ...]) -> Optional[str]:
    names = [c["name"].lower() for c in columns]
    for hint in hints:
        for i, n in enumerate(names):
            if hint in n:
                return columns[i]["name"]
    return None


def infer_table_kind(table: str) -> Optional[str]:
    t = table.lower()
    for kw in INCOME_KEYWORDS:
        if kw in t:
            return "ingreso"
    for kw in EXPENSE_KEYWORDS:
        if kw in t:
            return "egreso"
    return None


def quote_ident(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


def safe_sample_date(value: Any) -> Optional[date]:
    if value is None:
        return None
    if isinstance(value, (date, datetime)):
        return value.date() if isinstance(value, datetime) else value
    if isinstance(value, str):
        for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%d/%m/%Y"):
            try:
                return datetime.strptime(value[:19], fmt).date()
            except ValueError:
                continue
    return None


def analyze_table(table: str) -> Optional[dict[str, Any]]:
    columns = get_columns(table)
    if not columns:
        return None

    date_col = pick_column(columns, DATE_HINTS)
    amount_col = pick_column(columns, AMOUNT_HINTS)
    type_col = pick_column(columns, TYPE_HINTS)
    category_col = pick_column(columns, CATEGORY_HINTS)

    if not amount_col:
        return None

    select_cols = [amount_col]
    if date_col:
        select_cols.append(date_col)
    if type_col and type_col not in select_cols:
        select_cols.append(type_col)
    if category_col and category_col not in select_cols:
        select_cols.append(category_col)

    quoted = [quote_ident(c) for c in select_cols]
    where = ""
    params: tuple = ()
    if date_col:
        where = f" WHERE {quote_ident(date_col)} IS NOT NULL"
    elif type_col:
        where = f" WHERE {quote_ident(type_col)} IS NOT NULL"

    sql = f"SELECT {', '.join(quoted)} FROM {quote_ident(table)}{where}"
    rows = fetch_all(sql, params)

    ingresos = 0.0
    egresos = 0.0
    conteo_ingresos = 0
    conteo_egresos = 0
    samples: list[dict[str, Any]] = []

    for row in rows:
        raw_amount = row.get(amount_col)
        try:
            amount = float(raw_amount) if raw_amount is not None else 0.0
        except (TypeError, ValueError):
            continue

        kind: Optional[str] = None
        if type_col and row.get(type_col) is not None:
            value = str(row.get(type_col)).lower().strip()
            if any(kw in value for kw in INCOME_KEYWORDS):
                kind = "ingreso"
            elif any(kw in value for kw in EXPENSE_KEYWORDS):
                kind = "egreso"
            elif value in ("i", "+", "1", "true", "si", "sí"):
                kind = "ingreso"
            elif value in ("e", "-", "0", "false", "no"):
                kind = "egreso"

        if kind is None:
            kind = infer_table_kind(table)

        if kind is None:
            if amount >= 0:
                kind = "ingreso"
            else:
                kind = "egreso"

        if kind == "ingreso":
            ingresos += abs(amount)
            conteo_ingresos += 1
        else:
            egresos += abs(amount)
            conteo_egresos += 1

        if len(samples) < 5:
            samples.append(
                {
                    "monto": amount,
                    "tipo": kind,
                    "fecha": str(row.get(date_col)) if date_col else None,
                    "categoria": row.get(category_col) if category_col else None,
                }
            )

    total = ingresos - egresos
    return {
        "tabla": table,
        "columnas_detectadas": {
            "monto": amount_col,
            "fecha": date_col,
            "tipo": type_col,
            "categoria": category_col,
        },
        "total_registros": len(rows),
        "ingresos": round(ingresos, 2),
        "egresos": round(egresos, 2),
        "balance": round(total, 2),
        "conteo_ingresos": conteo_ingresos,
        "conteo_egresos": conteo_egresos,
        "muestra": samples,
    }


def aggregate_by_month(tables_meta: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[str, dict[str, float]] = {}
    for meta in tables_meta:
        columns = get_columns(meta["tabla"])
        date_col = pick_column(columns, DATE_HINTS)
        amount_col = pick_column(columns, AMOUNT_HINTS)
        type_col = pick_column(columns, TYPE_HINTS)
        if not date_col or not amount_col:
            continue

        select_cols = [quote_ident(date_col), quote_ident(amount_col)]
        if type_col:
            select_cols.append(quote_ident(type_col))
        sql = f"SELECT {', '.join(select_cols)} FROM {quote_ident(meta['tabla'])}"
        rows = fetch_all(sql)
        for row in rows:
            d = safe_sample_date(row.get(date_col))
            if not d:
                continue
            key = f"{d.year:04d}-{d.month:02d}"
            try:
                amount = float(row.get(amount_col))
            except (TypeError, ValueError):
                continue

            kind = infer_table_kind(meta["tabla"])
            if kind is None and type_col and row.get(type_col) is not None:
                value = str(row.get(type_col)).lower().strip()
                if any(kw in value for kw in INCOME_KEYWORDS):
                    kind = "ingreso"
                elif any(kw in value for kw in EXPENSE_KEYWORDS):
                    kind = "egreso"

            bucket = buckets.setdefault(key, {"ingresos": 0.0, "egresos": 0.0})
            if kind == "ingreso":
                bucket["ingresos"] += abs(amount)
            elif kind == "egreso":
                bucket["egresos"] += abs(amount)
            else:
                if amount >= 0:
                    bucket["ingresos"] += amount
                else:
                    bucket["egresos"] += abs(amount)

    result = []
    for key in sorted(buckets.keys()):
        ing = round(buckets[key]["ingresos"], 2)
        egr = round(buckets[key]["egresos"], 2)
        result.append(
            {
                "periodo": key,
                "ingresos": ing,
                "egresos": egr,
                "balance": round(ing - egr, 2),
            }
        )
    return result


def aggregate_by_category(tables_meta: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[str, dict[str, float]] = {}
    for meta in tables_meta:
        columns = get_columns(meta["tabla"])
        amount_col = pick_column(columns, AMOUNT_HINTS)
        category_col = pick_column(columns, CATEGORY_HINTS)
        type_col = pick_column(columns, TYPE_HINTS)
        if not amount_col or not category_col:
            continue

        select_cols = [quote_ident(amount_col), quote_ident(category_col)]
        if type_col:
            select_cols.append(quote_ident(type_col))
        sql = f"SELECT {', '.join(select_cols)} FROM {quote_ident(meta['tabla'])}"
        rows = fetch_all(sql)
        for row in rows:
            try:
                amount = float(row.get(amount_col))
            except (TypeError, ValueError):
                continue
            cat = row.get(category_col)
            if cat is None or str(cat).strip() == "":
                continue

            kind = infer_table_kind(meta["tabla"])
            if kind is None and type_col and row.get(type_col) is not None:
                value = str(row.get(type_col)).lower().strip()
                if any(kw in value for kw in INCOME_KEYWORDS):
                    kind = "ingreso"
                elif any(kw in value for kw in EXPENSE_KEYWORDS):
                    kind = "egreso"

            bucket = buckets.setdefault(str(cat), {"ingresos": 0.0, "egresos": 0.0})
            if kind == "ingreso":
                bucket["ingresos"] += abs(amount)
            elif kind == "egreso":
                bucket["egresos"] += abs(amount)
            else:
                if amount >= 0:
                    bucket["ingresos"] += amount
                else:
                    bucket["egresos"] += abs(amount)

    result = []
    for cat in sorted(buckets.keys(), key=lambda k: -(buckets[k]["ingresos"] + buckets[k]["egresos"])):
        ing = round(buckets[cat]["ingresos"], 2)
        egr = round(buckets[cat]["egresos"], 2)
        result.append(
            {
                "categoria": cat,
                "ingresos": ing,
                "egresos": egr,
                "balance": round(ing - egr, 2),
            }
        )
    return result[:20]


@app.get("/", response_class=JSONResponse)
def root() -> dict[str, Any]:
    return {
        "servicio": "Reporte Finanzas",
        "endpoints": {
            "GET /reporte": "Reporte breve de ingresos y egresos",
            "GET /tablas": "Lista de tablas detectadas en la BD",
            "GET /health": "Estado del servicio",
        },
    }


@app.get("/health")
def health() -> dict[str, Any]:
    try:
        rows = fetch_all("SELECT 1 AS ok")
        return {"status": "ok", "db": rows[0]["ok"] == 1}
    except HTTPException as exc:
        return JSONResponse(status_code=503, content={"status": "error", "detail": exc.detail})


@app.get("/tablas")
def tablas() -> dict[str, Any]:
    return {"database": DB_CONFIG["database"], "tablas": list_tables()}


@app.get("/reporte", response_model=ReportResponse)
def reporte() -> ReportResponse:
    tables = list_tables()
    detalle: list[dict[str, Any]] = []
    for t in tables:
        info = analyze_table(t)
        if info:
            detalle.append(info)

    if not detalle:
        raise HTTPException(
            status_code=404,
            detail=(
                "No se encontraron tablas con columnas de monto detectables "
                f"en la base de datos '{DB_CONFIG['database']}'."
            ),
        )

    total_ingresos = round(sum(d["ingresos"] for d in detalle), 2)
    total_egresos = round(sum(d["egresos"] for d in detalle), 2)
    balance = round(total_ingresos - total_egresos, 2)
    total_registros = sum(d["total_registros"] for d in detalle)

    return ReportResponse(
        database=DB_CONFIG["database"],
        generated_at=datetime.utcnow().isoformat(timespec="seconds") + "Z",
        tables_analizadas=[d["tabla"] for d in detalle],
        resumen={
            "total_ingresos": total_ingresos,
            "total_egresos": total_egresos,
            "balance": balance,
            "total_registros": total_registros,
            "margen_pct": (
                round(balance / total_ingresos * 100, 2) if total_ingresos > 0 else None
            ),
        },
        detalle_por_tabla=detalle,
        por_mes=aggregate_by_month(detalle),
        por_categoria=aggregate_by_category(detalle),
    )


if __name__ == "__main__":
    import uvicorn
    print("TEST - 2s -xas1w1 -gspos")
    uvicorn.run("main:app", host="0.0.0.0", port=int(os.getenv("PORT", "8000")), reload=False)
    