import copy
import datetime as dt
import uuid
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse

app = FastAPI(title="Shared Local Mock Webhook Sink & WooCommerce v3 Emulator", version="1.0.0")

SEED_PRODUCTS: list[dict[str, Any]] = [
    {
        "id": 101,
        "sku": "SKU-WIDGET-001",
        "name": "Industrial Brass Widget",
        "regular_price": "29.99",
        "sale_price": "",
        "stock_quantity": 120,
        "manage_stock": True,
        "description": "Protected product description - never overwritten by price guard.",
        "images": [{"id": 1, "src": "http://localhost:8091/assets/widget-001.png"}],
    },
    {
        "id": 102,
        "sku": "SKU-VALVE-002",
        "name": "High-Pressure Check Valve",
        "regular_price": "84.50",
        "sale_price": "79.00",
        "stock_quantity": 45,
        "manage_stock": True,
        "description": "Protected valve description.",
        "images": [{"id": 2, "src": "http://localhost:8091/assets/valve-002.png"}],
    },
    {
        "id": 103,
        "sku": "SKU-GASKET-003",
        "name": "Silicone Seal Gasket Pack",
        "regular_price": "14.25",
        "sale_price": "",
        "stock_quantity": 300,
        "manage_stock": True,
        "description": "Protected gasket description.",
        "images": [{"id": 3, "src": "http://localhost:8091/assets/gasket-003.png"}],
    },
    {
        "id": 104,
        "sku": "SKU-PUMP-004",
        "name": "Compact Diaphragm Pump",
        "regular_price": "149.00",
        "sale_price": "",
        "stock_quantity": 18,
        "manage_stock": True,
        "description": "Protected pump description.",
        "images": [{"id": 4, "src": "http://localhost:8091/assets/pump-004.png"}],
    },
    {
        "id": 105,
        "sku": "SKU-SENSOR-005",
        "name": "Digital Flow Sensor",
        "regular_price": "62.00",
        "sale_price": "",
        "stock_quantity": 64,
        "manage_stock": True,
        "description": "Protected sensor description.",
        "images": [{"id": 5, "src": "http://localhost:8091/assets/sensor-005.png"}],
    },
]

MESSAGES: list[dict[str, Any]] = []
CHAOS_DELIVERIES: list[dict[str, Any]] = []
WOO_PRODUCTS: dict[int, dict[str, Any]] = {p["id"]: copy.deepcopy(p) for p in SEED_PRODUCTS}
WOO_CHAOS: dict[str, Any] = {"status_code": 0, "retry_after": 2, "remaining_failures": 0}


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


async def _read_any_body(request: Request) -> Any:
    ctype = request.headers.get("content-type", "")
    raw = await request.body()
    if not raw:
        return {}
    if "application/json" in ctype:
        try:
            return await request.json()
        except Exception:
            return raw.decode("utf-8", errors="replace")
    return raw.decode("utf-8", errors="replace")


def _maybe_trigger_woo_chaos() -> Response | None:
    if WOO_CHAOS["status_code"] and WOO_CHAOS["remaining_failures"] > 0:
        WOO_CHAOS["remaining_failures"] -= 1
        code = int(WOO_CHAOS["status_code"])
        headers = {}
        if code == 429:
            headers["Retry-After"] = str(WOO_CHAOS.get("retry_after", 2))
        return JSONResponse(
            status_code=code,
            content={"code": f"mock_chaos_{code}", "message": f"Simulated WooCommerce HTTP {code}"},
            headers=headers,
        )
    return None


@app.get("/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": "mock-sink",
        "port": 8091,
        "messages_count": len(MESSAGES),
        "woo_products_count": len(WOO_PRODUCTS),
    }


# --- Local HITL / Notification Webhook Sink (replaces Telegram/Discord) ---
@app.post("/webhook/{channel}")
async def capture_webhook(channel: str, request: Request) -> dict[str, Any]:
    body = await _read_any_body(request)
    entry = {
        "id": str(uuid.uuid4()),
        "received_at": _now_iso(),
        "channel": channel,
        "headers": dict(request.headers),
        "body": body,
    }
    MESSAGES.append(entry)
    return {"ok": True, "stored": True, "id": entry["id"], "channel": channel}


@app.post("/notify")
async def capture_notify(request: Request) -> dict[str, Any]:
    return await capture_webhook("default", request)


