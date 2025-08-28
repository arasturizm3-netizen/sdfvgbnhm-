# app.py (v1.3.1) — LANG alias, data fix, tuple dönüş fix, debug/cfg
import os, json, re
import datetime as dt
from typing import List, Optional, Dict, Any, Tuple
from fastapi import FastAPI, Body, Response, Request
from pydantic import BaseModel, Field
from starlette.responses import RedirectResponse

from obus_core import post_with_session  # type: ignore

APP_VERSION = "1.3.1"

LOGS_ENDPOINT_PRIMARY = "/web/webagentlogsbydate"
LOGS_ENDPOINT_FALLBACK = "/web/WebAgentLogsByDate"

app = FastAPI(title="OBUS Satış & İade API", version=APP_VERSION)

# ----------------- Middleware -----------------
@app.middleware("http")
async def normalize_double_slash(request: Request, call_next):
    p = request.url.path
    fixed = re.sub(r"/+", "/", p)
    if fixed != p:
        qs = request.url.query
        url = fixed + (("?" + qs) if qs else "")
        return RedirectResponse(url=url, status_code=307)
    return await call_next(request)

# ----------------- CFG Loader -----------------
def _bool_env(name: str, default: bool = False) -> bool:
    val = (os.getenv(name) or "").strip().lower()
    if val in ("1", "true", "yes", "on"): return True
    if val in ("0", "false", "no", "off"): return False
    return default

def _load_cfg() -> Optional[Dict[str, Any]]:
    base_url = (os.getenv("OBUS_BASE_URL") or "").strip()
    if not base_url:
        return None
    base_url = base_url.rstrip("/")
    return {
        "base_url": base_url,
        "auth": {
            "basic_web": os.getenv("OBUS_AUTH_BASIC_WEB") or "",
            "basic_web_alt": os.getenv("OBUS_AUTH_BASIC_WEB_ALT") or "",
            "basic_client": os.getenv("OBUS_AUTH_BASIC") or "",
            "web_token": os.getenv("OBUS_WEB_TOKEN") or "",
        },
        "partner": {"code": os.getenv("OBUS_PARTNER_CODE") or ""},
        "language": os.getenv("OBUS_LANGUAGE") or "tr-TR",
        "force_web_auth": _bool_env("FORCE_WEB_AUTH", True),
    }

_CFG = _load_cfg()

# ---- CFG augment ----
def _augment_cfg(cfg: Dict[str, Any]) -> Dict[str, Any]:
    if not cfg:
        return cfg
    base_url = (cfg.get("base_url") or "").rstrip("/")
    auth = cfg.get("auth", {}) or {}
    partner_code = (cfg.get("partner") or {}).get("code", "")

    runtime = "WEB"
    if cfg.get("force_web_auth", True) and auth.get("basic_web"):
        runtime = "WEB"
    elif auth.get("basic_client"):
        runtime = "CLIENT"
    elif auth.get("web_token"):
        runtime = "WEB_TOKEN"
    elif auth.get("basic_web_alt"):
        runtime = "WEB_ALT"

    lang = cfg.get("language", "tr-TR")

    alias = {
        "AUTH_RUNTIME": runtime,
        "BASE_URL": base_url,
        "LANGUAGE": lang,
        "LANG": lang,  # <-- LANG alias eklendi
        "PARTNER_CODE": partner_code,
        "PARTNER": {"CODE": partner_code, "code": partner_code},
        "AUTH": {
            "BASIC_WEB": auth.get("basic_web") or "",
            "BASIC_WEB_ALT": auth.get("basic_web_alt") or "",
            "BASIC": auth.get("basic_client") or "",
            "WEB_TOKEN": auth.get("web_token") or "",
        },
    }
    out = dict(cfg)
    out.update(alias)
    return out

# ---- OBUS POST ----
def _obus_post(path: str, data_obj: Dict[str, Any]) -> Dict[str, Any]:
    if _CFG is None:
        return {}
    cfg_use = _augment_cfg(_CFG)
    try:
        status, j = post_with_session(cfg=cfg_use, path=path, data_obj=data_obj)
        return j or {}
    except KeyError as e:
        print(f"[obus_post] cfg KeyError {e}. WEB_ALT ile tekrar denenecek.")
        if cfg_use.get("AUTH", {}).get("BASIC_WEB_ALT"):
            cfg_use_alt = dict(cfg_use)
            cfg_use_alt["AUTH_RUNTIME"] = "WEB_ALT"
            status, j = post_with_session(cfg=cfg_use_alt, path=path, data_obj=data_obj)
            return j or {}
        return {}
    except Exception as e:
        print(f"[obus_post] {path} hata: {e}")
        return {}

# ----------------- Models -----------------
class SalesRefundsBody(BaseModel):
    startDate: str
    endDate: str
    creation_time: int = Field(1, ge=0, le=1)

class SalesRefundsByUsersBody(SalesRefundsBody):
    userIds: List[int] = Field(default_factory=list)
    branchId: Optional[int] = None

# ----------------- Helpers -----------------
STATE_SALE = {"purchased", "sale", "sold"}
STATE_REFUND = {"refunded", "purchaserefunded", "cancelled"}

def _normalize_state(s: Any) -> str:
    return str(s or "").strip().lower()

def _is_refund_state(s: str) -> bool:
    s = _normalize_state(s)
    return ("refund" in s) or (s in STATE_REFUND)

