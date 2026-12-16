#!/usr/bin/env python3
"""MOMOFORT 데일리 브리프 — 숫자·차트 중심, 발행 전 수치 검증 게이트 탑재.

데이터 소스 (단일 기준 시점 고정)
- momofort.com/data.json : 주봉 정배열 비율, 시장 체온, 초입 전이/명단, 업종 상대강도
- Naver fchart (KOSPI/KOSDAQ) : KRX 15:30 정규장 공식 일봉 (결측일 없음)
- Naver FX_USDKRW : 원/달러 일별 종가 단일 출처
- Yahoo Finance chart API : 글로벌 선행지표(선물·VIX·SOX·미10년물·WTI) 일봉

안전장치
- 종가 확정(priceSession == CLOSED & priceDate == 오늘 KST) 전 생성 금지.
- 모든 등락률은 직전 거래일 종가 대비 (당일-전일)/전일*100, 날짜 명시 대조.
- ONSET_TRANSITIONS entered/exited 방향·실재·개수 전수 assert.
- 발행 전 자동 검증 게이트(톤 일치, 실재, 수치 대조, 개수, 결측, 날짜) 통과 시에만
  output/YYYYMMDD/에 기록. 실패 시 output/failed/에 디버그 보관 후 중단·텔레그램 알림.
"""
import argparse
import html
import json
import math
import os
import re
import shutil
import sys
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch
import numpy as np
import requests

KST = ZoneInfo("Asia/Seoul")
UA_STR = "Mozilla/5.0 (compatible; Google-Agent; +https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)"
UA = {"User-Agent": UA_STR}
MOMOFORT_DATA_URL = "https://momofort.com/data.json"
NAVER_FCHART_URL = "https://fchart.stock.naver.com/sise.nhn"
NAVER_FX_PRICES_URL = "https://m.stock.naver.com/front-api/marketIndex/prices"
YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"

# 한국 증시 공휴일 (2025~2027 주요 휴장일 — 직전 거래일 공백 검증용)
KRX_HOLIDAYS = {
    "2025-01-01", "2025-01-27", "2025-01-28", "2025-01-29", "2025-01-30",
    "2025-03-03", "2025-05-01", "2025-05-05", "2025-05-06", "2025-06-03",
    "2025-06-06", "2025-08-15", "2025-10-03", "2025-10-06", "2025-10-07",
    "2025-10-08", "2025-10-09", "2025-12-25", "2025-12-31",
    "2026-01-01", "2026-02-16", "2026-02-17", "2026-02-18", "2026-03-02",
    "2026-05-01", "2026-05-05", "2026-05-25", "2026-06-03", "2026-08-17",
    "2026-09-24", "2026-09-25", "2026-10-05", "2026-10-09", "2026-12-25",
    "2026-12-31",
    "2027-01-01", "2027-02-08", "2027-02-09", "2027-03-01", "2027-05-05",
    "2027-05-13", "2027-06-07", "2027-08-16", "2027-09-14", "2027-09-15",
    "2027-09-16", "2027-10-04", "2027-10-11", "2027-12-27", "2027-12-31",
}


class BriefValidationError(Exception):
    """발행 전 검증 실패 예외 — 기대값·실제값·기준 시점을 구조화해 보관."""
    def __init__(self, check_name, message, expected=None, actual=None, meta=None):
        super().__init__(message)
        self.check_name = check_name
        self.message = message
        self.expected = expected
        self.actual = actual
        self.meta = meta or {}


# ---------- 디자인 시스템 ----------
NAVY, BG, CARD, BORDER = "#10233F", "#F4F6F9", "#FFFFFF", "#E2E8F0"
INK, MUTED = "#101828", "#667085"
UP, DOWN, AMBER, TEAL = "#D92D20", "#175CD3", "#B54708", "#027A48"
import matplotlib.font_manager as _fm
_avail = {f.name for f in _fm.fontManager.ttflist}
_font = next((f for f in ["Malgun Gothic", "AppleGothic", "Noto Sans CJK KR",
                          "Noto Sans CJK JP", "NanumGothic"] if f in _avail), "DejaVu Sans")
plt.rcParams["font.family"] = _font
plt.rcParams["axes.unicode_minus"] = False
W, H = 16.0, 10.0  # 1600x1000 @100dpi


# ---------- 날짜 · 거래일 유틸 (Asia/Seoul 고정) ----------
def now_kst() -> datetime:
    return datetime.now(KST)


def is_krx_trading_day(d: date) -> bool:
    if d.weekday() >= 5:
        return False
    return d.isoformat() not in KRX_HOLIDAYS


def expected_prev_krx_trading_day(d_str: str) -> str:
    d = date.fromisoformat(d_str) - timedelta(days=1)
    while not is_krx_trading_day(d):
        d -= timedelta(days=1)
    return d.isoformat()


def send_telegram_alert(title: str, lines: list[str]) -> bool:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    text = "\n".join([f"[MOMOFORT 숫자보장 중단] {title}", *lines])
    print(text, file=sys.stderr)
    if not token or not chat_id:
        return False
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text},
            timeout=15,
        )
        return r.ok
    except Exception as e:
        print(f"[경고] 텔레그램 알림 전송 실패: {e}", file=sys.stderr)
        return False


# ---------- 수집 ----------
# (표시명, 소스, 심볼, 소수자리)
SERIES = [
    ("코스피", "naver_fchart", "KOSPI", 2),
    ("코스닥", "naver_fchart", "KOSDAQ", 2),
    ("원/달러", "naver_fx", "FX_USDKRW", 2),
    ("VIX", "yahoo", "^VIX", 2),
    ("S&P500 선물", "yahoo", "ES=F", 2),
    ("나스닥100 선물", "yahoo", "NQ=F", 2),
    ("필라델피아 반도체", "yahoo", "^SOX", 2),
    ("미 10년물 금리", "yahoo", "^TNX", 2),
    ("WTI", "yahoo", "CL=F", 2),
]


def _num(s, default=None):
    if s is None:
        return default
    m = re.search(r"-?[\d,]+\.?\d*", str(s))
    return float(m.group().replace(",", "")) if m else default


def fetch_naver_fchart(symbol: str, count: int = 500) -> list[dict]:
    """KRX 15:30 공식 일봉(코스피·코스닥). 날짜(YYYY-MM-DD) 명시 포함."""
    r = requests.get(
        NAVER_FCHART_URL,
        params={"symbol": symbol, "timeframe": "day", "count": str(count), "requestType": "0"},
        headers=UA,
        timeout=20,
    )
    r.raise_for_status()
    root = ET.fromstring(r.text)
    rows = []
    for el in root.findall(".//item"):
        parts = el.attrib.get("data", "").split("|")
        if len(parts) < 5:
            continue
        ymd = parts[0].strip()
        if len(ymd) != 8 or not ymd.isdigit():
            continue
        try:
            o, h, l, c = float(parts[1]), float(parts[2]), float(parts[3]), float(parts[4])
        except ValueError:
            continue
        if any(math.isnan(x) or x <= 0 for x in (o, h, l, c)):
            continue
        d_str = f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:8]}"
        ts = int(datetime(int(ymd[:4]), int(ymd[4:6]), int(ymd[6:8]), 15, 30, tzinfo=KST).timestamp())
        rows.append({"date": d_str, "ts": ts, "o": o, "h": h, "l": l, "c": c})
    if len(rows) < 250:
        raise ValueError(f"Naver fchart {symbol}: 일봉 부족 ({len(rows)}개)")
    return _dedupe_sort_rows(rows)


