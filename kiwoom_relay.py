#!/usr/bin/env python3
"""
MOMOFORT Kiwoom REST API Trading OS Relay Server (v77.0 · 24h WebSocket Watch & Trailing Stop)
- Runs on Oracle Cloud Always Free Ubuntu VM (127.0.0.1:8787 behind Cloudflare Tunnel)
- Zero external pip dependencies (Python 3 stdlib only)
- Official Kiwoom REST API:
    * OAuth2 Token:        POST /oauth2/token     (api-id: au10001)
    * Account Holdings:    POST /api/dostk/acnt   (api-id: kt00018)
    * Deposit / Cash:      POST /api/dostk/acnt   (api-id: kt00001)
    * Unfilled Orders:     POST /api/dostk/acnt   (api-id: ka10075)
    * Daily Trade Diary:   POST /api/dostk/acnt   (api-id: ka10170)
    * Intraday Buy / Sell: POST /api/dostk/ordr   (api-id: kt10000 / kt10001)
    * Reserved Buy / Sell: POST /api/dostk/ordr   (api-id: kt03311 / kt03312)
    * Cancel Order:        POST /api/dostk/ordr   (api-id: kt10003)
- Built-in Safety & Rate-Limit Guards:
    1) Constant-time X-Relay-Secret authentication
    2) Localhost-only bind (127.0.0.1)
    3) DRY_RUN=true default + mock/real server switch (order write APIs never fire live in DRY_RUN)
    4) Per-order & daily KRW caps + same-day duplicate order block
    5) Thread-safe 1.15s account-TR rate limiter + 10s read cache (2026.11 Kiwoom 1 req/s policy)
    6) KST session auto-routing + optional Telegram receipt
"""
import base64
import hashlib
import hmac
import json
import os
import re
import socket
import ssl
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "v81.87"

# [v81.87] 한·미·릴레이 종단간 ATR 방어선 정책 상수 동기화
# (update_data.py / update_us_data.py / worker.js / index.html 과 100% 동일 유지)
ATR_STOP_BUFFER_PCT = 0.005     # 0.5% 종가 버퍼
ATR_STOP_CONFIRM_DAYS = 2       # 정규장 종가 2거래일 연속 이탈 확정
ATR_HARD_STOP_MULT = 3.5        # 3.5×ATR 급락 백스톱 (장중 즉시 이탈 확정 허용)

# [v81.51] KRX 공식 휴장일 (주봉 방어선 마감 점검일 판정용)
KR_MARKET_HOLIDAYS = {
    "2026-01-01", "2026-02-16", "2026-02-17", "2026-02-18", "2026-03-02",
    "2026-05-01", "2026-05-05", "2026-05-25", "2026-06-03", "2026-08-17",
    "2026-09-24", "2026-09-25", "2026-10-05", "2026-10-09", "2026-12-25", "2026-12-31",
    "2027-01-01", "2027-02-08", "2027-02-09", "2027-03-01", "2027-05-05",
    "2027-05-13", "2027-08-16", "2027-09-14", "2027-09-15", "2027-09-16",
    "2027-10-04", "2027-10-11", "2027-12-27", "2027-12-31",
}


def is_week_last_trading_day(dt_obj: datetime) -> bool:
    """dt_obj가 그 주(월~금)의 마지막 거래일이면 True."""
    wd = dt_obj.weekday()
    if wd >= 5:
        return False
    if dt_obj.strftime("%Y-%m-%d") in KR_MARKET_HOLIDAYS:
        return False
    for offset in range(1, 5 - wd):
        nxt = (dt_obj + timedelta(days=offset)).strftime("%Y-%m-%d")
        if nxt not in KR_MARKET_HOLIDAYS:
            return False
    return True
KST = timezone(timedelta(hours=9))
STATE_FILE = os.environ.get("STATE_FILE", "/opt/kiwoom-relay/today_orders.json")
WATCH_FILE = os.environ.get("WATCH_FILE", "/opt/kiwoom-relay/watch_rules.json")

_TOKEN_CACHE = {"token": "", "expires_ts": 0.0}
_TOKEN_LOCK = threading.Lock()
_ACNT_LOCK = threading.Lock()
_ORDER_LOCK = threading.Lock()  # [v82.22 P2] 중복 확인→전송→저장 단일 락 직렬화
_LAST_ACNT_CALL_TS = 0.0
_ACNT_MIN_INTERVAL = 1.15  # 2026.11 계좌 TR 초당 1회 유량 제한 안전 마진
_READ_CACHE = {}  # key -> {"ts": float, "data": dict}
_READ_CACHE_TTL = 10.0


def load_dotenv(path: str = ".env"):
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return int(str(raw).strip().replace(",", ""))
    except ValueError:
        raise SystemExit(f"[CONFIG ERROR] 환경변수 {name} 값이 정수가 아닙니다: {raw!r}")


def cfg():
    mode = os.environ.get("KIWOOM_MODE", "mock").strip().lower()
    base_url = "https://api.kiwoom.com" if mode == "real" else "https://mockapi.kiwoom.com"
    return {
        "mode": mode,
        "base_url": base_url,
        "app_key": os.environ.get("KIWOOM_APP_KEY", "").strip(),
        "secret_key": os.environ.get("KIWOOM_SECRET_KEY", "").strip(),
        "relay_secret": os.environ.get("RELAY_SECRET", "").strip(),
        "dry_run": os.environ.get("DRY_RUN", "true").strip().lower() not in ("0", "false", "no"),
        "max_order_krw": _env_int("MAX_ORDER_KRW", 30000000),
        "max_daily_krw": _env_int("MAX_DAILY_KRW", 50000000),
        "max_order_qty": max(1, _env_int("MAX_ORDER_QTY", 1000)),
        "allow_anytime_dryrun": os.environ.get("ALLOW_ANYTIME_DRYRUN", "true").strip().lower() not in ("0", "false", "no"),
        "tg_token": os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(),
        "tg_chat": os.environ.get("TELEGRAM_CHAT_ID", "").strip(),
        "host": os.environ.get("RELAY_HOST", "127.0.0.1").strip(),
        "port": _env_int("RELAY_PORT", 8787),
    }


def now_kst() -> datetime:
    return datetime.now(KST)


def _to_int(val, default: int = 0) -> int:
    if val is None or val == "":
        return default
    s = str(val).strip().replace(",", "")
    try:
        return int(round(float(s)))
    except Exception:
        return default


def _to_float(val, default: float = 0.0) -> float:
    if val is None or val == "":
        return default
    s = str(val).strip().replace(",", "").replace("%", "")
    try:
        return float(s)
    except Exception:
        return default


def _clean_ticker(val) -> str:
    s = str(val or "").strip().upper()
    if s.startswith("A") and len(s) == 7:
        s = s[1:]
    alnum = re.sub(r"[^0-9A-Z]", "", s)
    return alnum.zfill(6) if alnum else ""


def _is_valid_kr_ticker(tk: str) -> bool:
    """국내 종목코드 검증: 영숫자 6자리 + 숫자 최소 1개 포함 (ABCDEF 등 순수 영문 차단)"""
    return bool(re.match(r"^(?=[0-9A-Z]{6}$)(?=.*\d)[0-9A-Z]{6}$", str(tk or "")))


def _parse_strict_int(val, field_name: str, allow_zero: bool = False) -> tuple:
    """수량·가격 엄격 파싱: 비숫자 입력 시 예외 대신 (None, 오류메시지) 반환"""
    if val is None or str(val).strip() == "":
        return (0, None) if allow_zero else (None, f"{field_name} 값이 비어 있습니다.")
    try:
        num = int(round(float(str(val).strip().replace(",", ""))))
        return (num, None)
    except (TypeError, ValueError):
        return (None, f"{field_name} 형식이 올바르지 않습니다: {val!r}")


def _fetch_current_price_guard(c: dict, tk: str, token: str = "") -> int:
    """[v82.06] 시장가 주문 금액 상한 검증용 현재가 조회 (기존 시세 TR ka10004/ka10046 재사용)"""
    try:
        tok = token or get_kiwoom_token(c)
        r_st = _post_kiwoom_api(c, "/api/dostk/mrkcond", "ka10046", {"stk_cd": tk}, tok, throttle_acnt=False)
        if not _kiwoom_tr_err(r_st):
            parsed = _parse_strength_ka10046(r_st.get("data") or {})
            for row in (parsed.get("recent") or []):
                p = int(row.get("price") or 0)
                if p > 0:
                    return p
        r_ob = _post_kiwoom_api(c, "/api/dostk/mrkcond", "ka10004", {"stk_cd": tk}, tok, throttle_acnt=False)
        if not _kiwoom_tr_err(r_ob):
            d = r_ob.get("data") or {}
            for key in ("sel_fpr_bid", "buy_fpr_bid", "askp1", "bidp1", "cur_prc"):
                p = abs(_to_int(d.get(key), 0))
                if p > 0:
                    return p
    except Exception as e:
        print(f"[WARN] 현재가 조회 실패({tk}): {e}", flush=True)
    return 0


def get_order_session(dt: datetime, side: str = "buy") -> dict:
    """현재 시각(KST)에 따라 장중 일반주문(kt10000/kt10001) / 장외 예약주문(kt03311/kt03312) 자동 판별"""
    wd = dt.weekday()  # 0=Mon .. 6=Sun
    hm = dt.hour * 100 + dt.minute
    is_sell = side == "sell"
    if wd < 5 and 830 <= hm <= 1530:
        return {
            "orderType": "live",
            "apiId": "kt10001" if is_sell else "kt10000",
            "label": "장중 일반매도" if is_sell else "장중 일반매수",
            "withinWindow": True,
        }
    if (hm >= 1600) or (hm <= 730):
        return {
            "orderType": "reserve",
            "apiId": "kt03312" if is_sell else "kt03311",
            "label": "장외 예약매도" if is_sell else "장외 예약매수",
            "withinWindow": True,
        }
    return {
        "orderType": "closed",
        "apiId": "",
        "label": "주문 대기시간(08:30·16:00 개시)",
        "withinWindow": False,
    }


def load_today_state(today_key: str) -> dict:
    try:
        if os.path.exists(STATE_FILE):
            data = json.load(open(STATE_FILE, "r", encoding="utf-8"))
            if data.get("date") == today_key:
                data.setdefault("tickers", {})
                data.setdefault("sells", {})
                data.setdefault("totalKrw", 0)
                return data
    except Exception:
        pass
    return {"date": today_key, "tickers": {}, "sells": {}, "totalKrw": 0}


def save_today_state(st: dict):
    try:
        os.makedirs(os.path.dirname(STATE_FILE) or ".", exist_ok=True)
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def send_telegram(c: dict, text: str):
    if not c["tg_token"] or not c["tg_chat"]:
        return
    try:
        url = f"https://api.telegram.org/bot{c['tg_token']}/sendMessage"
        body = json.dumps({"chat_id": c["tg_chat"], "text": text}).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=5) as _:
            pass
    except Exception:
        pass


def invalidate_kiwoom_token(bad_token: str = ""):
    with _TOKEN_LOCK:
        if not bad_token or _TOKEN_CACHE["token"] == bad_token:
            _TOKEN_CACHE["token"] = ""
            _TOKEN_CACHE["expires_ts"] = 0.0


def _parse_kiwoom_expires_ts(expires_dt: str, fallback_ts: float) -> float:
    s = re.sub(r"[^0-9]", "", str(expires_dt or ""))
    if len(s) >= 14:
        try:
            dt = datetime.strptime(s[:14], "%Y%m%d%H%M%S").replace(tzinfo=KST)
            ts = dt.timestamp()
            if ts > time.time() + 60:
                return min(ts, fallback_ts)
        except Exception:
            pass
    return fallback_ts


def _is_kiwoom_token_invalid(res: dict) -> bool:
    if not isinstance(res, dict):
        return False
    if res.get("_http") == 401:
        return True
    err_s = str(res.get("error") or "")
    if "8005" in err_s or "Token이 유효하지" in err_s or "유효하지 않은 토큰" in err_s:
        return True
    j = res.get("data")
    if isinstance(j, dict):
        msg = str(j.get("return_msg") or "")
        if "8005" in msg or "Token이 유효하지" in msg or "유효하지 않은 토큰" in msg:
            return True
    return False