@app.get("/messages")
def list_messages(channel: str | None = None, limit: int = Query(50, ge=1, le=500)) -> dict[str, Any]:
    filtered = [m for m in MESSAGES if channel is None or m["channel"] == channel]
    return {"count": len(filtered), "messages": filtered[-limit:]}


@app.delete("/messages")
def clear_messages() -> dict[str, Any]:
    cleared = len(MESSAGES)
    MESSAGES.clear()
    return {"ok": True, "cleared": cleared}


# --- Mock WooCommerce REST v3 API (Project 07) ---
@app.get("/wp-json/wc/v3/products")
def woo_list_products(sku: str | None = None) -> Any:
    chaos = _maybe_trigger_woo_chaos()
    if chaos:
        return chaos
    items = list(WOO_PRODUCTS.values())
    if sku:
        items = [p for p in items if p["sku"] == sku]
    return items


@app.get("/wp-json/wc/v3/products/{product_id}")
def woo_get_product(product_id: int) -> Any:
    chaos = _maybe_trigger_woo_chaos()
    if chaos:
        return chaos
    prod = WOO_PRODUCTS.get(product_id)
    if not prod:
        raise HTTPException(status_code=404, detail="Product not found")
    return prod


@app.put("/wp-json/wc/v3/products/{product_id}")
async def woo_update_product(product_id: int, request: Request) -> Any:
    chaos = _maybe_trigger_woo_chaos()
    if chaos:
        return chaos
    prod = WOO_PRODUCTS.get(product_id)
    if not prod:
        raise HTTPException(status_code=404, detail="Product not found")
    data = await request.json()
    for field in ("regular_price", "stock_quantity"):
        if field in data:
            prod[field] = str(data[field]) if field == "regular_price" else int(data[field])
    return prod


@app.post("/wp-json/wc/v3/products/batch")
async def woo_batch_products(request: Request) -> Any:
    chaos = _maybe_trigger_woo_chaos()
    if chaos:
        return chaos
    payload = await request.json()
    updated = []
    for item in payload.get("update", []):
        pid = int(item["id"])
        if pid in WOO_PRODUCTS:
            for field in ("regular_price", "stock_quantity"):
                if field in item:
                    WOO_PRODUCTS[pid][field] = (
                        str(item[field]) if field == "regular_price" else int(item[field])
                    )
            updated.append(WOO_PRODUCTS[pid])
    return {"update": updated}


@app.post("/wp-json/wc/v3/_admin/reset")
def woo_reset() -> dict[str, Any]:
    WOO_PRODUCTS.clear()
    for p in SEED_PRODUCTS:
        WOO_PRODUCTS[p["id"]] = copy.deepcopy(p)
    WOO_CHAOS.update({"status_code": 0, "retry_after": 2, "remaining_failures": 0})
    return {"ok": True, "products_reset": len(WOO_PRODUCTS)}


@app.post("/wp-json/wc/v3/_admin/chaos")
async def woo_set_chaos(request: Request) -> dict[str, Any]:
    data = await request.json()
    WOO_CHAOS["status_code"] = int(data.get("status_code", 0))
    WOO_CHAOS["retry_after"] = int(data.get("retry_after", 2))
    WOO_CHAOS["remaining_failures"] = int(data.get("remaining_failures", 1))
    return {"ok": True, "chaos": WOO_CHAOS}


# --- Chaos Downstream Endpoint (Project 05 DLQ & Retry Tests) ---
@app.api_route("/chaos/respond/{status_code}", methods=["GET", "POST", "PUT", "PATCH"])
async def chaos_respond(status_code: int, request: Request, retry_after: int | None = None) -> Response:
    body = await _read_any_body(request)
    record = {
        "id": str(uuid.uuid4()),
        "received_at": _now_iso(),
        "status_code": status_code,
        "idempotency_key": request.headers.get("x-idempotency-key") or request.headers.get("idempotency-key"),
        "body": body,
    }
    CHAOS_DELIVERIES.append(record)
    headers = {}
    if retry_after is not None:
        headers["Retry-After"] = str(retry_after)
    return JSONResponse(status_code=status_code, content=record, headers=headers)


@app.get("/chaos/deliveries")
def chaos_list_deliveries() -> dict[str, Any]:
    return {"count": len(CHAOS_DELIVERIES), "deliveries": CHAOS_DELIVERIES}


@app.delete("/chaos/deliveries")
def chaos_clear_deliveries() -> dict[str, Any]:
    count = len(CHAOS_DELIVERIES)
    CHAOS_DELIVERIES.clear()
    return {"ok": True, "cleared": count}
