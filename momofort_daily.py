#!/usr/bin/env python3
"""MOMOFORT 데일리 브리프 — 모모포트 중심 6장(금요일 7장), 가독성 개편 + 수치 검증 게이트.

장표 구성 (1600x1000, 모바일 400px 축소 가독성 검증)
- 평일(월~목) 6장:
  1. 오늘의 모모포트 (표지 겸 요약: 한 줄 판정, 핵심 숫자 4개, 하단 지수·주봉정배열 한 줄)
  2. 초입 진입·이탈 (신규 진입 RS·27점·정배열 주차, 이탈 사유)
  3. 매수밴드 지도 (후보 종목 기준 밴드 안/위/아래 위치)
  4. 내 포지션 (보유 비중 %·평단 대비·방어선 거리·1차 익절 거리, 금액 미표기, 무보유 시 메시지)
  5. 방어선 거리 (후보 종목 ATR 방어선 거리, 보유 종목 중복 제거, 이탈=재점검)
  6. 시장 폭과 체온 (브레드스 4~8주 추이, 시장 체온, 업종 상·하위 2개, 서울 15:30 환율 종가)
- 금요일 7장 추가:
  7. 신호 기록 (실측·소급 구분, 최근 경과, 중앙값 음수·표본 부족 명시)

데이터 소스 & 안전장치
- momofort.com/data.json : 초입·진행·이탈, 매수밴드, ATR 방어선, 보유 포지션, 브레드스, 체온, 신호 기록
- Naver fchart (KOSPI/KOSDAQ) : KRX 15:30 정규장 공식 일봉 (직전 거래일 명시 대조)
- Naver FX_USDKRW 15:30 KST 고정 + Yahoo KRW=X 15:25~15:30 5분봉 외부 교차 검증 (API 키 불필요)
- 종가 확정(priceSession == CLOSED & priceDate == 오늘 KST) 전 생성 금지
- 검증 실패 시 output/failed/ 격리 보관 후 중단·텔레그램 알림
"""
import argparse
import html
import json
import math
import os
import re
import shutil
import statistics
import sys
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, Rectangle
import numpy as np
import requests

KST = ZoneInfo("Asia/Seoul")
UA_STR = (
    "Mozilla/5.0 (compatible; Google-Agent; "
    "+https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)"
)
UA = {"User-Agent": UA_STR}
MOMOFORT_DATA_URL = "https://momofort.com/data.json"
NAVER_FCHART_URL = "https://fchart.stock.naver.com/sise.nhn"
NAVER_FX_CHART_URL = "https://api.stock.naver.com/chart/domestic/exchange/FX_USDKRW"
YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"

# 한국 증시 공휴일 (2025~2027)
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

# 통일된 디자인 팔레트 (네이비·블루 기본 + 단일 강조색 + 단일 경고색)
# 상승/하락 빨강·파랑은 수치 방향 표시에만 사용, 배경·박스 색으로 절대 사용 금지
C_BG = "#0B1220"          # 전체 배경 (딥 네이비)
C_CARD = "#121C2E"        # 카드 배경 (통일 슬레이트 네이비)
C_CARD_ALT = "#162338"    # 보조 행 배경
C_BORDER = "#243552"      # 카드 테두리
C_TXT = "#F1F5F9"         # 본문 흰색
C_SUB = "#94A3B8"         # 보조 회색
C_MUTED = "#64748B"       # 하단/눈금 회색
C_ACCENT = "#3B82F6"      # 단일 강조색 (모모포트 블루)
C_WARN = "#F59E0B"        # 단일 경고색 (앰버)
C_UP_TXT = "#F87171"      # 상승 수치 텍스트 전용
C_DN_TXT = "#60A5FA"      # 하락 수치 텍스트 전용

# 타이포그래피 (1600x1000 @ 100dpi -> 1pt ≈ 1.39px)
# 제목 44px+(34pt), 종목명·핵심숫자 36px+(26pt+), 본문 28px+(20.5pt+)
FS_TITLE = 33      # ~46px
FS_SUB = 21        # ~29px
FS_KPI = 48        # ~67px
FS_HEAD = 26       # ~36px
FS_BODY = 21       # ~29px
FS_SMALL = 20.5    # ~28.5px (모바일 400px 축소 시 ~7.1px)