def get_kiwoom_token(c: dict, force_refresh: bool = False) -> str:
    with _TOKEN_LOCK:
        now_ts = time.time()
        if not force_refresh and _TOKEN_CACHE["token"] and _TOKEN_CACHE["expires_ts"] > now_ts + 300:
            return _TOKEN_CACHE["token"]
        if not c["app_key"] or not c["secret_key"]:
            raise RuntimeError("KIWOOM_APP_KEY / KIWOOM_SECRET_KEY가 .env에 설정되지 않았습니다.")
        url = f"{c['base_url']}/oauth2/token"
        payload = json.dumps({
            "grant_type": "client_credentials",
            "appkey": c["app_key"],
            "secretkey": c["secret_key"],
        }).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={
                "Content-Type": "application/json;charset=UTF-8",
                "api-id": "au10001",
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Accept": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            j = json.loads(resp.read().decode("utf-8", errors="ignore"))
        token = j.get("token") or j.get("access_token") or ""
        if not token:
            raise RuntimeError(f"토큰 발급 실패: {j.get('return_msg') or j}")
        _TOKEN_CACHE["token"] = token
        _TOKEN_CACHE["expires_ts"] = _parse_kiwoom_expires_ts(j.get("expires_dt", ""), now_ts + 3600 * 6)
        return token


def _post_kiwoom_api(c: dict, endpoint: str, api_id: str, body: dict, token: str, throttle_acnt: bool = False, _retry: bool = True) -> dict:
    global _LAST_ACNT_CALL_TS
    if throttle_acnt:
        with _ACNT_LOCK:
            wait = _ACNT_MIN_INTERVAL - (time.time() - _LAST_ACNT_CALL_TS)
            if wait > 0:
                time.sleep(wait)
            _LAST_ACNT_CALL_TS = time.time()

    url = f"{c['base_url']}{endpoint}"
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json;charset=UTF-8",
            "authorization": f"Bearer {token}",
            "api-id": api_id,
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            j = json.loads(resp.read().decode("utf-8", errors="ignore"))
            res = {"_http": resp.status, "data": j}
    except urllib.error.HTTPError as he:
        err_txt = he.read().decode("utf-8", errors="ignore")[:300]
        res = {"_http": he.code, "error": f"HTTP {he.code}: {err_txt}", "data": {}}
    except Exception as e:
        res = {"_http": 0, "error": str(e), "data": {}}

    if _retry and _is_kiwoom_token_invalid(res):
        print(f"[KiwoomAuth] {api_id} 토큰 무효(8005/401) 감지 — 토큰 재발급 후 1회 재시도", flush=True)
        invalidate_kiwoom_token(token)
        try:
            fresh_token = get_kiwoom_token(c, force_refresh=True)
            if fresh_token:
                return _post_kiwoom_api(c, endpoint, api_id, body, fresh_token, throttle_acnt=throttle_acnt, _retry=False)
        except Exception as re_err:
            print(f"[KiwoomAuth] 토큰 재발급 실패: {re_err}", flush=True)
    return res


def _post_kiwoom_order(c: dict, api_id: str, body: dict, token: str, order_type: str) -> dict:
    res = _post_kiwoom_api(c, "/api/dostk/ordr", api_id, body, token, throttle_acnt=False)
    if res.get("error"):
        return {"ok": False, "orderType": order_type, "apiId": api_id, "msg": res["error"]}
    j = res.get("data") or {}
    ret_code = j.get("return_code")
    ok = (ret_code in (0, "0", None)) and ("ord_no" in j or ret_code in (0, "0"))
    return {
        "ok": bool(ok),
        "orderType": order_type,
        "apiId": api_id,
        "ordNo": str(j.get("ord_no") or ""),
        "msg": str(j.get("return_msg") or ("접수 완료" if ok else j)),
    }


def submit_kt10000(c: dict, order: dict, token: str) -> dict:
    """장중 일반 현금매수 (kt10000)"""
    raw_tp = str(order.get("trdeTp") or "00").zfill(2)
    tp_map = {"00": "0", "03": "3", "05": "5"}
    trde_tp = tp_map.get(raw_tp, "0")
    body = {
        "dmst_stex_tp": str(order.get("exchange") or "KRX").upper(),
        "stk_cd": _clean_ticker(order["ticker"]),
        "ord_qty": str(int(order["qty"])),
        "ord_uv": "" if trde_tp == "3" else str(int(order["price"])),
        "trde_tp": trde_tp,
        "cond_uv": "",
    }
    return _post_kiwoom_order(c, "kt10000", body, token, "live")


def submit_kt03311(c: dict, order: dict, token: str) -> dict:
    """장외 예약매수 (kt03311)"""
    trde_tp = str(order.get("trdeTp") or "00").zfill(2)
    if trde_tp not in ("00", "03", "05"):
        trde_tp = "00"
    body = {
        "rsrv_ord_tp": "1",
        "trde_tp": trde_tp,
        "stk_cd": _clean_ticker(order["ticker"]),
        "ord_qty": str(int(order["qty"])),
        "ord_uv": "" if trde_tp == "03" else str(int(order["price"])),
        "dmst_stex_tp": str(order.get("exchange") or "KRX").upper(),
    }
    return _post_kiwoom_order(c, "kt03311", body, token, "reserve")


def submit_kt10001(c: dict, order: dict, token: str) -> dict:
    """장중 일반 현금매도 (kt10001)"""
    raw_tp = str(order.get("trdeTp") or "00").zfill(2)
    tp_map = {"00": "0", "03": "3", "05": "5"}
    trde_tp = tp_map.get(raw_tp, "0")
    body = {
        "dmst_stex_tp": str(order.get("exchange") or "KRX").upper(),
        "stk_cd": _clean_ticker(order["ticker"]),
        "ord_qty": str(int(order["qty"])),
        "ord_uv": "" if trde_tp == "3" else str(int(order["price"])),
        "trde_tp": trde_tp,
        "cond_uv": "",
    }
    return _post_kiwoom_order(c, "kt10001", body, token, "live")


def submit_kt03312(c: dict, order: dict, token: str) -> dict:
    """장외 예약매도 (kt03312)"""
    trde_tp = str(order.get("trdeTp") or "00").zfill(2)
    if trde_tp not in ("00", "03", "05"):
        trde_tp = "00"
    body = {
        "rsrv_ord_tp": "1",
        "trde_tp": trde_tp,
        "stk_cd": _clean_ticker(order["ticker"]),
        "ord_qty": str(int(order["qty"])),
        "ord_uv": "" if trde_tp == "03" else str(int(order["price"])),
        "dmst_stex_tp": str(order.get("exchange") or "KRX").upper(),
    }
    return _post_kiwoom_order(c, "kt03312", body, token, "reserve")


def submit_kt10003(c: dict, orig_ord_no: str, ticker: str, cncl_qty: int, exchange: str, token: str) -> dict:
    """주식 취소주문 (kt10003) — cncl_qty=0이면 잔량 전부 취소"""
    body = {
        "dmst_stex_tp": str(exchange or "KRX").upper(),
        "orig_ord_no": str(orig_ord_no).strip(),
        "stk_cd": _clean_ticker(ticker),
        "cncl_qty": str(max(0, int(cncl_qty))),
    }
    return _post_kiwoom_order(c, "kt10003", body, token, "cancel")


def fetch_account_snapshot(c: dict, force_refresh: bool = False) -> dict:
    """kt00018(계좌평가잔고내역) + kt00001(예수금상세현황) 조회"""
    cache_key = f"account:{c['mode']}"
    cached = _READ_CACHE.get(cache_key)
    if not force_refresh and cached and (time.time() - cached["ts"] < _READ_CACHE_TTL):
        out = dict(cached["data"])
        out["cached"] = True
        return out

    if not c["app_key"] or not c["secret_key"]:
        if c["dry_run"]:
            return {
                "ok": True,
                "mode": c["mode"],
                "dryRun": True,
                "simulated": True,
                "fetchedAt": now_kst().strftime("%Y-%m-%d %H:%M:%S KST"),
                "summary": {
                    "totPurAmt": 0,
                    "totEvltAmt": 0,
                    "totEvltPl": 0,
                    "totPrftRt": 0.0,
                    "prsmDpstAsetAmt": 0,
                    "deposit": 0,
                    "orderableCash": 0,
                    "d2Deposit": 0,
                },
                "holdings": [],
                "notice": "KIWOOM_APP_KEY 미설정 상태입니다(.env에 앱키/시크릿키 입력 후 실계좌/모의계좌 잔고가 자동 연동됩니다).",
            }
        return {"ok": False, "error": "KIWOOM_APP_KEY / KIWOOM_SECRET_KEY가 .env에 설정되지 않았습니다."}

    try:
        token = get_kiwoom_token(c)
    except Exception as e:
        return {"ok": False, "error": str(e)}

    r18 = _post_kiwoom_api(
        c, "/api/dostk/acnt", "kt00018",
        {"qry_tp": "1", "dmst_stex_tp": "KRX"},
        token, throttle_acnt=True,
    )
    if r18.get("error"):
        return {"ok": False, "error": f"잔고 조회(kt00018) 실패: {r18['error']}"}
    j18 = r18.get("data") or {}
    if j18.get("return_code") not in (0, "0", None):
        return {"ok": False, "error": f"잔고 조회(kt00018) 오류: {j18.get('return_msg') or j18}"}

    r01 = _post_kiwoom_api(
        c, "/api/dostk/acnt", "kt00001",
        {"qry_tp": "3"},
        token, throttle_acnt=True,
    )
    j01 = (r01.get("data") or {}) if not r01.get("error") else {}

    raw_rows = j18.get("acnt_evlt_remn_indv_tot") or j18.get("output") or []
    holdings = []
    for row in raw_rows:
        if not isinstance(row, dict):
            continue
        tk = _clean_ticker(row.get("stk_cd") or row.get("pdno"))
        qty = _to_int(row.get("rmnd_qty") or row.get("hldg_qty"))
        if not tk or qty <= 0:
            continue
        holdings.append({
            "ticker": tk,
            "name": str(row.get("stk_nm") or row.get("prdt_name") or tk).strip(),
            "qty": qty,
            "sellableQty": _to_int(row.get("trde_able_qty"), qty),
            "avgPrice": _to_int(row.get("pur_pric") or row.get("pchs_avg_pric")),
            "currentPrice": abs(_to_int(row.get("cur_prc") or row.get("prpr"))),
            "evalAmt": _to_int(row.get("evlt_amt")),
            "evalPl": _to_int(row.get("evltv_prft")),
            "pnlPct": round(_to_float(row.get("prft_rt")), 2),
        })

    out = {
        "ok": True,
        "mode": c["mode"],
        "dryRun": c["dry_run"],
        "simulated": False,
        "cached": False,
        "fetchedAt": now_kst().strftime("%Y-%m-%d %H:%M:%S KST"),
        "summary": {
            "totPurAmt": _to_int(j18.get("tot_pur_amt")),
            "totEvltAmt": _to_int(j18.get("tot_evlt_amt")),
            "totEvltPl": _to_int(j18.get("tot_evlt_pl")),
            "totPrftRt": round(_to_float(j18.get("tot_prft_rt")), 2),
            "prsmDpstAsetAmt": _to_int(j18.get("prsm_dpst_aset_amt")),
            "deposit": _to_int(j01.get("entr")),
            "orderableCash": _to_int(j01.get("ord_alow_amt") or j01.get("pymn_alow_amt") or j01.get("entr")),
            "d2Deposit": _to_int(j01.get("d2_entra") or j01.get("d1_entra")),
        },
        "holdings": holdings,
    }
    _READ_CACHE[cache_key] = {"ts": time.time(), "data": out}
    return out


def fetch_orders_and_diary(c: dict, force_refresh: bool = False) -> dict:
    """ka10075(미체결요청) + ka10170(당일매매일지요청) 조회"""
    cache_key = f"orders:{c['mode']}"
    cached = _READ_CACHE.get(cache_key)
    if not force_refresh and cached and (time.time() - cached["ts"] < _READ_CACHE_TTL):
        out = dict(cached["data"])
        out["cached"] = True
        return out

    if not c["app_key"] or not c["secret_key"]:
        if c["dry_run"]:
            return {
                "ok": True,
                "mode": c["mode"],
                "dryRun": True,
                "simulated": True,
                "fetchedAt": now_kst().strftime("%Y-%m-%d %H:%M:%S KST"),
                "unfilled": [],
                "diary": [],
                "diarySummary": {"totPlAmt": 0, "totPrftRt": 0.0, "totSellAmt": 0, "totBuyAmt": 0},
                "notice": "KIWOOM_APP_KEY 미설정 상태입니다(.env 설정 후 미체결·당일매매일지가 실시간 표시됩니다).",
            }
        return {"ok": False, "error": "KIWOOM_APP_KEY / KIWOOM_SECRET_KEY가 .env에 설정되지 않았습니다."}

    try:
        token = get_kiwoom_token(c)
    except Exception as e:
        return {"ok": False, "error": str(e)}

    r75 = _post_kiwoom_api(
        c, "/api/dostk/acnt", "ka10075",
        {"all_stk_tp": "0", "trde_tp": "0", "stk_cd": "", "stex_tp": "0"},
        token, throttle_acnt=True,
    )
    j75 = (r75.get("data") or {}) if not r75.get("error") else {}

    r170 = _post_kiwoom_api(
        c, "/api/dostk/acnt", "ka10170",
        {"base_dt": "", "ottks_tp": "1", "ch_crd_tp": "0"},
        token, throttle_acnt=True,
    )
    j170 = (r170.get("data") or {}) if not r170.get("error") else {}

    unfilled = []
    for row in (j75.get("oso") or []):
        if not isinstance(row, dict):
            continue
        ord_no = str(row.get("ord_no") or "").strip()
        tk = _clean_ticker(row.get("stk_cd"))
        oso_qty = _to_int(row.get("oso_qty"))
        if not ord_no or oso_qty <= 0:
            continue
        io_nm = str(row.get("io_tp_nm") or row.get("ord_gubun") or "").strip()
        side = "sell" if ("매도" in io_nm or io_nm.startswith("-")) else "buy"
        unfilled.append({
            "ordNo": ord_no,
            "ticker": tk,
            "name": str(row.get("stk_nm") or tk).strip(),
            "side": side,
            "sideLabel": io_nm or ("매도" if side == "sell" else "매수"),
            "ordQty": _to_int(row.get("ord_qty"), oso_qty),
            "unfilledQty": oso_qty,
            "ordPrice": abs(_to_int(row.get("ord_pric"))),
            "time": str(row.get("tm") or "").strip(),
            "exchange": "NXT" if "NXT" in str(row.get("stex_tp_txt") or "").upper() else "KRX",
        })

    diary = []
    for row in (j170.get("tdy_trde_diary") or []):
        if not isinstance(row, dict):
            continue
        tk = _clean_ticker(row.get("stk_cd"))
        nm = str(row.get("stk_nm") or tk).strip()
        sell_qty = _to_int(row.get("sell_qty") or row.get("sel_qty"))
        buy_qty = _to_int(row.get("buy_qty"))
        if not nm or (sell_qty <= 0 and buy_qty <= 0):
            continue
        diary.append({
            "ticker": tk,
            "name": nm,
            "buyAvgPrice": abs(_to_int(row.get("buy_avg_pric"))),
            "buyQty": buy_qty,
            "sellAvgPrice": abs(_to_int(row.get("sel_avg_pric") or row.get("sell_avg_pric"))),
            "sellQty": sell_qty,
            "feeTax": _to_int(row.get("cmsn_alm_tax")),
            "plAmt": _to_int(row.get("pl_amt")),
            "pnlPct": round(_to_float(row.get("prft_rt")), 2),
        })

    # [v76.3] 전일 이전 매수(스윙·중기 보유) 후 당일 매도한 종목은 ka10170의 buy_avg_pric/pl_amt가 0으로 내려옴
    # -> ka10072(일자별종목별실현손익요청_일자)로 실제 매입단가(buy_uv)와 당일 실현손익(tdy_sel_pl)을 자동 보강
    today_ymd = now_kst().strftime("%Y%m%d")
    enriched_pl_sum = 0
    enriched_cost_sum = 0
    for d_item in diary[:10]:
        if d_item["sellQty"] > 0 and (d_item["buyAvgPrice"] == 0 or d_item["plAmt"] == 0) and len(d_item["ticker"]) == 6:
            r72 = _post_kiwoom_api(
                c, "/api/dostk/acnt", "ka10072",
                {"stk_cd": d_item["ticker"], "strt_dt": today_ymd},
                token, throttle_acnt=True,
            )
            j72 = (r72.get("data") or {}) if not r72.get("error") else {}
            pl_rows = j72.get("dt_stk_div_rlzt_pl") or []
            if pl_rows:
                tot_q = 0
                tot_buy_val = 0
                tot_sell_val = 0
                tot_pl = 0
                tot_fee = 0
                for pr in pl_rows:
                    if not isinstance(pr, dict):
                        continue
                    q = abs(_to_int(pr.get("cntr_qty")))
                    buv = abs(_to_int(pr.get("buy_uv")))
                    suv = abs(_to_int(pr.get("cntr_pric")))
                    pl = _to_int(pr.get("tdy_sel_pl"))
                    fee = abs(_to_int(pr.get("tdy_trde_cmsn"))) + abs(_to_int(pr.get("tdy_trde_tax")))
                    if q > 0:
                        tot_q += q
                        tot_buy_val += buv * q
                        tot_sell_val += suv * q
                    tot_pl += pl
                    tot_fee += fee
                if tot_q > 0 and tot_buy_val > 0:
                    d_item["buyAvgPrice"] = int(round(tot_buy_val / tot_q))
                    if d_item["sellAvgPrice"] == 0 and tot_sell_val > 0:
                        d_item["sellAvgPrice"] = int(round(tot_sell_val / tot_q))
                    d_item["plAmt"] = tot_pl
                    d_item["feeTax"] = tot_fee or d_item["feeTax"]
                    d_item["pnlPct"] = round((tot_pl / tot_buy_val) * 100.0, 2)
        if d_item["sellQty"] > 0:
            enriched_pl_sum += d_item["plAmt"]
            enriched_cost_sum += d_item["buyAvgPrice"] * d_item["sellQty"]

    tot_pl_final = _to_int(j170.get("tot_pl_amt"))
    tot_rt_final = round(_to_float(j170.get("tot_prft_rt")), 2)
    if tot_pl_final == 0 and enriched_pl_sum != 0:
        tot_pl_final = enriched_pl_sum
        if enriched_cost_sum > 0:
            tot_rt_final = round((enriched_pl_sum / enriched_cost_sum) * 100.0, 2)

    out = {
        "ok": True,
        "mode": c["mode"],
        "dryRun": c["dry_run"],
        "simulated": False,
        "cached": False,
        "fetchedAt": now_kst().strftime("%Y-%m-%d %H:%M:%S KST"),
        "unfilled": unfilled,
        "diary": diary,
        "diarySummary": {
            "totPlAmt": tot_pl_final,
            "totPrftRt": tot_rt_final,
            "totSellAmt": _to_int(j170.get("tot_sell_amt")),
            "totBuyAmt": _to_int(j170.get("tot_buy_amt")),
        },
        "warnings": [x for x in [
            f"미체결(ka10075): {r75.get('error')}" if r75.get("error") else "",
            f"당일일지(ka10170): {r170.get('error')}" if r170.get("error") else "",
        ] if x],
    }
    _READ_CACHE[cache_key] = {"ts": time.time(), "data": out}
    return out


def process_reserve_orders(c: dict, orders: list) -> dict:
    with _ORDER_LOCK:
        return _process_reserve_orders_locked(c, orders)


def _process_reserve_orders_locked(c: dict, orders: list) -> dict:
    dt = now_kst()
    today_key = dt.strftime("%Y-%m-%d")
    sess = get_order_session(dt, side="buy")
    in_win = sess["withinWindow"]
    order_type = sess["orderType"]
    if not in_win and not (c["dry_run"] and c["allow_anytime_dryrun"]):
        return {
            "ok": False,
            "error": "현재 주문 대기시간입니다. (장중 일반매수 평일 08:30~15:30 / 장외 예약매수 16:00~익일 07:30 KST)",
            "orderType": order_type,
            "orderLabel": sess["label"],
            "withinWindow": False,
            "results": [],
        }

    st = load_today_state(today_key)
    token = ""
    if not c["dry_run"]:
        try:
            token = get_kiwoom_token(c)
        except Exception as e:
            return {"ok": False, "error": str(e), "orderType": order_type, "orderLabel": sess["label"], "results": []}

    results = []
    ok_lines = []
    for raw in (orders or [])[:15]:
        if not isinstance(raw, dict):
            results.append({"ticker": "", "name": "", "ok": False, "status": 400, "msg": "주문 항목 형식 오류"})
            continue
        tk = _clean_ticker(raw.get("ticker"))
        nm = str(raw.get("name") or tk).strip()
        qty, qty_err = _parse_strict_int(raw.get("qty"), "수량")
        price, px_err = _parse_strict_int(raw.get("price"), "단가", allow_zero=True)
        trde_tp = str(raw.get("trdeTp") or "00").zfill(2)
        if qty_err or px_err:
            results.append({"ticker": tk, "name": nm, "ok": False, "status": 400, "msg": qty_err or px_err})
            continue
        if not _is_valid_kr_ticker(tk) or qty <= 0 or (trde_tp != "03" and price <= 0):
            results.append({"ticker": tk, "name": nm, "ok": False, "status": 400, "msg": "종목코드·수량·단가 오류"})
            continue
        if qty > c["max_order_qty"]:
            results.append({"ticker": tk, "name": nm, "ok": False, "status": 400, "msg": f"주문 수량 상한({c['max_order_qty']:,}주) 초과"})
            continue
        eff_price = price
        if trde_tp == "03" or eff_price <= 0:
            eff_price = _fetch_current_price_guard(c, tk, token)
            if eff_price <= 0 and c["dry_run"]:
                ref_p, _ = _parse_strict_int(raw.get("refPrice") or raw.get("curPrice"), "참고가", allow_zero=True)
                eff_price = int(ref_p or 0)
            if eff_price <= 0:
                results.append({"ticker": tk, "name": nm, "ok": False, "status": 400, "msg": "현재가 조회 실패로 시장가 예약매수 금액 상한을 검증할 수 없어 거절되었습니다."})
                continue
        est_krw = qty * eff_price

        dup_key = f"{order_type}:{tk}@{price}"
        if dup_key in st["tickers"] and not c["dry_run"]:
            results.append({"ticker": tk, "name": nm, "ok": False, "msg": f"금일 동일 단가({price:,}원) 중복 주문 차단"})
            continue
        if est_krw > c["max_order_krw"]:
            results.append({"ticker": tk, "name": nm, "ok": False, "msg": f"종목당 상한({c['max_order_krw']:,}원) 초과 (추정 {est_krw:,}원)"})
            continue
        if st["totalKrw"] + est_krw > c["max_daily_krw"]:
            results.append({"ticker": tk, "name": nm, "ok": False, "msg": f"일일 누적 상한({c['max_daily_krw']:,}원) 초과 (추정 포함 {st['totalKrw'] + est_krw:,}원)"})
            continue

        if c["dry_run"]:
            results.append({
                "ticker": tk,
                "name": nm,
                "ok": True,
                "dryRun": True,
                "orderType": order_type,
                "ordNo": f"DRY-{tk}",
                "msg": f"[DRY-RUN {sess['label']}] {qty}주 × {price:,}원 ({'시장가' if trde_tp == '03' else '지정가'})",
            })
            continue

        order_payload = {"ticker": tk, "qty": qty, "price": price, "trdeTp": trde_tp, "exchange": raw.get("exchange") or "KRX"}
        res = submit_kt10000(c, order_payload, token) if order_type == "live" else submit_kt03311(c, order_payload, token)
        res["ticker"] = tk
        res["name"] = nm
        res["dryRun"] = False
        results.append(res)
        if res.get("ok"):
            st["tickers"][dup_key] = {"name": nm, "qty": qty, "price": price, "type": order_type, "ordNo": res.get("ordNo", ""), "at": dt.strftime("%H:%M:%S")}
            st["totalKrw"] += est_krw
            ok_lines.append(f"- {nm}({tk}): {qty}주 × {price:,}원 (주문번호 {res.get('ordNo') or '-'})")
        time.sleep(0.25)

    if ok_lines and not c["dry_run"]:
        save_today_state(st)
        _READ_CACHE.clear()
        send_telegram(c, f"🛒 [모모포트 키움 {sess['label']} 접수 · {c['mode'].upper()}]\n" + "\n".join(ok_lines))

    return {
        "ok": True,
        "mode": c["mode"],
        "dryRun": c["dry_run"],
        "orderType": order_type,
        "orderLabel": sess["label"],
        "withinWindow": in_win,
        "todayCount": len(st["tickers"]),
        "todayTotalKrw": st["totalKrw"],
        "results": results,
    }


def process_sell_order(c: dict, order: dict) -> dict:
    with _ORDER_LOCK:
        return _process_sell_order_locked(c, order)


def _process_sell_order_locked(c: dict, order: dict) -> dict:
    """단건 원클릭 매도 (장중 kt10001 / 장외 예약매도 kt03312)"""
    dt = now_kst()
    today_key = dt.strftime("%Y-%m-%d")
    sess = get_order_session(dt, side="sell")
    in_win = sess["withinWindow"]
    order_type = sess["orderType"]
    if not in_win and not (c["dry_run"] and c["allow_anytime_dryrun"]):
        return {
            "ok": False,
            "error": "현재 주문 대기시간입니다. (장중 일반매도 평일 08:30~15:30 / 장외 예약매도 16:00~익일 07:30 KST)",
            "orderType": order_type,
            "orderLabel": sess["label"],
            "withinWindow": False,
        }

    tk = _clean_ticker(order.get("ticker"))
    nm = str(order.get("name") or tk).strip()
    qty, qty_err = _parse_strict_int(order.get("qty"), "매도 수량")
    price, px_err = _parse_strict_int(order.get("price"), "매도 단가", allow_zero=True)
    if qty_err or px_err:
        return {"ok": False, "status": 400, "error": qty_err or px_err}
    trde_tp = str(order.get("trdeTp") or "00").zfill(2)
    if trde_tp not in ("00", "03", "05"):
        trde_tp = "00"
    exchange = "NXT" if str(order.get("exchange") or "KRX").upper() == "NXT" else "KRX"

    if not _is_valid_kr_ticker(tk) or qty <= 0 or (trde_tp != "03" and price <= 0):
        return {"ok": False, "status": 400, "error": "매도 종목코드·수량·단가를 확인해 주세요."}
    if qty > c["max_order_qty"]:
        return {"ok": False, "status": 400, "error": f"매도 수량({qty:,}주)이 상한({c['max_order_qty']:,}주)을 초과했습니다."}

    st = load_today_state(today_key)
    sell_key = f"{order_type}:{tk}@{price}:{qty}"
    now_ts = time.time()
    prev_sell = (st.get("sells") or {}).get(sell_key)
    if prev_sell and not c["dry_run"] and (now_ts - float(prev_sell.get("ts") or 0)) < 60:
        return {"ok": False, "error": "60초 이내 동일 수량·단가 중복 매도 요청이 차단되었습니다."}

    token = ""
    if not c["dry_run"]:
        try:
            token = get_kiwoom_token(c)
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # [v82.06] 매도 금액 상한 검증 (시장가 현재가 조회 실패 시 급락 청산 차단 방지를 위해 수량 상한만 적용 후 통과 + 로그)
    eff_price = price
    amount_cap_unverified = False
    if trde_tp == "03" or eff_price <= 0:
        eff_price = _fetch_current_price_guard(c, tk, token)
        if eff_price <= 0 and c["dry_run"]:
            ref_p, _ = _parse_strict_int(order.get("refPrice") or order.get("curPrice"), "참고가", allow_zero=True)
            eff_price = int(ref_p or 0)
        if eff_price <= 0:
            amount_cap_unverified = True
            print(f"[WARN] 시장가 매도({nm}/{tk} {qty}주) 현재가 조회 실패 — 금액 상한 미검증, 수량 상한({c['max_order_qty']}주)만 적용 후 통과", flush=True)

    est_krw = qty * eff_price if eff_price > 0 else 0
    if est_krw > 0:
        if est_krw > c["max_order_krw"]:
            return {"ok": False, "status": 400, "error": f"매도 종목당 상한({c['max_order_krw']:,}원) 초과 (추정 {est_krw:,}원)"}
        if st["totalKrw"] + est_krw > c["max_daily_krw"]:
            return {"ok": False, "status": 400, "error": f"일일 누적 상한({c['max_daily_krw']:,}원) 초과 (추정 포함 {st['totalKrw'] + est_krw:,}원)"}

    if c["dry_run"]:
        unver_note = " · 금액 상한 미검증" if amount_cap_unverified else ""
        return {
            "ok": True,
            "mode": c["mode"],
            "dryRun": True,
            "orderType": order_type,
            "orderLabel": sess["label"],
            "ticker": tk,
            "name": nm,
            "qty": qty,
            "price": price,
            "estKrw": est_krw,
            "amountCapUnverified": amount_cap_unverified,
            "ordNo": f"DRY-SELL-{tk}",
            "msg": f"[DRY-RUN {sess['label']}] {nm}({tk}) {qty:,}주 × {'시장가' if trde_tp == '03' else f'{price:,}원'}{unver_note}",
        }

    payload = {"ticker": tk, "qty": qty, "price": price, "trdeTp": trde_tp, "exchange": exchange}
    res = submit_kt10001(c, payload, token) if order_type == "live" else submit_kt03312(c, payload, token)
    res.update({
        "mode": c["mode"],
        "dryRun": False,
        "orderLabel": sess["label"],
        "ticker": tk,
        "name": nm,
        "qty": qty,
        "price": price,
        "estKrw": est_krw,
        "amountCapUnverified": amount_cap_unverified,
    })
    if res.get("ok"):
        st.setdefault("sells", {})[sell_key] = {
            "name": nm, "qty": qty, "price": price, "estKrw": est_krw, "ordNo": res.get("ordNo", ""), "ts": now_ts, "at": dt.strftime("%H:%M:%S")
        }
        if est_krw > 0:
            st["totalKrw"] += est_krw
        save_today_state(st)
        _READ_CACHE.clear()
        px_txt = "시장가" if trde_tp == "03" else f"{price:,}원"
        send_telegram(c, f"💸 [모모포트 키움 {sess['label']} 접수 · {c['mode'].upper()}]\n- {nm}({tk}): {qty:,}주 × {px_txt} (주문번호 {res.get('ordNo') or '-'})")
    return res


def process_cancel_order(c: dict, body: dict) -> dict:
    """미체결 주문 취소 (kt10003)"""
    orig_ord_no = str(body.get("origOrdNo") or body.get("ordNo") or "").strip()
    tk = _clean_ticker(body.get("ticker"))
    nm = str(body.get("name") or tk).strip()
    cncl_qty = max(0, int(body.get("qty") or 0))  # 0 = 잔량 전부 취소
    exchange = "NXT" if str(body.get("exchange") or "KRX").upper() == "NXT" else "KRX"

    if not orig_ord_no or len(tk) != 6:
        return {"ok": False, "error": "원주문번호와 6자리 종목코드가 필요합니다."}

    if c["dry_run"]:
        return {
            "ok": True,
            "mode": c["mode"],
            "dryRun": True,
            "origOrdNo": orig_ord_no,
            "ticker": tk,
            "name": nm,
            "ordNo": f"DRY-CNCL-{orig_ord_no}",
            "msg": f"[DRY-RUN 주문취소] {nm}({tk}) 원주문 {orig_ord_no} ({'전량' if cncl_qty == 0 else f'{cncl_qty:,}주'})",
        }

    try:
        token = get_kiwoom_token(c)
    except Exception as e:
        return {"ok": False, "error": str(e)}

    res = submit_kt10003(c, orig_ord_no, tk, cncl_qty, exchange, token)
    res.update({"mode": c["mode"], "dryRun": False, "origOrdNo": orig_ord_no, "ticker": tk, "name": nm})
    if res.get("ok"):
        _READ_CACHE.clear()
        send_telegram(c, f"🚫 [모모포트 키움 주문취소 · {c['mode'].upper()}]\n- {nm}({tk}) 원주문 {orig_ord_no} 취소 완료")
    return res




# ==============================================================================
# [v77.0] Pure-Stdlib TLS WebSocket Client (RFC 6455) + 24h Watch / Trailing Stop
# ==============================================================================
class SimpleWSClient:
    """Zero-dependency RFC 6455 TLS WebSocket client for Kiwoom REST API."""

    def __init__(self, url: str, timeout: float = 15.0):
        self.url = url
        self.timeout = timeout
        self.sock = None
        self._send_lock = threading.Lock()
        self.connected = False

    def connect(self):
        parsed = urllib.parse.urlparse(self.url)
        scheme = parsed.scheme.lower()
        host = parsed.hostname
        port = parsed.port or (443 if scheme == "wss" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query

        raw_sock = socket.create_connection((host, port), timeout=self.timeout)
        if scheme == "wss":
            ctx = ssl.create_default_context()
            self.sock = ctx.wrap_socket(raw_sock, server_hostname=host)
        else:
            self.sock = raw_sock
        self.sock.settimeout(self.timeout)

        ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
        host_hdr = f"{host}:{port}" if parsed.port else host
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host_hdr}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {ws_key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n"
            f"User-Agent: MOMOFORT-Relay/{VERSION}\r\n"
            f"\r\n"
        ).encode("utf-8")
        self.sock.sendall(req)

        resp = b""
        while b"\r\n\r\n" not in resp:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("WebSocket handshake closed unexpectedly")
            resp += chunk
            if len(resp) > 32768:
                raise ConnectionError("WebSocket handshake header too large")

        header_part = resp.split(b"\r\n\r\n", 1)[0].decode("utf-8", errors="ignore")
        status_line = header_part.splitlines()[0] if header_part else ""
        if " 101 " not in status_line:
            raise ConnectionError(f"WebSocket handshake rejected: {status_line}")

        self.connected = True
        self.sock.settimeout(30.0)

    def _recv_exact(self, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("WebSocket EOF")
            buf.extend(chunk)
        return bytes(buf)

    def _send_frame(self, opcode: int, payload: bytes):
        mask_key = os.urandom(4)
        length = len(payload)
        header = bytearray([0x80 | (opcode & 0x0F)])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask_key)
        masked = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
        with self._send_lock:
            if not self.sock:
                raise ConnectionError("WebSocket not connected")
            self.sock.sendall(bytes(header) + masked)

    def send_json(self, obj: dict):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send_frame(0x1, data)

    def send_pong(self, payload: bytes = b""):
        self._send_frame(0xA, payload[:125])

    def recv_text(self):
        """Returns decoded text frame, None on socket timeout, raises ConnectionError on close."""
        try:
            b1, b2 = self._recv_exact(2)
        except socket.timeout:
            return None
        opcode = b1 & 0x0F
        masked = (b2 & 0x80) != 0
        length = b2 & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._recv_exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._recv_exact(8))[0]
        mask_key = self._recv_exact(4) if masked else b""
        payload = self._recv_exact(length) if length > 0 else b""
        if masked:
            payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))

        if opcode == 0x8:  # Close
            self.connected = False
            raise ConnectionError("WebSocket closed by server")
        if opcode == 0x9:  # Ping
            self.send_pong(payload)
            return None
        if opcode == 0xA:  # Pong
            return None
        if opcode in (0x1, 0x2, 0x0):
            return payload.decode("utf-8", errors="ignore")
        return None

    def close(self):
        self.connected = False
        if self.sock:
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None