def fetch_naver_fx(reuters_code: str = "FX_USDKRW") -> list[dict]:
    """원/달러 단일 출처 일별 종가(Naver FX) + 장기 이평/ATR용 과거 시계열 보강."""
    fx_by_date = {}
    for page in range(1, 5):
        r = requests.get(
            NAVER_FX_PRICES_URL,
            params={"category": "exchange", "reutersCode": reuters_code, "page": str(page)},
            headers=UA,
            timeout=15,
        )
        r.raise_for_status()
        payload = r.json()
        items = payload.get("result") or []
        if not items:
            break
        for it in items:
            d_str = str(it.get("localTradedAt", ""))[:10]
            cp = _num(it.get("closePrice"))
            if len(d_str) == 10 and cp is not None and cp > 0:
                ts = int(datetime.fromisoformat(d_str).replace(hour=15, minute=30, tzinfo=KST).timestamp())
                fx_by_date[d_str] = {
                    "date": d_str, "ts": ts, "o": cp, "h": cp, "l": cp, "c": cp,
                    "source": "naver_fx",
                }
    if len(fx_by_date) < 5:
        raise ValueError(f"Naver FX {reuters_code}: 일별 종가 부족 ({len(fx_by_date)}개)")

    # 20~240일 이평·ATR 계산을 위해 Yahoo KRW=X 과거 일봉을 '이전 구간'에만 보강
    # (최근 2거래일 종가·등락률은 100% 단일 Naver FX 출처만 사용)
    merged = {}
    try:
        y_rows = fetch_yahoo("KRW=X", tz_override=KST)
        for row in y_rows:
            merged[row["date"]] = row
    except Exception:
        pass
    for d_str, row in fx_by_date.items():
        if d_str in merged:
            # 고저가 폭은 참고하되 종가는 단일 출처(Naver FX)로 고정
            old = merged[d_str]
            row["o"] = old["o"]
            row["h"] = max(old["h"], row["c"])
            row["l"] = min(old["l"], row["c"])
        merged[d_str] = row
    rows = _dedupe_sort_rows(list(merged.values()))
    if len(rows) < 250:
        raise ValueError(f"원/달러 일봉 부족 ({len(rows)}개)")
    return rows


def fetch_yahoo(symbol: str, tz_override=None) -> list[dict]:
    r = requests.get(
        YAHOO_CHART_URL.format(symbol=symbol),
        params={"range": "2y", "interval": "1d"},
        headers=UA,
        timeout=20,
    )
    r.raise_for_status()
    res = r.json()["chart"]["result"][0]
    meta = res.get("meta", {})
    tz_name = meta.get("exchangeTimezoneName") or "UTC"
    try:
        ex_tz = tz_override or ZoneInfo(tz_name)
    except Exception:
        ex_tz = KST
    q = res["indicators"]["quote"][0]
    rows = []
    for ts, o, h, l, c in zip(res["timestamp"], q["open"], q["high"], q["low"], q["close"]):
        if None in (o, h, l, c):
            continue
        if any(math.isnan(x) for x in (o, h, l, c)):
            continue
        d_str = datetime.fromtimestamp(ts, ex_tz).strftime("%Y-%m-%d")
        rows.append({"date": d_str, "ts": int(ts), "o": float(o), "h": float(h), "l": float(l), "c": float(c)})
    if len(rows) < 250:
        raise ValueError(f"{symbol}: 일봉 부족 ({len(rows)}개)")
    return _dedupe_sort_rows(rows)


def _dedupe_sort_rows(rows: list[dict]) -> list[dict]:
    by_date = {}
    for r in rows:
        d = r.get("date")
        if not d and "ts" in r:
            d = datetime.fromtimestamp(r["ts"], KST).strftime("%Y-%m-%d")
            r = {**r, "date": d}
        if d:
            by_date[d] = r
    return [by_date[k] for k in sorted(by_date.keys())]


def slice_series_asof(rows: list[dict], asof_date: str) -> list[dict]:
    """모든 외부 시계열을 단일 기준일(asof_date) 이하로 절단해 시점 혼합을 원천 차단."""
    norm = _dedupe_sort_rows(rows)
    return [r for r in norm if r["date"] <= asof_date]


def compute_daily_change(rows: list[dict], target_date: str | None = None,
                         check_krx_prev_day: bool = False,
                         name: str = "") -> dict:
    """직전 거래일 종가 대비 등락률 계산 + 날짜 명시 대조.

    공식: (당일 종가 - 전일 종가) / 전일 종가 * 100
    """
    norm = _dedupe_sort_rows(rows)
    if target_date:
        norm = [r for r in norm if r["date"] <= target_date]
    if len(norm) < 2:
        raise BriefValidationError("series_length", f"{name}: 시계열 행 부족", expected=">=2", actual=len(norm))

    last_row = norm[-1]
    prev_row = norm[-2]
    last_date = last_row["date"]
    prev_date = prev_row["date"]

    if target_date and check_krx_prev_day and last_date != target_date:
        raise BriefValidationError(
            "series_target_date",
            f"{name}: 기준일({target_date}) 종가 행 누락 (최신 행 {last_date})",
            expected=target_date,
            actual=last_date,
        )
    if prev_date >= last_date:
        raise BriefValidationError(
            "series_date_order",
            f"{name}: 전일 날짜({prev_date})가 당일({last_date})보다 빠르지 않음",
            expected=f"< {last_date}",
            actual=prev_date,
        )
    if check_krx_prev_day:
        exp_prev = expected_prev_krx_trading_day(last_date)
        if prev_date != exp_prev:
            raise BriefValidationError(
                "series_prev_trading_day",
                f"{name}: 직전 거래일 불일치 (기대 {exp_prev}, 실제 {prev_date} — 중간 거래일 결측 의심)",
                expected=exp_prev,
                actual=prev_date,
            )

    last_c = float(last_row["c"])
    prev_c = float(prev_row["c"])
    if prev_c <= 0 or math.isnan(last_c) or math.isnan(prev_c):
        raise BriefValidationError("series_invalid_price", f"{name}: 비정상 종가", expected=">0", actual=(prev_c, last_c))

    diff = last_c - prev_c
    chg_pct = (diff / prev_c) * 100.0
    return {
        "last": last_c,
        "prev": prev_c,
        "diff": diff,
        "chg": chg_pct,
        "date": last_date,
        "prev_date": prev_date,
    }


def series_stats(rows: list[dict], target_date: str | None = None,
                 check_krx_prev_day: bool = False, name: str = "") -> dict:
    sliced = slice_series_asof(rows, target_date) if target_date else _dedupe_sort_rows(rows)
    dc = compute_daily_change(sliced, target_date=target_date,
                              check_krx_prev_day=check_krx_prev_day, name=name)
    c = np.array([r["c"] for r in sliced], dtype=float)
    h = np.array([r["h"] for r in sliced], dtype=float)
    l = np.array([r["l"] for r in sliced], dtype=float)
    last = dc["last"]
    disp = []
    for win in (20, 60, 120, 200, 240):
        ma = c[-win:].mean() if len(c) >= win else c.mean()
        disp.append((f"{win}일", float((last / ma - 1) * 100)))
    tr = np.maximum(h[1:] - l[1:],
                    np.maximum(np.abs(h[1:] - c[:-1]), np.abs(l[1:] - c[:-1])))
    atr_pct = float(tr[-14:].mean() / last * 100)
    high52 = float(h[-252:].max()) if len(h) >= 252 else float(h.max())
    ret20 = float((last / c[-21] - 1) * 100) if len(c) >= 21 else 0.0
    return {
        "last": last,
        "prev": dc["prev"],
        "diff": dc["diff"],
        "chg": dc["chg"],
        "date": dc["date"],
        "prev_date": dc["prev_date"],
        "disp": disp,
        "atr": atr_pct,
        "from_high": float((last / high52 - 1) * 100),
        "ret20": ret20,
    }


def fetch_momofort() -> dict:
    r = requests.get(MOMOFORT_DATA_URL, headers=UA, timeout=30)
    r.raise_for_status()
    return r.json()


