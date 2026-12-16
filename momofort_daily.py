#!/usr/bin/env python3
"""MOMOFORT 숫자보장 — 규칙 일지 (종이/도면 질감 · 평일 5장 + 금요일 복기 1장).

차별화 방향: 시황 대시보드가 아니라 '내 규칙이 오늘 뭐라고 했고, 내일 뭘 하고 뭘 안 할 건가'를 적는 규칙 일지.
- 평일(월~목) 5장:
  1. 01_today_verdict.png       : 오늘의 판정 (판정 한 문장 + 도장 + 내일 할 것 / 내일 안 할 것 + 하단 핵심 3숫자)
  2. 02_plan_vs_result.png      : 어제 계획, 오늘 결과 (어제 1장 계획 문장 그대로 대조, 빗나간 날도 기록)
  3. 03_lifecycle.png           : 들어온 놈, 버티는 놈, 나간 놈 (생애주기 · 초입 주차/나이 · 한 단어 이탈 사유)
  4. 04_waiting_map.png         : 기다림의 지도 (밴드 안 + 밴드 밖 눌림까지 남은 거리 %)
  5. 05_defense_and_breadth.png : 지킬 것 (방어선 이탈=재점검) + 시장 폭 (주봉 정배열 순환 위치 해석)
- 금요일 6장 추가:
  6. 06_weekly_review.png       : 이번 주 복기 (계획 이행 요약 + 실측·소급 신호 기록, 나쁜 구간·표본 수 명시)

원칙:
- 데이 모드(종이/도면 미색 + 연한 격자 + 먹색 글자 + 주황 강조 1색) · 장표 번호 배지 제거
- 범용 지표(시장 체온·밸류에이션·업종 점수) 본문·장표 제외
- 보유·현금·비중 등 계좌 정보 완전 비공개 + 금지어 자동 검증 게이트
- 서울외환시장 15:30 종가 고정 + Yahoo 외부 대조 + 종가 확정 전 생성 금지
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

# 종이 일지 / 도면 팔레트 (미색 종이 + 연한 격자 + 먹색 글자 + 단일 주황 도장 강조)
C_BG = "#FCFBF8"          # 종이/도면 바탕 (따뜻한 미색)
C_GRID = "#ECE8DF"        # 연한 도면 격자선
C_CARD = "#FFFFFF"        # 종이 카드 바탕
C_CARD_ALT = "#F6F4EE"    # 연한 미색 줄무늬
C_RULE = "#262522"        # 도면 먹선 구분선
C_BORDER = "#D6D1C7"      # 제도선 테두리
C_TXT = "#18181B"         # 먹색 본문·제목
C_SUB = "#52525B"         # 중간 먹회색
C_MUTED = "#71717A"       # 각주·눈금
C_ACCENT = "#D94E1F"      # 단일 강조색 (인주/주황 — 도장·규칙·경고)
C_ACCENT_SOFT = "#FDF1EC" # 연한 주황 틴트 (도장 배경)
C_UP_TXT = "#C2410C"      # 상승 수치 텍스트 전용
C_DN_TXT = "#334155"      # 하락 수치 텍스트 전용

# 비공개 원칙 및 범용 지표 배제 자동 검증 상수
PRIVACY_FORBIDDEN_WORDS = ("보유", "포지션", "현금", "비중", "평단", "계좌", "잔고")
PRIVACY_FILENAME_FORBIDDEN = ("position", "holding", "portfolio", "cash", "balance", "보유", "포지션", "계좌")
PRIVACY_ALLOWED_CONTEXTS: tuple[str, ...] = ()
GENERIC_METRIC_FORBIDDEN = ("시장 체온", "밸류에이션", "업종 강세", "업종 약세")

# 타이포그래피 (1600x1000 @ 100dpi -> 1pt ≈ 1.39px)
# 제목 44px+(33pt), 종목명·핵심숫자 36px+(26pt+), 본문 28px+(20.5pt+)
FS_TITLE = 33      # ~46px
FS_SUB = 21        # ~29px
FS_KPI = 44        # ~61px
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


# ---------- 이탈 한 단어 분류 + 일지 기록 저장/대조 ----------
def classify_exit_one_word(item: dict) -> str:
    """이탈 사유를 한 단어로 압축 (생애주기 장표용)."""
    raw = str(item.get("reason") or "")
    if "방어선" in raw or "손절" in raw:
        return "방어선"
    if "정배열" in raw and ("붕괴" in raw or "이탈" in raw or "미달" in raw):
        return "정배열"
    if "신고가" in raw and "정체" in raw:
        return "정체"
    if "MDD" in raw or "낙폭" in raw:
        return "낙폭"
    if "등급" in raw:
        return "등급"
    return "규칙"


def classify_breadth_cycle(br: float, series: list[dict]) -> tuple[str, str]:
    """주봉 정배열 비율의 순환 위치(좁다 / 넓어지는 중 / 과열) 해석."""
    prev_val = None
    if len(series) >= 6:
        prev_val = _num(series[-6].get("alignedPct"))
    if br >= 45.0:
        return "과열", f"순환 위치: 과열 구간 ({br:.1f}% ≥ 45%) — 추격 금지"
    if br >= 15.0:
        if prev_val is not None and br >= prev_val + 2.0:
            return "넓어지는 중", f"순환 위치: 넓어지는 중 ({prev_val:.1f}% → {br:.1f}%)"
        return "확산", f"순환 위치: 확산 구간 ({br:.1f}% ≥ 15%) — 기준 유지"
    if prev_val is not None and br >= prev_val + 2.5:
        return "바닥 반등", f"순환 위치: 좁은 장 내 반등 ({prev_val:.1f}% → {br:.1f}%)"
    return "좁은 장", f"순환 위치: 좁은 장 ({br:.1f}% < 기준 15%) — 선별·분할만"


def load_journal_history(path: str) -> list[dict]:
    if not path or not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict) and x.get("date")]
    except Exception:
        pass
    return []


def save_journal_history(path: str, entries: list[dict]):
    if not path:
        return
    dedup = {}
    for e in entries:
        if e.get("date"):
            dedup[e["date"]] = e
    ordered = [dedup[k] for k in sorted(dedup.keys())][-60:]
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(ordered, f, ensure_ascii=False, indent=2)


def build_daily_plan(ctx: dict) -> dict:
    """1장 '오늘의 판정' 문장 · 도장 · 내일 할 것 / 내일 안 할 것 생성 (조건문, 계좌 비공개)."""
    br = ctx["breadth_total"]
    n_onset = ctx["onset_count"]
    n_in = len(ctx["entered"])
    n_out = len(ctx["exited"])
    n_band = ctx["in_band_count"]
    n_wait = max(0, n_onset - n_band)
    breached_n = sum(1 for s in ctx["candidate_stops"] if s["dist"] <= 0.0)
    near_n = sum(1 for s in ctx["candidate_stops"] if 0.0 < s["dist"] <= 5.0)
    alert_n = breached_n + near_n

    if br < 15.0:
        if n_band > 0:
            verdict = "좁은 장이다. 초입만, 분할로만 본다."
            stamp = "좁은 장 · 분할만"
        else:
            verdict = "좁은 장에 자리도 없다. 눌림까지 본다."
            stamp = "좁은 장 · 추격 금지"
    elif br >= 45.0:
        verdict = "넓지만 과열 구간이다. 추격하지 않는다."
        stamp = "과열 경계 · 추격 금지"
    else:
        if n_band > 0:
            verdict = "판이 넓어졌다. 밴드 안에서만 분할로 본다."
            stamp = "확산 · 분할만"
        else:
            verdict = "판은 넓어졌지만 이격이 크다. 눌림을 본다."
            stamp = "확산 · 추격 금지"

    do_list = [
        (
            f"매수밴드 안 {n_band}종목만 분할 접근 검토"
            if n_band > 0
            else "밴드 안 진입 종목이 생길 때까지 조건 관찰"
        ),
        (
            f"신규 초입 {n_in}종목 RS · 정배열 주차 점검"
            if n_in > 0
            else f"기존 초입 {n_onset}종목 정배열 유지 여부 점검"
        ),
        (
            f"방어선 이탈·5% 이내 {alert_n}종목 근거 재점검"
            if alert_n > 0
            else "초입·진행 종목 주봉 ATR 방어선 여유 확인"
        ),
    ]

    dont_list = [
        (
            f"밴드 밖(눌림 대기 {n_wait}종목) 추격 매수 금지"
            if n_wait > 0
            else "매수밴드 상단 돌파 추격 매수 금지"
        ),
        (
            f"좁은 장({br:.1f}%) 공격적 확대·레버리지 금지"
            if br < 15.0
            else "정배열 확산 구간이라도 레버리지 확대 금지"
        ),
        "방어선 이탈 시 자동 매도 금지 (재점검 우선)",
    ]

    return {
        "verdict": verdict,
        "stamp": stamp,
        "do_list": do_list,
        "dont_list": dont_list,
        "plan_summary": (
            f"밴드 안 {n_band}종목 분할 검토 · 눌림 대기 {n_wait}종목 추격 금지"
            if n_band > 0
            else f"초입 {n_onset}종목 밴드 진입 대기 · 추격 매수 금지"
        ),
    }


def compare_with_yesterday(ctx: dict, history: list[dict]) -> dict:
    """어제 저장된 1장 계획을 그대로 가져와 오늘 결과와 대조 (빗나간 날도 그대로 기록)."""
    prev_candidates = [h for h in history if h.get("date", "") < ctx["date_str"]]
    if not prev_candidates:
        return {
            "has_prev": False,
            "prev_date": None,
            "prev_verdict": None,
            "prev_stamp": None,
            "rows": [],
            "pass_rate_pct": None,
        }

    prev = sorted(prev_candidates, key=lambda x: x["date"])[-1]
    prev_do = prev.get("do_list") or []
    prev_dont = prev.get("dont_list") or []

    n_band = ctx["in_band_count"]
    prev_band = int(prev.get("in_band_count", 0))
    n_in = len(ctx["entered"])
    n_out = len(ctx["exited"])
    br = ctx["breadth_total"]
    prev_br = float(prev.get("breadth_total", br))
    breached_n = sum(1 for s in ctx["candidate_stops"] if s["dist"] <= 0.0)
    near_n = sum(1 for s in ctx["candidate_stops"] if 0.0 < s["dist"] <= 5.0)

    rows = []
    # 1) 어제 할 것[0] 대조 (밴드 안 후보)
    if prev_do:
        if prev_band > 0 and n_band > 0:
            st, res = "유지", f"오늘 밴드 안 {n_band}종목 유지 (신규 {n_in} · 이탈 {n_out})"
        elif prev_band > 0 and n_band == 0:
            st, res = "빗나감", f"오늘 밴드 안 0종목으로 축소 — 조건 재확인"
        elif prev_band == 0 and n_band > 0:
            st, res = "전환", f"오늘 밴드 안 {n_band}종목 신규 출현"
        else:
            st, res = "유지", f"오늘도 밴드 안 0종목 — 관찰 계획 유지"
        rows.append({"kind": "어제 할 것", "plan": prev_do[0], "status": st, "result": res})

    # 2) 어제 할 것[2] 대조 (방어선 점검)
    if len(prev_do) >= 3:
        if breached_n > 0:
            st, res = "점검", f"방어선 이탈 {breached_n} · 5% 이내 {near_n} — 재점검 대상"
        elif near_n > 0:
            st, res = "유지", f"방어선 이탈 0 · 5% 이내 {near_n}종목 경계"
        else:
            st, res = "이행", "초입·진행 전체 방어선 5% 밖 여유 유지"
        rows.append({"kind": "어제 할 것", "plan": prev_do[2], "status": st, "result": res})

    # 3) 어제 안 할 것[0] 대조 (추격 금지 / 시장 폭 변화)
    if prev_dont:
        if (prev_br < 15.0 and br >= 15.0):
            st, res = "전환", f"정배열 {prev_br:.1f}% → {br:.1f}% 기준선 돌파 (규율 유지)"
        elif (prev_br >= 15.0 and br < 15.0):
            st, res = "빗나감", f"정배열 {prev_br:.1f}% → {br:.1f}% 기준선 재이탈"
        else:
            st, res = "이행", f"정배열 {prev_br:.1f}% → {br:.1f}% · 밴드 밖 {max(0, ctx['onset_count'] - n_band)}종목 추격 금지 유지"
        rows.append({"kind": "어제 안 할 것", "plan": prev_dont[0], "status": st, "result": res})

    ok_cnt = sum(1 for r in rows if r["status"] in ("이행", "유지"))
    rate = round(ok_cnt / len(rows) * 100.0, 1) if rows else None

    return {
        "has_prev": True,
        "prev_date": prev["date"],
        "prev_verdict": prev.get("verdict", ""),
        "prev_stamp": prev.get("stamp", ""),
        "rows": rows,
        "pass_rate_pct": rate,
    }


# ---------- 공통 종이/도면 장표 프레임 (연한 격자 + 먹선 + 도장 + 번호 없음) ----------
def _new_canvas():
    fig = plt.figure(figsize=(16, 10), dpi=100, facecolor=C_BG)
    ax = fig.add_axes([0, 0, 1, 1], facecolor=C_BG)
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")
    # 종이 일지 / 도면 질감: 아주 연한 모눈 격자
    for gx in np.arange(0.025, 1.0, 0.025):
        ax.plot([gx, gx], [0.0, 1.0], color=C_GRID, lw=0.6, alpha=0.70, zorder=0)
    for gy in np.arange(0.04, 1.0, 0.04):
        ax.plot([0.0, 1.0], [gy, gy], color=C_GRID, lw=0.6, alpha=0.70, zorder=0)
    return fig, ax


def _card(ax, x, y, w, h, fc=C_CARD, ec=C_BORDER, lw=1.4, radius=0.010):
    patch = FancyBboxPatch(
        (x, y), w, h,
        boxstyle=f"round,pad=0,rounding_size={radius}",
        facecolor=fc, edgecolor=ec, linewidth=lw, zorder=2,
    )
    ax.add_patch(patch)
    return patch


def _draw_brand_icon(ax, x=0.032, y=0.918, size=0.042):
    """MOMOFORT 대표 벡터 아이콘 (먹색 바탕 + 흰 막대, 도면 일지 톤)."""
    w = size * (10.0 / 16.0)
    h = size
    box = FancyBboxPatch(
        (x, y), w, h,
        boxstyle="round,pad=0,rounding_size=0.006",
        facecolor=C_RULE, edgecolor="none", zorder=5,
    )
    ax.add_patch(box)
    bw = w * 0.16
    for i, frac in enumerate((0.36, 0.56, 0.78)):
        bx = x + w * (0.18 + i * 0.24)
        by = y + h * 0.16
        bh = h * 0.68 * frac
        ax.add_patch(Rectangle((bx, by), bw, bh, facecolor="#FFFFFF", edgecolor="none", zorder=6))


def _draw_stamp(ax, text: str, x_right: float = 0.968, y_center: float = 0.854):
    """판정 문장 옆 작은 인주 도장 느낌의 판정 표시."""
    # 글자 수에 맞춘 컴팩트 폭 계산
    w = max(0.145, min(0.245, 0.032 + len(text) * 0.0165))
    h = 0.056
    x = x_right - w
    y = y_center - h / 2.0
    # 외곽 주황 인주 테두리 + 안쪽 얇은 이중선
    outer = FancyBboxPatch(
        (x, y), w, h,
        boxstyle="round,pad=0,rounding_size=0.008",
        facecolor=C_ACCENT_SOFT, edgecolor=C_ACCENT, linewidth=2.4, zorder=6,
    )
    ax.add_patch(outer)
    inner = FancyBboxPatch(
        (x + 0.004, y + 0.005), w - 0.008, h - 0.010,
        boxstyle="round,pad=0,rounding_size=0.005",
        facecolor="none", edgecolor=C_ACCENT, linewidth=0.9, alpha=0.65, zorder=7,
    )
    ax.add_patch(inner)
    ax.text(
        x + w / 2.0, y_center, text,
        fontsize=19, fontweight="bold", color=C_ACCENT, va="center", ha="center", zorder=8,
    )


def _draw_header(ax, title: str, date_str: str, stamp: str = "", section_tag: str = "규칙 일지"):
    """규칙 일지 공통 헤더 — 번호 배지 없음, 설명형 부제 제거, 제목=판정 문장 + 선택 도장."""
    _draw_brand_icon(ax, x=0.032, y=0.918, size=0.042)
    ax.text(
        0.068, 0.939, f"MOMOFORT  ·  {section_tag}",
        fontsize=19, fontweight="bold", color=C_TXT, va="center", ha="left", zorder=5,
    )
    ax.text(
        0.968, 0.939, f"{date_str}  ·  KRX 15:30 종가",
        fontsize=18, fontweight="bold", color=C_SUB, va="center", ha="right", zorder=5,
    )
    ax.plot([0.032, 0.968], [0.900, 0.900], color=C_RULE, lw=1.6, zorder=4)

    # 판정 제목 한 문장 (44px+) + 우측 도장
    ax.text(
        0.032, 0.848, title,
        fontsize=FS_TITLE, fontweight="bold", color=C_TXT, va="center", ha="left", zorder=5,
    )
    if stamp:
        _draw_stamp(ax, stamp, x_right=0.968, y_center=0.848)

    ax.plot([0.032, 0.968], [0.796, 0.796], color=C_BORDER, lw=1.3, zorder=4)


def _draw_footer(ax, text: str):
    ax.plot([0.032, 0.968], [0.088, 0.088], color=C_RULE, lw=1.2, zorder=4)
    ax.text(
        0.032, 0.048, text,
        fontsize=FS_SMALL, color=C_SUB, va="center", ha="left", zorder=5,
    )


def _collect_fig_texts(fig) -> list[str]:
    texts = []
    for a in fig.axes:
        for t in a.texts:
            s = t.get_text().strip()
            if s:
                texts.append(s)
    return texts


def _save_fig(fig, path: str, ctx: dict | None = None):
    if ctx is not None:
        ctx.setdefault("chart_texts", []).extend(_collect_fig_texts(fig))
    fig.savefig(path, dpi=100, facecolor=C_BG)
    plt.close(fig)


# ---------- 장표 1: 오늘의 판정 (KPI 카드 폐기 · 판정 한 문장 + 도장 + 할 것 / 안 할 것) ----------
def render_chart_01_verdict(ctx: dict, out_path: str):
    fig, ax = _new_canvas()
    plan = ctx["plan"]

    _draw_header(
        ax,
        title=plan["verdict"],
        date_str=ctx["date_str"],
        stamp=plan["stamp"],
        section_tag="오늘의 판정",
    )

    # 좌측 칸: 내일 할 것
    _card(ax, 0.032, 0.220, 0.454, 0.545, fc=C_CARD, ec=C_BORDER, lw=1.5)
    ax.add_patch(Rectangle((0.032, 0.755), 0.454, 0.010, facecolor=C_RULE, edgecolor="none", zorder=4))
    ax.text(0.056, 0.715, "내일 할 것", fontsize=FS_HEAD, fontweight="bold", color=C_TXT, va="center", zorder=5)
    ax.plot([0.052, 0.466], [0.678, 0.678], color=C_BORDER, lw=1.1, zorder=4)

    for i, item in enumerate(plan["do_list"][:3]):
        ry = 0.590 - i * 0.145
        ax.text(0.056, ry, f"0{i + 1}", fontsize=FS_HEAD, fontweight="bold", color=C_SUB, va="center", zorder=5)
        ax.text(0.112, ry, item, fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
        if i < 2:
            ax.plot([0.052, 0.466], [ry - 0.072, ry - 0.072], color=C_GRID, lw=1.0, zorder=3)

    # 우측 칸: 내일 안 할 것 (주황 강조 — 규율의 차별점)
    _card(ax, 0.514, 0.220, 0.454, 0.545, fc=C_CARD, ec=C_ACCENT, lw=1.7)
    ax.add_patch(Rectangle((0.514, 0.755), 0.454, 0.010, facecolor=C_ACCENT, edgecolor="none", zorder=4))
    ax.text(0.538, 0.715, "내일 안 할 것", fontsize=FS_HEAD, fontweight="bold", color=C_ACCENT, va="center", zorder=5)
    ax.plot([0.534, 0.948], [0.678, 0.678], color=C_BORDER, lw=1.1, zorder=4)

    for i, item in enumerate(plan["dont_list"][:3]):
        ry = 0.590 - i * 0.145
        ax.text(0.538, ry, "금지", fontsize=19, fontweight="bold", color=C_ACCENT, va="center", zorder=5)
        ax.text(0.594, ry, item, fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
        if i < 2:
            ax.plot([0.534, 0.948], [ry - 0.072, ry - 0.072], color=C_GRID, lw=1.0, zorder=3)

    # 하단 핵심 숫자 3개 한 줄 (초입 수 · 밴드 안 수 · 주봉 정배열 비율)
    _card(ax, 0.032, 0.112, 0.936, 0.084, fc=C_CARD_ALT, ec=C_BORDER, lw=1.2)
    core3 = (
        f"초입 {ctx['onset_count']}종목    ·    "
        f"매수밴드 안 {ctx['in_band_count']}종목    ·    "
        f"주봉 정배열 {ctx['breadth_total']:.1f}% "
        f"(코스피 {ctx['breadth_kospi']:.1f}% · 코스닥 {ctx['breadth_kosdaq']:.1f}%)"
    )
    ax.text(0.500, 0.154, core3, fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", ha="center", zorder=5)

    # 하단 각주 (지수 + 15:30 환율 종가)
    kp, kq = ctx["kospi"], ctx["kosdaq"]
    fx = ctx.get("fx_1530")
    fx_txt = (
        f"  ·  원/달러 {fx['last']:,.1f}원 ({fx['diff_won']:+.1f}원, 15:30 종가)"
        if (fx and fx.get("available"))
        else ""
    )
    _draw_footer(ax, f"코스피 {kp['last']:,.2f} ({kp['chg']:+.2f}%)  ·  코스닥 {kq['last']:,.2f} ({kq['chg']:+.2f}%){fx_txt}")
    _save_fig(fig, out_path, ctx)


# ---------- 장표 2: 어제 계획, 오늘 결과 ----------
def render_chart_02_plan_vs_result(ctx: dict, out_path: str):
    fig, ax = _new_canvas()
    cmp_data = ctx["plan_compare"]

    if not cmp_data["has_prev"]:
        title = "첫 규칙 일지 기록 — 내일부터 어제 계획과 대조한다"
        _draw_header(ax, title=title, date_str=ctx["date_str"], stamp="기준점 기록", section_tag="어제 계획 · 오늘 결과")

        _card(ax, 0.032, 0.125, 0.936, 0.635, fc=C_CARD, ec=C_BORDER, lw=1.5)
        ax.text(0.056, 0.712, "오늘 저장되는 내일 대조 기준 (1장 계획 원문)", fontsize=FS_HEAD, fontweight="bold", color=C_TXT, va="center", zorder=5)
        ax.plot([0.052, 0.948], [0.674, 0.674], color=C_BORDER, lw=1.2, zorder=4)

        items = [
            ("할 것", ctx["plan"]["do_list"][0]),
            ("할 것", ctx["plan"]["do_list"][2]),
            ("안 할 것", ctx["plan"]["dont_list"][0]),
        ]
        for i, (tag, txt) in enumerate(items):
            ry = 0.575 - i * 0.135
            col = C_ACCENT if tag == "안 할 것" else C_TXT
            ax.text(0.060, ry, tag, fontsize=FS_BODY, fontweight="bold", color=col, va="center", zorder=5)
            ax.text(0.200, ry, txt, fontsize=FS_HEAD, fontweight="bold", color=C_TXT, va="center", zorder=5)
            if i < len(items) - 1:
                ax.plot([0.052, 0.948], [ry - 0.067, ry - 0.067], color=C_GRID, lw=1.0, zorder=3)

        ax.text(
            0.056, 0.175,
            f"오늘 기준 스냅샷: 초입 {ctx['onset_count']} · 밴드 안 {ctx['in_band_count']} · 신규 {len(ctx['entered'])} · 이탈 {len(ctx['exited'])} · 정배열 {ctx['breadth_total']:.1f}%",
            fontsize=FS_BODY, color=C_SUB, va="center", zorder=5,
        )
        _draw_footer(ax, "내일 장 마감 후 오늘 계획을 원문 그대로 불러와 이행·유지·빗나감을 기록한다")
        _save_fig(fig, out_path, ctx)
        return

    rows = cmp_data["rows"]
    miss_cnt = sum(1 for r in rows if r["status"] == "빗나감")
    if miss_cnt > 0:
        title = f"{cmp_data['prev_date']} 계획 대조 — 빗나간 {miss_cnt}건도 그대로 남긴다"
        stamp = "빗나감 기록"
    else:
        title = f"{cmp_data['prev_date']} 계획과 오늘 결과를 대조했다"
        stamp = f"이행 {cmp_data['pass_rate_pct']:.0f}%"

    _draw_header(ax, title=title, date_str=ctx["date_str"], stamp=stamp, section_tag="어제 계획 · 오늘 결과")

    _card(ax, 0.032, 0.125, 0.936, 0.635, fc=C_CARD, ec=C_BORDER, lw=1.5)
    ax.text(0.056, 0.718, f"어제 판정 ({cmp_data['prev_date']}): {cmp_data['prev_verdict']}", fontsize=FS_BODY, fontweight="bold", color=C_SUB, va="center", zorder=5)
    ax.plot([0.052, 0.948], [0.682, 0.682], color=C_BORDER, lw=1.2, zorder=4)

    for i, r in enumerate(rows[:3]):
        ry = 0.585 - i * 0.165
        st_col = C_ACCENT if r["status"] in ("빗나감", "점검") else C_TXT
        ax.text(0.058, ry + 0.028, f"[{r['kind']}]  {r['plan']}", fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
        ax.text(0.058, ry - 0.030, f"→  {r['result']}", fontsize=FS_BODY, color=C_SUB, va="center", zorder=5)
        ax.text(0.942, ry, r["status"], fontsize=FS_HEAD, fontweight="bold", color=st_col, va="center", ha="right", zorder=5)
        if i < min(len(rows), 3) - 1:
            ax.plot([0.052, 0.948], [ry - 0.082, ry - 0.082], color=C_GRID, lw=1.0, zorder=3)

    _draw_footer(ax, "어제 1장 계획 문장을 수정 없이 그대로 대조 · 빗나간 날도 지우지 않고 누적 기록")
    _save_fig(fig, out_path, ctx)


# ---------- 장표 3: 들어온 놈, 버티는 놈, 나간 놈 (생애주기 + 초입 주차/나이) ----------
def render_chart_03_lifecycle(ctx: dict, out_path: str):
    fig, ax = _new_canvas()
    entered = ctx["entered"]
    exited = ctx["exited"]
    staying = ctx["staying"]
    n_in, n_stay, n_out = len(entered), len(staying), len(exited)

    title = f"들어온 놈 {n_in} · 버티는 놈 {n_stay} · 나간 놈 {n_out}"
    _draw_header(ax, title=title, date_str=ctx["date_str"], stamp="생애주기", section_tag="순환과 나이")

    # 3열 균등 분할
    cols = [
        (0.032, 0.300, f"들어온 놈 ({n_in})", C_ACCENT),
        (0.350, 0.320, f"버티는 놈 ({n_stay})", C_TXT),
        (0.688, 0.280, f"나간 놈 ({n_out})", C_SUB),
    ]
    for cx, cw, label, col in cols:
        _card(ax, cx, 0.120, cw, 0.640, fc=C_CARD, ec=C_BORDER, lw=1.4)
        ax.text(cx + 0.020, 0.720, label, fontsize=FS_HEAD, fontweight="bold", color=col, va="center", zorder=5)
        ax.plot([cx + 0.016, cx + cw - 0.016], [0.682, 0.682], color=C_BORDER, lw=1.2, zorder=4)

    # 1열: 들어온 놈 (초입 주차 + RS)
    if not entered:
        ax.text(0.182, 0.410, "신규 진입 없음", fontsize=FS_HEAD, fontweight="bold", color=C_SUB, va="center", ha="center", zorder=5)
    else:
        for i, it in enumerate(entered[:6]):
            ry = 0.630 - i * 0.082
            ax.text(0.052, ry, it["name"][:8], fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
            ax.text(0.312, ry, f"{it['align_weeks']}주차 · RS {it['rs']}", fontsize=FS_SMALL, color=C_ACCENT, va="center", ha="right", zorder=5)
        if n_in > 6:
            ax.text(0.052, 0.145, f"외 {n_in - 6}종목", fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)

    # 2열: 버티는 놈 (기존 초입·진행 중 RS 상위 6개 + 주차/나이)
    if not staying:
        ax.text(0.510, 0.410, "유지 후보 없음", fontsize=FS_HEAD, fontweight="bold", color=C_SUB, va="center", ha="center", zorder=5)
    else:
        for i, it in enumerate(staying[:6]):
            ry = 0.630 - i * 0.082
            st_lbl = "진행" if it["stage"] == "progress" else "초입"
            ax.text(0.370, ry, it["name"][:8], fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
            ax.text(0.650, ry, f"{st_lbl} {it['align_weeks']}주차 · RS {it['rs']}", fontsize=FS_SMALL, color=C_SUB, va="center", ha="right", zorder=5)
        if n_stay > 6:
            ax.text(0.370, 0.145, f"외 {n_stay - 6}종목 (RS 순 접음)", fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)

    # 3열: 나간 놈 (한 단어 사유)
    if not exited:
        ax.text(0.828, 0.410, "이탈 없음", fontsize=FS_HEAD, fontweight="bold", color=C_SUB, va="center", ha="center", zorder=5)
    else:
        for i, it in enumerate(exited[:6]):
            ry = 0.630 - i * 0.088
            ax.text(0.708, ry + 0.012, it["name"][:8], fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
            ax.text(0.950, ry + 0.012, it["reason_word"], fontsize=FS_BODY, fontweight="bold", color=C_ACCENT, va="center", ha="right", zorder=5)
            ax.text(0.708, ry - 0.026, it["change_text"], fontsize=18, color=C_SUB, va="center", zorder=5)
        if n_out > 6:
            ax.text(0.708, 0.145, f"외 {n_out - 6}종목", fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)

    _draw_footer(ax, f"주차는 주봉 정배열 유지 나이 · 이탈 사유는 핵심 원인 1단어 표기 (초입 전체 {ctx['onset_count']}종목)")
    _save_fig(fig, out_path, ctx)


# ---------- 장표 4: 기다림의 지도 (매수밴드 · "아직 안 산 이유"와 눌림까지 거리) ----------
def render_chart_04_waiting_map(ctx: dict, out_path: str):
    fig, ax = _new_canvas()
    plans = ctx["buy_plans"]
    in_band = sorted([p for p in plans if p["position"] == "in"], key=lambda x: -x["rs"])
    waiting = sorted([p for p in plans if p["position"] != "in"], key=lambda x: -x["rs"])

    title = f"밴드 안 {len(in_band)}개 · 아직 안 보는 눌림 대기 {len(waiting)}개"
    _draw_header(ax, title=title, date_str=ctx["date_str"], stamp="기다림의 지도", section_tag="매수밴드")

    # 좌측 카드: 밴드 안 (분할 검토 구간)
    _card(ax, 0.032, 0.120, 0.454, 0.640, fc=C_CARD, ec=C_ACCENT, lw=1.6)
    ax.text(0.056, 0.720, f"밴드 안 — 분할 검토 ({len(in_band)})", fontsize=FS_HEAD, fontweight="bold", color=C_ACCENT, va="center", zorder=5)
    ax.plot([0.050, 0.468], [0.682, 0.682], color=C_BORDER, lw=1.2, zorder=4)

    if not in_band:
        ax.text(0.259, 0.420, "밴드 안 후보 없음", fontsize=FS_HEAD, fontweight="bold", color=C_SUB, va="center", ha="center", zorder=5)
        ax.text(0.259, 0.355, "가격이 밴드 안으로 내려오면 분할 검토", fontsize=FS_BODY, color=C_SUB, va="center", ha="center", zorder=5)
    else:
        for i, p in enumerate(in_band[:6]):
            ry = 0.630 - i * 0.080
            ax.text(0.056, ry, p["name"][:9], fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
            ax.text(0.355, ry, f"{p['cur']:,.0f}원", fontsize=FS_BODY, color=C_SUB, va="center", ha="right", zorder=5)
            ax.text(0.466, ry, f"RS {p['rs']}", fontsize=FS_BODY, fontweight="bold", color=C_ACCENT, va="center", ha="right", zorder=5)
            if i < min(len(in_band), 6) - 1:
                ax.plot([0.050, 0.468], [ry - 0.040, ry - 0.040], color=C_GRID, lw=0.9, zorder=3)
        if len(in_band) > 6:
            ax.text(0.056, 0.145, f"외 {len(in_band) - 6}종목", fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)

    # 우측 카드: 아직 안 보는 이유 — 눌림까지 남은 거리 (%)
    _card(ax, 0.514, 0.120, 0.454, 0.640, fc=C_CARD, ec=C_BORDER, lw=1.4)
    ax.text(0.538, 0.720, f"아직 안 보는 이유 — 눌림 대기 ({len(waiting)})", fontsize=FS_HEAD, fontweight="bold", color=C_TXT, va="center", zorder=5)
    ax.plot([0.532, 0.950], [0.682, 0.682], color=C_BORDER, lw=1.2, zorder=4)

    if not waiting:
        ax.text(0.741, 0.420, "눌림 대기 종목 없음", fontsize=FS_HEAD, fontweight="bold", color=C_SUB, va="center", ha="center", zorder=5)
    else:
        for i, p in enumerate(waiting[:6]):
            ry = 0.630 - i * 0.080
            # 밴드 상단까지 내려와야 할 거리(%)
            pull_pct = ((p["band_high"] - p["cur"]) / p["cur"] * 100.0) if p["cur"] > 0 else 0.0
            dist_lbl = f"눌림 {pull_pct:+.1f}%" if pull_pct < 0 else "밴드 아래"
            ax.text(0.538, ry, p["name"][:9], fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
            ax.text(0.815, ry, f"RS {p['rs']}", fontsize=FS_SMALL, color=C_SUB, va="center", ha="right", zorder=5)
            ax.text(0.948, ry, dist_lbl, fontsize=FS_BODY, fontweight="bold", color=C_ACCENT, va="center", ha="right", zorder=5)
            if i < min(len(waiting), 6) - 1:
                ax.plot([0.532, 0.950], [ry - 0.040, ry - 0.040], color=C_GRID, lw=0.9, zorder=3)
        if len(waiting) > 6:
            ax.text(0.538, 0.145, f"외 {len(waiting) - 6}종목 (추격 금지 · RS 순 접음)", fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)

    _draw_footer(ax, "밴드 밖 종목은 추격하지 않는다 — 가격이 매수밴드 안으로 내려오면 분할로 본다")
    _save_fig(fig, out_path, ctx)


# ---------- 장표 5: 지킬 것 (방어선) + 시장 폭 (범용 지표 제거) ----------
def render_chart_05_defense_and_breadth(ctx: dict, out_path: str):
    fig, ax = _new_canvas()
    stops = ctx["candidate_stops"]
    breached = [s for s in stops if s["dist"] <= 0.0]
    within5 = [s for s in stops if 0.0 < s["dist"] <= 5.0]
    br = ctx["breadth_total"]
    cycle_tag, cycle_line = classify_breadth_cycle(br, ctx["breadth_series"])

    if breached:
        title = f"방어선 이탈 {len(breached)}개 · 5% 이내 {len(within5)}개, 시장은 {cycle_tag}"
    elif within5:
        title = f"방어선 5% 이내 {len(within5)}개 경계, 시장은 {cycle_tag}"
    else:
        title = f"초입·진행 전체 방어선 여유, 시장은 {cycle_tag}"

    _draw_header(ax, title=title, date_str=ctx["date_str"], stamp=cycle_tag, section_tag="지킬 것 · 시장 폭")

    # 좌측 카드: 초입·진행 종목 ATR 방어선 거리
    _card(ax, 0.032, 0.120, 0.540, 0.640, fc=C_CARD, ec=C_BORDER, lw=1.4)
    ax.text(0.054, 0.720, "지킬 것 — 주봉 ATR 방어선 거리", fontsize=FS_HEAD, fontweight="bold", color=C_TXT, va="center", zorder=5)
    ax.plot([0.048, 0.556], [0.682, 0.682], color=C_BORDER, lw=1.2, zorder=4)

    show = stops[:6]
    remain = len(stops) - len(show)
    zero_x = 0.305
    max_pos = max([s["dist"] for s in show if s["dist"] > 0] + [15.0])
    max_neg = max([abs(s["dist"]) for s in show if s["dist"] < 0] + [10.0])

    ax.plot([zero_x, zero_x], [0.195, 0.660], color=C_ACCENT, lw=1.5, ls="--", zorder=4)

    for i, s in enumerate(show):
        ry = 0.620 - i * 0.078
        d = s["dist"]
        is_breach = d <= 0.0
        is_near = 0.0 < d <= 5.0
        bar_col = C_ACCENT if (is_breach or is_near) else C_RULE

        ax.text(0.052, ry, s["name"][:8], fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
        if d >= 0:
            bw = min(0.110, (d / max(max_pos, 15.0)) * 0.105)
            ax.add_patch(Rectangle((zero_x, ry - 0.016), max(bw, 0.006), 0.032, facecolor=bar_col, edgecolor="none", zorder=5))
        else:
            bw = min(0.065, (abs(d) / max(max_neg, 10.0)) * 0.060)
            ax.add_patch(Rectangle((zero_x - bw, ry - 0.016), bw, 0.032, facecolor=C_ACCENT, edgecolor="none", zorder=5))

        if is_breach:
            lbl = f"{d:+.1f}% 이탈=재점검"
            ax.text(0.554, ry, lbl, fontsize=19, fontweight="bold", color=C_ACCENT, va="center", ha="right", zorder=5)
        elif is_near:
            ax.text(0.554, ry, f"+{d:.1f}% 근접", fontsize=19, fontweight="bold", color=C_ACCENT, va="center", ha="right", zorder=5)
        else:
            ax.text(0.554, ry, f"+{d:.1f}%", fontsize=19, fontweight="bold", color=C_TXT, va="center", ha="right", zorder=5)

    note_line = f"외 {remain}종목 여유 · 이탈=재점검 (자동 매도 아님)" if remain > 0 else "이탈=재점검 알림 (자동 매도 아님)"
    ax.text(0.052, 0.145, note_line, fontsize=18.5, color=C_SUB, va="center", zorder=5)

    # 우측 카드: 주봉 정배열 비율 추이 + 순환 위치 1줄 해석
    _card(ax, 0.594, 0.120, 0.374, 0.640, fc=C_CARD, ec=C_BORDER, lw=1.4)
    ax.text(0.616, 0.720, "시장 폭 — 주봉 정배열 8주", fontsize=FS_HEAD, fontweight="bold", color=C_TXT, va="center", zorder=5)
    ax.plot([0.610, 0.952], [0.682, 0.682], color=C_BORDER, lw=1.2, zorder=4)

    bseries = ctx["breadth_series"][-40:]
    if len(bseries) >= 2:
        inset = fig.add_axes([0.642, 0.310, 0.305, 0.335], facecolor=C_CARD)
        xs = np.arange(len(bseries))
        ys = np.array([float(x["alignedPct"]) for x in bseries])
        inset.plot(xs, ys, color=C_RULE, lw=2.8, zorder=4)
        inset.fill_between(xs, ys, 0, color=C_BORDER, alpha=0.25, zorder=3)
        inset.axhline(15.0, color=C_ACCENT, ls="--", lw=1.6, zorder=3)
        inset.text(xs[-1], 15.8, "기준 15%", fontsize=16, fontweight="bold", color=C_ACCENT, va="bottom", ha="right")
        inset.scatter([xs[-1]], [ys[-1]], color=C_ACCENT, s=75, zorder=6)
        inset.text(xs[-1], ys[-1] + 1.3, f"{ys[-1]:.1f}%", fontsize=18, fontweight="bold", color=C_TXT, ha="right")
        ymax = max(22.0, float(np.max(ys)) + 4.0)
        inset.set_ylim(0, ymax)
        inset.set_xlim(0, len(xs) - 1)
        tick_idx = [0, len(xs) - 1]
        inset.set_xticks(tick_idx)
        inset.set_xticklabels([bseries[i]["time"][5:] for i in tick_idx], fontsize=16, color=C_SUB)
        inset.tick_params(axis="y", labelsize=16, colors=C_SUB)
        for sp in ("top", "right"):
            inset.spines[sp].set_visible(False)
        for sp in ("left", "bottom"):
            inset.spines[sp].set_color(C_BORDER)
        inset.grid(axis="y", color=C_GRID, lw=0.8)

    # 순환 위치 해석 박스
    _card(ax, 0.614, 0.145, 0.334, 0.110, fc=C_ACCENT_SOFT, ec=C_ACCENT, lw=1.1, radius=0.008)
    ax.text(0.630, 0.218, f"순환 위치: {cycle_tag}", fontsize=FS_BODY, fontweight="bold", color=C_ACCENT, va="center", zorder=5)
    ax.text(
        0.630, 0.172,
        f"코스피 {ctx['breadth_kospi']:.1f}% · 코스닥 {ctx['breadth_kosdaq']:.1f}%",
        fontsize=18.5, color=C_TXT, va="center", zorder=5,
    )

    fx = ctx.get("fx_1530")
    fx_txt = (
        f"원/달러 {fx['last']:,.1f}원 ({fx['diff_won']:+.1f}원, {fx['chg_pct']:+.2f}%, 15:30 종가)"
        if (fx and fx.get("available"))
        else "원/달러 15:30 종가 미확보로 생략"
    )
    _draw_footer(ax, f"주봉 종가 확정 기준 · {fx_txt}")
    _save_fig(fig, out_path, ctx)


# ---------- 장표 6 (금요일 전용): 이번 주 복기 ----------
def render_chart_06_weekly_review(ctx: dict, out_path: str):
    fig, ax = _new_canvas()
    sv = ctx["signal_verify"]
    live = sv["live"]
    retro = sv["retro"]
    wk = ctx["weekly_plan_stats"]

    title = f"이번 주 복기 — 신호 {sv['total_n']}건, 계획 기록 {wk['days']}일"
    _draw_header(ax, title=title, date_str=ctx["date_str"], stamp="주간 복기", section_tag="금요일 복기")

    # 상단 2카드: 주간 계획 이행 + 실측/소급 분리 기록
    _card(ax, 0.032, 0.505, 0.454, 0.255, fc=C_CARD, ec=C_BORDER, lw=1.4)
    ax.text(0.056, 0.720, "이번 주 계획 대조", fontsize=FS_HEAD, fontweight="bold", color=C_TXT, va="center", zorder=5)
    if wk["checked"] > 0:
        ax.text(0.056, 0.635, f"계획 이행·유지 {wk['rate']:.0f}% ({wk['ok']}/{wk['checked']})", fontsize=FS_HEAD, fontweight="bold", color=C_ACCENT, va="center", zorder=5)
        ax.text(0.056, 0.560, f"빗나감 {wk['missed']}건도 삭제 없이 누적 보관", fontsize=FS_BODY, color=C_SUB, va="center", zorder=5)
    else:
        ax.text(0.056, 0.635, f"이번 주 기록 {wk['days']}일 — 대조 표본 축적 중", fontsize=FS_BODY, fontweight="bold", color=C_ACCENT, va="center", zorder=5)
        ax.text(0.056, 0.560, "매일 1장 계획을 저장해 다음 날 자동 대조", fontsize=FS_BODY, color=C_SUB, va="center", zorder=5)

    _card(ax, 0.514, 0.505, 0.454, 0.255, fc=C_CARD, ec=C_BORDER, lw=1.4)
    ax.text(0.538, 0.720, f"신호 기록 (실측 {live['n']} · 소급 {retro['n']})", fontsize=FS_HEAD, fontweight="bold", color=C_TXT, va="center", zorder=5)
    r20 = f"{retro['med_d20']:+.2f}%" if retro["med_d20"] is not None else "—"
    if live["n_d5"] == 0:
        ax.text(0.538, 0.635, f"실측 D+5 완료 표본 부족 (진행 {live['n']}건)", fontsize=FS_BODY, fontweight="bold", color=C_ACCENT, va="center", zorder=5)
    else:
        d5 = f"{live['med_d5']:+.2f}%" if live["med_d5"] is not None else "—"
        ax.text(0.538, 0.635, f"실측 D+5 중앙값 {d5} (n={live['n_d5']})", fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
    ax.text(0.538, 0.560, f"소급 D+20 중앙값 {r20} (음수 구간 포함 · 실측 아님)", fontsize=18.5, color=C_SUB, va="center", zorder=5)

    # 하단 카드: 최근 실측 5건 경과
    _card(ax, 0.032, 0.120, 0.936, 0.355, fc=C_CARD, ec=C_BORDER, lw=1.4)
    ax.text(0.056, 0.438, "최근 실측 신호 5건 경과 (표본 수 명시)", fontsize=FS_HEAD, fontweight="bold", color=C_TXT, va="center", zorder=5)
    ax.plot([0.050, 0.950], [0.402, 0.402], color=C_BORDER, lw=1.2, zorder=4)

    for i, ev in enumerate(sv["recent_live"][:5]):
        ry = 0.355 - i * 0.054
        ax.text(0.056, ry, ev["date"][5:], fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)
        ax.text(0.175, ry, ev["name"][:10], fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
        ax.text(0.520, ry, f"D+{ev['elapsed']}", fontsize=FS_SMALL, color=C_SUB, va="center", ha="right", zorder=5)
        val = ev["ret_d5"] if ev["ret_d5"] is not None else ev["ret_cur"]
        tag = "D+5" if ev["ret_d5"] is not None else "진행중"
        vtxt = f"{val:+.2f}% ({tag})" if val is not None else "집계 전"
        ax.text(0.944, ry, vtxt, fontsize=FS_BODY, fontweight="bold", color=C_ACCENT if (val or 0) < 0 else C_TXT, va="center", ha="right", zorder=5)

    _draw_footer(ax, "검증 기록은 나쁜 구간도 그대로 남긴다 · 과거 기록은 규칙 점검용이며 수익을 보장하지 않음")
    _save_fig(fig, out_path, ctx)


# ---------- 원고 생성 (제목에 감정 · 본문에 사실과 조건문 계획 · 마지막 촌철살인 고정) ----------
def build_title_and_verdict(ctx: dict) -> tuple[str, str]:
    n_in = len(ctx["entered"])
    n_out = len(ctx["exited"])
    br = ctx["breadth_total"]
    near_n = sum(1 for s in ctx["candidate_stops"] if s["dist"] <= 5.0)

    if n_in >= 3 and br < 15.0:
        title = "초입은 늘었는데 판은 여전히 좁다 — 욕심낼 자리가 아니다"
    elif n_in == 0 and n_out > 0:
        title = "새 얼굴은 없고 자리만 비었다 — 억지로 손대지 않는다"
    elif near_n >= 4:
        title = "방어선 턱밑까지 내려온 날 — 지킬 선부터 다시 본다"
    elif br >= 15.0 and n_in >= 1:
        title = "판이 조금 넓어졌다 — 그래도 규칙 밖으로는 안 나간다"
    else:
        title = f"초입 {ctx['onset_count']}개, 요란할 것 없이 규칙만 확인한 날"
    return title, ctx["plan"]["verdict"]


def build_post_markdown(ctx: dict) -> tuple[str, str]:
    """규칙 일지 원고: 감정 제목 → 오늘 판정(할 것/안 할 것) → 어제 대조 → 생애주기 → 기다림·방어선 → 각주 → 촌철살인."""
    title = ctx["title"]
    plan = ctx["plan"]
    cmp_data = ctx["plan_compare"]
    n_onset = ctx["onset_count"]
    entered = ctx["entered"]
    exited = ctx["exited"]
    in_band = [p for p in ctx["buy_plans"] if p["position"] == "in"]
    waiting = [p for p in ctx["buy_plans"] if p["position"] != "in"]
    stops = ctx["candidate_stops"]
    breached = [s for s in stops if s["dist"] <= 0.0]
    within5 = [s for s in stops if 0.0 < s["dist"] <= 5.0]
    kp, kq = ctx["kospi"], ctx["kosdaq"]
    fx = ctx.get("fx_1530")
    cycle_tag, _ = classify_breadth_cycle(ctx["breadth_total"], ctx["breadth_series"])

    lines = [f"# {title}", ""]

    # 1. 오늘의 판정 + 내일 할 것 / 안 할 것
    lines.append(
        f"{ctx['date_str']} 규칙 일지 판정은 **{plan['verdict']}** [{plan['stamp']}]이다. "
        f"초입 후보는 {n_onset}종목, 매수밴드 안은 {len(in_band)}종목, 주봉 정배열 비율은 "
        f"{ctx['breadth_total']:.1f}%(코스피 {ctx['breadth_kospi']:.1f}% · 코스닥 {ctx['breadth_kosdaq']:.1f}%)로 {cycle_tag} 구간이다."
    )
    lines.append(f"**내일 할 것**: {plan['do_list'][0]}. {plan['do_list'][2]}.")
    lines.append(f"**내일 안 할 것**: {plan['dont_list'][0]}. {plan['dont_list'][1]}.")
    lines.append("")

    # 2. 어제 계획, 오늘 결과
    if cmp_data["has_prev"]:
        summary_rows = " / ".join(f"{r['plan']} → {r['result']}({r['status']})" for r in cmp_data["rows"])
        lines.append(f"**어제({cmp_data['prev_date']}) 계획 대조**: {summary_rows}.")
    else:
        lines.append("**계획 대조 기록**: 오늘 계획을 첫 기준점으로 저장했다. 내일부터 어제 계획과 오늘 결과를 같은 자리에서 대조한다.")
    lines.append("")

    # 3. 생애주기 (들어온 놈 · 버티는 놈 · 나간 놈)
    if entered:
        in_txt = ", ".join(f"{e['name']}({e['align_weeks']}주차 · RS {e['rs']})" for e in entered)
        lines.append(f"**들어온 놈({len(entered)})**: {in_txt}.")
    else:
        lines.append("**들어온 놈(0)**: 오늘은 규칙 안으로 새로 들어온 종목이 없다.")
    if exited:
        ex_txt = ", ".join(f"{e['name']}({e['reason_word']})" for e in exited)
        lines.append(f"**나간 놈({len(exited)})**: {ex_txt}.")
    else:
        lines.append("**나간 놈(0)**: 오늘 규칙 밖으로 나간 종목은 없다.")
    lines.append("")

    # 4. 기다림의 지도 + 지킬 것 (조건문 계획)
    if in_band:
        b_names = ", ".join(p["name"] for p in in_band[:5])
        more = f" 외 {len(in_band) - 5}개" if len(in_band) > 5 else ""
        lines.append(
            f"매수밴드 안에 들어온 초입 후보는 {len(in_band)}개({b_names}{more})다. "
            f"나머지 {len(waiting)}개는 밴드 위에 있어 아직 볼 자리가 아니다. "
            f"가격이 밴드 안으로 내려오면 분할로 접근하고, 밴드 밖에서는 추격하지 않는다."
        )
    else:
        lines.append(
            f"초입 후보 {n_onset}개 모두 매수밴드 밖에 있다. 가격이 밴드 안으로 내려오면 분할로 본다."
        )

    if breached or within5:
        b_txt = f"방어선 이탈(재점검) {len(breached)}개" if breached else ""
        w_txt = f"5% 이내 근접 {len(within5)}개" if within5 else ""
        joined = " · ".join(x for x in (b_txt, w_txt) if x)
        lines.append(
            f"초입·진행 종목 중 {joined}다. 주봉 종가로 방어선을 이탈하면 자동 매도가 아니라 근거를 다시 점검한다."
        )
    else:
        lines.append("초입·진행 종목 모두 주봉 ATR 방어선에서 5% 이상 떨어져 있다. 이탈하면 근거를 다시 본다.")
    lines.append("")

    # 5. 금요일 전용 복기 문단
    if ctx["is_friday"]:
        sv = ctx["signal_verify"]
        live, retro = sv["live"], sv["retro"]
        r20_txt = f"{retro['med_d20']:+.2f}%" if retro["med_d20"] is not None else "—"
        lines.append(
            f"금요일 주간 복기: 신호 기록은 실측 {live['n']}건, 소급 참고 {retro['n']}건이다. "
            f"{'실측은 아직 D+5 완료 표본이 부족하다. ' if live['n_d5'] == 0 else ''}"
            f"소급 D+20 중앙값은 {r20_txt}로 나쁜 구간까지 그대로 남기며 실측과 섞지 않는다."
        )
        lines.append("")

    # 각주 한 줄 (지수 + 15:30 환율 종가 — 범용 점수 배제)
    foot_parts = [
        f"코스피 {kp['last']:,.2f}({kp['chg']:+.2f}%, {sign_word(kp['chg'])})",
        f"코스닥 {kq['last']:,.2f}({kq['chg']:+.2f}%, {sign_word(kq['chg'])})",
    ]
    if fx and fx.get("available"):
        foot_parts.append(f"원/달러 {fx['last']:,.1f}원({fx['diff_won']:+.1f}원, {fx['chg_pct']:+.2f}%, 15:30 종가)")
    lines.append("참고 지수: " + " · ".join(foot_parts) + ".")
    lines.append("")

    # 6. 촌철살인 마무리 한 줄 고정 자리
    if ctx["breadth_total"] < 15.0:
        lines.append("종목이 몇 개 떴다고 판이 바뀐 건 아니다. 좁은 날일수록 안 할 것부터 먼저 지킨다.")
    else:
        lines.append("판이 넓어질수록 규칙이 느슨해지기 쉽다. 들어갈 이유보다 안 할 이유를 먼저 적는다.")

    md = "\n".join(lines).strip() + "\n"

    html_parts = [f"<h2>{html.escape(title)}</h2>"]
    for idx, fn in enumerate(ctx["chart_files"], 1):
        html_parts.append(f'<p><img src="{html.escape(fn)}" alt="규칙 일지 {idx}" style="max-width:100%;height:auto;"></p>')
    for p in md.split("\n\n")[1:]:
        p_clean = p.strip()
        if not p_clean:
            continue
        p_html = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", html.escape(p_clean))
        html_parts.append(f"<p>{p_html}</p>")
    return md, "\n".join(html_parts) + "\n"


# ---------- 발행 전 수치·비공개·일지 검증 게이트 ----------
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

    # 4. 후보 장표 수치 원본 대조
    add("buy_band_total_match", len(ctx["buy_plans"]) == len(onset_tickers), f"plans={len(ctx['buy_plans'])} == onset={len(onset_tickers)}")
    exp_cand_cnt = sum(
        1 for s in (momo.get("STOCKS_DATA") or [])
        if s.get("stage") in ("onset", "progress")
        and (_num(s.get("lastClose") or s.get("price"), 0.0) or 0.0) > 0
        and (_num(s.get("trailingStopPrice"), 0.0) or 0.0) > 0
    )
    add("candidate_stops_full_match", len(ctx["candidate_stops"]) == exp_cand_cnt, f"cand={len(ctx['candidate_stops'])} == expected={exp_cand_cnt}")

    # 5. 환율 15:30 종가 고정 + 외부 대조 검증
    fx = ctx.get("fx_1530")
    if fx and fx.get("available"):
        fx_printed = f"{fx['last']:,.1f}원" in md and f"{fx['diff_won']:+.1f}원" in md
        add("fx_1530_external_crosscheck", fx["ext_diff_pct"] <= 0.5, f"Naver={fx['last']} vs Yahoo={fx['ext_yahoo_1530']} (diff {fx['ext_diff_pct']}%)")
        add("fx_1530_in_post", fx_printed, f"{fx['last']:,.1f}원 ({fx['diff_won']:+.1f}원)")
    else:
        add("fx_omitted_when_unavailable", "원/달러" not in md, f"reason={fx.get('reason') if fx else 'none'}")

    # 6. 평일 5장 / 금요일 6장 장표 개수 + 금요일 복기 검증
    expected_charts = 6 if ctx["is_friday"] else 5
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

    # 8. 비공개 원칙 검증 게이트
    def _scan_privacy(text: str) -> list[str]:
        cleaned = text
        for allow in PRIVACY_ALLOWED_CONTEXTS:
            cleaned = cleaned.replace(allow, "")
        return [w for w in PRIVACY_FORBIDDEN_WORDS if w in cleaned]

    post_priv_hits = _scan_privacy(md)
    add("privacy_no_forbidden_in_post", len(post_priv_hits) == 0, f"hits={post_priv_hits}")
    chart_blob = "\n".join(ctx.get("chart_texts") or [])
    chart_priv_hits = _scan_privacy(chart_blob)
    add("privacy_no_forbidden_in_charts", len(chart_priv_hits) == 0, f"hits={chart_priv_hits}")
    fn_priv_hits = [
        fn for fn in ctx["chart_files"]
        if any(tok in fn.lower() for tok in PRIVACY_FILENAME_FORBIDDEN)
    ]
    add("privacy_no_forbidden_in_filenames", len(fn_priv_hits) == 0, f"hits={fn_priv_hits}")
    has_holdings_path = ("holdings" in ctx) or hasattr(sys.modules[__name__], "extract_my_positions")
    add("privacy_no_holdings_data_path", not has_holdings_path, f"clean={not has_holdings_path}")

    # 9. 규칙 일지 차별화 검증 (종이/도면 데이 모드 · 번호 없음 · 할것/안할것 · 범용 지표 제거)
    page_badge_hits = [
        t for t in (ctx.get("chart_texts") or [])
        if re.fullmatch(r"\d+\s*/\s*[567]", t)
    ]
    add("journal_paper_theme_and_no_badge", C_BG.upper() == "#FCFBF8" and C_ACCENT.upper() == "#D94E1F" and len(page_badge_hits) == 0, f"bg={C_BG}, accent={C_ACCENT}, badges={page_badge_hits}")
    has_do_dont = ("내일 할 것" in md) and ("내일 안 할 것" in md)
    add("journal_verdict_and_do_dont", has_do_dont, f"has_do_dont={has_do_dont}")
    generic_hits = [g for g in GENERIC_METRIC_FORBIDDEN if (g in md or g in chart_blob)]
    add("journal_no_generic_metrics", len(generic_hits) == 0, f"hits={generic_hits}")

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
                  fx_1530: dict | None, force_friday: bool = False,
                  history: list[dict] | None = None) -> dict:
    td = date.fromisoformat(date_str)
    is_friday = force_friday or (td.weekday() == 4)

    kp = series_stats(kospi_rows, target_date=date_str, check_krx_prev_day=True, name="코스피")
    kq = series_stats(kosdaq_rows, target_date=date_str, check_krx_prev_day=True, name="코스닥")

    part = momo.get("PARTICIPATION") or {}
    sc = momo.get("STAGE_COUNTS") or {}

    stocks = momo.get("STOCKS_DATA") or []
    onset_stocks = [s for s in stocks if s.get("stage") == "onset"]
    buy_plans = [compute_onset_buy_plan(s) for s in onset_stocks]
    in_band_count = sum(1 for p in buy_plans if p["position"] == "in")

    entered = extract_entered_enriched(momo)
    entered_tickers = {e["ticker"] for e in entered}
    exited = extract_exited_enriched(momo)
    for ex in exited:
        ex["reason_word"] = classify_exit_one_word({"reason": ex.get("reason_short", "")})

    # 버티는 놈: 신규 진입을 제외한 초입·진행 종목 (주차/나이 포함)
    staying = []
    candidate_stops = []
    for s in stocks:
        if s.get("stage") not in ("onset", "progress"):
            continue
        tk = str(s.get("ticker", ""))
        if tk not in entered_tickers:
            staying.append({
                "ticker": tk,
                "name": str(s.get("name", "")),
                "stage": str(s.get("stage", "")),
                "rs": int(_num(s.get("rsPercentile"), 0) or 0),
                "align_weeks": int(_num(s.get("alignWeeks"), 0) or 0),
            })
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
    staying.sort(key=lambda x: (-x["rs"], -x["align_weeks"]))
    candidate_stops.sort(key=lambda x: x["dist"])

    ctx = {
        "date_str": date_str,
        "is_friday": is_friday,
        "kospi": kp,
        "kosdaq": kq,
        "fx_1530": fx_1530,
        "onset_count": int(sc.get("onset", len(onset_stocks))),
        "entered": entered,
        "staying": staying,
        "exited": exited,
        "buy_plans": buy_plans,
        "in_band_count": in_band_count,
        "candidate_stops": candidate_stops,
        "breadth_total": float(_num(part.get("weeklyAlignedRatio"), 0.0) or 0.0),
        "breadth_kospi": float(_num((part.get("kospiBreakdown") or {}).get("alignedRatio"), 0.0) or 0.0),
        "breadth_kosdaq": float(_num((part.get("kosdaqBreakdown") or {}).get("alignedRatio"), 0.0) or 0.0),
        "breadth_series": part.get("breadthSeries") or [],
        "signal_verify": summarize_signal_verify(momo),
        "chart_files": [],
        "chart_texts": [],
    }
    ctx["plan"] = build_daily_plan(ctx)
    hist_list = history if history is not None else []
    ctx["plan_compare"] = compare_with_yesterday(ctx, hist_list)

    # 최근 5영업일 주간 계획 대조 집계 (금요일 복기용)
    recent_hist = [h for h in hist_list if h.get("date", "") <= date_str][-5:]
    ok_sum = sum(int(h.get("compare_ok", 0)) for h in recent_hist)
    chk_sum = sum(int(h.get("compare_checked", 0)) for h in recent_hist)
    miss_sum = sum(int(h.get("compare_missed", 0)) for h in recent_hist)
    if ctx["plan_compare"]["has_prev"]:
        rows = ctx["plan_compare"]["rows"]
        ok_sum += sum(1 for r in rows if r["status"] in ("이행", "유지"))
        chk_sum += len(rows)
        miss_sum += sum(1 for r in rows if r["status"] == "빗나감")
    ctx["weekly_plan_stats"] = {
        "days": len(recent_hist) + 1,
        "ok": ok_sum,
        "checked": chk_sum,
        "missed": miss_sum,
        "rate": round(ok_sum / chk_sum * 100.0, 1) if chk_sum > 0 else 0.0,
    }

    title, verdict = build_title_and_verdict(ctx)
    ctx["title"] = title
    ctx["verdict_line"] = verdict
    return ctx


def make_history_record(ctx: dict) -> dict:
    cmp_rows = ctx["plan_compare"]["rows"] if ctx["plan_compare"]["has_prev"] else []
    return {
        "date": ctx["date_str"],
        "verdict": ctx["plan"]["verdict"],
        "stamp": ctx["plan"]["stamp"],
        "do_list": ctx["plan"]["do_list"],
        "dont_list": ctx["plan"]["dont_list"],
        "onset_count": ctx["onset_count"],
        "in_band_count": ctx["in_band_count"],
        "breadth_total": ctx["breadth_total"],
        "compare_ok": sum(1 for r in cmp_rows if r["status"] in ("이행", "유지")),
        "compare_checked": len(cmp_rows),
        "compare_missed": sum(1 for r in cmp_rows if r["status"] == "빗나감"),
    }


def main():
    parser = argparse.ArgumentParser(description="MOMOFORT 숫자보장 규칙 일지 생성기")
    parser.add_argument("--out", default="output", help="출력 루트 디렉토리")
    parser.add_argument("--date", default="", help="대상 거래일 YYYY-MM-DD (기본: 오늘 KST)")
    parser.add_argument("--history", default="journal_history.json", help="전일 계획 대조용 기록 JSON 경로")
    parser.add_argument("--force-friday", action="store_true", help="금요일 6장(주간 복기 포함) 강제 생성")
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

    momo_after = fetch_momofort()
    if (momo_after.get("meta") or {}).get("updatedAt") != meta_before.get("updatedAt"):
        msg = "[MOMOFORT 중단] 수집 도중 data.json updatedAt 변경 감지 — 기준 시점 혼합 방지"
        print(msg, file=sys.stderr)
        send_telegram_alert(msg)
        sys.exit(3)

    history = load_journal_history(args.history)
    ctx = build_context(
        date_str, momo, kospi_rows, kosdaq_rows, fx_1530,
        force_friday=args.force_friday, history=history,
    )

    staging_dir = os.path.join(args.out, "_staging_" + ymd)
    os.makedirs(staging_dir, exist_ok=True)

    chart_specs = [
        ("01_today_verdict.png", render_chart_01_verdict),
        ("02_plan_vs_result.png", render_chart_02_plan_vs_result),
        ("03_lifecycle.png", render_chart_03_lifecycle),
        ("04_waiting_map.png", render_chart_04_waiting_map),
        ("05_defense_and_breadth.png", render_chart_05_defense_and_breadth),
    ]
    if ctx["is_friday"]:
        chart_specs.append(("06_weekly_review.png", render_chart_06_weekly_review))

    for fname, renderer in chart_specs:
        renderer(ctx, os.path.join(staging_dir, fname))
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

    # 검증 통과한 날의 계획만 journal_history.json에 누적 저장
    history.append(make_history_record(ctx))
    save_journal_history(args.history, history)

    print(f"[OK] {date_str} 규칙 일지 생성·검증 완료 ({report['passed_checks']}/{report['total_checks']} PASSED, 장표 {len(chart_specs)}장) -> {final_dir}")


if __name__ == "__main__":
    main()