class KiwoomWatchManager:
    """
    24시간 실시간 감시 · 방어선 손절 · 트레일링 스탑 · 실시간 체결 알림 엔진
    - 기본값은 모든 종목 autoSell=False (알림만 발송, 종목별 수동 ON 시에만 자동 시장가 매도)
    - WebSocket(0B 주식체결, 00 주문체결, 04 잔고) + 장중 연결 끊김 시 REST 폴백 감시
    """

    def __init__(self):
        self._lock = threading.Lock()
        self.rules = {}      # ticker -> dict
        self.events = []     # recent 60 events (newest first)
        self.ws = None
        self.ws_connected = False
        self.ws_url = ""
        self.ws_last_msg_at = ""
        self.ws_error = ""
        self._subscribed_tickers = set()
        self._stop_evt = threading.Event()
        self._started = False
        self._last_save_ts = 0.0
        self._load_state()

    def _load_state(self):
        try:
            if os.path.exists(WATCH_FILE):
                raw = json.load(open(WATCH_FILE, "r", encoding="utf-8"))
                if isinstance(raw, dict):
                    self.rules = raw.get("rules", {}) if isinstance(raw.get("rules"), dict) else {}
                    self.events = raw.get("events", [])[:60] if isinstance(raw.get("events"), list) else []
        except Exception as e:
            print(f"[WatchManager] load error: {e}", flush=True)

    def _save_state_unlocked(self):
        try:
            os.makedirs(os.path.dirname(WATCH_FILE) or ".", exist_ok=True)
            tmp = WATCH_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"rules": self.rules, "events": self.events[:60]}, f, ensure_ascii=False, indent=2)
            os.replace(tmp, WATCH_FILE)
            self._last_save_ts = time.time()
        except Exception as e:
            print(f"[WatchManager] save error: {e}", flush=True)

    def _add_event_unlocked(self, ev_type: str, ticker: str, name: str, message: str, detail: str = ""):
        ev = {
            "at": now_kst().strftime("%Y-%m-%d %H:%M:%S KST"),
            "type": ev_type,
            "ticker": ticker,
            "name": name,
            "message": message,
            "detail": detail,
        }
        self.events.insert(0, ev)
        if len(self.events) > 60:
            self.events = self.events[:60]
        return ev

    def start(self):
        if self._started:
            return
        self._started = True
        threading.Thread(target=self._ws_loop, name="kiwoom-ws-watch", daemon=True).start()
        threading.Thread(target=self._fallback_poll_loop, name="kiwoom-fallback-watch", daemon=True).start()

    def _is_regular_market_hours(self, dt: datetime) -> bool:
        if dt.weekday() >= 5:
            return False
        hm = dt.hour * 100 + dt.minute
        return 900 <= hm <= 1520

    def _is_ws_active_window(self, dt: datetime) -> bool:
        if dt.weekday() >= 5:
            return False
        hm = dt.hour * 100 + dt.minute
        return 825 <= hm <= 1545

    def _ws_candidate_urls(self, c: dict) -> list:
        custom = os.environ.get("KIWOOM_WS_URL", "").strip()
        if custom:
            return [custom]
        host = "api.kiwoom.com" if c["mode"] == "real" else "mockapi.kiwoom.com"
        return [
            f"wss://{host}:10000/api/dostk/websocket",
            f"wss://{host}:10000/api/websocket",
        ]

    def _ws_loop(self):
        backoff = 5
        while not self._stop_evt.is_set():
            c = cfg()
            if not c["app_key"] or not c["secret_key"]:
                self.ws_error = "KIWOOM_APP_KEY/SECRET_KEY 미설정"
                time.sleep(15)
                continue

            ws = None
            try:
                token = get_kiwoom_token(c)
                last_err = ""
                for candidate_url in self._ws_candidate_urls(c):
                    try:
                        cand = SimpleWSClient(candidate_url, timeout=12.0)
                        cand.connect()
                        ws = cand
                        self.ws_url = candidate_url
                        break
                    except Exception as e:
                        last_err = f"{candidate_url}: {e}"
                if ws is None:
                    raise ConnectionError(last_err or "WebSocket 연결 실패")

                self.ws = ws
                ws.send_json({"trnm": "LOGIN", "token": token})
                self.ws_connected = True
                self.ws_error = ""
                self._subscribed_tickers = set()
                backoff = 5
                print(f"[WatchManager] WS connected: {self.ws_url}", flush=True)

                # Wait briefly for LOGIN ack, then subscribe 00/04 + watched 0B
                login_ok = False
                for _ in range(3):
                    txt = ws.recv_text()
                    if not txt:
                        continue
                    msg = json.loads(txt)
                    trnm = str(msg.get("trnm") or "").upper()
                    if trnm == "LOGIN":
                        rc = _to_int(msg.get("return_code"), 0)
                        if rc != 0:
                            invalidate_kiwoom_token(token)
                            raise ConnectionError(f"WS LOGIN 실패({rc}): {msg.get('return_msg')}")
                        login_ok = True
                        break
                    elif trnm == "PING":
                        ws.send_json(msg)

                if not login_ok:
                    print("[WatchManager] WS LOGIN ack timed out, proceeding with REG", flush=True)

                # Subscribe real-time order execution (00) & balance (04)
                ws.send_json({
                    "trnm": "REG",
                    "grp_no": "1",
                    "refresh": "1",
                    "data": [{"item": [""], "type": ["00", "04"]}],
                })
                self.sync_ws_subscriptions()

                while not self._stop_evt.is_set() and ws.connected:
                    txt = ws.recv_text()
                    if txt is None:
                        # Periodic subscription sync check
                        self.sync_ws_subscriptions()
                        continue
                    self.ws_last_msg_at = now_kst().strftime("%H:%M:%S KST")
                    try:
                        msg = json.loads(txt)
                    except Exception:
                        continue
                    self._handle_ws_message(c, ws, msg)

            except Exception as e:
                self.ws_connected = False
                self.ws_error = str(e)[:140]
                print(f"[WatchManager] WS disconnected ({self.ws_error}); retry in {backoff}s", flush=True)
            finally:
                if ws:
                    ws.close()
                self.ws = None
                self.ws_connected = False

            time.sleep(backoff)
            backoff = min(backoff * 2, 30)

    def sync_ws_subscriptions(self):
        ws = self.ws
        if not ws or not self.ws_connected:
            return
        with self._lock:
            active_tks = sorted([tk for tk, r in self.rules.items() if r.get("enabled")])
        active_set = set(active_tks)
        if active_set == self._subscribed_tickers:
            return
        try:
            if active_tks:
                ws.send_json({
                    "trnm": "REG",
                    "grp_no": "2",
                    "refresh": "0",
                    "data": [{"item": active_tks, "type": ["0B"]}],
                })
            else:
                ws.send_json({
                    "trnm": "REMOVE",
                    "grp_no": "2",
                    "data": [{"item": list(self._subscribed_tickers), "type": ["0B"]}],
                })
            self._subscribed_tickers = active_set
            print(f"[WatchManager] WS 0B subscribed: {active_tks}", flush=True)
        except Exception as e:
            print(f"[WatchManager] WS sync_sub error: {e}", flush=True)

    def _handle_ws_message(self, c: dict, ws: SimpleWSClient, msg: dict):
        trnm = str(msg.get("trnm") or "").upper()
        if trnm == "PING":
            try:
                ws.send_json(msg)
            except Exception:
                pass
            return
        if trnm != "REAL":
            return

        data_list = msg.get("data")
        if isinstance(data_list, dict):
            data_list = [data_list]
        if not isinstance(data_list, list):
            return

        for entry in data_list:
            if not isinstance(entry, dict):
                continue
            rtype = str(entry.get("type") or entry.get("name") or "").strip()
            item_cd = _clean_ticker(entry.get("item") or "")
            vals = entry.get("values") if isinstance(entry.get("values"), dict) else entry

            if rtype in ("0B", "주식체결"):
                price = abs(_to_int(vals.get("10") or vals.get("cur_prc") or vals.get("price")))
                if item_cd and price > 0:
                    self.evaluate_price_tick(c, item_cd, price, source="WS-0B")
            elif rtype in ("00", "주문체결"):
                self._handle_order_exec_event(c, vals)

    def _handle_order_exec_event(self, c: dict, vals: dict):
        ord_no = str(vals.get("9203") or vals.get("ord_no") or "").strip()
        tk = _clean_ticker(vals.get("9001") or vals.get("stk_cd") or "")
        nm = str(vals.get("302") or vals.get("stk_nm") or tk).strip()
        ord_status = str(vals.get("913") or "").strip()  # 접수 / 체결 / 확인
        side_txt = str(vals.get("905") or "").strip()    # +매수 / -매도
        exec_price = abs(_to_int(vals.get("910") or 0))
        exec_qty = abs(_to_int(vals.get("911") or 0))
        unfilled_qty = abs(_to_int(vals.get("902") or 0))

        if not ord_no and not tk:
            return
        if exec_qty > 0 or "체결" in ord_status:
            title = f"✅ [체결 알림] {nm}({tk}) {side_txt} {exec_qty:,}주 @ {exec_price:,}원"
            detail = f"주문 #{ord_no} · 상태 {ord_status or '체결'} · 미체결잔량 {unfilled_qty:,}주"
            with self._lock:
                self._add_event_unlocked("exec", tk, nm, title, detail)
                self._save_state_unlocked()
            _READ_CACHE.clear()
            send_telegram(c, f"{title}\n- {detail}")
        elif ord_status in ("접수", "확인", "거부"):
            title = f"📩 [주문 {ord_status}] {nm}({tk}) {side_txt}"
            detail = f"주문 #{ord_no} · 잔량 {unfilled_qty:,}주"
            with self._lock:
                self._add_event_unlocked("order", tk, nm, title, detail)
                self._save_state_unlocked()

    def _fallback_poll_loop(self):
        """장중 WebSocket 미연결 상태일 때 kt00018 보유 평가가격으로 30초 간격 안전 폴백 감시."""
        while not self._stop_evt.is_set():
            time.sleep(30)
            c = cfg()
            dt = now_kst()
            if not self._is_ws_active_window(dt):
                continue
            with self._lock:
                active_tks = [tk for tk, r in self.rules.items() if r.get("enabled")]
            if not active_tks:
                continue
            # WS가 최근 25초 내 정상 수신 중이면 폴백 불필요
            if self.ws_connected and self.ws_last_msg_at:
                continue
            try:
                snap = fetch_account_snapshot(c, force_refresh=True)
                if snap.get("ok"):
                    for h in snap.get("holdings", []):
                        tk = _clean_ticker(h.get("ticker"))
                        px = abs(_to_int(h.get("curPrice")))
                        if tk in active_tks and px > 0:
                            self.evaluate_price_tick(c, tk, px, source="REST-FALLBACK")
            except Exception as e:
                print(f"[WatchManager] fallback poll error: {e}", flush=True)

    def evaluate_price_tick(self, c: dict, ticker: str, price: int, source: str = "WS"):
        """핵심 방어선 손절 + 트레일링 스탑 평가 (thread-safe, 중복 매도 원천 차단)."""
        dt = now_kst()
        now_ts = time.time()
        tg_messages = []
        auto_sell_order = None

        with self._lock:
            rule = self.rules.get(ticker)
            if not rule or not rule.get("enabled"):
                return

            nm = rule.get("name") or ticker
            prev_price = _to_int(rule.get("lastPrice"), 0)
            rule["lastPrice"] = price
            rule["lastTickAt"] = dt.strftime("%H:%M:%S KST")

            avg_p = _to_int(rule.get("avgPrice"), 0)
            stop_p = _to_int(rule.get("stopPrice"), 0)
            weekly_stop_p = _to_int(rule.get("weeklyStopPrice"), 0)
            stop_type = str(rule.get("stopType") or "backstop").strip().lower()
            trail_act = _to_float(rule.get("trailActivatePct"), 0.0)
            trail_drop = _to_float(rule.get("trailDropPct"), 0.0)
            hwm = _to_int(rule.get("highWaterMark"), 0)

            dirty = False
            if price > hwm:
                rule["highWaterMark"] = price
                hwm = price
                dirty = True

            # 1) 트레일링 스탑 무장 확인
            if trail_act > 0 and trail_drop > 0 and avg_p > 0 and not rule.get("trailingArmed"):
                gain_pct = ((hwm - avg_p) / avg_p) * 100.0
                if gain_pct >= trail_act:
                    rule["trailingArmed"] = True
                    rule["wasAboveTrail"] = True
                    dirty = True
                    arm_px = int(round(hwm * (1.0 - trail_drop / 100.0)))
                    msg = f"🎯 [트레일링 무장] {nm}({ticker}) +{gain_pct:.1f}% 도달 (고점 {hwm:,}원 · 익절발동가 {arm_px:,}원)"
                    self._add_event_unlocked("trail_armed", ticker, nm, msg, f"source={source}")
                    tg_messages.append(msg)

            # 2) [v80.3] 하향 돌파(위 → 아래) 전용 이탈 조건 체크
            #    - 이미 기준가 아래에 머물거나, 아래에서 위로 올라오며 도달하는 경우에는 알림/매도 미발동
            #    - 기준가 위(> 기준가)에 있던 가격이 아래(<= 기준가)로 내려올 때만 1회 발동 후, 다시 위(> 기준가)로 회복해야 재무장
            trigger_reason = ""
            # [v81.87] 통합 ATR 방어선 정책 (update_data.py / worker.js / index.html 동일):
            # 1) 1차 방어선(2.5×ATR, weeklyStopPrice): 장중 이탈은 '경계' 알림 전용 (자동매도·이탈 확정 금지)
            # 2) 정규장 마감 확정(15:30 이후): 종가 < 방어선 × (1 - atrBufferPct) 일수 누적 → 1일차 '경계(1/2일)', 2거래일 연속 '이탈 확정(2/2일)'
            # 3) 3.5×ATR 급락 백스톱(hardStopPrice 또는 stopType=='backstop') 및 fixed 고정손절가: 장중 즉시 '이탈 확정' 허용
            hm_now = dt.hour * 100 + dt.minute
            today_key = dt.strftime("%Y-%m-%d")
            buf_pct = _to_float(rule.get("atrBufferPct"), ATR_STOP_BUFFER_PCT)
            confirm_days = max(1, _to_int(rule.get("atrConfirmDays"), ATR_STOP_CONFIRM_DAYS))
            hard_stop_p = _to_int(rule.get("hardStopPrice"), 0)
            eff_hard_p = hard_stop_p if hard_stop_p > 0 else (stop_p if stop_type in ("backstop", "fixed") else 0)
            eff_weekly_p = weekly_stop_p if weekly_stop_p > 0 else (stop_p if stop_type == "weekly" else 0)

            # (A) 급락 백스톱(3.5×ATR) / 고정 손절가 — 장중 즉시 이탈 확정 허용
            if eff_hard_p > 0:
                was_above_stop = rule.get("wasAboveStop")
                if was_above_stop is None:
                    was_above_stop = (prev_price > eff_hard_p) if prev_price > 0 else (price > eff_hard_p)
                    rule["wasAboveStop"] = was_above_stop
                    dirty = True
                if price > eff_hard_p:
                    if not was_above_stop:
                        rule["wasAboveStop"] = True
                        dirty = True
                elif was_above_stop:
                    rule["wasAboveStop"] = False
                    dirty = True
                    prev_txt = f"직전 {prev_price:,}원 → " if prev_price > eff_hard_p else ""
                    lbl = "고정 손절가" if stop_type == "fixed" else f"급락 백스톱({ATR_HARD_STOP_MULT}×ATR)"
                    trigger_reason = f"{lbl} 즉시 이탈 확정 ({prev_txt}현재가 {price:,}원 ≤ {eff_hard_p:,}원)"

            # (B) 1차 ATR 방어선(2.5×ATR) — 장중 '경계' 알림 전용 + 정규장 종가 0.5% 버퍼 2거래일 연속 이탈 확정
            if eff_weekly_p > 0:
                buf_threshold = int(round(eff_weekly_p * (1.0 - buf_pct)))
                if hm_now < 1530:
                    # 장중(09:00~15:29): 경계 알림만 1일 1회 발송 (절대 자동매도/이탈 확정 금지)
                    if price <= eff_weekly_p and rule.get("lastIntradayWarnDate") != today_key:
                        rule["lastIntradayWarnDate"] = today_key
                        dirty = True
                        wmsg = (
                            f"⚠️ [ATR 방어선 장중 경계] {nm}({ticker}) 현재 {price:,}원 ≤ 1차 방어선 {eff_weekly_p:,}원 "
                            f"(장중 경계 전용 · 정규장 종가 {buf_threshold:,}원 이하 {confirm_days}거래일 연속 시 이탈 확정)"
                        )
                        self._add_event_unlocked("atr_intraday_warn", ticker, nm, wmsg, f"source={source}")
                        tg_messages.append(wmsg)
                else:
                    # 정규장 마감 확정(15:30 이후): 거래일당 1회 종가 판정
                    if rule.get("lastCloseEvalDate") != today_key:
                        rule["lastCloseEvalDate"] = today_key
                        dirty = True
                        if price <= buf_threshold:
                            breach_days = _to_int(rule.get("atrBreachDays"), 0) + 1
                            rule["atrBreachDays"] = breach_days
                            if breach_days >= confirm_days:
                                cmsg = (
                                    f"🚨 [ATR 방어선 이탈 확정 ({breach_days}/{confirm_days}일)] {nm}({ticker}) "
                                    f"정규장 종가 {price:,}원 ≤ 버퍼 기준 {buf_threshold:,}원 (1차 방어선 {eff_weekly_p:,}원 -{buf_pct*100:.1f}%)"
                                )
                                self._add_event_unlocked("atr_close_confirmed", ticker, nm, cmsg, f"source={source}")
                                tg_messages.append(cmsg)
                                if not trigger_reason:
                                    trigger_reason = f"ATR 방어선 정규장 종가 {breach_days}/{confirm_days}일 연속 이탈 확정 ({price:,}원 ≤ {buf_threshold:,}원)"
                            else:
                                wmsg = (
                                    f"⚠️ [ATR 방어선 종가 경계 ({breach_days}/{confirm_days}일)] {nm}({ticker}) "
                                    f"정규장 종가 {price:,}원 ≤ 버퍼 기준 {buf_threshold:,}원 — 내일 정규장 종가 재이탈 시 이탈 확정"
                                )
                                self._add_event_unlocked("atr_close_warn", ticker, nm, wmsg, f"source={source}")
                                tg_messages.append(wmsg)
                        else:
                            if _to_int(rule.get("atrBreachDays"), 0) > 0:
                                rule["atrBreachDays"] = 0
                                rmsg = f"✅ [ATR 방어선 회복] {nm}({ticker}) 정규장 종가 {price:,}원 > 버퍼 기준 {buf_threshold:,}원 (연속 이탈 카운트 초기화)"
                                self._add_event_unlocked("atr_recovered", ticker, nm, rmsg, f"source={source}")

            if rule.get("trailingArmed") and trail_drop > 0 and hwm > 0:
                trail_stop_px = int(round(hwm * (1.0 - trail_drop / 100.0)))
                was_above_trail = rule.get("wasAboveTrail")
                if was_above_trail is None:
                    was_above_trail = (prev_price > trail_stop_px) if prev_price > 0 else (price > trail_stop_px)
                    rule["wasAboveTrail"] = was_above_trail
                    dirty = True
                if price > trail_stop_px:
                    if not was_above_trail:
                        rule["wasAboveTrail"] = True
                        dirty = True
                elif was_above_trail:
                    rule["wasAboveTrail"] = False
                    dirty = True
                    if not trigger_reason:
                        drop_pct = ((price - hwm) / hwm) * 100.0
                        trigger_reason = f"트레일링 스탑 하향 도달 (고점 {hwm:,}원 대비 {drop_pct:.1f}% · 기준 {trail_stop_px:,}원)"

            if trigger_reason and not rule.get("triggered"):
                if rule.get("autoSell"):
                    # 정규장(09:00~15:20) 내에서만 자동 시장가 매도 실행
                    if self._is_regular_market_hours(dt):
                        qty = max(0, _to_int(rule.get("qty"), 0))
                        ratio = _to_int(rule.get("sellRatio"), 100)
                        ratio = 50 if ratio == 50 else 100
                        sell_qty = max(1, int(round(qty * ratio / 100.0))) if qty > 0 else 0
                        if sell_qty > 0:
                            # 중복 매도 방지: 주문 호출 전에 triggered=True 디스크 영구 저장!
                            rule["triggered"] = True
                            rule["triggeredReason"] = trigger_reason
                            rule["triggeredAt"] = dt.strftime("%Y-%m-%d %H:%M:%S KST")
                            self._add_event_unlocked(
                                "auto_sell", ticker, nm,
                                f"⚡ [자동매도 발동] {nm}({ticker}) {sell_qty:,}주 시장가 매도",
                                trigger_reason
                            )
                            self._save_state_unlocked()
                            auto_sell_order = {
                                "ticker": ticker,
                                "name": nm,
                                "qty": sell_qty,
                                "price": 0,
                                "trdeTp": "03",
                                "exchange": "KRX",
                                "reason": trigger_reason,
                            }
                else:
                    # 기본 모드(알림만): 10분 쿨다운으로 텔레그램 + 화면 알림
                    last_alert = float(rule.get("alertCooldownTs") or 0.0)
                    if now_ts - last_alert >= 600:
                        rule["alertCooldownTs"] = now_ts
                        dirty = True
                        alert_msg = f"🚨 [감시 경보 · 알림모드] {nm}({ticker})\n- 사유: {trigger_reason}\n- 자동매도 OFF 상태이므로 모모포트에서 확인 후 매도해 주세요."
                        self._add_event_unlocked("alert", ticker, nm, f"🚨 {nm}({ticker}) {trigger_reason}", "자동매도 OFF (알림만)")
                        tg_messages.append(alert_msg)

            if dirty and (now_ts - self._last_save_ts >= 15.0 or tg_messages):
                self._save_state_unlocked()

        # Lock 해제 후 외부 네트워크 호출 (텔레그램 / 자동매도 주문)
        for tmsg in tg_messages:
            send_telegram(c, tmsg)

        if auto_sell_order:
            reason = auto_sell_order.pop("reason", "")
            res = process_sell_order(c, auto_sell_order)
            status_txt = f"주문번호 {res.get('ordNo') or '-'}" if res.get("ok") else f"실패: {res.get('error') or res.get('msg')}"
            result_msg = f"⚡ [자동매도 결과] {auto_sell_order['name']}({auto_sell_order['ticker']}) {auto_sell_order['qty']:,}주 시장가\n- 사유: {reason}\n- 결과: {status_txt}"
            with self._lock:
                self._add_event_unlocked("auto_sell_result", auto_sell_order["ticker"], auto_sell_order["name"],
                                         f"⚡ 자동매도 {'접수완료' if res.get('ok') else '실패'}: {auto_sell_order['name']}",
                                         status_txt)
                self._save_state_unlocked()
            send_telegram(c, result_msg)

    def get_snapshot(self, c: dict) -> dict:
        with self._lock:
            rules_list = sorted(self.rules.values(), key=lambda x: (not x.get("enabled"), x.get("ticker", "")))
            active_cnt = sum(1 for r in rules_list if r.get("enabled"))
            auto_cnt = sum(1 for r in rules_list if r.get("enabled") and r.get("autoSell"))
            return {
                "ok": True,
                "version": VERSION,
                "mode": c["mode"],
                "dryRun": c["dry_run"],
                "wsConnected": self.ws_connected,
                "wsUrl": self.ws_url,
                "wsLastMsgAt": self.ws_last_msg_at,
                "wsError": self.ws_error,
                "telegramConfigured": bool(c["tg_token"] and c["tg_chat"]),
                "activeCount": active_cnt,
                "autoSellCount": auto_cnt,
                "rules": rules_list,
                "events": self.events[:30],
            }

    def upsert_rule(self, c: dict, body: dict) -> dict:
        action = str(body.get("action") or "save").strip().lower()
        tk = _clean_ticker(body.get("ticker"))
        if len(tk) != 6:
            return {"ok": False, "error": "6자리 종목코드가 필요합니다."}

        with self._lock:
            if action == "delete":
                removed = self.rules.pop(tk, None)
                if removed:
                    self._add_event_unlocked("rule", tk, removed.get("name", tk), f"🗑️ {removed.get('name', tk)}({tk}) 감시 해제", "")
                self._save_state_unlocked()
                out = {"ok": True, "action": "delete", "ticker": tk}
            elif action == "rearm":
                rule = self.rules.get(tk)
                if not rule:
                    return {"ok": False, "error": "등록된 감시 규칙이 없습니다."}
                rule["triggered"] = False
                rule["triggeredReason"] = ""
                rule["triggeredAt"] = ""
                rule["alertCooldownTs"] = 0
                rule["enabled"] = True
                _lp = _to_int(rule.get("lastPrice"), 0)
                _sp = _to_int(rule.get("stopPrice"), 0)
                _hw = _to_int(rule.get("highWaterMark"), 0)
                _td = _to_float(rule.get("trailDropPct"), 0.0)
                _ts_px = int(round(_hw * (1.0 - _td / 100.0))) if (_td > 0 and _hw > 0) else 0
                rule["wasAboveStop"] = (_lp > _sp) if (_lp > 0 and _sp > 0) else None
                rule["wasAboveTrail"] = (_lp > _ts_px) if (_lp > 0 and _ts_px > 0) else None
                self._add_event_unlocked("rule", tk, rule.get("name", tk), f"🔄 {rule.get('name', tk)}({tk}) 감시 재무장 완료", "")
                self._save_state_unlocked()
                out = {"ok": True, "action": "rearm", "rule": rule}
            else:
                prev = self.rules.get(tk, {})
                nm = str(body.get("name") or prev.get("name") or tk).strip()[:40]
                cur_p = abs(_to_int(body.get("curPrice") or prev.get("lastPrice"), 0))
                avg_p = abs(_to_int(body.get("avgPrice") if body.get("avgPrice") is not None else prev.get("avgPrice"), 0))
                qty = max(0, _to_int(body.get("qty") if body.get("qty") is not None else prev.get("qty"), 0))
                stop_p = max(0, _to_int(body.get("stopPrice") if body.get("stopPrice") is not None else prev.get("stopPrice"), 0))
                weekly_stop_p = max(0, _to_int(body.get("weeklyStopPrice") if body.get("weeklyStopPrice") is not None else prev.get("weeklyStopPrice"), 0))
                hard_stop_p = max(0, _to_int(body.get("hardStopPrice") if body.get("hardStopPrice") is not None else prev.get("hardStopPrice"), 0))
                atr_buf_pct = max(0.0, min(0.05, _to_float(body.get("atrBufferPct") if body.get("atrBufferPct") is not None else prev.get("atrBufferPct"), ATR_STOP_BUFFER_PCT)))
                atr_confirm_days = max(1, min(5, _to_int(body.get("atrConfirmDays") if body.get("atrConfirmDays") is not None else prev.get("atrConfirmDays"), ATR_STOP_CONFIRM_DAYS)))
                atr_hard_mult = max(2.0, min(6.0, _to_float(body.get("atrHardStopMult") if body.get("atrHardStopMult") is not None else prev.get("atrHardStopMult"), ATR_HARD_STOP_MULT)))
                intraday_warn_only = bool(body.get("intradayWarnOnly") if body.get("intradayWarnOnly") is not None else prev.get("intradayWarnOnly", True))
                allow_intraday_hard = bool(body.get("allowIntradayExitOnlyOnHardStop") if body.get("allowIntradayExitOnlyOnHardStop") is not None else prev.get("allowIntradayExitOnlyOnHardStop", True))
                stop_type = str(body.get("stopType") or prev.get("stopType") or "backstop").strip().lower()
                if stop_type not in ("backstop", "fixed", "weekly"):
                    stop_type = "backstop"
                trail_act = max(0.0, min(200.0, _to_float(body.get("trailActivatePct") if body.get("trailActivatePct") is not None else prev.get("trailActivatePct"), 0.0)))
                trail_drop = max(0.0, min(50.0, _to_float(body.get("trailDropPct") if body.get("trailDropPct") is not None else prev.get("trailDropPct"), 0.0)))
                enabled = bool(body.get("enabled", True))
                # 기본값은 반드시 False (알림만)
                auto_sell = bool(body.get("autoSell", False))
                sell_ratio = 50 if _to_int(body.get("sellRatio"), 100) == 50 else 100
                hwm = max(cur_p, _to_int(prev.get("highWaterMark"), 0))

                rule = {
                    "ticker": tk,
                    "name": nm,
                    "enabled": enabled,
                    "autoSell": auto_sell,
                    "avgPrice": avg_p,
                    "qty": qty,
                    "stopPrice": stop_p,
                    "weeklyStopPrice": weekly_stop_p,
                    "hardStopPrice": hard_stop_p,
                    "atrBufferPct": round(atr_buf_pct, 4),
                    "atrConfirmDays": atr_confirm_days,
                    "atrHardStopMult": round(atr_hard_mult, 2),
                    "intradayWarnOnly": intraday_warn_only,
                    "allowIntradayExitOnlyOnHardStop": allow_intraday_hard,
                    "atrBreachDays": _to_int(prev.get("atrBreachDays"), 0),
                    "lastCloseEvalDate": str(prev.get("lastCloseEvalDate") or ""),
                    "lastIntradayWarnDate": str(prev.get("lastIntradayWarnDate") or ""),
                    "stopType": stop_type,
                    "trailActivatePct": round(trail_act, 2),
                    "trailDropPct": round(trail_drop, 2),
                    "sellRatio": sell_ratio,
                    "highWaterMark": hwm,
                    "trailingArmed": bool(prev.get("trailingArmed", False)) if not body.get("resetTrailing") else False,
                    "lastPrice": cur_p,
                    "lastTickAt": prev.get("lastTickAt", ""),
                    "triggered": False,
                    "triggeredReason": "",
                    "triggeredAt": "",
                    "alertCooldownTs": 0,
                    "wasAboveStop": (cur_p > stop_p) if (cur_p > 0 and stop_p > 0) else None,
                    "wasAboveTrail": (
                        (cur_p > int(round(hwm * (1.0 - trail_drop / 100.0))))
                        if (cur_p > 0 and trail_drop > 0 and hwm > 0)
                        else None
                    ),
                    "updatedAt": now_kst().strftime("%Y-%m-%d %H:%M:%S KST"),
                }
                # 저장 시 이미 트레일링 발동 조건을 충족했으면 자동 무장
                if trail_act > 0 and trail_drop > 0 and avg_p > 0 and hwm > 0:
                    if ((hwm - avg_p) / avg_p) * 100.0 >= trail_act:
                        rule["trailingArmed"] = True

                self.rules[tk] = rule
                mode_tag = f"⚡자동매도({sell_ratio}%)" if auto_sell else "🔔알림만"
                self._add_event_unlocked(
                    "rule", tk, nm,
                    f"🛡️ {nm}({tk}) 감시 {'저장' if enabled else '일시정지'} · {mode_tag}",
                    f"방어선 {stop_p:,}원 · 트레일링 +{trail_act}%/-{trail_drop}%"
                )
                self._save_state_unlocked()
                out = {"ok": True, "action": "save", "rule": rule}

        self.sync_ws_subscriptions()
        return out