def verify_onset_transitions(momo: dict, prev_momo: dict | None = None) -> dict:
    """ONSET_TRANSITIONS의 entered/exited 방향·실재·개수 전수 검증."""
    stocks = momo.get("STOCKS_DATA", [])
    onset_stocks = [s for s in stocks if s.get("stage") == "onset"]
    onset_names = {s["name"] for s in onset_stocks if s.get("name")}
    trans = momo.get("ONSET_TRANSITIONS", {}) or {}
    entered_items = trans.get("entered", []) or []
    exited_items = trans.get("exited", []) or []
    promoted_items = trans.get("toProgress", []) or []

    entered_names = [i["name"] for i in entered_items if i.get("name")]
    exited_names = [i["name"] for i in exited_items if i.get("name")]

    meta_info = {
        "priceDate": (momo.get("meta") or {}).get("priceDate"),
        "updatedAt": (momo.get("meta") or {}).get("updatedAt"),
        "priceSession": (momo.get("meta") or {}).get("priceSession"),
    }

    # 1. entered와 exited 교집합 금지
    overlap = sorted(set(entered_names) & set(exited_names))
    if overlap:
        raise BriefValidationError(
            "onset_overlap",
            f"entered와 exited에 동일 종목 중복: {overlap}",
            expected="교집합 0건",
            actual=overlap,
            meta=meta_info,
        )

    # 2. entered 종목은 전부 당일 초입 목록 안에 있어야 함
    missing_entered = [n for n in entered_names if n not in onset_names]
    if missing_entered:
        raise BriefValidationError(
            "onset_entered_not_in_onset",
            f"entered 종목이 당일 초입 목록에 없음(방향 뒤집힘 의심): {missing_entered}",
            expected="entered 전원 당일 onset 포함",
            actual=missing_entered,
            meta=meta_info,
        )

    # 3. exited 종목은 전부 당일 초입 목록 밖에 있어야 함
    still_in_onset = [n for n in exited_names if n in onset_names]
    if still_in_onset:
        raise BriefValidationError(
            "onset_exited_still_in_onset",
            f"exited 종목이 당일 초입 목록에 여전히 존재(방향 뒤집힘 의심): {still_in_onset}",
            expected="exited 전원 당일 onset 제외",
            actual=still_in_onset,
            meta=meta_info,
        )

    # 4. 전일 캐시가 있으면 차집합 직접 재계산 대조
    recalc_checked = False
    if prev_momo is not None:
        prev_onset = {s["name"] for s in prev_momo.get("STOCKS_DATA", []) if s.get("stage") == "onset" and s.get("name")}
        calc_entered = onset_names - prev_onset
        calc_exited = prev_onset - onset_names
        # toProgress는 초입→진행 전환이므로 exited 또는 toProgress 합집합에 속함
        reported_left = set(exited_names) | {i["name"] for i in promoted_items if i.get("name")}
        if set(entered_names) != calc_entered:
            raise BriefValidationError(
                "onset_recalc_entered_mismatch",
                f"전일 대비 재계산 entered 불일치: data.json={sorted(entered_names)} vs 재계산={sorted(calc_entered)}",
                expected=sorted(calc_entered),
                actual=sorted(entered_names),
                meta=meta_info,
            )
        if reported_left != calc_exited:
            raise BriefValidationError(
                "onset_recalc_exited_mismatch",
                f"전일 대비 재계산 이탈/전환 불일치: data.json={sorted(reported_left)} vs 재계산={sorted(calc_exited)}",
                expected=sorted(calc_exited),
                actual=sorted(reported_left),
                meta=meta_info,
            )
        recalc_checked = True

    return {
        "entered": [(i["name"], i.get("rsPercentile")) for i in entered_items if i.get("name")],
        "promoted": [(i["name"], i.get("rsPercentile")) for i in promoted_items if i.get("name")],
        "exited": [(i["name"], None) for i in exited_items if i.get("name")],
        "onset_names": onset_names,
        "recalc_checked": recalc_checked,
    }


def check_session_gate(momo: dict, today_str: str, allow_intraday: bool = False,
                       target_date: str | None = None) -> dict:
    """종가 확정(CLOSED) 및 날짜 일치 사전 게이트."""
    meta = momo.get("meta") or {}
    price_date = str(meta.get("priceDate") or "").strip()
    price_session = str(meta.get("priceSession") or "").strip().upper()
    updated_at = str(meta.get("updatedAt") or "").strip()
    expected_date = target_date or today_str

    meta_info = {
        "priceDate": price_date,
        "updatedAt": updated_at,
        "priceSession": price_session,
        "generatedAtKst": now_kst().strftime("%Y-%m-%d %H:%M:%S KST"),
    }

    if not price_date:
        raise BriefValidationError("meta_price_date", "data.json meta.priceDate 누락",
                                   expected=expected_date, actual=price_date, meta=meta_info)

    if price_date != expected_date:
        raise BriefValidationError(
            "date_mismatch",
            f"데이터 기준일({price_date})이 목표 날짜({expected_date})와 불일치 (휴장일 또는 갱신 지연)",
            expected=expected_date,
            actual=price_date,
            meta=meta_info,
        )

    if not allow_intraday and price_session != "CLOSED":
        raise BriefValidationError(
            "session_not_closed",
            f"종가 확정 전 생성 금지: priceSession={price_session} (CLOSED만 발행 허용)",
            expected="CLOSED",
            actual=price_session or "MISSING",
            meta=meta_info,
        )

    return meta_info


def build_data(momo: dict, series: dict, prev_momo: dict | None = None,
               allow_intraday: bool = False) -> dict:
    """단일 스냅샷(momo) + 기준일 절단 시계열(series) → 장표 입력 dict."""
    meta = momo.get("meta", {}) or {}
    date_str = str(meta.get("priceDate") or now_kst().strftime("%Y-%m-%d"))
    price_session = str(meta.get("priceSession") or "").upper()
    gen_kst = now_kst()

    if allow_intraday and price_session != "CLOSED":
        asof = f"{date_str} 장중 스냅샷 {gen_kst.strftime('%H:%M')} 기준"
    else:
        asof = f"{date_str} 기준"

    stats = {}
    for name, src, _, _ in SERIES:
        is_krx = name in ("코스피", "코스닥", "원/달러")
        stats[name] = series_stats(
            series[name],
            target_date=date_str,
            check_krx_prev_day=is_krx,
            name=name,
        )
    dec = {name: d for name, _, _, d in SERIES}

    def make_card(name, sub=None):
        s = stats[name]
        if sub is None:
            d20 = dict(s["disp"])["20일"]
            d200 = dict(s["disp"])["200일"]
            sub = f"20일 {d20:+.1f}% · 200일 {d200:+.1f}%"
        return {"name": name, "value": f"{s['last']:,.{dec[name]}f}",
                "chg": s["chg"], "sub": sub}

    wti = stats["WTI"]
    cards = [make_card(n) for n in ("코스피", "코스닥", "원/달러", "VIX",
                                    "S&P500 선물", "나스닥100 선물", "필라델피아 반도체")]
    cards.append(make_card("미 10년물 금리",
                           sub=f"WTI {wti['last']:,.2f} ({wti['chg']:+.2f}%)"))

    disp_names = ("코스피", "코스닥", "나스닥100 선물", "S&P500 선물",
                  "필라델피아 반도체", "원/달러")
    disparity = {n: stats[n]["disp"] for n in disp_names}
    atr = [(n, stats[n]["atr"], stats[n]["from_high"]) for n in disp_names]

    sectors = []
    for it in momo.get("INDUSTRY_DATA", []):
        ret = _num(it.get("ret20d"))
        if ret is None:
            continue
        sectors.append((it["name"], it.get("score"), ret, it.get("count", "")))

    onset_verified = verify_onset_transitions(momo, prev_momo=prev_momo)

    onset_stocks = [s for s in momo.get("STOCKS_DATA", []) if s.get("stage") == "onset"]
    top = []
    for s in onset_stocks:
        tech = _num(str(s.get("score", "")).split("/")[0], 0) or 0
        supply = s.get("supplyScore15") or 0
        m = re.search(r"RS\s*(\d+)", s.get("verdict", ""))
        top.append((s["name"], s.get("industry", ""), s.get("price") or 0,
                    s.get("changePct") or 0, tech + supply,
                    int(m.group(1)) if m else 0))
    top.sort(key=lambda t: t[5], reverse=True)

    return {
        "date": date_str,
        "asof": asof,
        "meta": {
            "priceDate": date_str,
            "updatedAt": meta.get("updatedAt"),
            "priceSession": price_session,
            "generatedAtKst": gen_kst.strftime("%Y-%m-%d %H:%M:%S KST"),
        },
        "breadth_pct": (momo.get("PARTICIPATION", {}) or {}).get("weeklyAlignedRatio"),
        "breadth_kospi": ((momo.get("PARTICIPATION", {}) or {}).get("kospiBreakdown") or {}).get("alignedRatio"),
        "breadth_kosdaq": ((momo.get("PARTICIPATION", {}) or {}).get("kosdaqBreakdown") or {}).get("alignedRatio"),
        "thermometer": meta.get("thermometerScore"),
        "cards": cards,
        "disparity": disparity,
        "atr": atr,
        "sectors": sectors,
        "kospi_20d": stats["코스피"]["ret20"],
        "kospi": stats["코스피"],
        "kosdaq": stats["코스닥"],
        "usdkrw": stats["원/달러"],
        "global": [(n, f"{stats[n]['last']:,.2f}", stats[n]["chg"])
                   for n in ("필라델피아 반도체", "나스닥100 선물", "원/달러", "미 10년물 금리")],
        "wti": (f"{wti['last']:,.2f}", wti["chg"]),
        "vix": (f"{stats['VIX']['last']:,.2f}", stats["VIX"]["chg"]),
        "onset": {
            "entered": onset_verified["entered"],
            "promoted": onset_verified["promoted"],
            "exited": onset_verified["exited"],
            "top": top[:8],
            "recalc_checked": onset_verified["recalc_checked"],
        },
    }