def setup_fonts():
    from matplotlib import font_manager
    candidate_paths = [
        "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
        "/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf",
        "/usr/share/fonts/truetype/nanum/NanumBarunGothic.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    ]
    for fp in candidate_paths:
        if os.path.exists(fp):
            try:
                font_manager.fontManager.addfont(fp)
            except Exception:
                pass
    preferred = [
        "NanumGothic", "NanumBarunGothic", "Noto Sans CJK KR",
        "Noto Sans CJK JP", "AppleGothic", "Malgun Gothic",
        "Noto Sans KR", "DejaVu Sans",
    ]
    avail = {f.name for f in font_manager.fontManager.ttflist}
    chosen = [p for p in preferred if p in avail]
    if not chosen:
        chosen = ["DejaVu Sans"]
    plt.rcParams["font.family"] = "sans-serif"
    plt.rcParams["font.sans-serif"] = chosen + ["DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False


# ---------- 날짜 / 수학 유틸 ----------
def is_krx_trading_day(d: date) -> bool:
    return d.weekday() < 5 and d.isoformat() not in KRX_HOLIDAYS


def expected_prev_krx_trading_day(d: date) -> date:
    cur = d - timedelta(days=1)
    while not is_krx_trading_day(cur):
        cur -= timedelta(days=1)
    return cur


def calc_pct_change(today_close: float, prev_close: float) -> float:
    if prev_close is None or prev_close <= 0:
        raise ValueError(f"전일 종가 오류: {prev_close}")
    return (today_close - prev_close) / prev_close * 100.0


def sign_arrow(chg: float) -> str:
    if chg > 0:
        return "▲"
    if chg < 0:
        return "▼"
    return "―"


def sign_word(chg: float) -> str:
    if chg > 0:
        return "상승"
    if chg < 0:
        return "하락"
    return "보합"


def dir_color(val: float) -> str:
    if val > 0:
        return C_UP_TXT
    if val < 0:
        return C_DN_TXT
    return C_SUB


def _num(val, default=None):
    if val is None:
        return default
    if isinstance(val, (int, float)):
        return None if (math.isnan(val) or math.isinf(val)) else float(val)
    s = str(val).replace(",", "").replace("원", "").replace("%", "").replace("pt", "").strip()
    if not s or s.lower() in ("nan", "none", "null", "undefined", "-"):
        return default
    try:
        v = float(s)
        return None if (math.isnan(v) or math.isinf(v)) else v
    except ValueError:
        return default


def round_krx_tick(p: float) -> int:
    if not p or p <= 0:
        return 0
    tick = (
        1 if p < 2000 else
        5 if p < 5000 else
        10 if p < 20000 else
        50 if p < 50000 else
        100 if p < 200000 else
        500 if p < 500000 else
        1000
    )
    return int(round(p / tick) * tick)


def _dedupe_sort_rows(rows: list[dict]) -> list[dict]:
    by_date = {}
    for row in rows:
        d = row["date"]
        by_date[d] = row
    return [by_date[k] for k in sorted(by_date.keys())]


# ---------- 데이터 수집 ----------
def fetch_momofort() -> dict:
    r = requests.get(MOMOFORT_DATA_URL, headers=UA, timeout=30)
    r.raise_for_status()
    return r.json()


def fetch_naver_fchart(symbol: str, count: int = 30) -> list[dict]:
    """KRX 공식 지수 일봉 (Naver fchart: KOSPI/KOSDAQ)."""
    r = requests.get(
        NAVER_FCHART_URL,
        params={"symbol": symbol, "timeframe": "day", "count": str(count), "requestType": "0"},
        headers=UA,
        timeout=20,
    )
    r.raise_for_status()
    xml_txt = r.content.decode("euc-kr", errors="replace")
    rows = []
    for raw in re.findall(r'data="([^"]+)"', xml_txt):
        parts = raw.split("|")
        if len(parts) < 5:
            continue
        ds = parts[0].strip()
        if len(ds) != 8 or not ds.isdigit():
            continue
        d_str = f"{ds[:4]}-{ds[4:6]}-{ds[6:8]}"
        o, h, l, c = _num(parts[1]), _num(parts[2]), _num(parts[3]), _num(parts[4])
        if c is None or c <= 0:
            continue
        ts = int(datetime.fromisoformat(d_str).replace(hour=15, minute=30, tzinfo=KST).timestamp())
        rows.append({
            "date": d_str, "ts": ts,
            "o": o if o else c, "h": h if h else c, "l": l if l else c, "c": c,
            "source": "naver_fchart",
        })
    if len(rows) < 5:
        raise ValueError(f"Naver fchart {symbol}: 일봉 부족 ({len(rows)}개)")
    return _dedupe_sort_rows(rows)


def series_stats(rows: list[dict], target_date: str, check_krx_prev_day: bool = True,
                 name: str = "") -> dict:
    """직전 거래일 명시 대조 후 종가·등락률 산출."""
    filtered = [r for r in rows if r["date"] <= target_date]
    if len(filtered) < 2:
        raise ValueError(f"{name}: {target_date} 이하 거래일 부족")
    last_row = filtered[-1]
    prev_row = filtered[-2]
    if check_krx_prev_day:
        if last_row["date"] != target_date:
            raise ValueError(f"{name}: 당일({target_date}) 종가 없음 (최근={last_row['date']})")
        exp_prev = expected_prev_krx_trading_day(date.fromisoformat(target_date)).isoformat()
        if prev_row["date"] != exp_prev:
            raise ValueError(
                f"{name}: 직전 거래일 불일치 (기대={exp_prev}, 실제={prev_row['date']})"
            )
    chg = calc_pct_change(last_row["c"], prev_row["c"])
    return {
        "last": last_row["c"],
        "prev": prev_row["c"],
        "diff": last_row["c"] - prev_row["c"],
        "chg": chg,
        "last_date": last_row["date"],
        "prev_date": prev_row["date"],
        "source": last_row.get("source", "unknown"),
    }


def fetch_seoul_fx_1530(target_date: str) -> dict | None:
    """서울외환시장 15:30 KST 종가 기준 환율 수집 + Yahoo 15:25~15:30 5분봉 외부 대조.

    - API 키 없이 공개 JSON 차트만 사용
    - 야간·연장거래 실시간 호가를 쓰지 않고 15:30 KST 시점 고정
    - 외부 교차 대조(Yahoo 5m 15:25 KST 바)와 0.5% 초과 괴리 시 None 반환(틀린 값 출력 방지)
    """
    td = date.fromisoformat(target_date)
    prev_date = expected_prev_krx_trading_day(td).isoformat()
    td_ymd = target_date.replace("-", "")
    prev_ymd = prev_date.replace("-", "")

    def _pick_1530_tick(pts: list[dict], ymd: str) -> tuple[float | None, str | None]:
        best_px, best_dt, best_sec = None, None, 10**9
        for pt in pts:
            ldt = str(pt.get("localDateTime", ""))
            if not ldt.startswith(ymd) or len(ldt) < 12:
                continue
            hh = int(ldt[8:10])
            mm = int(ldt[10:12])
            ss = int(ldt[12:14]) if len(ldt) >= 14 else 0
            sec = hh * 3600 + mm * 60 + ss
            target_sec = 15 * 3600 + 30 * 60
            # 15:20 ~ 15:35 범위 내에서 15:30:00에 가장 가까운 시세 (15:30:00~15:31:00 최우선)
            if 15 * 3600 + 20 * 60 <= sec <= 15 * 3600 + 35 * 60:
                px = _num(pt.get("currentPrice"))
                if px is None or px <= 0:
                    continue
                dist = abs(sec - target_sec)
                if dist < best_sec:
                    best_sec = dist
                    best_px = px
                    best_dt = ldt
        return best_px, best_dt

    try:
        r_day = requests.get(
            NAVER_FX_CHART_URL, params={"periodType": "day"}, headers=UA, timeout=15
        )
        r_day.raise_for_status()
        day_json = r_day.json()
        day_infos = day_json.get("priceInfos") or []
        today_px, today_dt = _pick_1530_tick(day_infos, td_ymd)

        r_wk = requests.get(
            NAVER_FX_CHART_URL, params={"periodType": "week"}, headers=UA, timeout=15
        )
        r_wk.raise_for_status()
        wk_json = r_wk.json()
        wk_infos = wk_json.get("priceInfos") or {}

        if today_px is None and isinstance(wk_infos, dict) and td_ymd in wk_infos:
            today_px, today_dt = _pick_1530_tick(wk_infos[td_ymd], td_ymd)

        prev_px, prev_dt = (None, None)
        if isinstance(wk_infos, dict) and prev_ymd in wk_infos:
            prev_px, prev_dt = _pick_1530_tick(wk_infos[prev_ymd], prev_ymd)

        if today_px is None or prev_px is None:
            return {
                "available": False,
                "reason": f"15:30 시점 데이터 누락 (today={today_px}, prev={prev_px})",
            }

        # 독립 외부 대조: Yahoo KRW=X 5분봉 (15:25 KST 바 = 15:25~15:30 KST 종가)
        ext_today, ext_prev = None, None
        try:
            ry = requests.get(
                YAHOO_CHART_URL.format(symbol="KRW=X"),
                params={"interval": "5m", "range": "5d"},
                headers=UA,
                timeout=15,
            )
            ry.raise_for_status()
            yj = ry.json()["chart"]["result"][0]
            ts_list = yj.get("timestamp") or []
            cl_list = yj["indicators"]["quote"][0].get("close") or []
            for t, c in zip(ts_list, cl_list):
                if c is None:
                    continue
                dt = datetime.fromtimestamp(t, tz=KST)
                ds = dt.strftime("%Y-%m-%d")
                if dt.hour == 15 and dt.minute == 25:
                    if ds == target_date:
                        ext_today = float(c)
                    elif ds == prev_date:
                        ext_prev = float(c)
        except Exception as e:
            return {
                "available": False,
                "reason": f"외부 대조(Yahoo 15:30) 실패: {e}",
            }

        if ext_today is None:
            return {
                "available": False,
                "reason": f"외부 대조(Yahoo 15:25 KST) 당일({target_date}) 바 없음",
            }

        ext_diff_pct = abs(today_px - ext_today) / ext_today * 100.0
        if ext_diff_pct > 0.5:
            return {
                "available": False,
                "reason": (
                    f"15:30 외부 대조 괴리 초과: Naver={today_px:.2f} vs "
                    f"Yahoo={ext_today:.2f} ({ext_diff_pct:.2f}% > 0.5%)"
                ),
            }

        diff_won = today_px - prev_px
        chg_pct = calc_pct_change(today_px, prev_px)
        return {
            "available": True,
            "date": target_date,
            "prev_date": prev_date,
            "last": round(today_px, 1),
            "prev": round(prev_px, 1),
            "diff_won": round(diff_won, 1),
            "chg_pct": round(chg_pct, 2),
            "tick_time": today_dt,
            "prev_tick_time": prev_dt,
            "ext_yahoo_1530": round(ext_today, 2),
            "ext_diff_pct": round(ext_diff_pct, 3),
            "basis": "15:30 종가",
        }
    except Exception as e:
        return {"available": False, "reason": f"환율 15:30 수집 오류: {e}"}


# ---------- 모모포트 고유 지표 산출 (index.html 공식 100% 동일) ----------
def compute_onset_buy_plan(stock: dict) -> dict:
    """index.html의 computeOnsetBuyPlan + computeTimingSignal과 동일 공식."""
    cur = _num(stock.get("lastClose") or stock.get("price"), 0.0) or 0.0
    raw_stop = _num(stock.get("trailingStopPrice"), 0.0) or 0.0
    stop = round_krx_tick(raw_stop if 0 < raw_stop < cur else cur * 0.92)
    wc = stock.get("weeklyCandles") or []
    last_w = wc[-1] if wc else {}
    ma4 = _num(last_w.get("ma4") if last_w.get("ma4") is not None else last_w.get("m4")) or (cur * 0.975)
    prev_slice = wc[max(0, len(wc) - 13):len(wc) - 1] if len(wc) >= 5 else []
    base_pivot = max(
        (_num(c.get("high") or c.get("close"), 0.0) or 0.0 for c in prev_slice),
        default=0.0,
    )

    stop_gap = ((cur - stop) / cur * 100.0) if cur > 0 else 10.0
    ma4_gap = ((cur / ma4) - 1.0) * 100.0 if ma4 > 0 else 0.0
    is_red = (raw_stop > 0 and cur <= raw_stop) or stop_gap > 15.0 or ma4_gap > 12.0
    over_pivot = base_pivot > 0 and cur > base_pivot * 1.06

    if is_red or over_pivot or stop_gap > 14.0:
        risk_cap_high = (stop / 0.89) if stop > 0 else (cur * 0.94)
        safe_floor = stop * 1.02
        raw_low = max(safe_floor, min(ma4, cur * 0.92))
        clamped_low = min(raw_low, cur * 0.95)
        raw_pull_high = min(cur * 0.96, max(clamped_low * 1.03, min(ma4 * 1.035, risk_cap_high)))
        band_low = round_krx_tick(clamped_low)
        band_high = round_krx_tick(min(cur * 0.975, max(band_low * 1.025, raw_pull_high)))
        if band_high <= band_low:
            band_low = round_krx_tick(max(stop * 1.01, band_high * 0.97))
        position = "above"
        pos_label = "이격과대 · 눌림 대기" if is_red else "밴드 위 · 눌림 대기"
    else:
        clamped_ma4 = max(cur * 0.955, min(cur * 0.985, ma4))
        entry2 = round_krx_tick(min(cur, max(clamped_ma4, stop * 1.015)))
        band_low = entry2
        band_high = round_krx_tick(max(band_low * 1.025, cur * 1.025))
        if cur < band_low:
            position = "below"
            pos_label = "밴드 아래"
        elif cur > band_high:
            position = "above"
            pos_label = "밴드 위 · 눌림 대기"
        else:
            position = "in"
            pos_label = "밴드 안"

    raw_stop_dist = ((cur - raw_stop) / cur * 100.0) if (cur > 0 and raw_stop > 0) else stop_gap
    return {
        "ticker": str(stock.get("ticker", "")),
        "name": str(stock.get("name", "")),
        "cur": cur,
        "band_low": band_low,
        "band_high": band_high,
        "position": position,      # "in" | "above" | "below"
        "pos_label": pos_label,
        "stop": raw_stop,
        "stop_dist": round(raw_stop_dist, 1),
        "rs": int(_num(stock.get("rsPercentile"), 0) or 0),
        "score27": str(stock.get("totalScore27") or stock.get("score") or ""),
        "align_weeks": int(_num(stock.get("alignWeeks"), 0) or 0),
    }


def classify_exit_reason(item: dict) -> str:
    """이탈 종목의 data.json 사유를 간결한 분류 문자열로 정리."""
    raw = str(item.get("reason") or "")
    parts = []
    if "방어선" in raw or "손절" in raw:
        parts.append("방어선 이탈")
    if "정배열" in raw and ("붕괴" in raw or "이탈" in raw or "미달" in raw):
        parts.append("정배열 붕괴")
    if "등급" in raw:
        parts.append("등급 하락")
    mdd_m = re.search(r"MDD\s*\d+%", raw)
    if mdd_m:
        parts.append(mdd_m.group(0))
    if "신고가" in raw and "정체" in raw:
        m = re.search(r"신고가\s*\d+주\s*정체", raw)
        if m:
            parts.append(m.group(0))
    if not parts:
        # fallback: 첫 두 토막
        segs = [s.strip() for s in raw.split("·") if s.strip()]
        parts = segs[:2] if segs else ["규칙 이탈"]
    return " · ".join(parts[:2])


def extract_my_positions(momo: dict) -> list[dict]:
    """MY_PORTFOLIO_STATUS에서 보유 종목 비중(%)·거리(%) 추출 (금액 절대 미포함)."""
    raw_list = momo.get("MY_PORTFOLIO_STATUS") or []
    if not raw_list:
        return []
    stock_by_ticker = {str(s.get("ticker", "")): s for s in (momo.get("STOCKS_DATA") or [])}
    out = []
    for h in raw_list:
        tk = str(h.get("ticker", ""))
        st = stock_by_ticker.get(tk, {})
        cur = _num(h.get("currentPrice") or st.get("lastClose") or st.get("price"), 0.0) or 0.0
        avg = _num(h.get("avgPrice") or h.get("entryPrice"), 0.0) or 0.0
        stop = _num(h.get("stopPrice") or h.get("trailingStopPrice") or st.get("trailingStopPrice"), 0.0) or 0.0
        tp1 = _num(h.get("tp1") or h.get("targetPrice"), 0.0) or 0.0
        if tp1 <= 0 and avg > 0 and stop > 0 and avg > stop:
            tp1 = avg + (avg - stop) * 2.0
        weight = _num(h.get("weightPct") or h.get("weight"), 0.0) or 0.0
        pnl_pct = ((cur - avg) / avg * 100.0) if (cur > 0 and avg > 0) else 0.0
        stop_dist = ((cur - stop) / cur * 100.0) if (cur > 0 and stop > 0) else 0.0
        tp1_dist = ((tp1 - cur) / cur * 100.0) if (cur > 0 and tp1 > 0) else 0.0
        out.append({
            "ticker": tk,
            "name": str(h.get("name") or st.get("name") or tk),
            "weight_pct": round(weight, 1),
            "pnl_pct": round(pnl_pct, 1),
            "stop_dist": round(stop_dist, 1),
            "tp1_dist": round(tp1_dist, 1),
            "breached": bool(stop > 0 and cur <= stop),
        })
    out.sort(key=lambda x: x["stop_dist"])
    return out


def summarize_signal_verify(momo: dict) -> dict:
    """SIGNAL_VERIFY 실측(live) vs 소급(retro) 분리 집계."""
    sv = momo.get("SIGNAL_VERIFY") or {}
    live = sv.get("liveEvents") or []
    retro = sv.get("retroEvents") or []

    def _stats(evts: list[dict]) -> dict:
        r1 = [e["outcome"]["ret1wA"] for e in evts if (e.get("outcome") or {}).get("ret1wA") is not None]
        r4 = [e["outcome"]["ret4wA"] for e in evts if (e.get("outcome") or {}).get("ret4wA") is not None]
        rc = [e["outcome"]["currentRetA"] for e in evts if (e.get("outcome") or {}).get("currentRetA") is not None]
        return {
            "n": len(evts),
            "n_d5": len(r1),
            "med_d5": round(statistics.median(r1), 2) if r1 else None,
            "n_d20": len(r4),
            "med_d20": round(statistics.median(r4), 2) if r4 else None,
            "n_cur": len(rc),
            "med_cur": round(statistics.median(rc), 2) if rc else None,
        }

    recent_live = []
    for e in sorted(live, key=lambda x: (str(x.get("date", "")), str(x.get("name", ""))), reverse=True)[:5]:
        oc = e.get("outcome") or {}
        recent_live.append({
            "date": str(e.get("date", "")),
            "name": str(e.get("name", "")),
            "elapsed": int(_num(oc.get("elapsedDays"), 0) or 0),
            "ret_d5": _num(oc.get("ret1wA")),
            "ret_d20": _num(oc.get("ret4wA")),
            "ret_cur": _num(oc.get("currentRetA")),
        })

    return {
        "live": _stats(live),
        "retro": _stats(retro),
        "recent_live": recent_live,
        "total_n": len(live) + len(retro),
    }


def extract_entered_enriched(momo: dict) -> list[dict]:
    """ONSET_TRANSITIONS.entered를 STOCKS_DATA와 결합해 RS·27점·정배열 주차 완비."""
    ot = momo.get("ONSET_TRANSITIONS") or {}
    stocks = {str(s.get("ticker", "")): s for s in (momo.get("STOCKS_DATA") or [])}
    out = []
    for item in (ot.get("entered") or []):
        tk = str(item.get("ticker", ""))
        st = stocks.get(tk, {})
        # totalScore27은 STOCKS_DATA 우선, 없으면 reason에서 파싱
        s27 = str(st.get("totalScore27") or "")
        if not s27:
            m = re.search(r"점수\s*([\d.]+/27)", str(item.get("reason", "")))
            s27 = m.group(1) if m else f"{_num(item.get('score'), 0):.1f}/12"
        aw = int(_num(st.get("alignWeeks"), 0) or 0)
        if aw <= 0:
            m = re.search(r"정배열\s*(\d+)주", str(item.get("reason", "")))
            aw = int(m.group(1)) if m else 1
        out.append({
            "ticker": tk,
            "name": str(item.get("name") or st.get("name") or ""),
            "rs": int(_num(item.get("rsPercentile") or st.get("rsPercentile"), 0) or 0),
            "score27": s27,
            "align_weeks": aw,
            "grade": str(item.get("rightBadge") or st.get("rightBadge") or "B"),
        })
    return out


def extract_exited_enriched(momo: dict) -> list[dict]:
    ot = momo.get("ONSET_TRANSITIONS") or {}
    out = []
    for item in (ot.get("exited") or []):
        out.append({
            "ticker": str(item.get("ticker", "")),
            "name": str(item.get("name", "")),
            "change_text": str(item.get("changeText", "")),
            "reason_short": classify_exit_reason(item),
        })
    return out


# ---------- 공통 장표 프레임 (아이콘 + 위계 + 카드) ----------
def _new_canvas():
    fig = plt.figure(figsize=(16, 10), dpi=100, facecolor=C_BG)
    ax = fig.add_axes([0, 0, 1, 1], facecolor=C_BG)
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")
    return fig, ax


def _card(ax, x, y, w, h, fc=C_CARD, ec=C_BORDER, lw=1.6, radius=0.016):
    patch = FancyBboxPatch(
        (x, y), w, h,
        boxstyle=f"round,pad=0,rounding_size={radius}",
        facecolor=fc, edgecolor=ec, linewidth=lw, zorder=2,
    )
    ax.add_patch(patch)
    return patch


def _draw_brand_icon(ax, x=0.032, y=0.908, size=0.040):
    """MOMOFORT 대표 벡터 아이콘 (이모지 금지)."""
    # 16:10 비율 보정 (세로 size, 가로 size * 10/16)
    w = size * (10.0 / 16.0)
    h = size
    box = FancyBboxPatch(
        (x, y), w, h,
        boxstyle="round,pad=0,rounding_size=0.007",
        facecolor=C_ACCENT, edgecolor="none", zorder=5,
    )
    ax.add_patch(box)
    # 상승 막대 3개 모티프
    bw = w * 0.16
    for i, frac in enumerate((0.36, 0.56, 0.78)):
        bx = x + w * (0.18 + i * 0.24)
        by = y + h * 0.16
        bh = h * 0.68 * frac
        ax.add_patch(Rectangle((bx, by), bw, bh, facecolor="#FFFFFF", edgecolor="none", zorder=6))


def _draw_header(ax, title: str, subtitle: str, date_str: str, page_idx: int, page_total: int):
    _draw_brand_icon(ax, x=0.032, y=0.916, size=0.044)
    ax.text(
        0.068, 0.938, "MOMOFORT",
        fontsize=20, fontweight="bold", color=C_TXT, va="center", ha="left", zorder=5,
    )
    ax.text(
        0.195, 0.938, f"{date_str}  ·  KRX 15:30 종가 기준",
        fontsize=17, color=C_SUB, va="center", ha="left", zorder=5,
    )
    # 우측 페이지 배지
    _card(ax, 0.905, 0.914, 0.063, 0.046, fc=C_CARD_ALT, ec=C_BORDER, lw=1.2, radius=0.010)
    ax.text(
        0.9365, 0.937, f"{page_idx} / {page_total}",
        fontsize=18, fontweight="bold", color=C_SUB, va="center", ha="center", zorder=6,
    )
    # 한 줄 메시지 제목 (44px+)
    ax.text(
        0.032, 0.858, title,
        fontsize=FS_TITLE, fontweight="bold", color=C_TXT, va="center", ha="left", zorder=5,
    )
    if subtitle:
        ax.text(
            0.032, 0.804, subtitle,
            fontsize=FS_SUB, color=C_SUB, va="center", ha="left", zorder=5,
        )
    # 구분선
    ax.plot([0.032, 0.968], [0.774, 0.774], color=C_BORDER, lw=1.4, zorder=4)


def _draw_footer(ax, text: str):
    ax.plot([0.032, 0.968], [0.088, 0.088], color=C_BORDER, lw=1.0, zorder=4)
    ax.text(
        0.032, 0.050, text,
        fontsize=FS_SMALL, color=C_SUB, va="center", ha="left", zorder=5,
    )


def _save_fig(fig, path: str):
    fig.savefig(path, dpi=100, facecolor=C_BG)
    plt.close(fig)


# ---------- 장표 1: 오늘의 모모포트 ----------
def render_chart_01_today(ctx: dict, out_path: str, page_total: int):
    fig, ax = _new_canvas()
    n_onset = ctx["onset_count"]
    n_in = len(ctx["entered"])
    n_out = len(ctx["exited"])
    br = ctx["breadth_total"]
    verdict = ctx["verdict_line"]

    _draw_header(
        ax,
        title=verdict,
        subtitle="오늘 모모포트 규칙 화면의 핵심 숫자 4개",
        date_str=ctx["date_str"],
        page_idx=1,
        page_total=page_total,
    )

    # 2x2 대형 KPI 카드 (체온 제외 — 체온은 6장)
    kpis = [
        ("초입 종목", f"{n_onset}개", "규칙 통과 후보군", C_ACCENT),
        ("오늘 신규 진입", f"{n_in}개", "오늘 새로 편입" if n_in > 0 else "신규 편입 없음", C_ACCENT if n_in > 0 else C_SUB),
        ("오늘 이탈", f"{n_out}개", "규칙 밖으로 이동" if n_out > 0 else "이탈 종목 없음", C_WARN if n_out > 0 else C_SUB),
        ("주봉 정배열 (브레드스)", f"{br:.1f}%", "기준 15% 미만 · 좁은 장" if br < 15.0 else "기준 15% 이상 · 확산", C_WARN if br < 15.0 else C_ACCENT),
    ]
    cw, ch = 0.454, 0.295
    gap_x, gap_y = 0.028, 0.036
    for idx, (label, big_val, sub_txt, bar_col) in enumerate(kpis):
        col = idx % 2
        row = idx // 2
        x = 0.032 + col * (cw + gap_x)
        y = 0.440 - row * (ch + gap_y)
        _card(ax, x, y, cw, ch)
        # 상단 얇은 상태 바 (강조색 또는 경고색만)
        ax.add_patch(Rectangle((x + 0.018, y + ch - 0.014), 0.090, 0.008, facecolor=bar_col, edgecolor="none", zorder=4))
        ax.text(x + 0.022, y + ch - 0.058, label, fontsize=FS_HEAD, fontweight="bold", color=C_SUB, va="center", zorder=5)
        ax.text(x + 0.022, y + ch * 0.46, big_val, fontsize=54, fontweight="bold", color=C_TXT, va="center", zorder=5)
        ax.text(x + 0.022, y + 0.048, sub_txt, fontsize=FS_BODY, color=bar_col if bar_col == C_WARN else C_SUB, va="center", zorder=5)

    # 하단 작은 한 줄: 코스피·코스닥 종가 + 주봉 정배열 코스피·코스닥 구분
    kp, kq = ctx["kospi"], ctx["kosdaq"]
    footer = (
        f"코스피 {kp['last']:,.2f} ({kp['chg']:+.2f}%)  ·  "
        f"코스닥 {kq['last']:,.2f} ({kq['chg']:+.2f}%)    |    "
        f"주봉 정배열  코스피 {ctx['breadth_kospi']:.1f}% · 코스닥 {ctx['breadth_kosdaq']:.1f}%"
    )
    _draw_footer(ax, footer)
    _save_fig(fig, out_path)


# ---------- 장표 2: 초입 진입·이탈 ----------
def render_chart_02_changes(ctx: dict, out_path: str, page_total: int):
    fig, ax = _new_canvas()
    entered = ctx["entered"]
    exited = ctx["exited"]
    n_in, n_out = len(entered), len(exited)

    if n_in == 0 and n_out == 0:
        title = "오늘은 초입 진입도 이탈도 없다"
    elif n_in == 0:
        title = f"오늘은 새로 들어온 종목이 없다 (이탈 {n_out}개)"
    elif n_out == 0:
        title = f"오늘 초입에 {n_in}종목 새로 들어왔다"
    else:
        title = f"오늘 초입에 {n_in}종목 들어오고 {n_out}종목 나갔다"

    _draw_header(
        ax,
        title=title,
        subtitle="신규 진입은 RS · 종합 27점 · 정배열 주차, 이탈은 규칙 사유 기준",
        date_str=ctx["date_str"],
        page_idx=2,
        page_total=page_total,
    )

    # 좌측: 신규 진입 (폭 0.59) / 우측: 이탈 (폭 0.32)
    _card(ax, 0.032, 0.115, 0.590, 0.630)
    ax.text(0.054, 0.708, f"신규 진입 ({n_in})", fontsize=FS_HEAD, fontweight="bold", color=C_ACCENT, va="center", zorder=5)

    if n_in == 0:
        ax.text(
            0.327, 0.415, "오늘은 새로 들어온 종목이 없다",
            fontsize=30, fontweight="bold", color=C_TXT, va="center", ha="center", zorder=5,
        )
        ax.text(
            0.327, 0.345, "규칙을 통과한 신규 초입 후보 없음",
            fontsize=FS_BODY, color=C_SUB, va="center", ha="center", zorder=5,
        )
    else:
        # 헤더 행
        ax.text(0.054, 0.648, "종목", fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)
        ax.text(0.325, 0.648, "RS", fontsize=FS_SMALL, color=C_SUB, va="center", ha="right", zorder=5)
        ax.text(0.470, 0.648, "점수(27)", fontsize=FS_SMALL, color=C_SUB, va="center", ha="right", zorder=5)
        ax.text(0.598, 0.648, "정배열", fontsize=FS_SMALL, color=C_SUB, va="center", ha="right", zorder=5)
        ax.plot([0.050, 0.604], [0.620, 0.620], color=C_BORDER, lw=1.2, zorder=4)

        show_in = entered[:6]
        row_h = 0.078
        for i, it in enumerate(show_in):
            ry = 0.570 - i * row_h
            if i % 2 == 1:
                ax.add_patch(Rectangle((0.044, ry - 0.034), 0.566, 0.068, facecolor=C_CARD_ALT, edgecolor="none", zorder=3))
            name_disp = it["name"][:10]
            ax.text(0.054, ry, name_disp, fontsize=FS_HEAD, fontweight="bold", color=C_TXT, va="center", zorder=5)
            ax.text(0.325, ry, f"{it['rs']}", fontsize=FS_HEAD, fontweight="bold", color=C_ACCENT, va="center", ha="right", zorder=5)
            ax.text(0.470, ry, it["score27"], fontsize=FS_BODY, color=C_TXT, va="center", ha="right", zorder=5)
            ax.text(0.598, ry, f"{it['align_weeks']}주", fontsize=FS_BODY, color=C_SUB, va="center", ha="right", zorder=5)
        if n_in > 6:
            ax.text(0.054, 0.145, f"외 {n_in - 6}종목", fontsize=FS_BODY, color=C_SUB, va="center", zorder=5)

    # 우측: 이탈 카드
    _card(ax, 0.648, 0.115, 0.320, 0.630)
    ax.text(0.670, 0.708, f"초입 이탈 ({n_out})", fontsize=FS_HEAD, fontweight="bold", color=C_WARN, va="center", zorder=5)

    if n_out == 0:
        ax.text(
            0.808, 0.415, "이탈 종목 없음",
            fontsize=28, fontweight="bold", color=C_TXT, va="center", ha="center", zorder=5,
        )
    else:
        ax.plot([0.666, 0.950], [0.620, 0.620], color=C_BORDER, lw=1.2, zorder=4)
        for i, it in enumerate(exited[:5]):
            ry = 0.555 - i * 0.105
            ax.text(0.670, ry + 0.015, it["name"][:10], fontsize=FS_HEAD, fontweight="bold", color=C_TXT, va="center", zorder=5)
            ax.text(0.946, ry + 0.015, it["change_text"], fontsize=FS_BODY, fontweight="bold", color=C_DN_TXT if "▼" in it["change_text"] else C_SUB, va="center", ha="right", zorder=5)
            ax.text(0.670, ry - 0.032, it["reason_short"][:22], fontsize=FS_SMALL, color=C_WARN, va="center", zorder=5)
        if n_out > 5:
            ax.text(0.670, 0.145, f"외 {n_out - 5}종목", fontsize=FS_BODY, color=C_SUB, va="center", zorder=5)

    _draw_footer(ax, f"당일 초입 전체 {ctx['onset_count']}종목 중 신규 {n_in} · 이탈 {n_out} (data.json 기준)")
    _save_fig(fig, out_path)


# ---------- 장표 3: 매수밴드 지도 (후보 종목) ----------
def render_chart_03_buy_band(ctx: dict, out_path: str, page_total: int):
    fig, ax = _new_canvas()
    plans = ctx["buy_plans"]
    in_band = [p for p in plans if p["position"] == "in"]
    above = [p for p in plans if p["position"] == "above"]
    below = [p for p in plans if p["position"] == "below"]

    title = f"초입 후보 중 매수밴드 안은 {len(in_band)}개"
    subtitle = f"전체 초입 {len(plans)}종목  ·  밴드 안 {len(in_band)}  ·  눌림 대기(밴드 위) {len(above)}  ·  밴드 아래 {len(below)}"
    _draw_header(ax, title=title, subtitle=subtitle, date_str=ctx["date_str"], page_idx=3, page_total=page_total)

    # 밴드 안 우선 + RS 순으로 상위 7개 표시, 나머지는 "외 N종목"
    ordered = sorted(plans, key=lambda x: (0 if x["position"] == "in" else (1 if x["position"] == "below" else 2), -x["rs"]))
    show = ordered[:7]
    remain = len(ordered) - len(show)

    _card(ax, 0.032, 0.115, 0.936, 0.630)
    ax.text(0.056, 0.708, "후보 종목", fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)
    ax.text(0.310, 0.708, "상태", fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)
    ax.text(0.620, 0.708, "현재가", fontsize=FS_SMALL, color=C_SUB, va="center", ha="right", zorder=5)
    ax.text(0.865, 0.708, "매수밴드 (2차~1차)", fontsize=FS_SMALL, color=C_SUB, va="center", ha="right", zorder=5)
    ax.text(0.944, 0.708, "RS", fontsize=FS_SMALL, color=C_SUB, va="center", ha="right", zorder=5)
    ax.plot([0.050, 0.950], [0.678, 0.678], color=C_BORDER, lw=1.2, zorder=4)

    row_h = 0.068
    for i, p in enumerate(show):
        ry = 0.636 - i * row_h
        if i % 2 == 1:
            ax.add_patch(Rectangle((0.044, ry - 0.032), 0.912, 0.064, facecolor=C_CARD_ALT, edgecolor="none", zorder=3))
        is_in = p["position"] == "in"
        dot_col = C_ACCENT if is_in else C_SUB
        ax.add_patch(Rectangle((0.048, ry - 0.018), 0.006, 0.036, facecolor=dot_col, edgecolor="none", zorder=5))
        ax.text(0.064, ry, p["name"][:11], fontsize=FS_HEAD, fontweight="bold", color=C_TXT, va="center", zorder=5)
        ax.text(0.310, ry, p["pos_label"], fontsize=FS_BODY, fontweight="bold" if is_in else "normal", color=C_ACCENT if is_in else C_SUB, va="center", zorder=5)
        ax.text(0.620, ry, f"{p['cur']:,.0f}원", fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", ha="right", zorder=5)
        ax.text(0.865, ry, f"{p['band_low']:,.0f} ~ {p['band_high']:,.0f}", fontsize=FS_BODY, color=C_SUB, va="center", ha="right", zorder=5)
        ax.text(0.944, ry, f"{p['rs']}", fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", ha="right", zorder=5)

    if remain > 0:
        ax.text(0.056, 0.138, f"외 {remain}종목 (모두 눌림 대기 · RS 순 접음)", fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)

    _draw_footer(ax, "초입 후보 종목 기준 매수밴드 위치 (추격 매수 회피 · 분할 진입 참고)")
    _save_fig(fig, out_path)


# ---------- 장표 4: 내 포지션 (신규 — 금액 미표기, 비중 %·거리 %만) ----------
def render_chart_04_positions(ctx: dict, out_path: str, page_total: int):
    fig, ax = _new_canvas()
    holdings = ctx["holdings"]

    if not holdings:
        title = "지금 보유 종목이 없다. 현금으로 기다리는 중"
        subtitle = "규칙에 맞는 자리가 올 때까지 현금 비중 100% 유지"
        _draw_header(ax, title=title, subtitle=subtitle, date_str=ctx["date_str"], page_idx=4, page_total=page_total)
        _card(ax, 0.032, 0.160, 0.936, 0.560)
        ax.add_patch(Rectangle((0.450, 0.580), 0.100, 0.010, facecolor=C_ACCENT, edgecolor="none", zorder=5))
        ax.text(
            0.500, 0.475, "보유 종목 0개  ·  현금 대기",
            fontsize=40, fontweight="bold", color=C_TXT, va="center", ha="center", zorder=5,
        )
        ax.text(
            0.500, 0.365, "지금 보유 종목이 없다. 현금으로 기다리는 중",
            fontsize=FS_HEAD, color=C_SUB, va="center", ha="center", zorder=5,
        )
        ax.text(
            0.500, 0.275,
            f"초입 후보 {ctx['onset_count']}개 중 매수밴드 안 {ctx['in_band_count']}개 · 브레드스 {ctx['breadth_total']:.1f}%",
            fontsize=FS_BODY, color=C_ACCENT, va="center", ha="center", zorder=5,
        )
        _draw_footer(ax, "내 포지션은 비중(%)과 방어선·익절 거리(%)만 공개하며 금액은 표기하지 않음")
        _save_fig(fig, out_path)
        return

    near_cnt = sum(1 for h in holdings if h["stop_dist"] <= 5.0)
    breach_cnt = sum(1 for h in holdings if h["breached"])
    if breach_cnt > 0:
        title = f"보유 {len(holdings)}종목 중 {breach_cnt}개 방어선 이탈 — 재점검 필요"
    elif near_cnt > 0:
        title = f"보유 {len(holdings)}종목 중 {near_cnt}개 방어선 5% 이내 접근"
    else:
        title = f"보유 {len(holdings)}종목, 모두 방어선 위에서 진행 중"

    _draw_header(
        ax,
        title=title,
        subtitle="보유 비중(%) · 평단 대비 · ATR 방어선 거리 · 1차 익절 거리 (금액 미표기)",
        date_str=ctx["date_str"],
        page_idx=4,
        page_total=page_total,
    )

    _card(ax, 0.032, 0.115, 0.936, 0.630)
    ax.text(0.056, 0.708, "보유 종목", fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)
    ax.text(0.370, 0.708, "비중", fontsize=FS_SMALL, color=C_SUB, va="center", ha="right", zorder=5)
    ax.text(0.530, 0.708, "평단 대비", fontsize=FS_SMALL, color=C_SUB, va="center", ha="right", zorder=5)
    ax.text(0.760, 0.708, "방어선 거리", fontsize=FS_SMALL, color=C_SUB, va="center", ha="right", zorder=5)
    ax.text(0.944, 0.708, "1차 익절까지", fontsize=FS_SMALL, color=C_SUB, va="center", ha="right", zorder=5)
    ax.plot([0.050, 0.950], [0.678, 0.678], color=C_BORDER, lw=1.2, zorder=4)

    show = holdings[:7]
    for i, h in enumerate(show):
        ry = 0.628 - i * 0.075
        if i % 2 == 1:
            ax.add_patch(Rectangle((0.044, ry - 0.032), 0.912, 0.064, facecolor=C_CARD_ALT, edgecolor="none", zorder=3))
        is_warn = h["breached"] or h["stop_dist"] <= 5.0
        stop_txt = f"{h['stop_dist']:+.1f}% (이탈=재점검)" if h["breached"] else f"{h['stop_dist']:+.1f}%"
        ax.text(0.056, ry, h["name"][:11], fontsize=FS_HEAD, fontweight="bold", color=C_TXT, va="center", zorder=5)
        ax.text(0.370, ry, f"{h['weight_pct']:.1f}%", fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", ha="right", zorder=5)
        ax.text(0.530, ry, f"{h['pnl_pct']:+.1f}%", fontsize=FS_BODY, fontweight="bold", color=dir_color(h["pnl_pct"]), va="center", ha="right", zorder=5)
        ax.text(0.760, ry, stop_txt, fontsize=FS_BODY, fontweight="bold", color=C_WARN if is_warn else C_TXT, va="center", ha="right", zorder=5)
        ax.text(0.944, ry, f"{h['tp1_dist']:+.1f}%", fontsize=FS_BODY, color=C_ACCENT, va="center", ha="right", zorder=5)

    if len(holdings) > 7:
        ax.text(0.056, 0.138, f"외 {len(holdings) - 7}종목", fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)

    _draw_footer(ax, "방어선 이탈은 자동 매도 지시가 아닌 재점검 알림 · 금액은 공개하지 않음")
    _save_fig(fig, out_path)


# ---------- 장표 5: 방어선 거리 (후보 종목 — 보유 종목 중복 제거) ----------
def render_chart_05_stop_distance(ctx: dict, out_path: str, page_total: int):
    fig, ax = _new_canvas()
    stops = ctx["candidate_stops"]
    breached = [s for s in stops if s["dist"] <= 0.0]
    within5 = [s for s in stops if 0.0 < s["dist"] <= 5.0]
    alert_n = len(breached) + len(within5)

    if breached:
        title = f"후보 중 방어선 이탈 {len(breached)}개 · 5% 이내 {len(within5)}개"
    elif within5:
        title = f"후보 중 방어선 5% 이내 접근은 {len(within5)}개"
    else:
        title = f"후보 {len(stops)}종목 모두 방어선 5% 밖 여유 구간"

    subtitle = "초입·진행 후보 종목의 현재가 대비 주봉 ATR 방어선 거리 (보유 종목 제외)"
    _draw_header(ax, title=title, subtitle=subtitle, date_str=ctx["date_str"], page_idx=5, page_total=page_total)

    _card(ax, 0.032, 0.115, 0.936, 0.630)
    show = stops[:7]
    remain = len(stops) - len(show)

    # 가로 막대 차트 영역: x=0.33 ~ 0.80 (0% 기준선 = 0.42)
    zero_x = 0.44
    max_pos = max([s["dist"] for s in show if s["dist"] > 0] + [15.0])
    max_neg = max([abs(s["dist"]) for s in show if s["dist"] < 0] + [10.0])

    ax.plot([zero_x, zero_x], [0.165, 0.705], color=C_WARN, lw=1.6, ls="--", zorder=4)
    ax.text(zero_x, 0.722, "방어선 0%", fontsize=FS_SMALL, fontweight="bold", color=C_WARN, ha="center", va="center", zorder=5)

    row_h = 0.074
    for i, s in enumerate(show):
        ry = 0.648 - i * row_h
        d = s["dist"]
        is_breach = d <= 0.0
        is_near = 0.0 < d <= 5.0
        bar_col = C_WARN if (is_breach or is_near) else C_ACCENT

        ax.text(0.056, ry, s["name"][:10], fontsize=FS_HEAD, fontweight="bold", color=C_TXT, va="center", zorder=5)
        st_lbl = "진행" if s["stage"] == "progress" else "초입"
        ax.text(0.295, ry, st_lbl, fontsize=FS_SMALL, color=C_SUB, va="center", ha="right", zorder=5)

        if d >= 0:
            bw = min(0.36, (d / max(max_pos, 15.0)) * 0.34)
            ax.add_patch(Rectangle((zero_x, ry - 0.018), max(bw, 0.008), 0.036, facecolor=bar_col, edgecolor="none", zorder=5))
        else:
            bw = min(0.11, (abs(d) / max(max_neg, 10.0)) * 0.10)
            ax.add_patch(Rectangle((zero_x - bw, ry - 0.018), bw, 0.036, facecolor=C_WARN, edgecolor="none", zorder=5))

        if is_breach:
            lbl = f"{d:+.1f}% · 이탈 = 재점검"
            ax.text(0.946, ry, lbl, fontsize=FS_BODY, fontweight="bold", color=C_WARN, va="center", ha="right", zorder=5)
        elif is_near:
            ax.text(0.946, ry, f"+{d:.1f}% · 근접 주의", fontsize=FS_BODY, fontweight="bold", color=C_WARN, va="center", ha="right", zorder=5)
        else:
            ax.text(0.946, ry, f"+{d:.1f}%", fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", ha="right", zorder=5)

    if remain > 0:
        ax.text(0.056, 0.138, f"외 {remain}종목 (방어선 거리 여유 순 접음)", fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)

    _draw_footer(ax, "방어선 이탈은 재점검 알림이며 자동 매도 지시가 아님 (주봉 종가 확정 기준)")
    _save_fig(fig, out_path)


# ---------- 장표 6: 시장 폭과 체온 (배경 시장 1장 압축, 글로벌 과밀 시 제외) ----------
def render_chart_06_breadth_temp(ctx: dict, out_path: str, page_total: int):
    fig, ax = _new_canvas()
    temp = ctx["market_temp"]
    br = ctx["breadth_total"]

    status_word = "좁다" if br < 15.0 else "넓어지고 있다"
    title = f"시장 체온 {temp:.1f}pt, 주봉 정배열은 {br:.1f}%로 {status_word}"
    subtitle = "최근 8주 브레드스 추이와 업종·환율 배경 (글로벌 지표는 과밀 방지로 생략)"
    _draw_header(ax, title=title, subtitle=subtitle, date_str=ctx["date_str"], page_idx=6, page_total=page_total)

    # 좌측 카드: 최근 8주 브레드스(주봉 정배열 %) 선 그래프
    _card(ax, 0.032, 0.250, 0.560, 0.495)
    ax.text(0.056, 0.708, "주봉 정배열 비율 추이 (최근 8주)", fontsize=FS_HEAD, fontweight="bold", color=C_TXT, va="center", zorder=5)

    bseries = ctx["breadth_series"][-40:]  # 약 8주 (40거래일)
    if len(bseries) >= 2:
        inset = fig.add_axes([0.085, 0.305, 0.480, 0.355], facecolor=C_CARD)
        xs = np.arange(len(bseries))
        ys = np.array([float(x["alignedPct"]) for x in bseries])
        inset.plot(xs, ys, color=C_ACCENT, lw=3.2, zorder=4)
        inset.fill_between(xs, ys, 0, color=C_ACCENT, alpha=0.14, zorder=3)
        # 기준선 15%
        inset.axhline(15.0, color=C_WARN, ls="--", lw=1.8, zorder=3)
        inset.text(xs[-1], 15.7, "진입 기준 15%", fontsize=17, fontweight="bold", color=C_WARN, va="bottom", ha="right")
        # 마지막 점 강조
        inset.scatter([xs[-1]], [ys[-1]], color=C_TXT, s=80, zorder=6)
        inset.text(xs[-1], ys[-1] + 1.2, f"{ys[-1]:.1f}%", fontsize=19, fontweight="bold", color=C_TXT, ha="right")

        ymax = max(20.0, float(np.max(ys)) + 4.0)
        inset.set_ylim(0, ymax)
        inset.set_xlim(0, len(xs) - 1)
        tick_idx = [0, len(xs) // 2, len(xs) - 1]
        inset.set_xticks(tick_idx)
        inset.set_xticklabels([bseries[i]["time"][5:] for i in tick_idx], fontsize=17, color=C_SUB)
        inset.tick_params(axis="y", labelsize=17, colors=C_SUB)
        for sp in ("top", "right"):
            inset.spines[sp].set_visible(False)
        for sp in ("left", "bottom"):
            inset.spines[sp].set_color(C_BORDER)
        inset.grid(axis="y", color=C_BORDER, alpha=0.5, lw=0.8)

    # 우측 카드: 시장 체온 + 핵심 구성축 2개
    _card(ax, 0.616, 0.250, 0.352, 0.495)
    ax.text(0.640, 0.708, "시장 체온", fontsize=FS_HEAD, fontweight="bold", color=C_SUB, va="center", zorder=5)
    ax.text(0.640, 0.605, f"{temp:.1f}pt", fontsize=50, fontweight="bold", color=C_TXT, va="center", zorder=5)

    # 간단한 체온 게이지 바 (0~100)
    gx, gy, gw, gh = 0.640, 0.515, 0.304, 0.022
    ax.add_patch(Rectangle((gx, gy), gw, gh, facecolor=C_CARD_ALT, edgecolor=C_BORDER, lw=1.0, zorder=4))
    fill_w = gw * max(0.0, min(1.0, temp / 100.0))
    ax.add_patch(Rectangle((gx, gy), fill_w, gh, facecolor=C_WARN if temp >= 65 else C_ACCENT, edgecolor="none", zorder=5))

    # 체온 구성축 중 가장 극단/눈에 띄는 2개
    axes_list = ctx["thermo_axes"][:2]
    for i, ax_item in enumerate(axes_list):
        ay = 0.420 - i * 0.115
        ax.text(0.640, ay + 0.018, ax_item["name"], fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
        ax.text(0.944, ay + 0.018, f"{ax_item['score']:.1f} ({ax_item['status']})", fontsize=FS_BODY, fontweight="bold", color=C_WARN if ax_item["status"] in ("부담", "공포", "과열") else C_ACCENT, va="center", ha="right", zorder=5)
        ax.text(0.640, ay - 0.028, ax_item["desc"][:24], fontsize=17, color=C_SUB, va="center", zorder=5)

    # 하단 카드: 업종 상·하위 각 2개 + 환율 15:30 종가 한 줄
    _card(ax, 0.032, 0.112, 0.936, 0.112)
    top2 = " · ".join(f"{s['name']}({s['rs']:.0f})" for s in ctx["sectors_top2"])
    bot2 = " · ".join(f"{s['name']}({s['rs']:.0f})" for s in ctx["sectors_bot2"])
    ax.text(0.056, 0.186, f"업종 강세  {top2}    |    약세  {bot2}", fontsize=FS_BODY, color=C_TXT, va="center", zorder=5)

    fx = ctx.get("fx_1530")
    if fx and fx.get("available"):
        fx_line = (
            f"원/달러 (15:30 종가)  {fx['last']:,.1f}원 "
            f"({fx['diff_won']:+.1f}원, {fx['chg_pct']:+.2f}%)"
        )
        ax.text(0.056, 0.136, fx_line, fontsize=FS_BODY, fontweight="bold", color=dir_color(fx["diff_won"]), va="center", zorder=5)
    else:
        ax.text(0.056, 0.136, "원/달러 15:30 종가: 외부 대조 미확보로 생략", fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)

    _draw_footer(
        ax,
        f"주봉 정배열  코스피 {ctx['breadth_kospi']:.1f}% · 코스닥 {ctx['breadth_kosdaq']:.1f}%  (통합 {br:.1f}%)",
    )
    _save_fig(fig, out_path)


# ---------- 장표 7 (금요일 전용): 신호 기록 ----------
def render_chart_07_signal_record(ctx: dict, out_path: str, page_total: int):
    fig, ax = _new_canvas()
    sv = ctx["signal_verify"]
    live = sv["live"]
    retro = sv["retro"]

    title = f"신호 기록 누적 {sv['total_n']}건 — 실측과 소급을 나눠 본다"
    subtitle = "주봉 확정 금요일 전용 점검 · 성과가 나쁜 구간과 표본 부족을 그대로 기록"
    _draw_header(ax, title=title, subtitle=subtitle, date_str=ctx["date_str"], page_idx=7, page_total=page_total)

    # 상단 2카드: 실측 vs 소급 명확 분리
    _card(ax, 0.032, 0.495, 0.454, 0.250)
    ax.text(0.056, 0.708, f"실측 기록  ({live['n']}건)", fontsize=FS_HEAD, fontweight="bold", color=C_ACCENT, va="center", zorder=5)
    if live["n_d5"] == 0:
        ax.text(0.056, 0.625, "아직 D+5/D+20 완료 표본이 적다", fontsize=FS_BODY, fontweight="bold", color=C_WARN, va="center", zorder=5)
        cur_txt = f"진행 중 현재 중앙값 {live['med_cur']:+.2f}%" if live["med_cur"] is not None else "집계 중"
        ax.text(0.056, 0.555, cur_txt, fontsize=FS_BODY, color=C_TXT, va="center", zorder=5)
    else:
        d5 = f"{live['med_d5']:+.2f}%" if live["med_d5"] is not None else "—"
        d20 = f"{live['med_d20']:+.2f}%" if live["med_d20"] is not None else "—"
        ax.text(0.056, 0.620, f"D+5 중앙값 {d5} (n={live['n_d5']})", fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
        ax.text(0.056, 0.555, f"D+20 중앙값 {d20} (n={live['n_d20']})", fontsize=FS_BODY, color=C_SUB, va="center", zorder=5)

    _card(ax, 0.514, 0.495, 0.454, 0.250)
    ax.text(0.538, 0.708, f"소급 참고  ({retro['n']}건 · 실측 아님)", fontsize=FS_HEAD, fontweight="bold", color=C_SUB, va="center", zorder=5)
    r5 = f"{retro['med_d5']:+.2f}%" if retro["med_d5"] is not None else "—"
    r20 = f"{retro['med_d20']:+.2f}%" if retro["med_d20"] is not None else "—"
    ax.text(0.538, 0.620, f"D+5 중앙값 {r5}  ·  D+20 중앙값 {r20}", fontsize=FS_BODY, fontweight="bold", color=dir_color(retro["med_d20"] or 0), va="center", zorder=5)
    neg_note = "소급 중앙값이 음수인 구간 — 기술 조건만 재현한 참고치" if (retro["med_d20"] or 0) < 0 else "기술적 정배열 전환만 재현한 참고치"
    ax.text(0.538, 0.555, neg_note, fontsize=18, color=C_WARN if (retro["med_d20"] or 0) < 0 else C_SUB, va="center", zorder=5)

    # 하단 카드: 최근 실측 5건 경과
    _card(ax, 0.032, 0.115, 0.936, 0.355)
    ax.text(0.056, 0.432, "최근 실측 신호 5건 경과", fontsize=FS_HEAD, fontweight="bold", color=C_TXT, va="center", zorder=5)
    ax.plot([0.050, 0.950], [0.398, 0.398], color=C_BORDER, lw=1.2, zorder=4)

    for i, ev in enumerate(sv["recent_live"][:5]):
        ry = 0.352 - i * 0.054
        ax.text(0.056, ry, ev["date"][5:], fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)
        ax.text(0.175, ry, ev["name"][:10], fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
        ax.text(0.520, ry, f"D+{ev['elapsed']}", fontsize=FS_SMALL, color=C_SUB, va="center", ha="right", zorder=5)
        val = ev["ret_d5"] if ev["ret_d5"] is not None else ev["ret_cur"]
        tag = "D+5" if ev["ret_d5"] is not None else "진행중"
        vtxt = f"{val:+.2f}% ({tag})" if val is not None else "집계 전"
        ax.text(0.944, ry, vtxt, fontsize=FS_BODY, fontweight="bold", color=dir_color(val or 0), va="center", ha="right", zorder=5)

    _draw_footer(ax, "실측과 소급을 분리 집계 · 과거 기록은 규칙 검증용이며 미래 성과를 의미하지 않음")
    _save_fig(fig, out_path)


# ---------- 원고 생성 (모모포트 관점 · 드라이한 기록 + 촌철살인) ----------
def build_title_and_verdict(ctx: dict) -> tuple[str, str]:
    n_in = len(ctx["entered"])
    n_out = len(ctx["exited"])
    br = ctx["breadth_total"]
    near_n = sum(1 for s in ctx["candidate_stops"] if s["dist"] <= 5.0)

    if n_in >= 3 and br < 15.0:
        title = "초입은 늘었는데 시장은 아직 좁다"
        verdict = f"초입 {n_in}종목 새로 들어왔다. 시장은 아직 좁다."
    elif n_in == 0 and n_out > 0:
        title = "새로 들어온 종목 없이 자리만 비워진 날"
        verdict = f"신규 초입 0개, 이탈 {n_out}개. 기다리는 쪽이 맞다."
    elif near_n >= 4:
        title = "방어선 근처 종목이 늘어난 날"
        verdict = f"방어선 5% 이내 후보가 {near_n}개다. 지킬 자리부터 본다."
    elif br >= 15.0 and n_in >= 1:
        title = "시장이 넓어지면서 초입도 붙기 시작했다"
        verdict = f"주봉 정배열 {br:.1f}%, 초입 {n_in}종목 신규 진입."
    else:
        title = f"초입 {ctx['onset_count']}개, 규칙 안에서 자리만 확인한 날"
        verdict = f"초입 {ctx['onset_count']}개 · 신규 {n_in} · 이탈 {n_out}. 브레드스 {br:.1f}%."
    return title, verdict


def build_post_markdown(ctx: dict) -> tuple[str, str]:
    """모모포트 판정 → 진입·이탈 → 매수밴드·내 포지션·방어선 → 시장 배경 한 줄 → 촌철살인 마무리."""
    title = ctx["title"]
    n_onset = ctx["onset_count"]
    entered = ctx["entered"]
    exited = ctx["exited"]
    in_band = [p for p in ctx["buy_plans"] if p["position"] == "in"]
    holdings = ctx["holdings"]
    stops = ctx["candidate_stops"]
    breached = [s for s in stops if s["dist"] <= 0.0]
    within5 = [s for s in stops if 0.0 < s["dist"] <= 5.0]
    kp, kq = ctx["kospi"], ctx["kosdaq"]
    fx = ctx.get("fx_1530")

    lines = [f"# {title}", ""]

    # 1. 오늘의 모모포트 판정
    lines.append(
        f"{ctx['date_str']} 모모포트 초입은 {n_onset}종목이다. "
        f"오늘 {len(entered)}종목이 새로 들어오고 {len(exited)}종목이 나갔다. "
        f"주봉 정배열 비율은 {ctx['breadth_total']:.1f}%(코스피 {ctx['breadth_kospi']:.1f}% · 코스닥 {ctx['breadth_kosdaq']:.1f}%)로 "
        f"{'기준선 15% 아래에 머물러 있다.' if ctx['breadth_total'] < 15.0 else '기준선 15% 위로 올라섰다.'}"
    )
    lines.append("")

    # 2. 진입·이탈
    if entered:
        in_names = ", ".join(f"{e['name']}(RS {e['rs']})" for e in entered)
        lines.append(f"**신규 진입({len(entered)})**: {in_names}.")
    else:
        lines.append("**신규 진입(0)**: 오늘은 새로 들어온 종목이 없다.")
    if exited:
        ex_names = ", ".join(f"{e['name']}({e['reason_short']})" for e in exited)
        lines.append(f"**초입 이탈({len(exited)})**: {ex_names}.")
    else:
        lines.append("**초입 이탈(0)**: 오늘 규칙 밖으로 밀려난 종목은 없다.")
    lines.append("")

    # 3. 매수밴드 · 내 포지션 · 방어선
    if in_band:
        b_names = ", ".join(p["name"] for p in in_band[:5])
        more = f" 외 {len(in_band) - 5}개" if len(in_band) > 5 else ""
        lines.append(
            f"초입 후보 {n_onset}개 가운데 현재가가 매수밴드 안에 있는 종목은 {len(in_band)}개({b_names}{more})다. "
            f"나머지 {n_onset - len(in_band)}개는 이격이 벌어져 눌림 대기 구간이다."
        )
    else:
        lines.append(f"초입 후보 {n_onset}개 가운데 매수밴드 안에 들어온 종목이 아직 없다.")

    if not holdings:
        lines.append("내 포지션은 비어 있다. 지금은 보유 종목 없이 현금으로 기다리는 중이다.")
    else:
        h_summary = ", ".join(
            f"{h['name']}(비중 {h['weight_pct']:.1f}%, 방어선 {h['stop_dist']:+.1f}%)"
            for h in holdings[:5]
        )
        lines.append(f"내 포지션({len(holdings)}종목): {h_summary}.")

    if breached or within5:
        b_txt = f"방어선 이탈(재점검 대상) {len(breached)}개" if breached else ""
        w_txt = f"5% 이내 근접 {len(within5)}개" if within5 else ""
        joined = " · ".join(x for x in (b_txt, w_txt) if x)
        lines.append(f"후보 종목 중 {joined}. 방어선 이탈은 자동 매도가 아니라 근거를 다시 보는 신호다.")
    else:
        lines.append("후보 종목은 모두 방어선에서 5% 이상 여유를 두고 있다.")
    lines.append("")

    # 4. 시장 배경 한 줄 (지수 + 체온 + 15:30 종가 환율)
    bg_parts = [
        f"코스피 {kp['last']:,.2f}({kp['chg']:+.2f}%, {sign_word(kp['chg'])})",
        f"코스닥 {kq['last']:,.2f}({kq['chg']:+.2f}%, {sign_word(kq['chg'])})",
        f"시장 체온 {ctx['market_temp']:.1f}pt",
    ]
    if fx and fx.get("available"):
        bg_parts.append(f"원/달러 {fx['last']:,.1f}원({fx['diff_won']:+.1f}원, {fx['chg_pct']:+.2f}%, 15:30 종가)")
    lines.append("시장 배경은 한 줄이면 족하다. " + " · ".join(bg_parts) + ".")
    lines.append("")

    # 금요일 전용 신호 기록 문단
    if ctx["is_friday"]:
        sv = ctx["signal_verify"]
        live, retro = sv["live"], sv["retro"]
        r20_txt = f"{retro['med_d20']:+.2f}%" if retro["med_d20"] is not None else "—"
        lines.append(
            f"금요일 주봉 확정 기준 신호 기록은 실측 {live['n']}건, 소급 참고 {retro['n']}건이다. "
            f"{'실측은 아직 D+5 완료 표본이 부족해 진행 중 기록을 쌓는 단계다. ' if live['n_d5'] == 0 else ''}"
            f"소급 D+20 중앙값은 {r20_txt}로, 기술 조건만 재현한 참고치일 뿐 실측과 섞어 보지 않는다."
        )
        lines.append("")

    # 5. 촌철살인 마무리
    if ctx["breadth_total"] < 15.0:
        lines.append("종목이 몇 개 떴다고 장이 바뀐 건 아니다. 좁은 판에서는 더 세게 고르고 더 짧게 지킨다.")
    else:
        lines.append("판이 넓어질수록 기준이 느슨해지기 쉽다. 들어갈 때보다 지킬 선을 먼저 적는다.")

    md = "\n".join(lines).strip() + "\n"

    # 네이버 블로그 복붙용 HTML
    html_parts = [f"<h2>{html.escape(title)}</h2>"]
    for idx, fn in enumerate(ctx["chart_files"], 1):
        html_parts.append(f'<p><img src="{html.escape(fn)}" alt="장표 {idx}" style="max-width:100%;height:auto;"></p>')
    for p in md.split("\n\n")[1:]:
        p_clean = p.strip()
        if not p_clean:
            continue
        p_html = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", html.escape(p_clean))
        html_parts.append(f"<p>{p_html}</p>")
    return md, "\n".join(html_parts) + "\n"


# ---------- 발행 전 수치 검증 게이트 ----------
def run_verification_gate(ctx: dict, md: str, momo: dict) -> dict:
    checks = []

    def add(name: str, passed: bool, detail: str):
        checks.append({"check": name, "passed": bool(passed), "detail": detail})

    # 1. 종가 확정 및 날짜 일치
    meta = momo.get("meta") or {}
    add("price_session_closed", meta.get("priceSession") == "CLOSED", f"priceSession={meta.get('priceSession')}")
    add("price_date_match", meta.get("priceDate") == ctx["date_str"], f"priceDate={meta.get('priceDate')} vs {ctx['date_str']}")

    # 2. 코스피·코스닥 직전 거래일 명시 대조 + 원고 수치 일치
    kp, kq = ctx["kospi"], ctx["kosdaq"]
    exp_prev = expected_prev_krx_trading_day(date.fromisoformat(ctx["date_str"])).isoformat()
    add("kospi_prev_trading_day", kp["prev_date"] == exp_prev, f"{kp['prev_date']} == {exp_prev}")
    add("kosdaq_prev_trading_day", kq["prev_date"] == exp_prev, f"{kq['prev_date']} == {exp_prev}")
    add("kospi_in_post", f"{kp['last']:,.2f}" in md and f"{kp['chg']:+.2f}%" in md, f"{kp['last']:,.2f} ({kp['chg']:+.2f}%)")
    add("kosdaq_in_post", f"{kq['last']:,.2f}" in md and f"{kq['chg']:+.2f}%" in md, f"{kq['last']:,.2f} ({kq['chg']:+.2f}%)")

    # 3. entered / exited 방향·실재·개수 전수 대조
    onset_tickers = {str(s.get("ticker", "")) for s in (momo.get("STOCKS_DATA") or []) if s.get("stage") == "onset"}
    ot = momo.get("ONSET_TRANSITIONS") or {}
    ent_raw = ot.get("entered") or []
    ext_raw = ot.get("exited") or []
    ent_in_onset = all(str(e.get("ticker", "")) in onset_tickers for e in ent_raw)
    ext_not_onset = all(str(e.get("ticker", "")) not in onset_tickers for e in ext_raw)
    add("entered_in_onset_set", ent_in_onset, f"entered={len(ent_raw)} all in onset")
    add("exited_outside_onset_set", ext_not_onset, f"exited={len(ext_raw)} all outside onset")
    add("entered_count_match", len(ctx["entered"]) == len(ent_raw), f"{len(ctx['entered'])} == {len(ent_raw)}")
    add("exited_count_match", len(ctx["exited"]) == len(ext_raw), f"{len(ctx['exited'])} == {len(ext_raw)}")

    # 4. 새 장표 수치 원본 대조 (매수밴드·내 포지션·방어선·브레드스·체온)
    add("buy_band_total_match", len(ctx["buy_plans"]) == len(onset_tickers), f"plans={len(ctx['buy_plans'])} == onset={len(onset_tickers)}")
    add("market_temp_valid", ctx["market_temp"] > 0 and f"시장 체온 {ctx['market_temp']:.1f}pt" in md, f"market_temp={ctx['market_temp']:.1f}")
    held_tickers = {h["ticker"] for h in ctx["holdings"]}
    cand_tickers = {s["ticker"] for s in ctx["candidate_stops"]}
    add("no_holding_dup_in_candidates", held_tickers.isdisjoint(cand_tickers), f"held={len(held_tickers)}, cand={len(cand_tickers)}")
    add("holdings_no_amount_leaked", not bool(re.search(r"내 포지션[^\n]*\d+[만억]원", md)), "비중(%)·거리(%)만 표기")
    if not ctx["holdings"]:
        add("empty_holdings_message", "현금으로 기다리는" in md, "무보유 메시지 반영")

    # 5. 환율 15:30 종가 고정 + 외부 대조 검증
    fx = ctx.get("fx_1530")
    if fx and fx.get("available"):
        fx_printed = f"{fx['last']:,.1f}원" in md and f"{fx['diff_won']:+.1f}원" in md
        add("fx_1530_external_crosscheck", fx["ext_diff_pct"] <= 0.5, f"Naver={fx['last']} vs Yahoo={fx['ext_yahoo_1530']} (diff {fx['ext_diff_pct']}%)")
        add("fx_1530_in_post", fx_printed, f"{fx['last']:,.1f}원 ({fx['diff_won']:+.1f}원)")
    else:
        # 못 가져오면 원고에서 환율 숫자를 빼야 통과
        add("fx_omitted_when_unavailable", "원/달러" not in md, f"reason={fx.get('reason') if fx else 'none'}")

    # 6. 평일 6장 / 금요일 7장 장표 개수 + 금요일 신호 기록 검증
    expected_charts = 7 if ctx["is_friday"] else 6
    add("chart_count_by_weekday", len(ctx["chart_files"]) == expected_charts, f"files={len(ctx['chart_files'])}, expected={expected_charts}, is_friday={ctx['is_friday']}")
    if ctx["is_friday"]:
        sv = momo.get("SIGNAL_VERIFY") or {}
        add("signal_live_retro_count",
            ctx["signal_verify"]["live"]["n"] == len(sv.get("liveEvents") or []) and
            ctx["signal_verify"]["retro"]["n"] == len(sv.get("retroEvents") or []),
            f"live={ctx['signal_verify']['live']['n']}, retro={ctx['signal_verify']['retro']['n']}")

    # 7. 결측 문자열·금지 문구·이모지 차단
    bad_tokens = ["NaN", "undefined", "None", "null", "교육용 자료", "장중 스냅샷"]
    found_bad = [t for t in bad_tokens if t in md]
    add("no_broken_or_forbidden_tokens", len(found_bad) == 0, f"found={found_bad}")
    has_emoji = bool(re.search(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", md))
    add("no_emoji_in_post", not has_emoji, f"has_emoji={has_emoji}")

    failed = [c for c in checks if not c["passed"]]
    return {
        "date": ctx["date_str"],
        "meta": {
            "priceDate": meta.get("priceDate"),
            "priceSession": meta.get("priceSession"),
            "updatedAt": meta.get("updatedAt"),
        },
        "verified_at_kst": datetime.now(KST).isoformat(),
        "status": "PASSED" if not failed else "FAILED",
        "total_checks": len(checks),
        "passed_checks": len(checks) - len(failed),
        "failed_checks": failed,
        "checks": checks,
        "fx_1530": fx,
    }


def send_telegram_alert(message: str):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": message},
            timeout=10,
        )
    except Exception:
        pass


# ---------- 메인 파이프라인 ----------
def build_context(date_str: str, momo: dict, kospi_rows: list[dict], kosdaq_rows: list[dict],
                  fx_1530: dict | None, force_friday: bool = False) -> dict:
    td = date.fromisoformat(date_str)
    is_friday = force_friday or (td.weekday() == 4)

    kp = series_stats(kospi_rows, target_date=date_str, check_krx_prev_day=True, name="코스피")
    kq = series_stats(kosdaq_rows, target_date=date_str, check_krx_prev_day=True, name="코스닥")

    part = momo.get("PARTICIPATION") or {}
    sc = momo.get("STAGE_COUNTS") or {}
    meta = momo.get("meta") or {}

    stocks = momo.get("STOCKS_DATA") or []
    onset_stocks = [s for s in stocks if s.get("stage") == "onset"]
    buy_plans = [compute_onset_buy_plan(s) for s in onset_stocks]
    in_band_count = sum(1 for p in buy_plans if p["position"] == "in")

    holdings = extract_my_positions(momo)
    held_tickers = {h["ticker"] for h in holdings}

    candidate_stops = []
    for s in stocks:
        if s.get("stage") not in ("onset", "progress"):
            continue
        tk = str(s.get("ticker", ""))
        if tk in held_tickers:
            continue
        cur = _num(s.get("lastClose") or s.get("price"), 0.0) or 0.0
        st_p = _num(s.get("trailingStopPrice"), 0.0) or 0.0
        if cur > 0 and st_p > 0:
            candidate_stops.append({
                "ticker": tk,
                "name": str(s.get("name", "")),
                "stage": str(s.get("stage", "")),
                "cur": cur,
                "stop": st_p,
                "dist": round((cur - st_p) / cur * 100.0, 1),
            })
    candidate_stops.sort(key=lambda x: x["dist"])

    # 업종 상·하위 각 2개
    ind_list = []
    for it in (momo.get("INDUSTRY_DATA") or []):
        rs = _num(it.get("score") if it.get("score") is not None else (it.get("rs") if it.get("rs") is not None else it.get("avgRs")))
        if rs is not None:
            ind_list.append({"name": str(it.get("name") or it.get("industry") or ""), "rs": rs})
    ind_list.sort(key=lambda x: x["rs"], reverse=True)
    sectors_top2 = ind_list[:2]
    sectors_bot2 = list(reversed(ind_list[-2:])) if len(ind_list) >= 2 else ind_list

    # 체온 구성축 (극단 점수순 상위 2개)
    axes = list(momo.get("THERMOMETER_AXES") or [])
    axes.sort(key=lambda a: abs((_num(a.get("score"), 50.0) or 50.0) - 50.0), reverse=True)

    ctx = {
        "date_str": date_str,
        "is_friday": is_friday,
        "kospi": kp,
        "kosdaq": kq,
        "fx_1530": fx_1530,
        "onset_count": int(sc.get("onset", len(onset_stocks))),
        "entered": extract_entered_enriched(momo),
        "exited": extract_exited_enriched(momo),
        "buy_plans": buy_plans,
        "in_band_count": in_band_count,
        "holdings": holdings,
        "candidate_stops": candidate_stops,
        "breadth_total": float(_num(part.get("weeklyAlignedRatio"), 0.0) or 0.0),
        "breadth_kospi": float(_num((part.get("kospiBreakdown") or {}).get("alignedRatio"), 0.0) or 0.0),
        "breadth_kosdaq": float(_num((part.get("kosdaqBreakdown") or {}).get("alignedRatio"), 0.0) or 0.0),
        "breadth_series": part.get("breadthSeries") or [],
        "market_temp": float(_num(meta.get("thermometerScore") or meta.get("marketTemp") or (meta.get("pulseSnapshot") or {}).get("thermometerScore"), 0.0) or 0.0),
        "thermo_axes": axes,
        "sectors_top2": sectors_top2,
        "sectors_bot2": sectors_bot2,
        "signal_verify": summarize_signal_verify(momo),
        "chart_files": [],
    }
    title, verdict = build_title_and_verdict(ctx)
    ctx["title"] = title
    ctx["verdict_line"] = verdict
    return ctx


def main():
    parser = argparse.ArgumentParser(description="MOMOFORT 데일리 브리프 생성기")
    parser.add_argument("--out", default="output", help="출력 루트 디렉토리")
    parser.add_argument("--date", default="", help="대상 거래일 YYYY-MM-DD (기본: 오늘 KST)")
    parser.add_argument("--force-friday", action="store_true", help="금요일 7장(신호 기록 포함) 강제 생성")
    args = parser.parse_args()

    setup_fonts()
    date_str = args.date.strip() or datetime.now(KST).strftime("%Y-%m-%d")
    ymd = date_str.replace("-", "")

    momo = fetch_momofort()
    meta_before = dict(momo.get("meta") or {})
    if meta_before.get("priceSession") != "CLOSED" or meta_before.get("priceDate") != date_str:
        msg = (
            f"[MOMOFORT 중단] 종가 미확정: priceSession={meta_before.get('priceSession')}, "
            f"priceDate={meta_before.get('priceDate')} (기대={date_str})"
        )
        print(msg, file=sys.stderr)
        send_telegram_alert(msg)
        sys.exit(2)

    kospi_rows = fetch_naver_fchart("KOSPI", count=30)
    kosdaq_rows = fetch_naver_fchart("KOSDAQ", count=30)
    fx_1530 = fetch_seoul_fx_1530(date_str)

    # 생성 도중 data.json 갱신 여부 재확인 (단일 기준 시점 보장)
    momo_after = fetch_momofort()
    if (momo_after.get("meta") or {}).get("updatedAt") != meta_before.get("updatedAt"):
        msg = "[MOMOFORT 중단] 수집 도중 data.json updatedAt 변경 감지 — 기준 시점 혼합 방지"
        print(msg, file=sys.stderr)
        send_telegram_alert(msg)
        sys.exit(3)

    ctx = build_context(date_str, momo, kospi_rows, kosdaq_rows, fx_1530, force_friday=args.force_friday)

    staging_dir = os.path.join(args.out, "_staging_" + ymd)
    os.makedirs(staging_dir, exist_ok=True)

    page_total = 7 if ctx["is_friday"] else 6
    chart_specs = [
        ("01_today_momofort.png", render_chart_01_today),
        ("02_onset_changes.png", render_chart_02_changes),
        ("03_buy_band_map.png", render_chart_03_buy_band),
        ("04_my_positions.png", render_chart_04_positions),
        ("05_stop_distance.png", render_chart_05_stop_distance),
        ("06_breadth_temp.png", render_chart_06_breadth_temp),
    ]
    if ctx["is_friday"]:
        chart_specs.append(("07_signal_record.png", render_chart_07_signal_record))

    for fname, renderer in chart_specs:
        renderer(ctx, os.path.join(staging_dir, fname), page_total)
        ctx["chart_files"].append(fname)

    md, html_doc = build_post_markdown(ctx)
    with open(os.path.join(staging_dir, f"post_{ymd}.md"), "w", encoding="utf-8") as f:
        f.write(md)
    with open(os.path.join(staging_dir, f"post_{ymd}.html"), "w", encoding="utf-8") as f:
        f.write(html_doc)

    report = run_verification_gate(ctx, md, momo)
    with open(os.path.join(staging_dir, f"verification_log_{ymd}.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    if report["status"] != "PASSED":
        fail_dir = os.path.join(args.out, "failed", ymd)
        if os.path.exists(fail_dir):
            shutil.rmtree(fail_dir)
        os.makedirs(os.path.dirname(fail_dir), exist_ok=True)
        shutil.move(staging_dir, fail_dir)
        err_msg = f"[MOMOFORT 검증 실패] {date_str}: {report['failed_checks']}"
        print(err_msg, file=sys.stderr)
        send_telegram_alert(err_msg)
        sys.exit(1)

    final_dir = os.path.join(args.out, ymd)
    if os.path.exists(final_dir):
        shutil.rmtree(final_dir)
    shutil.move(staging_dir, final_dir)
    print(f"[OK] {date_str} 생성·검증 완료 ({report['passed_checks']}/{report['total_checks']} PASSED, 장표 {page_total}장) -> {final_dir}")


if __name__ == "__main__":
    main()