WATCH_MGR = KiwoomWatchManager()



# =============================================================================
# [v80.0] 키움 REST API 종목 실시간 인텔리전스 (10호가 · 체결강도 · 프로그램매매 · 주요 거래원)
# - ka10004: 주식호가요청 (/api/dostk/mrkcond)
# - ka10046: 체결강도추이시간별요청 (/api/dostk/mrkcond)
# - ka90008: 종목시간별프로그램매매추이요청 (/api/dostk/mrkcond)
# - ka10002: 주식거래원요청 (/api/dostk/stkinfo)
# =============================================================================
_INTEL_CACHE = {}
_INTEL_LOCK = threading.Lock()
_INTEL_CACHE_TTL = 10.0
_FOREIGN_BROKERS = (
    "모건", "JP모건", "제이피모건", "골드만", "UBS", "씨티", "메릴린치",
    "CLSA", "노무라", "맥쿼리", "다이와", "홍콩상하이", "HSBC", "바클레이",
    "크레디트", "도이치", "BNP", "SG", "소시에테", "외국계", "BofA", "BoA",
)


def _to_abs_int(v) -> int:
    s = re.sub(r"[^0-9\-]", "", str(v or ""))
    if not s or s == "-":
        return 0
    try:
        return abs(int(s))
    except Exception:
        return 0