def collect_series() -> dict:
    out = {}
    for name, src, sym, _ in SERIES:
        if src == "naver_fchart":
            out[name] = fetch_naver_fchart(sym)
        elif src == "naver_fx":
            out[name] = fetch_naver_fx(sym)
        else:
            out[name] = fetch_yahoo(sym)
    return out


def find_prev_cache(out_root: str, cur_date_ymd: str) -> dict | None:
    if not os.path.isdir(out_root):
        return None
    caches = sorted(
        f for f in os.listdir(out_root)
        if f.startswith("cache_") and f.endswith(".json") and f[6:14] < cur_date_ymd
    )
    if not caches:
        return None
    try:
        raw = json.load(open(os.path.join(out_root, caches[-1]), encoding="utf-8"))
        return raw.get("momo")
    except Exception:
        return None


# ---------- 공통 레이아웃 (기존 디자인 규칙 유지) ----------
ICON_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "assets", "momofort-icon.png")
LEFT, RIGHT = 28, 1572


def canvas(kicker, title, asof):
    fig = plt.figure(figsize=(W, H), dpi=100)
    fig.patch.set_facecolor(BG)
    ax = fig.add_axes([0, 0, 1, 1]); ax.set_xlim(0, 1600); ax.set_ylim(0, 1000); ax.axis("off")
    ax.text(LEFT, 952, kicker, fontsize=13, fontweight="bold", color=AMBER, va="center")
    ax.text(LEFT, 908, title, fontsize=30, fontweight="bold", color=NAVY, va="center")
    ax.text(RIGHT, 952, asof, fontsize=12.5, color=MUTED, ha="right", va="center")
    ax.plot([LEFT, RIGHT], [868, 868], color=NAVY, lw=2.4)
    if os.path.exists(ICON_PATH):
        icon = plt.imread(ICON_PATH)
        ax.imshow(icon, extent=(LEFT, LEFT + 30, 19, 49), aspect="auto", zorder=5)
    ax.text(LEFT + 40, 34, "MOMOFORT · momofort.com", fontsize=11, fontweight="bold", color=MUTED, va="center")
    return fig, ax


def card(ax, x, y, w, h, face=CARD, edge=BORDER):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0,rounding_size=14",
                                facecolor=face, edgecolor=edge, lw=1.2))


def chg_color(v): return UP if v > 0.005 else DOWN if v < -0.005 else MUTED
def arrow(v): return "▲" if v > 0.005 else "▼" if v < -0.005 else "—"


def save(fig, path):
    fig.savefig(path, dpi=100, facecolor=BG)
    plt.close(fig)
    print(" ", os.path.basename(path))


