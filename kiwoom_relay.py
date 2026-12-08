#!/usr/bin/env python3
"""
MOMOFORT Kiwoom REST API Auto-Order Relay Server (v73.10)
- Runs on Oracle Cloud Always Free Ubuntu VM (127.0.0.1:8787 behind Cloudflare Tunnel)
- Zero external pip dependencies (Python 3 stdlib only)
- Official Kiwoom REST API:
    * OAuth2 Token: POST /oauth2/token (au10001)
    * Intraday Regular Buy (08:30~15:30 KST Mon-Fri): POST /api/dostk/ordr (api-id: kt10000)
    * After-hours Reserved Buy (16:00~07:30 KST):     POST /api/dostk/ordr (api-id: kt03311)
- Built-in 5-layer safety guards:
    1) Constant-time X-Relay-Secret authentication
    2) Localhost-only bind (127.0.0.1)
    3) DRY_RUN=true default + mock/real server switch
    4) Per-order & daily KRW caps + same-day duplicate (session:ticker@price) block
    5) KST session auto-routing + optional Telegram receipt
"""
import hmac
import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KST = timezone(timedelta(hours=9))
STATE_FILE = os.environ.get("STATE_FILE", "/opt/kiwoom-relay/today_orders.json")

_TOKEN_CACHE = {"token": "", "expires_ts": 0.0}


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
        "max_order_krw": int(os.environ.get("MAX_ORDER_KRW", "5000000")),
        "max_daily_krw": int(os.environ.get("MAX_DAILY_KRW", "15000000")),
        "allow_anytime_dryrun": os.environ.get("ALLOW_ANYTIME_DRYRUN", "true").strip().lower() not in ("0", "false", "no"),
        "tg_token": os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(),
        "tg_chat": os.environ.get("TELEGRAM_CHAT_ID", "").strip(),
        "host": os.environ.get("RELAY_HOST", "127.0.0.1").strip(),
        "port": int(os.environ.get("RELAY_PORT", "8787")),
    }


def now_kst() -> datetime:
    return datetime.now(KST)


def get_order_session(dt: datetime) -> dict:
    """현재 시각(KST)에 따라 장중 일반매수(kt10000) / 장외 예약매수(kt03311) 자동 판별"""
    wd = dt.weekday()  # 0=Mon .. 6=Sun
    hm = dt.hour * 100 + dt.minute
    if wd < 5 and 830 <= hm <= 1530:
        return {
            "orderType": "live",
            "apiId": "kt10000",
            "label": "장중 일반매수",
            "withinWindow": True,
        }
    if (hm >= 1600) or (hm <= 730):
        return {
            "orderType": "reserve",
            "apiId": "kt03311",
            "label": "장외 예약매수",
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
                return data
    except Exception:
        pass
    return {"date": today_key, "tickers": {}, "totalKrw": 0}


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


def get_kiwoom_token(c: dict) -> str:
    now_ts = time.time()
    if _TOKEN_CACHE["token"] and _TOKEN_CACHE["expires_ts"] > now_ts + 120:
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
    _TOKEN_CACHE["expires_ts"] = now_ts + 3600 * 6
    return token


def _post_kiwoom_order(c: dict, api_id: str, body: dict, token: str, order_type: str) -> dict:
    url = f"{c['base_url']}/api/dostk/ordr"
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
        with urllib.request.urlopen(req, timeout=10) as resp:
            j = json.loads(resp.read().decode("utf-8", errors="ignore"))
    except urllib.error.HTTPError as he:
        err_txt = he.read().decode("utf-8", errors="ignore")[:300]
        return {"ok": False, "orderType": order_type, "apiId": api_id, "msg": f"HTTP {he.code}: {err_txt}"}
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
        "stk_cd": str(order["ticker"]).zfill(6),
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
        "stk_cd": str(order["ticker"]).zfill(6),
        "ord_qty": str(int(order["qty"])),
        "ord_uv": "" if trde_tp == "03" else str(int(order["price"])),
        "dmst_stex_tp": str(order.get("exchange") or "KRX").upper(),
    }
    return _post_kiwoom_order(c, "kt03311", body, token, "reserve")