def _to_signed_float(v) -> float:
    s = re.sub(r"[^0-9.\-]", "", str(v or ""))
    if not s or s in ("-", ".", "-."):
        return 0.0
    try:
        return float(s)
    except Exception:
        return 0.0


def _first_list_in_dict(d: dict) -> list:
    if not isinstance(d, dict):
        return []
    for k, v in d.items():
        if isinstance(v, list) and v:
            return v
    return []


def _parse_orderbook_ka10004(data: dict) -> dict:
    if not isinstance(data, dict):
        return {"asks": [], "bids": [], "totalAskQty": 0, "totalBidQty": 0, "bidAskRatio": 0.0}
    ord_keys = [
        ("fpr", "fpr"),
        ("2th_pre", "2th_pre"),
        ("3th_pre", "3th_pre"),
        ("4th_pre", "4th_pre"),
        ("5th_pre", "5th_pre"),
    ]
    asks, bids = [], []
    for idx, (ak, bk) in enumerate(ord_keys, 1):
        ap = _to_abs_int(data.get(f"sel_{ak}_bid") or data.get(f"sel_hoga{idx}") or data.get(f"askp{idx}"))
        aq = _to_abs_int(data.get(f"sel_{ak}_req") or data.get(f"sel_req{idx}") or data.get(f"askp_rsqn{idx}"))
        if ap > 0:
            asks.append({"level": idx, "price": ap, "qty": aq})
        bp = _to_abs_int(data.get(f"buy_{bk}_bid") or data.get(f"buy_hoga{idx}") or data.get(f"bidp{idx}"))
        bq = _to_abs_int(data.get(f"buy_{bk}_req") or data.get(f"buy_req{idx}") or data.get(f"bidp_rsqn{idx}"))
        if bp > 0:
            bids.append({"level": idx, "price": bp, "qty": bq})
    tot_ask = _to_abs_int(data.get("tot_sel_req") or data.get("total_askp_rsqn") or sum(x["qty"] for x in asks))
    tot_bid = _to_abs_int(data.get("tot_buy_req") or data.get("total_bidp_rsqn") or sum(x["qty"] for x in bids))
    ratio = round((tot_bid / tot_ask) * 100, 1) if tot_ask > 0 else 0.0
    asks_sorted = sorted(asks, key=lambda x: -x["price"])
    bids_sorted = sorted(bids, key=lambda x: -x["price"])
    best_ask = asks_sorted[-1]["price"] if asks_sorted else 0
    best_bid = bids_sorted[0]["price"] if bids_sorted else 0
    spread = max(0, best_ask - best_bid) if (best_ask > 0 and best_bid > 0) else 0
    spread_pct = round((spread / best_bid) * 100.0, 2) if (spread > 0 and best_bid > 0) else 0.0
    return {
        "asks": asks_sorted,
        "bids": bids_sorted,
        "totalAskQty": tot_ask,
        "totalBidQty": tot_bid,
        "bidAskRatio": ratio,
        "spread": spread,
        "spreadPct": spread_pct,
    }