def _is_sale_state(s: str) -> bool:
    s = _normalize_state(s)
    return s in STATE_SALE

def _row_amount(row: Dict[str, Any]) -> Optional[float]:
    for k in ("total-amount", "totalAmount", "amount", "price", "fare", "sales-person-price"):
        if k in row:
            try:
                return float(str(row[k]).replace(",", "."))
            except:
                return None
    return None

def _to_int_maybe(x: Any) -> Optional[int]:
    try: return int(x)
    except: return None

# ----------------- Fetch logs -----------------
def _fetch_logs(start_date: str, end_date: str, creation_time: int,
                branch_id: Optional[int] = None) -> List[Dict[str, Any]]:
    tz = os.getenv("OBUS_TZ_OFFSET", "+03:00")
    data_obj = {
        "start-date": f"{start_date}T00:00:01.00{tz}",
        "end-date": f"{end_date}T23:59:59.00{tz}",
        "is-order-creation-time": int(creation_time),
    }
    if branch_id is not None:
        data_obj["branch-id"] = branch_id

    resp = _obus_post(LOGS_ENDPOINT_PRIMARY, data_obj)
    data = resp.get("data")
    if not data:
        resp = _obus_post(LOGS_ENDPOINT_FALLBACK, data_obj)
        data = resp.get("data")

    if isinstance(data, dict):
        logs = data.get("logs") or data.get("items") or []
    elif isinstance(data, list):
        logs = data
    else:
        logs = resp.get("logs", [])

    return [row for row in logs if isinstance(row, dict)]

# ----------------- Summarize -----------------
def _summarize_from_logs(logs: List[Dict[str, Any]],
                         filter_user_id: Optional[int] = None,
                         filter_branch_id: Optional[int] = None):
    total_sales = total_refunds = 0.0
    sales_cnt = refund_cnt = 0
    for row in logs:
        uid = _to_int_maybe(row.get("user-id") or row.get("sales-user-id"))
        bid = _to_int_maybe(row.get("branch-id") or row.get("sales-branch-id"))
        if filter_user_id and uid != filter_user_id: continue
        if filter_branch_id and bid != filter_branch_id: continue
        st = _normalize_state(row.get("state"))
        amt = _row_amount(row)
        if _is_refund_state(st):
            refund_cnt += 1
            if amt: total_refunds += amt
        elif _is_sale_state(st):
            sales_cnt += 1
            if amt: total_sales += amt
    return (
        {"totalSales": round(total_sales, 2),
         "totalRefunds": round(total_refunds, 2),
         "netRevenue": round(total_sales - total_refunds, 2)},
        {"salesCount": sales_cnt, "refundCount": refund_cnt},
    )

# ----------------- Endpoints -----------------
@app.get("/favicon.ico", include_in_schema=False)
def favicon(): return Response(status_code=204)

@app.get("/", summary="Health")
def root():
    return {"ok": True, "message": "OBUS Bridge API aktif", "version": APP_VERSION,
            "endpoints": ["/getSalesAndRefunds", "/getSalesAndRefundsByUsers", "/healthz", "/debug/cfg"],
            "cfgLoaded": bool(_CFG)}

@app.get("/healthz")
def healthz():
    return {"status": "ok", "ts": dt.datetime.utcnow().isoformat() + "Z", "cfgLoaded": bool(_CFG)}

@app.get("/debug/cfg")
def debug_cfg():
    return _augment_cfg(_CFG or {})

@app.post("/getSalesAndRefunds")
def get_sales_and_refunds(body: SalesRefundsBody = Body(...)):
    logs = _fetch_logs(body.startDate, body.endDate, body.creation_time)
    if not logs: return {"status": 200, "summary": None, "cfgLoaded": bool(_CFG)}
    amounts, counts = _summarize_from_logs(logs)
    return {"status": 200, "summary": amounts if amounts["totalSales"] or amounts["totalRefunds"] else counts,
            "cfgLoaded": bool(_CFG)}

@app.post("/getSalesAndRefundsByUsers")
def get_sales_and_refunds_by_users(body: SalesRefundsByUsersBody = Body(...)):
    logs = _fetch_logs(body.startDate, body.endDate, body.creation_time, body.branchId)
    if not logs:
        return {"ok": True, "results": [], "teamSummary": None, "cfgLoaded": bool(_CFG)}
    user_ids = body.userIds or list({ _to_int_maybe(r.get("user-id") or r.get("sales-user-id")) for r in logs if r.get("user-id") })
    results, team_sales, team_refunds = [], 0.0, 0.0
    for uid in user_ids:
        amounts, counts = _summarize_from_logs(logs, uid, body.branchId)
        if amounts["totalSales"] or amounts["totalRefunds"]:
            results.append({"userId": uid, "status": 200, "summary": amounts})
            team_sales += amounts["totalSales"]; team_refunds += amounts["totalRefunds"]
        elif counts["salesCount"] or counts["refundCount"]:
            results.append({"userId": uid, "status": 200, "summary": counts})
    teamSummary = {"totalSales": round(team_sales, 2),
                   "totalRefunds": round(team_refunds, 2),
                   "netRevenue": round(team_sales - team_refunds, 2)} if team_sales or team_refunds else None
    return {"ok": True, "results": results, "teamSummary": teamSummary, "cfgLoaded": bool(_CFG)}