def process_reserve_orders(c: dict, orders: list) -> dict:
    dt = now_kst()
    today_key = dt.strftime("%Y-%m-%d")
    sess = get_order_session(dt)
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
        tk = re.sub(r"[^0-9]", "", str(raw.get("ticker") or "")).zfill(6)
        nm = str(raw.get("name") or tk).strip()
        qty = int(raw.get("qty") or 0)
        price = int(round(float(raw.get("price") or 0)))
        trde_tp = str(raw.get("trdeTp") or "00").zfill(2)
        est_krw = qty * max(price, 0)

        if len(tk) != 6 or qty <= 0 or (trde_tp != "03" and price <= 0):
            results.append({"ticker": tk, "name": nm, "ok": False, "msg": "종목코드·수량·단가 오류"})
            continue
        dup_key = f"{order_type}:{tk}@{price}"
        if dup_key in st["tickers"] and not c["dry_run"]:
            results.append({"ticker": tk, "name": nm, "ok": False, "msg": f"금일 동일 단가({price:,}원) 중복 주문 차단"})
            continue
        if est_krw > c["max_order_krw"]:
            results.append({"ticker": tk, "name": nm, "ok": False, "msg": f"종목당 상한({c['max_order_krw']:,}원) 초과"})
            continue
        if st["totalKrw"] + est_krw > c["max_daily_krw"]:
            results.append({"ticker": tk, "name": nm, "ok": False, "msg": f"일일 누적 상한({c['max_daily_krw']:,}원) 초과"})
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
        time.sleep(0.25)  # 초당 5회 유량 여유 준수

    if ok_lines and not c["dry_run"]:
        save_today_state(st)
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

    def do_GET(self):
        c = cfg()
        if not self._auth_ok(c):
            return self._send_json(401, {"ok": False, "error": "Unauthorized"})
        if self.path.startswith("/health"):
            dt = now_kst()
            sess = get_order_session(dt)
            st = load_today_state(dt.strftime("%Y-%m-%d"))
            return self._send_json(200, {
                "ok": True,
                "mode": c["mode"],
                "dryRun": c["dry_run"],
                "orderType": sess["orderType"],
                "orderLabel": sess["label"],
                "withinWindow": sess["withinWindow"],
                "todayCount": len(st["tickers"]),
                "todayTotalKrw": st["totalKrw"],
                "maxOrderKrw": c["max_order_krw"],
                "maxDailyKrw": c["max_daily_krw"],
            })
        return self._send_json(404, {"ok": False, "error": "Not Found"})

    def do_POST(self):
        c = cfg()
        if not self._auth_ok(c):
            return self._send_json(401, {"ok": False, "error": "Unauthorized"})
        if self.path.startswith("/reserve-buy"):
            try:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(min(length, 65536)).decode("utf-8", errors="ignore")
                body = json.loads(raw or "{}")
            except Exception:
                return self._send_json(400, {"ok": False, "error": "Invalid JSON"})
            orders = body.get("orders")
            if not isinstance(orders, list) or not orders:
                return self._send_json(400, {"ok": False, "error": "주문 목록이 비어 있습니다."})
            out = process_reserve_orders(c, orders)
            return self._send_json(200 if out.get("ok") else 400, out)
        return self._send_json(404, {"ok": False, "error": "Not Found"})


def main():
    load_dotenv(os.environ.get("ENV_FILE", "/opt/kiwoom-relay/.env"))
    c = cfg()
    if not c["relay_secret"]:
        raise SystemExit("RELAY_SECRET 환경변수를 .env에 설정해 주세요.")
    srv = ThreadingHTTPServer((c["host"], c["port"]), RelayHandler)
    print(f"[Kiwoom Relay v73.10] Listening on http://{c['host']}:{c['port']} (mode={c['mode']}, dry_run={c['dry_run']})", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