def _parse_strength_ka10046(data: dict) -> dict:
    rows = _first_list_in_dict(data)
    recent = []
    for r in rows[:6]:
        if not isinstance(r, dict):
            continue
        t_raw = re.sub(r"[^0-9]", "", str(r.get("cntr_tm") or r.get("tm") or r.get("stck_cntg_hour") or ""))
        t_fmt = f"{t_raw[:2]}:{t_raw[2:4]}" if len(t_raw) >= 4 else t_raw
        val = _to_signed_float(r.get("cntr_str") or r.get("cntr_str_5min") or r.get("strength"))
        cur_p = _to_abs_int(r.get("cur_prc") or r.get("stck_prpr"))
        if t_fmt or val > 0:
            recent.append({"t": t_fmt, "value": round(val, 2), "price": cur_p})
    cur_val = recent[0]["value"] if recent else round(_to_signed_float(data.get("cntr_str")), 2)
    return {"current": cur_val, "recent": recent}


def _parse_program_ka90008(data: dict) -> dict:
    rows = _first_list_in_dict(data)
    recent = []
    for r in rows[:6]:
        if not isinstance(r, dict):
            continue
        t_raw = re.sub(r"[^0-9]", "", str(r.get("tm") or r.get("cntr_tm") or r.get("dt") or ""))
        t_fmt = f"{t_raw[:2]}:{t_raw[2:4]}" if len(t_raw) >= 4 else t_raw
        # amt_qty_tp="0" (금액: 백만원 단위 -> /100 = 억원)
        net_mil = _to_signed_float(r.get("prm_netprps_amt") or r.get("prm_netprps_amt_irds") or r.get("netprps_amt") or r.get("prm_netprps_qty"))
        buy_mil = _to_signed_float(r.get("prm_buy_amt") or r.get("buy_amt"))
        sell_mil = _to_signed_float(r.get("prm_sell_amt") or r.get("sell_amt"))
        recent.append({
            "t": t_fmt,
            "netEok": round(net_mil / 100.0, 2),
            "buyEok": round(buy_mil / 100.0, 2),
            "sellEok": round(sell_mil / 100.0, 2),
        })
    top = recent[0] if recent else {"netEok": 0.0, "buyEok": 0.0, "sellEok": 0.0}
    return {
        "netEok": top["netEok"],
        "buyEok": top["buyEok"],
        "sellEok": top["sellEok"],
        "recent": recent,
    }