# ---------- 장표 1~6 ----------
def board1(d, out):
    fig, ax = canvas("MOMOFORT DAILY BRIEF · 01", "지수 · 선물 · 매크로", d["asof"])
    cw, ch, gx, gy, x0, y0 = 372, 340, 18, 18, LEFT, 492
    for i, c in enumerate(d["cards"][:8]):
        x = x0 + (i % 4) * (cw + gx); y = y0 - (i // 4) * (ch + gy)
        card(ax, x, y, cw, ch)
        ax.plot([x + 24, x + 76], [y + ch - 26, y + ch - 26], color=chg_color(c["chg"]), lw=5, solid_capstyle="round")
        ax.text(x + 24, y + ch - 66, c["name"], fontsize=16, color=MUTED, va="center")
        ax.text(x + 24, y + 172, c["value"], fontsize=33, fontweight="bold", color=INK, va="center")
        chg_txt = "— 0.00%" if abs(c["chg"]) <= 0.005 else f"{arrow(c['chg'])} {abs(c['chg']):.2f}%"
        ax.text(x + 24, y + 108, chg_txt,
                fontsize=19, fontweight="bold", color=chg_color(c["chg"]), va="center")
        ax.text(x + 24, y + 50, c["sub"], fontsize=13.5, color=MUTED, va="center")
    bits = []
    if d.get("breadth_kospi") is not None and d.get("breadth_kosdaq") is not None:
        bits.append(f"주봉 정배열 코스피 {d['breadth_kospi']:.1f}% · 코스닥 {d['breadth_kosdaq']:.1f}%")
    if d["thermometer"] is not None:
        bits.append(f"시장 체온 {d['thermometer']:.1f}")
    if bits:
        ax.text(RIGHT, 92, " · ".join(bits), fontsize=12.5,
                color=MUTED, ha="right", va="center")
    save(fig, out)


def candle_panel(fig, rect, rows, name, stat):
    rows = slice_series_asof(rows, stat["date"])[-110:]
    ax = fig.add_axes(rect); ax.set_facecolor(CARD)
    o = np.array([r["o"] for r in rows]); h = np.array([r["h"] for r in rows])
    l = np.array([r["l"] for r in rows]); c = np.array([r["c"] for r in rows])
    x = np.arange(len(rows))
    for i in x:
        col = UP if c[i] >= o[i] else DOWN
        ax.plot([i, i], [l[i], h[i]], color=col, lw=0.9)
        ax.plot([i, i], [o[i], c[i]], color=col, lw=2.6, solid_capstyle="butt")
    for win, col, lw in [(5, "#F79009", 1.1), (20, UP, 1.8), (60, TEAL, 1.6)]:
        if len(c) >= win:
            ma = np.convolve(c, np.ones(win) / win, mode="valid")
            ax.plot(x[win - 1:], ma, color=col, lw=lw, label=f"{win}일선")
    ax.set_title(f"{name} {stat['last']:,.2f} ({stat['chg']:+.2f}%)", loc="left",
                 fontsize=17, fontweight="bold", color=chg_color(stat["chg"]), pad=10)
    ax.legend(loc="upper left", fontsize=10.5, frameon=False, ncol=3)
    ax.grid(axis="y", color="#EEF2F6", lw=0.9); ax.set_axisbelow(True)
    for s in ["top", "right", "left"]: ax.spines[s].set_visible(False)
    ax.spines["bottom"].set_color(BORDER)
    ax.tick_params(labelsize=10.5, colors=MUTED, length=0)
    ticks = list(range(0, len(rows), 22))
    ax.set_xticks(ticks)
    ax.set_xticklabels([rows[i]["date"][5:].replace("-", "/") for i in ticks])
    ax.margins(x=0.01, y=0.08)


def board2(d, series, out):
    fig, ax = canvas("MOMOFORT DAILY BRIEF · 02", "코스피 · 코스닥 일봉 (최근 110거래일)", d["asof"])
    card(ax, LEFT, 470, RIGHT - LEFT, 368); card(ax, LEFT, 84, RIGHT - LEFT, 368)
    candle_panel(fig, [0.045, 0.515, 0.935, 0.285], series["코스피"], "코스피", d["kospi"])
    candle_panel(fig, [0.045, 0.129, 0.935, 0.285], series["코스닥"], "코스닥", d["kosdaq"])
    save(fig, out)


def board3(d, out):
    fig, ax = canvas("MOMOFORT DAILY BRIEF · 03", "이평선 이격률 · 변동성(ATR)", d["asof"])
    names = list(d["disparity"].keys())
    cols = ["20일", "60일", "120일", "200일", "240일"]
    x0, y0, cw, ch = 300, 688, 150, 82
    for j, cn in enumerate(cols):
        ax.text(x0 + j * cw + cw / 2, y0 + ch + 30, cn, fontsize=14, fontweight="bold",
                color=MUTED, ha="center", va="center")
    for i, name in enumerate(names):
        y = y0 - i * (ch + 10)
        ax.text(272, y + ch / 2, name, fontsize=15, fontweight="bold", color=INK,
                ha="right", va="center")
        for j, (_, v) in enumerate(d["disparity"][name]):
            x = x0 + j * cw
            inten = min(abs(v) / 24, 1)
            face = (1 - 0.45 * inten, 0.88 - 0.35 * inten, 0.88 - 0.35 * inten) if v > 0 \
                else (0.88 - 0.35 * inten, 0.92 - 0.25 * inten, 1 - 0.25 * inten)
            card(ax, x + 4, y, cw - 8, ch, face=face, edge="none")
            ax.text(x + cw / 2, y + ch / 2, f"{v:+.1f}%", fontsize=16, fontweight="bold",
                    color=chg_color(v), ha="center", va="center")
    ax.text(1108, y0 + ch + 30, "14일 ATR · 52주 고점대비", fontsize=14, fontweight="bold", color=MUTED, va="center")
    max_atr = max(a for _, a, _ in d["atr"]) or 1
    for i, (name, atr, mdd) in enumerate(d["atr"]):
        y = y0 - i * (ch + 10) + ch / 2
        ax.add_patch(FancyBboxPatch((1108, y - 17), atr / max_atr * 300, 34,
                                    boxstyle="round,pad=0,rounding_size=8", facecolor="#6941C6", edgecolor="none"))
        ax.text(1108 + atr / max_atr * 300 + 12, y, f"{atr:.2f}% ({mdd:.1f}%)",
                fontsize=13.5, color=INK, va="center")
    ax.text(LEFT, 104, "이격률 = 현재가 ÷ 이평선 − 1 · ATR = 14일 평균 일변동폭",
            fontsize=12.5, color=MUTED, va="center")
    save(fig, out)


def board4(d, out):
    fig, ax = canvas("MOMOFORT DAILY BRIEF · 04", "업종 상대강도 (20거래일)", d["asof"])
    secs = sorted(d["sectors"], key=lambda s: s[2] - d["kospi_20d"], reverse=True)[:8]
    x0, x1, y0, rh = 500, 1060, 756, 82
    max_rs = max((abs(s[2] - d["kospi_20d"]) for s in secs), default=1) or 1
    ax.plot([x0, x0], [120, 800], color=BORDER, lw=1.4)
    ax.text(x0, 812, f"코스피 20일 {d['kospi_20d']:+.1f}% 기준 초과수익 (%p)",
            fontsize=13, color=MUTED, va="center")
    for i, (name, score, r20, count) in enumerate(secs):
        rs = r20 - d["kospi_20d"]; y = y0 - i * rh
        ax.text(400, y, name, fontsize=16.5, fontweight="bold", color=INK, ha="right", va="center")
        w = abs(rs) / max_rs * (x1 - x0)
        bx = x0 if rs >= 0 else x0 - w
        ax.add_patch(FancyBboxPatch((bx, y - 21), max(w, 6), 42,
                                    boxstyle="round,pad=0,rounding_size=9",
                                    facecolor=UP if rs >= 0 else DOWN, edgecolor="none"))
        ax.text(x0 + w + 14 if rs >= 0 else x0 + 14, y, f"{rs:+.1f}%p", fontsize=15,
                fontweight="bold", color=chg_color(rs), ha="left", va="center")
        if score is not None:
            ax.text(1300, y, f"점수 {score:.0f}", fontsize=14.5, color=INK, va="center")
        if count:
            ax.text(1480, y, f"초입 {count}", fontsize=14.5, color=MUTED, va="center")
    ax.text(1300, 812, "업종 점수", fontsize=13, fontweight="bold", color=MUTED, va="center")
    ax.text(1480, 812, "초입 종목", fontsize=13, fontweight="bold", color=MUTED, va="center")
    save(fig, out)


def board5(d, out):
    fig, ax = canvas("MOMOFORT DAILY BRIEF · 05", "글로벌 선행지표", d["asof"])
    cw, ch, gx, gy, x0, y0 = 763, 352, 18, 18, LEFT, 478
    for i, (name, val, chg) in enumerate(d["global"]):
        x = x0 + (i % 2) * (cw + gx); y = y0 - (i // 2) * (ch + gy)
        card(ax, x, y, cw, ch)
        ax.text(x + 32, y + ch - 52, name, fontsize=17, color=MUTED, va="center")
        chg_txt = "— 0.00%" if abs(chg) <= 0.005 else f"{arrow(chg)} {abs(chg):.2f}%"
        ax.text(x + cw - 32, y + ch - 52, chg_txt, fontsize=18,
                fontweight="bold", color=chg_color(chg), ha="right", va="center")
        ax.text(x + 32, y + ch - 122, val, fontsize=38, fontweight="bold", color=INK, va="center")
        disp = d["disparity"].get(name)
        if disp:
            for j, (lab, v) in enumerate(disp):
                bx = x + 32 + j * 145
                ax.text(bx, y + 118, lab, fontsize=12.5, color=MUTED, va="center")
                ax.text(bx, y + 76, f"{v:+.1f}%", fontsize=17, fontweight="bold",
                        color=chg_color(v), va="center")
            ax.text(x + 32, y + 34, "이평선 이격률", fontsize=12, color=MUTED, va="center")
        else:
            ax.text(x + 32, y + 96, f"WTI {d['wti'][0]} ({d['wti'][1]:+.2f}%)",
                    fontsize=17, color=INK, va="center")
            ax.text(x + 32, y + 52, f"VIX {d['vix'][0]} ({d['vix'][1]:+.2f}%)",
                    fontsize=17, color=INK, va="center")
    save(fig, out)


def board6(d, out):
    fig, ax = canvas("MOMOFORT DAILY BRIEF · 06", "초입 포착", d["asof"])
    o = d["onset"]
    groups = [("신규 진입", o["entered"], "#FEF3F2", UP),
              ("진행 전환", o["promoted"], "#ECFDF3", TEAL),
              ("경계 · 이탈", o["exited"], "#EFF8FF", DOWN)]
    cw, gx, x0, y0, ch = 506, 12, LEFT, 584, 252
    for i, (lab, items, face, col) in enumerate(groups):
        x = x0 + i * (cw + gx)
        card(ax, x, y0, cw, ch)
        ax.add_patch(FancyBboxPatch((x + 20, y0 + ch - 62), 240, 42,
                                    boxstyle="round,pad=0,rounding_size=10", facecolor=face, edgecolor="none"))
        ax.text(x + 36, y0 + ch - 41, f"{lab} ({len(items)})", fontsize=15.5,
                fontweight="bold", color=col, va="center")
        if not items:
            ax.text(x + 24, y0 + 92, "변동 없음", fontsize=15, color=MUTED, va="center")
        for j, (name, rs) in enumerate(items[:4]):
            ax.text(x + 24, y0 + ch - 104 - j * 36,
                    f"· {name}" + (f" RS {rs}" if rs else ""),
                    fontsize=16, color=INK, va="center")
        if len(items) > 4:
            ax.text(x + cw - 24, y0 + ch - 41, f"외 {len(items) - 4}종목", fontsize=13.5,
                    color=MUTED, ha="right", va="center")
    ty = 520
    ax.text(LEFT, ty, "초입 상위 (RS순)", fontsize=19, fontweight="bold", color=NAVY, va="center")
    cols = [("종목", LEFT, "left"), ("업종", 430, "left"), ("현재가", 900, "right"),
            ("등락", 1080, "right"), ("점수 /27", 1300, "right"), ("RS", 1540, "right")]
    for lab, x, ha in cols:
        ax.text(x, ty - 48, lab, fontsize=13.5, fontweight="bold", color=MUTED, ha=ha, va="center")
    ax.plot([LEFT, RIGHT], [ty - 72, ty - 72], color=BORDER, lw=1.4)
    for i, (name, sec, price, chg, score, rs) in enumerate(o["top"]):
        y = ty - 112 - i * 46
        if i % 2 == 0:
            ax.add_patch(FancyBboxPatch((16, y - 21), 1568, 42,
                                        boxstyle="round,pad=0,rounding_size=8", facecolor="#FFFFFF", edgecolor="none"))
        ax.text(LEFT, y, name, fontsize=16, fontweight="bold", color=INK, va="center")
        ax.text(430, y, sec, fontsize=14.5, color=MUTED, va="center")
        ax.text(900, y, f"{price:,}", fontsize=15.5, color=INK, ha="right", va="center")
        ax.text(1080, y, f"{chg:+.1f}%", fontsize=15.5, fontweight="bold",
                color=chg_color(chg), ha="right", va="center")
        ax.text(1300, y, f"{score:.1f}", fontsize=15.5, color=INK, ha="right", va="center")
        ax.text(1540, y, str(rs), fontsize=16, fontweight="bold", color=NAVY, ha="right", va="center")
    save(fig, out)


# ---------- 본문 생성 (검증된 등락률 부호에서만 톤 파생) ----------
def _dir(v: float) -> str:
    return "상승" if v > 0.005 else "하락" if v < -0.005 else "보합"


def draft_text(d: dict) -> tuple[str, str]:
    """검증된 등락률 부호에서만 제목·리드 톤을 분기한다."""
    k, q = d["kospi"], d["kosdaq"]
    k_dir, q_dir = _dir(k["chg"]), _dir(q["chg"])
    seed = sum(int(x) for x in d["date"].split("-"))
    pick = lambda opts: opts[seed % len(opts)]

    if k_dir == "상승" and q_dir == "상승":
        title = pick(["지수는 올랐는데 폭은 아직 모르겠다",
                      "오르긴 올랐고, 확인은 내일"])
        lead = pick(["올랐다고 다 오른건 아니다. 폭이 따라오는지 봐야 한다.",
                     "일단 반등은 반등이다. 추격은 아직 이르다고 본다."])
    elif k_dir == "하락" and q_dir == "하락":
        title = pick(["밀린 날, 버티는 쪽만 본다",
                      "지수는 아래로, 기록은 그대로"])
        lead = pick(["밀리는 날일수록 버티는 이름이 먼저 보인다.",
                     "약한 장이다. 무리해서 살 자리는 아닌거 같다."])
    elif k_dir == "상승" and q_dir == "하락":
        title = pick(["코스피는 버티고 코스닥은 밀린 날",
                      "큰 쪽은 오르고 작은 쪽은 빠진 하루"])
        lead = pick(["코스피는 플러스로 버텼는데 코스닥은 힘을 못 썼다. 지수 하나로 장을 뭉뚱그리기 어려운 날이다.",
                     "방향이 갈렸다. 대형주 쪽만 버티고 중소형은 밀린 하루다."])
    elif k_dir == "하락" and q_dir == "상승":
        title = pick(["코스피는 밀리고 코스닥은 버틴 날",
                      "큰 쪽은 빠지고 작은 쪽은 들썩인 하루"])
        lead = pick(["큰 손 빠진 자리에서 잔주만 들썩였다. 지수만 보면 무거운데 안쪽은 또 다르다.",
                     "방향이 갈렸다. 코스피는 눌렸지만 코스닥 쪽은 버텼다."])
    else:
        title = pick(["방향 없이 숨 고른 하루",
                      "지수 보합, 안쪽 종목만 본다"])
        lead = pick(["지수는 제자리걸음이다. 이런 날은 지수보다 종목 움직임만 기록해 둔다.",
                     "큰 방향은 없다. 종목별 수급과 추세만 차분히 본다."])

    top = d["onset"]["top"][:3]
    ent_list = d["onset"]["entered"]
    ex_list = d["onset"]["exited"]
    entered_str = ", ".join(n for n, _ in ent_list) if ent_list else "없음"
    exited_str = ", ".join(n for n, _ in ex_list) if ex_list else "없음"

    secs = sorted(d["sectors"], key=lambda s: s[2], reverse=True)
    sec_line = (f"업종은 {secs[0][0]}이랑 {secs[1][0]} 쪽이 강했고 {secs[-1][0]}은 뒤쪽이었다."
                if len(secs) >= 3 else "")

    if d.get("breadth_kospi") is not None and d.get("breadth_kosdaq") is not None:
        breadth = (f"(주봉 정배열은 코스피 {d['breadth_kospi']:.1f}%, "
                   f"코스닥 {d['breadth_kosdaq']:.1f}%. 아직 좁은 편이다.)")
    else:
        breadth = ""

    close = pick(["기록만 남긴다. 판단은 각자 기준대로.",
                  "오늘 숫자는 여기까지. 내일 또 본다.",
                  "숫자는 거짓말을 안하는데 해석이 늘 문제다. 기록만 해둔다."])

    thermo_txt = f" · 시장 체온 {d['thermometer']:.1f}" if d.get("thermometer") is not None else ""
    fx = d["usdkrw"]
    fx_line = f"원/달러 {fx['last']:,.2f}원 ({fx['chg']:+.2f}%){thermo_txt}."

    onset_line = f"초입 신규 진입 {len(ent_list)}종목: {entered_str}."
    if ex_list:
        onset_line += f" 이탈 {len(ex_list)}종목: {exited_str}."

    lines = [
        f"코스피 {k['last']:,.2f} ({k['chg']:+.2f}% {k_dir}), 코스닥 {q['last']:,.2f} ({q['chg']:+.2f}% {q_dir}).",
        fx_line,
        lead,
        breadth, "",
        "[CHART_1]", "[CHART_2]", "[CHART_3]", "",
        sec_line, "",
        "[CHART_4]", "[CHART_5]", "",
        onset_line,
        "상위 RS는 " + ", ".join(f"{n} {rs}" for n, _, _, _, _, rs in top) + " 정도.",
        pick(["들어온 이름보다 버티는 이름을 봐야 한다.", "일단 지켜보는 쪽이다.", ""]),
        "", "[CHART_6]", "",
        close,
        f"{d['date']} 종가 기준." if d["meta"].get("priceSession") == "CLOSED" else f"{d['asof']}.",
        "",
        "#주식일일시황 #코스피 #코스닥 #상대강도 #이평선 #ATR #모모포트 #투자일지",
    ]
    body = "\n".join(lines)
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    return title, body


def preview_html(title, body, img_names, path):
    parts = []
    for line in body.splitlines():
        if line.startswith("[CHART_"):
            n = int(line[7])
            parts.append(f'<figure><img src="{img_names[n-1]}" alt="장표 {n}"></figure>')
        elif line.strip():
            parts.append(f"<p>{html.escape(line)}</p>")
    doc = f"""<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title><style>
body{{font-family:'Noto Sans CJK KR','Malgun Gothic',sans-serif;max-width:820px;margin:48px auto;padding:0 16px;color:#101828;line-height:1.75}}
h1{{font-size:26px;letter-spacing:-.02em;border-bottom:3px solid #10233F;padding-bottom:14px}}
p{{font-size:16px;margin:14px 0}} figure{{margin:22px 0}}
img{{width:100%;height:auto;border:1px solid #E2E8F0;border-radius:12px}}
</style></head><body><h1>{html.escape(title)}</h1>{''.join(parts)}</body></html>"""
    open(path, "w", encoding="utf-8").write(doc)


# ---------- 발행 전 자동 검증 게이트 (6대 항목) ----------
def verify_pre_publish(d: dict, momo: dict, title: str, body: str,
                       folder_ymd: str) -> dict:
    """원고·장표 입력 데이터·원본 data.json 스냅샷을 코드로 전수 대조."""
    checks = []
    meta = d["meta"]

    def record(name, ok, expected, actual, err_msg=None):
        checks.append({"check": name, "passed": ok, "expected": expected, "actual": actual})
        if not ok:
            raise BriefValidationError(name, err_msg or f"{name} 실패", expected, actual, meta)

    # 0. 기본 데이터 충분성
    record("cards_count", len(d["cards"]) >= 8, ">=8", len(d["cards"]), "대시보드 카드 8개 미만")
    record("onset_top_nonempty", bool(d["onset"]["top"]), "non-empty", len(d["onset"]["top"]), "초입 상위 명단 없음")
    record("sectors_count", len(d["sectors"]) >= 3, ">=3", len(d["sectors"]), "업종 데이터 부족")

    # 1. 지수 방향 - 제목/본문 톤 일치
    k_chg = d["kospi"]["chg"]
    q_chg = d["kosdaq"]["chg"]
    k_dir = _dir(k_chg)
    q_dir = _dir(q_chg)

    if k_dir == "상승" and q_dir == "상승":
        bad_down = [w for w in ("하락", "밀린", "무너진", "빠진") if w in title]
        record("tone_title_up", not bad_down, "하락 톤 표현 없음", title,
               f"동반 상승일 제목에 하락 표현 포함: {title}")
    elif k_dir == "하락" and q_dir == "하락":
        bad_up = [w for w in ("상승", "반등", "올랐", "돌아온") if w in title]
        record("tone_title_down", not bad_up, "상승 톤 표현 없음", title,
               f"동반 하락일 제목에 상승 표현 포함: {title}")
    elif k_dir == "상승" and q_dir == "하락":
        bad = ("코스피는 밀리고" in title) or ("큰 쪽은 빠지고" in title) or (title.startswith("밀린 날"))
        record("tone_title_split_ku_qd", not bad, "코스피 상승·코스닥 하락 톤", title,
               f"코스피 상승(+{k_chg:.2f}%)일 제목 방향 오류: {title}")
    elif k_dir == "하락" and q_dir == "상승":
        bad = ("코스피는 버티고" in title) or ("큰 쪽은 오르고" in title)
        record("tone_title_split_kd_qu", not bad, "코스피 하락·코스닥 상승 톤", title,
               f"코스피 하락({k_chg:.2f}%)일 제목 방향 오류: {title}")

    exp_kospi_phrase = f"코스피 {d['kospi']['last']:,.2f} ({k_chg:+.2f}% {k_dir})"
    exp_kosdaq_phrase = f"코스닥 {d['kosdaq']['last']:,.2f} ({q_chg:+.2f}% {q_dir})"
    record("body_kospi_match", exp_kospi_phrase in body, exp_kospi_phrase, body.splitlines()[0],
           "본문 코스피 수치/방향 불일치")
    record("body_kosdaq_match", exp_kosdaq_phrase in body, exp_kosdaq_phrase, body.splitlines()[0],
           "본문 코스닥 수치/방향 불일치")

    # 2. 진입/이탈 종목 실재 재확인 + 개수 일치
    onset_set = {s["name"] for s in momo.get("STOCKS_DATA", []) if s.get("stage") == "onset"}
    ent_names = [n for n, _ in d["onset"]["entered"]]
    ex_names = [n for n, _ in d["onset"]["exited"]]
    record("entered_in_onset", all(n in onset_set for n in ent_names),
           "전원 onset 포함", ent_names, "신규 진입 종목 중 당일 초입 미포함 존재")
    record("exited_not_in_onset", all(n not in onset_set for n in ex_names),
           "전원 onset 제외", ex_names, "이탈 종목 중 당일 초입 잔존 존재")
    record("entered_count_in_body", f"초입 신규 진입 {len(ent_names)}종목" in body,
           len(ent_names), f"초입 신규 진입 {len(ent_names)}종목", "본문 신규 진입 개수 불일치")
    for n in ent_names:
        record(f"entered_listed_{n}", n in body, n, "present" if n in body else "missing",
               f"신규 진입 종목 {n} 원고 누락")
    if ex_names:
        record("exited_count_in_body", f"이탈 {len(ex_names)}종목" in body,
               len(ex_names), f"이탈 {len(ex_names)}종목", "본문 이탈 개수 불일치")

    # 3. 수치 대조 (시장 체온 · 주봉 정배열 · 환율 · 상위 RS)
    raw_thermo = (momo.get("meta") or {}).get("thermometerScore")
    if raw_thermo is not None:
        thermo_match = (d.get("thermometer") is not None
                        and abs(float(d["thermometer"]) - float(raw_thermo)) < 1e-6
                        and f"시장 체온 {float(raw_thermo):.1f}" in body)
        record("thermometer_exact", thermo_match, f"{float(raw_thermo):.1f}", d.get("thermometer"),
               f"시장 체온 불일치: data.json={raw_thermo} vs 생성값={d.get('thermometer')}")

    raw_bk = ((momo.get("PARTICIPATION") or {}).get("kospiBreakdown") or {}).get("alignedRatio")
    raw_bq = ((momo.get("PARTICIPATION") or {}).get("kosdaqBreakdown") or {}).get("alignedRatio")
    if raw_bk is not None and raw_bq is not None:
        ok_b = (abs(float(d["breadth_kospi"]) - float(raw_bk)) < 1e-6
                and abs(float(d["breadth_kosdaq"]) - float(raw_bq)) < 1e-6
                and f"코스피 {float(raw_bk):.1f}%" in body
                and f"코스닥 {float(raw_bq):.1f}%" in body)
        record("breadth_exact", ok_b, (raw_bk, raw_bq), (d["breadth_kospi"], d["breadth_kosdaq"]),
               "주봉 정배열 비율 불일치")

    fx_phrase = f"원/달러 {d['usdkrw']['last']:,.2f}원 ({d['usdkrw']['chg']:+.2f}%)"
    record("usdkrw_in_body", fx_phrase in body, fx_phrase, "matched" if fx_phrase in body else "missing",
           "원/달러 수치 원고 불일치")

    for n, _, _, _, _, rs in d["onset"]["top"][:3]:
        tok = f"{n} {rs}"
        record(f"top_rs_{n}", tok in body, tok, "matched" if tok in body else "missing",
               f"상위 RS {tok} 원고 불일치")

    # 4. 빈 값·결측 표기 노출 금지
    blob = json.dumps(d, ensure_ascii=False, default=str) + "\n" + title + "\n" + body
    for bad in ("N/A", "NaN", "undefined", "조회 실패", "미확인"):
        record(f"no_bad_token_{bad}", bad not in blob, "absent", "present" if bad in blob else "absent",
               f"결측 표기 노출: {bad}")

    # 5. 날짜 3중 일치 (폴더명 = 원고 날짜 = priceDate)
    price_ymd = str((momo.get("meta") or {}).get("priceDate") or "").replace("-", "")
    draft_date_ok = (d["date"] in body) and (d["date"].replace("-", "") == folder_ymd == price_ymd)
    record("date_triple_match", draft_date_ok,
           {"folder": folder_ymd, "draft": d["date"], "priceDate": price_ymd},
           {"folder": folder_ymd, "draft": d["date"], "priceDate": price_ymd},
           f"날짜 불일치: folder={folder_ymd}, draft={d['date']}, priceDate={price_ymd}")

    return {
        "status": "PASSED",
        "verifiedAtKst": now_kst().strftime("%Y-%m-%d %H:%M:%S KST"),
        "meta": meta,
        "folder": folder_ymd,
        "checks_count": len(checks),
        "checks": checks,
    }


def run_once(args, today_str: str, today_ymd: str) -> int:
    cache_path = os.path.join(args.out, f"cache_{today_ymd}.json")
    prev_momo = None

    if args.offline:
        caches = sorted(f for f in os.listdir(args.out)
                        if f.startswith("cache_") and f.endswith(".json"))
        if not caches:
            raise BriefValidationError("offline_cache", "캐시 없음 — 먼저 온라인 실행 필요")
        cache_path = os.path.join(args.out, caches[-1])
        raw = json.load(open(cache_path, encoding="utf-8"))
        momo, series = raw["momo"], raw["series"]
        target_date = args.date or (momo.get("meta") or {}).get("priceDate")
    else:
        momo = fetch_momofort()
        target_date = args.date or today_str
        # 휴장일·갱신 전 체크
        if not args.date and not is_krx_trading_day(date.fromisoformat(today_str)):
            print(f"[건너뜀] {today_str}은 휴장일(주말/공휴일)입니다. 생성·업로드를 건너뜁니다.")
            return 0
        check_session_gate(momo, today_str, allow_intraday=args.allow_intraday, target_date=target_date)
        series = collect_series()
        # 수집 원본 스냅샷 저장
        with open(cache_path, "w", encoding="utf-8") as f:
            json.dump({"momo": momo, "series": series}, f, ensure_ascii=False)

    start_updated_at = (momo.get("meta") or {}).get("updatedAt")
    cur_ymd = str((momo.get("meta") or {}).get("priceDate") or today_str).replace("-", "")
    prev_momo = find_prev_cache(args.out, cur_ymd)

    d = build_data(momo, series, prev_momo=prev_momo, allow_intraday=args.allow_intraday)
    title, body = draft_text(d)

    # 임시 스테이징 폴더에서 생성 후 검증 통과 시에만 최종 폴더로 원자적 이동
    stage_dir = os.path.join(args.out, f"_staging_{cur_ymd}_{now_kst().strftime('%H%M%S')}")
    os.makedirs(stage_dir, exist_ok=True)
    try:
        prefix = f"{cur_ymd}_intraday" if (args.allow_intraday and d["meta"]["priceSession"] != "CLOSED") else cur_ymd
        names = [f"{prefix}_{i:02d}_{n}.png" for i, n in
                 enumerate(["dashboard", "index_candles", "ma_atr",
                            "sector_rs", "global", "onset"], 1)]
        print(f"{d['date']} 브리프 생성 (meta: {d['meta']['priceSession']} / {d['meta']['updatedAt']})")
        board1(d, os.path.join(stage_dir, names[0]))
        board2(d, series, os.path.join(stage_dir, names[1]))
        board3(d, os.path.join(stage_dir, names[2]))
        board4(d, os.path.join(stage_dir, names[3]))
        board5(d, os.path.join(stage_dir, names[4]))
        board6(d, os.path.join(stage_dir, names[5]))
        with open(os.path.join(stage_dir, "draft.md"), "w", encoding="utf-8") as f:
            f.write(f"# {title}\n\n{body}\n")
        preview_html(title, body, names, os.path.join(stage_dir, "preview.html"))

        # 생성 도중 data.json 갱신 여부 확인 (온라인 모드)
        if not args.offline:
            latest_momo = fetch_momofort()
            end_updated_at = (latest_momo.get("meta") or {}).get("updatedAt")
            if end_updated_at and start_updated_at and end_updated_at != start_updated_at:
                raise BriefValidationError(
                    "mid_run_data_refresh",
                    f"생성 도중 data.json 갱신 감지 ({start_updated_at} -> {end_updated_at}) — 산출물 폐기 후 재시도 필요",
                    expected=start_updated_at,
                    actual=end_updated_at,
                    meta=d["meta"],
                )

        # 6대 발행 전 자동 검증 게이트
        report = verify_pre_publish(d, momo, title, body, cur_ymd)
        with open(os.path.join(stage_dir, f"verification_log_{cur_ymd}.json"), "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)

        # 검증 통과 → 최종 발행 폴더 반영 (장중본은 intraday/ 하위로 격리)
        if args.allow_intraday and d["meta"]["priceSession"] != "CLOSED":
            final_dir = os.path.join(args.out, "intraday", cur_ymd)
        else:
            final_dir = os.path.join(args.out, cur_ymd)
        if os.path.exists(final_dir):
            shutil.rmtree(final_dir)
        os.makedirs(os.path.dirname(final_dir), exist_ok=True)
        shutil.move(stage_dir, final_dir)
        print(f"  [검증 통과: {report['checks_count']}개 항목] → {final_dir}")
        return 0
    except Exception:
        # 실패 산출물은 발행 폴더가 아닌 output/failed/에 디버그 보관
        fail_dir = os.path.join(args.out, "failed", f"{cur_ymd}_{now_kst().strftime('%H%M%S')}")
        os.makedirs(os.path.dirname(fail_dir), exist_ok=True)
        if os.path.exists(stage_dir):
            shutil.move(stage_dir, fail_dir)
        raise


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true", help="최근 캐시로 재생성")
    ap.add_argument("--out", default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "output"))
    ap.add_argument("--date", default=None, help="특정 기준일(YYYY-MM-DD) 강제 검증 실행")
    ap.add_argument("--allow-intraday", action="store_true", help="명시적 장중 스냅샷 생성 (종가본과 분리)")
    ap.add_argument("--max-retries", type=int, default=2, help="최대 자동 재시도 횟수 (기본 2회)")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)

    today_dt = now_kst()
    today_str = today_dt.strftime("%Y-%m-%d")
    today_ymd = today_dt.strftime("%Y%m%d")

    last_err_key = None
    for attempt in range(args.max_retries + 1):
        try:
            return run_once(args, today_str, today_ymd)
        except BriefValidationError as e:
            err_key = (e.check_name, str(e.expected), str(e.actual))
            # 실패 로그 기록
            fail_log_dir = os.path.join(args.out, "failed")
            os.makedirs(fail_log_dir, exist_ok=True)
            log_path = os.path.join(fail_log_dir, f"fail_{today_ymd}_{now_kst().strftime('%H%M%S')}.json")
            with open(log_path, "w", encoding="utf-8") as f:
                json.dump({
                    "status": "FAILED",
                    "attempt": attempt + 1,
                    "check": e.check_name,
                    "message": e.message,
                    "expected": e.expected,
                    "actual": e.actual,
                    "meta": e.meta,
                    "timeKst": now_kst().strftime("%Y-%m-%d %H:%M:%S KST"),
                }, f, ensure_ascii=False, indent=2)

            # 같은 오류 반복 시 즉시 재시도 중단
            if attempt >= args.max_retries or err_key == last_err_key or args.offline:
                send_telegram_alert(
                    e.message,
                    [
                        f"- 실패 항목: {e.check_name}",
                        f"- 기대값: {e.expected}",
                        f"- 실제값: {e.actual}",
                        f"- 데이터 기준: {json.dumps(e.meta, ensure_ascii=False)}",
                    ],
                )
                return 2
            last_err_key = err_key
            print(f"[재시도 {attempt + 1}/{args.max_retries}] {e.message} — 15초 후 데이터 갱신 재확인", file=sys.stderr)
            time.sleep(15)
        except Exception as e:
            if attempt >= args.max_retries or args.offline:
                send_telegram_alert(f"수집/생성 예외: {e}", [f"- 시각(KST): {now_kst().strftime('%Y-%m-%d %H:%M:%S KST')}"])
                return 1
            print(f"[재시도 {attempt + 1}/{args.max_retries}] 예외 발생: {e}", file=sys.stderr)
            time.sleep(10)
    return 1


if __name__ == "__main__":
    sys.exit(main())