def _parse_brokers_ka10002(data: dict) -> dict:
    if not isinstance(data, dict):
        return {"buyers": [], "sellers": [], "foreignNetQty": 0}
    buyers, sellers = [], []
    foreign_net = 0
    for i in range(1, 6):
        b_name = str(data.get(f"buy_trde_ori_nm_{i}") or data.get(f"buy_trde_ori_{i}") or "").strip()
        b_qty = _to_abs_int(data.get(f"buy_trde_qty_{i}") or data.get(f"buy_qty_{i}"))
        if b_name:
            is_f = any(fb.lower() in b_name.lower() for fb in _FOREIGN_BROKERS)
            buyers.append({"rank": i, "name": b_name, "qty": b_qty, "isForeign": is_f})
            if is_f:
                foreign_net += b_qty
        s_name = str(data.get(f"sel_trde_ori_nm_{i}") or data.get(f"sel_trde_ori_{i}") or "").strip()
        s_qty = _to_abs_int(data.get(f"sel_trde_qty_{i}") or data.get(f"sel_qty_{i}"))
        if s_name:
            is_f = any(fb.lower() in s_name.lower() for fb in _FOREIGN_BROKERS)
            sellers.append({"rank": i, "name": s_name, "qty": s_qty, "isForeign": is_f})
            if is_f:
                foreign_net -= s_qty
    return {"buyers": buyers, "sellers": sellers, "foreignNetQty": foreign_net}


def _kiwoom_tr_err(res: dict) -> str:
    if not isinstance(res, dict):
        return "응답 없음"
    if res.get("error"):
        return str(res["error"])
    data = res.get("data")
    if not isinstance(data, dict):
        return "빈 응답"
    rc = data.get("return_code")
    if rc not in (None, 0, "0"):
        return str(data.get("return_msg") or f"return_code={rc}")
    return ""


def _latest_weekday_ymd(dt: datetime, back_days: int = 0) -> str:
    d = dt - timedelta(days=back_days)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d.strftime("%Y%m%d")


def fetch_stock_intel(c: dict, ticker: str, force_refresh: bool = False) -> dict:
    tk = _clean_ticker(ticker)
    if not tk or not re.match(r"^(?=[0-9A-Z]{6}$)(?=.*\d)[0-9A-Z]{6}$", tk):
        return {"ok": False, "error": "유효하지 않은 국내 종목코드입니다."}
    now_ts = time.time()
    with _INTEL_LOCK:
        cached = _INTEL_CACHE.get(tk)
        if cached and not force_refresh and (now_ts - cached["ts"]) < _INTEL_CACHE_TTL:
            return cached["data"]

    try:
        token = get_kiwoom_token(c)
    except Exception as e:
        return {"ok": False, "error": f"키움 토큰 발급 실패: {e}"}

    dt_now = now_kst()
    pg_ymd = _latest_weekday_ymd(dt_now, back_days=1 if (dt_now.weekday() < 5 and dt_now.hour < 9) else 0)
    errors = {}

    # 4개 시세 TR 병렬 조회 (키움 시세 TR 초당 5회 제한 이내, 응답속도 ~3배 단축)
    def _call(ep, api_id, body):
        return _post_kiwoom_api(c, ep, api_id, body, token, throttle_acnt=False)

    with ThreadPoolExecutor(max_workers=4) as ex:
        f_ob = ex.submit(_call, "/api/dostk/mrkcond", "ka10004", {"stk_cd": tk})
        f_st = ex.submit(_call, "/api/dostk/mrkcond", "ka10046", {"stk_cd": tk})
        f_pg = ex.submit(_call, "/api/dostk/mrkcond", "ka90008", {"amt_qty_tp": "0", "stk_cd": tk, "date": pg_ymd})
        f_br = ex.submit(_call, "/api/dostk/stkinfo", "ka10002", {"stk_cd": tk})
        r_ob, r_st, r_pg, r_br = f_ob.result(), f_st.result(), f_pg.result(), f_br.result()

    for key, res in (("orderbook", r_ob), ("strength", r_st), ("program", r_pg), ("brokers", r_br)):
        err_msg = _kiwoom_tr_err(res)
        if err_msg:
            errors[key] = err_msg

    # 모든 TR이 실패한 경우 캐시 오염 방지 + ok=False 반환
    if len(errors) >= 4:
        first_err = next(iter(errors.values()), "키움 시세 조회 실패")
        return {"ok": False, "error": f"키움 실시간 조회 실패: {first_err}", "partialErrors": errors}

    parsed_pg = _parse_program_ka90008(r_pg.get("data") or {})
    # 공휴일 등으로 오늘 프로그램 데이터가 비어 있으면 직전 영업일 1회 보조 조회
    if not parsed_pg.get("recent") and "program" not in errors:
        prev_ymd = _latest_weekday_ymd(dt_now, back_days=1 if dt_now.weekday() < 5 else 3)
        if prev_ymd != pg_ymd:
            r_pg2 = _call("/api/dostk/mrkcond", "ka90008", {"amt_qty_tp": "0", "stk_cd": tk, "date": prev_ymd})
            if not _kiwoom_tr_err(r_pg2):
                parsed_pg2 = _parse_program_ka90008(r_pg2.get("data") or {})
                if parsed_pg2.get("recent"):
                    parsed_pg = parsed_pg2

    out = {
        "ok": True,
        "ticker": tk,
        "updatedAt": now_kst().strftime("%H:%M:%S KST"),
        "orderbook": _parse_orderbook_ka10004(r_ob.get("data") or {}),
        "strength": _parse_strength_ka10046(r_st.get("data") or {}),
        "program": parsed_pg,
        "brokers": _parse_brokers_ka10002(r_br.get("data") or {}),
        "partialErrors": errors,
    }
    with _INTEL_LOCK:
        _INTEL_CACHE[tk] = {"ts": now_ts, "data": out}
        if len(_INTEL_CACHE) > 120:
            oldest_k = min(_INTEL_CACHE.keys(), key=lambda k: _INTEL_CACHE[k]["ts"])
            _INTEL_CACHE.pop(oldest_k, None)
    return out


class RelayHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        print(f"[{now_kst().strftime('%H:%M:%S')}] {fmt % args}", flush=True)

    def _send_json(self, code: int, obj: dict):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _auth_ok(self, c: dict) -> bool:
        sec = c["relay_secret"]
        hdr = (self.headers.get("X-Relay-Secret") or "").strip()
        return bool(sec and hdr and hmac.compare_digest(sec, hdr))

    def _read_json_body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(min(length, 65536)).decode("utf-8", errors="ignore")
            return json.loads(raw or "{}"), None
        except Exception:
            return None, "Invalid JSON"

    def do_GET(self):
        c = cfg()
        if not self._auth_ok(c):
            return self._send_json(401, {"ok": False, "error": "Unauthorized"})
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        force_refresh = (qs.get("refresh", ["0"])[0] in ("1", "true", "yes"))

        if parsed.path == "/health":
            dt = now_kst()
            sess = get_order_session(dt, side="buy")
            st = load_today_state(dt.strftime("%Y-%m-%d"))
            return self._send_json(200, {
                "ok": True,
                "version": VERSION,
                "mode": c["mode"],
                "dryRun": c["dry_run"],
                "orderType": sess["orderType"],
                "orderLabel": sess["label"],
                "withinWindow": sess["withinWindow"],
                "todayCount": len(st["tickers"]),
                "todayTotalKrw": st["totalKrw"],
                "maxOrderKrw": c["max_order_krw"],
                "maxDailyKrw": c["max_daily_krw"],
                "maxOrderQty": c["max_order_qty"],
                "features": ["reserve-buy", "account", "orders", "sell", "cancel", "watch", "ws-realtime", "intel"],
            })

        if parsed.path == "/account":
            out = fetch_account_snapshot(c, force_refresh=force_refresh)
            return self._send_json(200 if out.get("ok") else 502, out)

        if parsed.path == "/orders":
            out = fetch_orders_and_diary(c, force_refresh=force_refresh)
            return self._send_json(200 if out.get("ok") else 502, out)

        if parsed.path == "/watch":
            return self._send_json(200, WATCH_MGR.get_snapshot(c))

        if parsed.path == "/intel":
            tk = (qs.get("ticker", [""])[0] or "").strip().upper()
            out = fetch_stock_intel(c, tk, force_refresh=force_refresh)
            return self._send_json(200 if out.get("ok") else 400, out)

        return self._send_json(404, {"ok": False, "error": "Not Found"})

    def do_POST(self):
        c = cfg()
        if not self._auth_ok(c):
            return self._send_json(401, {"ok": False, "error": "Unauthorized"})
        parsed = urllib.parse.urlparse(self.path)
        body, err = self._read_json_body()
        if err:
            return self._send_json(400, {"ok": False, "error": err})

        if parsed.path == "/reserve-buy":
            orders = body.get("orders")
            if not isinstance(orders, list) or not orders:
                return self._send_json(400, {"ok": False, "error": "주문 목록이 비어 있습니다."})
            out = process_reserve_orders(c, orders)
            return self._send_json(200 if out.get("ok") else 400, out)

        if parsed.path == "/sell":
            out = process_sell_order(c, body)
            return self._send_json(200 if out.get("ok") else 400, out)

        if parsed.path == "/cancel":
            out = process_cancel_order(c, body)
            return self._send_json(200 if out.get("ok") else 400, out)

        if parsed.path == "/watch/rule":
            out = WATCH_MGR.upsert_rule(c, body)
            return self._send_json(200 if out.get("ok") else 400, out)

        if parsed.path == "/watch/test-telegram":
            if not c["tg_token"] or not c["tg_chat"]:
                return self._send_json(400, {
                    "ok": False,
                    "error": "오라클 서버 .env에 TELEGRAM_BOT_TOKEN과 TELEGRAM_CHAT_ID가 아직 설정되지 않았습니다."
                })
            try:
                msg = (
                    f"🛡️ [모모포트 24h 자동감시 테스트]\n"
                    f"- 서버: Kiwoom Relay {VERSION} ({c['mode'].upper()})\n"
                    f"- 시각: {now_kst().strftime('%Y-%m-%d %H:%M:%S KST')}\n"
                    f"- 텔레그램 알림 연동이 정상 작동합니다!"
                )
                url = f"https://api.telegram.org/bot{c['tg_token']}/sendMessage"
                payload = json.dumps({"chat_id": c["tg_chat"], "text": msg}).encode("utf-8")
                req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(req, timeout=8) as resp:
                    if getattr(resp, "status", 200) == 200:
                        return self._send_json(200, {"ok": True, "msg": "텔레그램 테스트 메시지를 발송했습니다."})
                return self._send_json(502, {"ok": False, "error": "텔레그램 응답 오류"})
            except Exception as e:
                return self._send_json(502, {"ok": False, "error": f"텔레그램 발송 실패: {e}"})

        return self._send_json(404, {"ok": False, "error": "Not Found"})


def main():
    load_dotenv(os.environ.get("ENV_FILE", "/opt/kiwoom-relay/.env"))
    c = cfg()
    if not c["relay_secret"]:
        raise SystemExit("RELAY_SECRET 환경변수를 .env에 설정해 주세요.")
    WATCH_MGR.start()
    srv = ThreadingHTTPServer((c["host"], c["port"]), RelayHandler)
    print(f"[Kiwoom Relay {VERSION}] Listening on http://{c['host']}:{c['port']} (mode={c['mode']}, dry_run={c['dry_run']})", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
