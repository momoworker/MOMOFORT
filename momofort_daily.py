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
import hashlib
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


# ---------- 모모포트 고유 지표 산출 (단일 상태 객체 · v6 정확성 보장) ----------
STAMP_FORBIDDEN_TEXTS = (
    "좁은 장 · 분할만", "좁은 장 · 추격 금지", "과열 경계 · 추격 금지",
    "확산 · 분할만", "확산 · 추격 금지", "기준점 기록", "생애주기",
    "기다림의 지도", "주간 복기", "빗나감 기록",
)


def classify_population(stock: dict) -> str:
    """고정 모집단 분류:
    - 초입: stage=='onset' AND 주봉 정배열 1~6주 AND 완전정배열(등급 B)
    - 진행: stage=='progress' OR 정배열 7주 이상 OR 단기정배열 확산(W / 확산)
    """
    raw_stage = str(stock.get("stage") or "")
    grade = str(stock.get("rightBadge") or "")
    aw = int(_num(stock.get("alignWeeks"), 0) or 0)
    if raw_stage == "onset" and 1 <= aw <= 6 and grade == "B":
        return "초입"
    return "진행"


def compute_stop_state(cur: float, raw_stop: float) -> dict:
    """방어선 거리 및 상태 단일 계산 (내부 소수 2자리, +0.0% 이탈 및 -0.0% 원천 금지)."""
    if cur <= 0 or raw_stop <= 0:
        return {
            "stop": 0.0,
            "stop_dist_exact": None,
            "stop_dist": None,
            "stop_status": "none",
            "stop_status_label": "",
            "stop_dist_display": "",
        }
    dist_exact = round((cur - raw_stop) / cur * 100.0, 2)
    if cur < raw_stop:
        # 반드시 음수 표기 (-0.0% 금지)
        disp_val = dist_exact if dist_exact <= -0.05 else -0.1
        return {
            "stop": float(raw_stop),
            "stop_dist_exact": dist_exact,
            "stop_dist": round(disp_val, 1),
            "stop_status": "breach",
            "stop_status_label": "이탈",
            "stop_dist_display": f"{disp_val:.1f}%",
        }
    if abs(dist_exact) < 0.05:
        return {
            "stop": float(raw_stop),
            "stop_dist_exact": dist_exact,
            "stop_dist": 0.0,
            "stop_status": "border",
            "stop_status_label": "경계",
            "stop_dist_display": "0.0%",
        }
    if dist_exact <= 5.0:
        return {
            "stop": float(raw_stop),
            "stop_dist_exact": dist_exact,
            "stop_dist": round(dist_exact, 1),
            "stop_status": "near",
            "stop_status_label": "근접",
            "stop_dist_display": f"+{dist_exact:.1f}%",
        }
    return {
        "stop": float(raw_stop),
        "stop_dist_exact": dist_exact,
        "stop_dist": round(dist_exact, 1),
        "stop_status": "safe",
        "stop_status_label": "여유",
        "stop_dist_display": f"+{dist_exact:.1f}%",
    }


def compute_onset_buy_plan(stock: dict) -> dict:
    """실제 가격·4주선·방어선(11% 리스크 상한) 기반 매수밴드 및 눌림 거리 산출.
    - 방어선 하회(cur < stop) 종목은 'below(방어선 하회)'로 분리 (눌림 대기로 오분류 금지).
    - 이격과대(stop_gap > 14% 등) 종목은 종목별 실제 방어선(stop/0.89)과 ma4 기준으로 눌림 밴드를 계산해
      인위적 일괄 클램핑(-5.2% 반복)을 제거한다.
    """
    cur = _num(stock.get("lastClose") or stock.get("price"), 0.0) or 0.0
    raw_stop = _num(stock.get("trailingStopPrice"), 0.0) or 0.0
    stop_info = compute_stop_state(cur, raw_stop)
    stop = round_krx_tick(raw_stop if 0 < raw_stop < cur else cur * 0.92) if cur > 0 else 0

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
    over_pivot = base_pivot > 0 and cur > base_pivot * 1.06

    if stop_info["stop_status"] == "breach":
        band_low = round_krx_tick(raw_stop)
        band_high = round_krx_tick(max(raw_stop * 1.025, ma4))
        position = "below"
        pos_label = "방어선 하회"
        pull_pct = None
    elif stop_info["stop_status"] == "border":
        band_low = round_krx_tick(raw_stop)
        band_high = round_krx_tick(max(raw_stop * 1.025, ma4, cur * 1.025))
        position = "in"
        pos_label = "밴드 안 · 방어선 경계"
        pull_pct = 0.0
    elif stop_gap > 14.0 or ma4_gap > 12.0 or over_pivot:
        # 종목별 실제 ATR 방어선(11% 리스크 상한 = stop / 0.89)과 4주선 기준 눌림 상단 산출
        risk_cap_high = (raw_stop / 0.89) if raw_stop > 0 else (cur * 0.94)
        safe_floor = raw_stop * 1.02 if raw_stop > 0 else cur * 0.90
        raw_high = min(cur * 0.975, risk_cap_high)
        if ma4 > 0 and ma4 < raw_high:
            raw_high = min(raw_high, ma4 * 1.02)
        raw_high = max(safe_floor * 1.02, raw_high)
        band_high = round_krx_tick(min(cur * 0.975, raw_high))
        band_low = round_krx_tick(max(safe_floor, min(ma4, band_high * 0.96)))
        if band_low >= band_high:
            band_low = round_krx_tick(max(raw_stop * 1.01, band_high * 0.97))
        position = "above"
        pos_label = "이격과대 · 눌림 대기"
        pull_pct = round((band_high - cur) / cur * 100.0, 2) if cur > 0 else 0.0
    else:
        clamped_ma4 = max(cur * 0.955, min(cur * 0.985, ma4))
        band_low = round_krx_tick(min(cur, max(clamped_ma4, stop * 1.015)))
        band_high = round_krx_tick(max(band_low * 1.025, cur * 1.025))
        if cur < band_low:
            position = "below"
            pos_label = "밴드 아래"
            pull_pct = None
        elif cur > band_high:
            position = "above"
            pos_label = "밴드 위 · 눌림 대기"
            pull_pct = round((band_high - cur) / cur * 100.0, 2) if cur > 0 else 0.0
        else:
            position = "in"
            pos_label = "밴드 안"
            pull_pct = 0.0

    pop = classify_population(stock)
    return {
        "ticker": str(stock.get("ticker", "")),
        "name": str(stock.get("name", "")),
        "raw_stage": str(stock.get("stage") or ""),
        "population": pop,
        "grade": str(stock.get("rightBadge") or ""),
        "cur": cur,
        "band_low": band_low,
        "band_high": band_high,
        "position": position,      # "in" | "above" | "below"
        "pos_label": pos_label,
        "pull_pct": pull_pct,      # above일 때 음수(밴드 상단까지 하락폭%)
        "stop": stop_info["stop"],
        "stop_dist_exact": stop_info["stop_dist_exact"],
        "stop_dist": stop_info["stop_dist"],
        "stop_status": stop_info["stop_status"],
        "stop_status_label": stop_info["stop_status_label"],
        "stop_dist_display": stop_info["stop_dist_display"],
        "rs": int(_num(stock.get("rsPercentile"), 0) or 0),
        "score27": str(stock.get("totalScore27") or stock.get("score") or ""),
        "align_weeks": int(_num(stock.get("alignWeeks"), 0) or 0),
        "is_entered": False,
        "entry_breach_reason": "",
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
        parts.append("신고가 정체")
    if not parts:
        cleaned = re.sub(r"[^가-힣A-Za-z0-9 %·/+-]", "", raw).strip()
        return cleaned[:24] if cleaned else "규칙 이탈"
    return " · ".join(parts[:2])


def summarize_signal_verify(momo: dict) -> dict:
    """SIGNAL_VERIFY를 실측(liveEvents)과 소급 참고(retroEvents)로 엄격 분리."""
    sv = momo.get("SIGNAL_VERIFY") or {}
    live_ev = sv.get("liveEvents") or []
    retro_ev = sv.get("retroEvents") or []

    def _agg(events: list[dict]) -> dict:
        d5 = [_num(e.get("retD5")) for e in events if _num(e.get("retD5")) is not None]
        d20 = [_num(e.get("retD20")) for e in events if _num(e.get("retD20")) is not None]
        cur = [_num(e.get("retCurrent")) for e in events if _num(e.get("retCurrent")) is not None]
        return {
            "n": len(events),
            "n_d5": len(d5),
            "n_d20": len(d20),
            "med_d5": round(statistics.median(d5), 2) if d5 else None,
            "med_d20": round(statistics.median(d20), 2) if d20 else None,
            "win_d20": round(sum(1 for x in d20 if x > 0) / len(d20) * 100.0, 1) if d20 else None,
            "med_cur": round(statistics.median(cur), 2) if cur else None,
        }

    recent_live = []
    for e in sorted(live_ev, key=lambda x: str(x.get("signalDate", "")), reverse=True)[:5]:
        recent_live.append({
            "date": str(e.get("signalDate", "")),
            "name": str(e.get("name", "")),
            "ticker": str(e.get("ticker", "")),
            "elapsed": int(_num(e.get("elapsedDays"), 0) or 0),
            "ret_cur": _num(e.get("retCurrent")),
            "ret_d5": _num(e.get("retD5")),
        })
    return {
        "live": _agg(live_ev),
        "retro": _agg(retro_ev),
        "total_n": len(live_ev) + len(retro_ev),
        "recent_live": recent_live,
    }


def extract_entered_enriched(momo: dict) -> list[dict]:
    """ONSET_TRANSITIONS.entered를 STOCKS_DATA와 결합."""
    ot = momo.get("ONSET_TRANSITIONS") or {}
    stocks = {str(s.get("ticker", "")): s for s in (momo.get("STOCKS_DATA") or [])}
    out = []
    for item in (ot.get("entered") or []):
        tk = str(item.get("ticker", ""))
        st = stocks.get(tk, {})
        s27 = str(st.get("totalScore27") or "")
        if not s27:
            m = re.search(r"점수\s*([\d.]+/27)", str(item.get("reason", "")))
            s27 = m.group(1) if m else f"{_num(item.get('score'), 0):.1f}/12"
        aw = int(_num(st.get("alignWeeks"), 0) or 0)
        if aw <= 0:
            m = re.search(r"정배열\s*(\d+)주", str(item.get("reason", "")))
            aw = int(m.group(1)) if m else 1
        pop = classify_population(st) if st else ("초입" if aw <= 6 else "진행")
        out.append({
            "ticker": tk,
            "name": str(item.get("name") or st.get("name") or ""),
            "rs": int(_num(item.get("rsPercentile") or st.get("rsPercentile"), 0) or 0),
            "score27": s27,
            "align_weeks": aw,
            "grade": str(item.get("rightBadge") or st.get("rightBadge") or "B"),
            "population": pop,
            "entry_breach_reason": "",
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


def build_unified_stock_states(momo: dict) -> dict:
    """모든 장표가 참조하는 단일 종목 상태 객체 생성 (모집단·매수밴드·방어선 1회 계산)."""
    stocks = momo.get("STOCKS_DATA") or []
    entered_raw = extract_entered_enriched(momo)
    entered_tickers = {e["ticker"] for e in entered_raw}

    states = []
    state_by_tk = {}
    for s in stocks:
        if s.get("stage") not in ("onset", "progress"):
            continue
        st = compute_onset_buy_plan(s)
        tk = st["ticker"]
        if tk in entered_tickers:
            st["is_entered"] = True
            if st["stop_status"] == "breach":
                st["entry_breach_reason"] = "재편입 당일 주봉 ATR 하회"
        states.append(st)
        state_by_tk[tk] = st

    # entered 리스트에 단일 상태 정보 동기화
    entered = []
    for e in entered_raw:
        st = state_by_tk.get(e["ticker"])
        if st:
            e["population"] = st["population"]
            e["align_weeks"] = st["align_weeks"]
            e["stop_status"] = st["stop_status"]
            e["stop_dist"] = st["stop_dist"]
            e["stop_dist_display"] = st["stop_dist_display"]
            e["entry_breach_reason"] = st["entry_breach_reason"]
        entered.append(e)

    onset_states = [s for s in states if s["population"] == "초입"]
    progress_states = [s for s in states if s["population"] == "진행"]
    staying_states = sorted(
        [s for s in states if not s["is_entered"]],
        key=lambda x: (-x["rs"], -x["align_weeks"]),
    )
    candidate_stops = sorted(
        [s for s in states if s["stop"] > 0 and s["stop_dist_exact"] is not None],
        key=lambda x: x["stop_dist_exact"],
    )

    return {
        "all_states": states,
        "onset_states": onset_states,
        "progress_states": progress_states,
        "entered": entered,
        "staying": staying_states,
        "buy_plans": onset_states,          # 매수밴드는 고정 모집단 '초입'
        "candidate_stops": candidate_stops,  # 방어선은 고정 모집단 '초입+진행'
    }


# ---------- 이탈 한 단어 분류 + 일지 기록 저장/대조 ----------
def classify_exit_one_word(item: dict) -> str:
    """이탈 사유를 한 단어로 압축."""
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
    """주봉 정배열 비율의 순환 위치 (시장 폭 장표 1곳에서만 사용)."""
    prev_val = None
    if len(series) >= 6:
        prev_val = _num(series[-6].get("alignedPct"))
    if br >= 45.0:
        return "과열", f"과열 구간 ({br:.1f}% >= 45%)"
    if br >= 15.0:
        if prev_val is not None and br >= prev_val + 2.0:
            return "넓어지는 중", f"확산 진행 ({prev_val:.1f}% -> {br:.1f}%)"
        return "확산", f"확산 구간 ({br:.1f}% >= 15%)"
    if prev_val is not None and br >= prev_val + 2.5:
        return "바닥 반등", f"기준 하회 반등 ({prev_val:.1f}% -> {br:.1f}%)"
    return "좁은 장", f"좁은 장 ({br:.1f}% < 기준 15%)"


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


def compute_plan_sha256(date_str: str, do_list: list[str], dont_list: list[str]) -> str:
    payload = json.dumps(
        {"date": date_str, "do_list": do_list, "dont_list": dont_list},
        ensure_ascii=False,
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def build_daily_plan(ctx: dict) -> dict:
    """1장 '오늘의 계획' — 짧은 조건+행동 문장만 작성 (해설·형용사·정배열% 반복 금지)."""
    n_onset = ctx["onset_count"]
    n_in = len(ctx["entered"])
    n_band = ctx["in_band_count"]
    n_wait = ctx["waiting_count"]
    breached_n = sum(1 for s in ctx["candidate_stops"] if s["stop_status"] == "breach")
    border_n = sum(1 for s in ctx["candidate_stops"] if s["stop_status"] == "border")
    near_n = sum(1 for s in ctx["candidate_stops"] if s["stop_status"] == "near")
    alert_parts = []
    if breached_n:
        alert_parts.append(f"이탈 {breached_n}")
    if border_n:
        alert_parts.append(f"경계 {border_n}")
    if near_n:
        alert_parts.append(f"근접 {near_n}")

    do_list = [
        (
            f"밴드 안 {n_band}종목만 분할 접근"
            if n_band > 0
            else "밴드 안 진입 종목 출현까지 대기"
        ),
        (
            f"신규 초입 {n_in}종목 정배열·방어선 확인"
            if n_in > 0
            else f"초입 {n_onset}종목 정배열 유지 확인"
        ),
        (
            f"방어선 {'·'.join(alert_parts)}종목 재점검"
            if alert_parts
            else "방어선 5% 이내 진입 시 재점검"
        ),
    ]

    dont_list = [
        (
            f"밴드 밖(눌림 대기 {n_wait}종목) 추격 매수 금지"
            if n_wait > 0
            else "매수밴드 상단 돌파 추격 매수 금지"
        ),
        "레버리지·공격적 확대 금지",
        "방어선 이탈 시 자동 매도 금지",
    ]

    plan_sha256 = compute_plan_sha256(ctx["date_str"], do_list, dont_list)
    return {
        "do_list": do_list,
        "dont_list": dont_list,
        "item_count": len(do_list) + len(dont_list),
        "plan_sha256": plan_sha256,
    }


def compare_with_yesterday(ctx: dict, history: list[dict]) -> dict:
    """어제 저장된 1장 계획의 모든 항목(전수)을 원문 그대로 불러와 오늘 결과와 대조."""
    prev_candidates = [h for h in history if h.get("date", "") < ctx["date_str"]]
    if not prev_candidates:
        return {
            "has_prev": False,
            "prev_date": None,
            "prev_item_count": 0,
            "prev_sha256": None,
            "rows": [],
            "pass_rate_pct": None,
        }

    prev = sorted(prev_candidates, key=lambda x: x["date"])[-1]
    prev_do = list(prev.get("do_list") or [])
    prev_dont = list(prev.get("dont_list") or [])

    n_band = ctx["in_band_count"]
    prev_band = int(prev.get("in_band_count", 0))
    n_in = len(ctx["entered"])
    n_out = len(ctx["exited"])
    n_wait = ctx["waiting_count"]
    breached_n = sum(1 for s in ctx["candidate_stops"] if s["stop_status"] == "breach")
    border_n = sum(1 for s in ctx["candidate_stops"] if s["stop_status"] == "border")
    near_n = sum(1 for s in ctx["candidate_stops"] if s["stop_status"] == "near")

    rows = []
    for idx, txt in enumerate(prev_do):
        if idx == 0:
            if prev_band > 0 and n_band > 0:
                st, res = "유지", f"밴드 안 {n_band}종목 유지"
            elif prev_band > 0 and n_band == 0:
                st, res = "빗나감", "밴드 안 0종목으로 축소"
            elif prev_band == 0 and n_band > 0:
                st, res = "전환", f"밴드 안 {n_band}종목 출현"
            else:
                st, res = "유지", "밴드 안 0종목 유지"
        elif idx == 1:
            st, res = "점검", f"신규 {n_in} · 이탈 {n_out} 반영"
        else:
            if breached_n > 0 or border_n > 0:
                st, res = "점검", f"이탈 {breached_n} · 경계 {border_n} · 근접 {near_n}"
            elif near_n > 0:
                st, res = "유지", f"5% 이내 근접 {near_n}종목"
            else:
                st, res = "이행", "전체 방어선 5% 밖 여유"
        rows.append({"kind": "할 것", "plan": txt, "status": st, "result": res})

    for idx, txt in enumerate(prev_dont):
        if idx == 0:
            st, res = "이행", f"눌림 대기 {n_wait}종목 분리 유지"
        elif idx == 1:
            st, res = "유지", "확대 금지 규칙 유지"
        else:
            st, res = ("점검", f"이탈 {breached_n}건 재점검 대상") if breached_n > 0 else ("유지", "방어선 이탈 0건")
        rows.append({"kind": "안 할 것", "plan": txt, "status": st, "result": res})

    ok_cnt = sum(1 for r in rows if r["status"] in ("이행", "유지"))
    rate = round(ok_cnt / len(rows) * 100.0, 1) if rows else None

    return {
        "has_prev": True,
        "prev_date": prev["date"],
        "prev_item_count": len(prev_do) + len(prev_dont),
        "prev_sha256": prev.get("plan_sha256"),
        "rows": rows,
        "pass_rate_pct": rate,
    }


# ---------- 공통 종이/도면 장표 프레임 (도장·배지 완전 제거 · 번호 없음 · 데이 모드) ----------
def _new_canvas():
    fig = plt.figure(figsize=(16, 10), dpi=100, facecolor=C_BG)
    ax = fig.add_axes([0, 0, 1, 1], facecolor=C_BG)
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")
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


def _draw_brand_icon(ax, x=0.032, y=0.922, size=0.040):
    """MOMOFORT 대표 벡터 아이콘."""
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


def _draw_header(ax, title: str, date_str: str, section_tag: str = "규칙 일지", sub_line: str = ""):
    """공통 헤더 — 우상단 도장/배지 완전 제거, 날짜+기준 시각만 표기, 제목=사실 라벨."""
    _draw_brand_icon(ax, x=0.032, y=0.922, size=0.040)
    ax.text(
        0.068, 0.942, f"MOMOFORT  ·  {section_tag}",
        fontsize=19, fontweight="bold", color=C_TXT, va="center", ha="left", zorder=5,
    )
    ax.text(
        0.968, 0.942, f"{date_str}  ·  KRX 15:30 종가",
        fontsize=18, fontweight="bold", color=C_SUB, va="center", ha="right", zorder=5,
    )
    ax.plot([0.032, 0.968], [0.905, 0.905], color=C_RULE, lw=1.6, zorder=4)

    # 사실 라벨 제목 (44px+) — 우측 도장 없음
    ax.text(
        0.032, 0.854, title,
        fontsize=FS_TITLE, fontweight="bold", color=C_TXT, va="center", ha="left", zorder=5,
    )
    if sub_line:
        ax.text(
            0.968, 0.852, sub_line,
            fontsize=FS_SMALL, fontweight="bold", color=C_SUB, va="center", ha="right", zorder=5,
        )
    ax.plot([0.032, 0.968], [0.805, 0.805], color=C_BORDER, lw=1.3, zorder=4)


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


def _save_fig(fig, path: str, ctx: dict | None = None, chart_key: str = ""):
    texts = _collect_fig_texts(fig)
    if ctx is not None:
        ctx.setdefault("chart_texts", []).extend(texts)
        if chart_key:
            ctx.setdefault("chart_texts_by_key", {})[chart_key] = texts
    fig.savefig(path, dpi=100, facecolor=C_BG)
    plt.close(fig)


# ---------- 장표 1: 오늘의 계획 (사실 라벨 · 짧은 조건+행동 · 정배열% 미반복) ----------
def render_chart_01_verdict(ctx: dict, out_path: str):
    fig, ax = _new_canvas()
    plan = ctx["plan"]

    _draw_header(
        ax,
        title="오늘의 계획",
        date_str=ctx["date_str"],
        section_tag="규칙 일지",
        sub_line=f"초입 {ctx['onset_count']} · 진행 {ctx['progress_count']} (합계 {ctx['total_candidates']})",
    )

    # 좌측 카드: 내일 할 것
    _card(ax, 0.032, 0.215, 0.454, 0.560, fc=C_CARD, ec=C_BORDER, lw=1.5)
    ax.add_patch(Rectangle((0.032, 0.765), 0.454, 0.010, facecolor=C_RULE, edgecolor="none", zorder=4))
    ax.text(0.056, 0.725, "내일 할 것", fontsize=FS_HEAD, fontweight="bold", color=C_TXT, va="center", zorder=5)
    ax.plot([0.052, 0.466], [0.688, 0.688], color=C_BORDER, lw=1.1, zorder=4)

    for i, item in enumerate(plan["do_list"]):
        ry = 0.600 - i * 0.145
        ax.text(0.056, ry, f"0{i + 1}", fontsize=FS_HEAD, fontweight="bold", color=C_SUB, va="center", zorder=5)
        ax.text(0.114, ry, item, fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
        if i < len(plan["do_list"]) - 1:
            ax.plot([0.052, 0.466], [ry - 0.072, ry - 0.072], color=C_GRID, lw=1.0, zorder=3)

    # 우측 카드: 내일 안 할 것
    _card(ax, 0.514, 0.215, 0.454, 0.560, fc=C_CARD, ec=C_ACCENT, lw=1.7)
    ax.add_patch(Rectangle((0.514, 0.765), 0.454, 0.010, facecolor=C_ACCENT, edgecolor="none", zorder=4))
    ax.text(0.538, 0.725, "내일 안 할 것", fontsize=FS_HEAD, fontweight="bold", color=C_ACCENT, va="center", zorder=5)
    ax.plot([0.534, 0.948], [0.688, 0.688], color=C_BORDER, lw=1.1, zorder=4)

    for i, item in enumerate(plan["dont_list"]):
        ry = 0.600 - i * 0.145
        ax.text(0.538, ry, "금지", fontsize=FS_SMALL, fontweight="bold", color=C_ACCENT, va="center", zorder=5)
        ax.text(0.598, ry, item, fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
        if i < len(plan["dont_list"]) - 1:
            ax.plot([0.534, 0.948], [ry - 0.072, ry - 0.072], color=C_GRID, lw=1.0, zorder=3)

    # 하단 핵심 숫자 바 (모집단 합계 일치 · 정배열%는 5장에서만 표기)
    _card(ax, 0.032, 0.112, 0.936, 0.082, fc=C_CARD, ec=C_BORDER, lw=1.3)
    core_line = (
        f"초입 {ctx['onset_count']} (밴드 안 {ctx['in_band_count']} · 눌림 대기 {ctx['waiting_count']} · 방어선 하회 {ctx['below_count']})    |    "
        f"진행 {ctx['progress_count']}    |    신규 {len(ctx['entered'])} · 이탈 {len(ctx['exited'])}"
    )
    ax.text(0.500, 0.153, core_line, fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", ha="center", zorder=5)

    kp, kq = ctx["kospi"], ctx["kosdaq"]
    fx = ctx.get("fx_1530")
    fx_txt = (
        f"  ·  원/달러 {fx['last']:,.1f}원 ({fx['diff_won']:+.1f}원, 15:30 종가)"
        if (fx and fx.get("available"))
        else ""
    )
    _draw_footer(ax, f"코스피 {kp['last']:,.2f} ({kp['chg']:+.2f}%)  ·  코스닥 {kq['last']:,.2f} ({kq['chg']:+.2f}%){fx_txt}")
    _save_fig(fig, out_path, ctx, chart_key="01")


# ---------- 장표 2: 계획 대조 (전수 원문 복사 · 누락 금지) ----------
def render_chart_02_plan_vs_result(ctx: dict, out_path: str):
    fig, ax = _new_canvas()
    cmp_data = ctx["plan_compare"]
    plan = ctx["plan"]

    if not cmp_data["has_prev"]:
        _draw_header(
            ax,
            title="계획 대조 · 첫 기록",
            date_str=ctx["date_str"],
            section_tag="어제 계획 · 오늘 결과",
            sub_line=f"저장 항목 {plan['item_count']}건 원문",
        )

        _card(ax, 0.032, 0.115, 0.936, 0.665, fc=C_CARD, ec=C_BORDER, lw=1.5)
        ax.text(0.056, 0.742, "오늘 저장된 계획 원문 전체 (전일 기록 없음)", fontsize=FS_HEAD, fontweight="bold", color=C_TXT, va="center", zorder=5)
        ax.plot([0.052, 0.948], [0.706, 0.706], color=C_BORDER, lw=1.2, zorder=4)

        all_items = [("할 것", t) for t in plan["do_list"]] + [("안 할 것", t) for t in plan["dont_list"]]
        for i, (tag, txt) in enumerate(all_items):
            ry = 0.648 - i * 0.092
            col = C_ACCENT if tag == "안 할 것" else C_TXT
            ax.text(0.058, ry, tag, fontsize=FS_BODY, fontweight="bold", color=col, va="center", zorder=5)
            ax.text(0.185, ry, txt, fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
            if i < len(all_items) - 1:
                ax.plot([0.052, 0.948], [ry - 0.046, ry - 0.046], color=C_GRID, lw=1.0, zorder=3)

        _draw_footer(ax, f"journal_history.json 저장 완료 ({plan['item_count']}건 · SHA-256 {plan['plan_sha256'][:12]}) · 내일부터 원문 대조")
        _save_fig(fig, out_path, ctx, chart_key="02")
        return

    rows = cmp_data["rows"]
    _draw_header(
        ax,
        title=f"{cmp_data['prev_date']} 계획 대조",
        date_str=ctx["date_str"],
        section_tag="어제 계획 · 오늘 결과",
        sub_line=f"대조 {len(rows)}건 · 이행·유지 {cmp_data['pass_rate_pct']:.0f}%",
    )

    _card(ax, 0.032, 0.115, 0.936, 0.665, fc=C_CARD, ec=C_BORDER, lw=1.5)
    ax.text(0.056, 0.742, f"{cmp_data['prev_date']} 저장 원문 전체 ({len(rows)}건)", fontsize=FS_HEAD, fontweight="bold", color=C_TXT, va="center", zorder=5)
    ax.plot([0.052, 0.948], [0.706, 0.706], color=C_BORDER, lw=1.2, zorder=4)

    n_rows = len(rows)
    step = min(0.095, 0.56 / max(n_rows, 1))
    top_y = 0.652
    for i, r in enumerate(rows):
        ry = top_y - i * step
        tag_col = C_ACCENT if r["kind"] == "안 할 것" else C_TXT
        st_col = C_ACCENT if r["status"] in ("빗나감", "점검") else C_TXT
        ax.text(0.056, ry, r["kind"], fontsize=FS_SMALL, fontweight="bold", color=tag_col, va="center", zorder=5)
        ax.text(0.155, ry, r["plan"], fontsize=FS_SMALL, fontweight="bold", color=C_TXT, va="center", zorder=5)
        ax.text(0.840, ry, r["result"], fontsize=FS_SMALL, color=C_SUB, va="center", ha="right", zorder=5)
        ax.text(0.946, ry, r["status"], fontsize=FS_BODY, fontweight="bold", color=st_col, va="center", ha="right", zorder=5)
        if i < n_rows - 1:
            ax.plot([0.052, 0.948], [ry - step / 2.0, ry - step / 2.0], color=C_GRID, lw=0.9, zorder=3)

    _draw_footer(ax, "전일 저장된 계획 원문 전수 대조 · 빗나간 항목도 수정 없이 누적 기록")
    _save_fig(fig, out_path, ctx, chart_key="02")


# ---------- 장표 3: 초입·진행 진입·이탈 (모집단 소계=총계 · 7주+는 진행 표기) ----------
def render_chart_03_lifecycle(ctx: dict, out_path: str):
    fig, ax = _new_canvas()
    entered = ctx["entered"]
    exited = ctx["exited"]
    staying = ctx["staying"]
    n_in, n_stay, n_out = len(entered), len(staying), len(exited)
    n_total = ctx["total_candidates"]

    _draw_header(
        ax,
        title="초입·진행 진입·이탈",
        date_str=ctx["date_str"],
        section_tag="종목 변화",
        sub_line=f"모집단: 초입 {ctx['onset_count']} + 진행 {ctx['progress_count']} = {n_total}종목",
    )

    cols = [
        (0.032, 0.320, f"신규 진입 ({n_in})", C_ACCENT),
        (0.368, 0.324, f"유지 ({n_stay})", C_TXT),
        (0.708, 0.260, f"이탈 ({n_out})", C_SUB),
    ]
    for cx, cw, label, col in cols:
        _card(ax, cx, 0.115, cw, 0.665, fc=C_CARD, ec=C_BORDER, lw=1.4)
        ax.text(cx + 0.018, 0.742, label, fontsize=FS_HEAD, fontweight="bold", color=col, va="center", zorder=5)
        ax.plot([cx + 0.014, cx + cw - 0.014], [0.705, 0.705], color=C_BORDER, lw=1.2, zorder=4)

    # 1열: 신규 진입
    if not entered:
        ax.text(0.192, 0.420, "신규 진입 없음", fontsize=FS_HEAD, fontweight="bold", color=C_SUB, va="center", ha="center", zorder=5)
    else:
        for i, it in enumerate(entered[:6]):
            ry = 0.648 - i * 0.086
            ax.text(0.050, ry, it["name"][:8], fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
            right_txt = f"{it['population']} {it['align_weeks']}주차 · RS {it['rs']}"
            if it.get("entry_breach_reason"):
                right_txt = f"{it['population']} {it['align_weeks']}주 · ATR하회"
            ax.text(0.336, ry, right_txt, fontsize=FS_SMALL, color=C_ACCENT, va="center", ha="right", zorder=5)
            if i < min(len(entered), 6) - 1:
                ax.plot([0.046, 0.338], [ry - 0.043, ry - 0.043], color=C_GRID, lw=0.9, zorder=3)
        if n_in > 6:
            ax.text(0.050, 0.140, f"외 {n_in - 6}종목", fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)

    # 2열: 유지 (초입 1~6주 B vs 진행 7주+/확산 정확 표기)
    if not staying:
        ax.text(0.530, 0.420, "유지 종목 없음", fontsize=FS_HEAD, fontweight="bold", color=C_SUB, va="center", ha="center", zorder=5)
    else:
        for i, it in enumerate(staying[:6]):
            ry = 0.648 - i * 0.086
            ax.text(0.386, ry, it["name"][:8], fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
            ax.text(0.676, ry, f"{it['population']} {it['align_weeks']}주차 · RS {it['rs']}", fontsize=FS_SMALL, color=C_SUB, va="center", ha="right", zorder=5)
            if i < min(len(staying), 6) - 1:
                ax.plot([0.382, 0.678], [ry - 0.043, ry - 0.043], color=C_GRID, lw=0.9, zorder=3)
        if n_stay > 6:
            ax.text(0.386, 0.140, f"외 {n_stay - 6}종목 (RS 순)", fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)

    # 3열: 이탈 (한 단어 사유)
    if not exited:
        ax.text(0.838, 0.420, "이탈 없음", fontsize=FS_HEAD, fontweight="bold", color=C_SUB, va="center", ha="center", zorder=5)
    else:
        for i, it in enumerate(exited[:6]):
            ry = 0.648 - i * 0.088
            ax.text(0.726, ry + 0.012, it["name"][:8], fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
            ax.text(0.952, ry + 0.012, it["reason_word"], fontsize=FS_BODY, fontweight="bold", color=C_ACCENT, va="center", ha="right", zorder=5)
            ax.text(0.726, ry - 0.026, it["change_text"], fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)
            if i < min(len(exited), 6) - 1:
                ax.plot([0.722, 0.954], [ry - 0.046, ry - 0.046], color=C_GRID, lw=0.9, zorder=3)
        if n_out > 6:
            ax.text(0.726, 0.140, f"외 {n_out - 6}종목", fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)

    _draw_footer(
        ax,
        f"합계 검증: 신규 {n_in} + 유지 {n_stay} = {n_total} (초입 {ctx['onset_count']} + 진행 {ctx['progress_count']}) · 초입=정배열 1~6주 B, 진행=7주+ 또는 확산",
    )
    _save_fig(fig, out_path, ctx, chart_key="03")


# ---------- 장표 4: 매수밴드 위치 (밴드 안 전체 종목명 + 현재가 + 밴드가격대 + 실제 눌림%) ----------
def render_chart_04_waiting_map(ctx: dict, out_path: str):
    fig, ax = _new_canvas()
    plans = ctx["buy_plans"]  # 모집단: 초입
    in_band = sorted([p for p in plans if p["position"] == "in"], key=lambda x: -x["rs"])
    waiting = sorted([p for p in plans if p["position"] == "above"], key=lambda x: (-(x["pull_pct"] or -999.0), -x["rs"]))
    below = [p for p in plans if p["position"] == "below"]

    _draw_header(
        ax,
        title="매수밴드 위치",
        date_str=ctx["date_str"],
        section_tag="매수밴드",
        sub_line=f"모집단: 초입 {len(plans)}종목 (밴드 안 {len(in_band)} · 눌림 대기 {len(waiting)} · 하회 {len(below)})",
    )

    # 좌측 카드: 밴드 안 — 전체 종목명 + 현재가 + 밴드 가격대 (누락 금지)
    _card(ax, 0.032, 0.115, 0.456, 0.665, fc=C_CARD, ec=C_ACCENT, lw=1.6)
    ax.text(0.052, 0.742, f"밴드 안 ({len(in_band)}종목 전체)", fontsize=FS_HEAD, fontweight="bold", color=C_ACCENT, va="center", zorder=5)
    ax.plot([0.048, 0.472], [0.705, 0.705], color=C_BORDER, lw=1.2, zorder=4)

    if not in_band:
        ax.text(0.260, 0.430, "밴드 안 종목 없음", fontsize=FS_HEAD, fontweight="bold", color=C_SUB, va="center", ha="center", zorder=5)
    else:
        n_in = len(in_band)
        step = min(0.105, 0.56 / max(n_in, 1))
        top_y = 0.648
        for i, p in enumerate(in_band):
            ry = top_y - i * step
            band_str = f"{p['band_low']:,}~{p['band_high']:,}"
            name_lbl = p["name"]
            if p["stop_status"] == "border":
                name_lbl = f"{p['name']}(경계)"
            ax.text(0.052, ry + 0.014, name_lbl, fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
            ax.text(0.468, ry + 0.014, f"{p['cur']:,.0f}원", fontsize=FS_BODY, fontweight="bold", color=C_ACCENT, va="center", ha="right", zorder=5)
            ax.text(0.052, ry - 0.022, f"밴드 {band_str}원", fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)
            if i < n_in - 1:
                ax.plot([0.048, 0.472], [ry - step / 2.0, ry - step / 2.0], color=C_GRID, lw=0.9, zorder=3)

    # 우측 카드: 눌림 대기 — 현재가 · 밴드상단 · 실제 눌림%
    _card(ax, 0.512, 0.115, 0.456, 0.665, fc=C_CARD, ec=C_BORDER, lw=1.4)
    ax.text(0.532, 0.742, f"눌림 대기 ({len(waiting)}종목)", fontsize=FS_HEAD, fontweight="bold", color=C_TXT, va="center", zorder=5)
    ax.plot([0.528, 0.952], [0.705, 0.705], color=C_BORDER, lw=1.2, zorder=4)

    if not waiting:
        ax.text(0.740, 0.430, "눌림 대기 종목 없음", fontsize=FS_HEAD, fontweight="bold", color=C_SUB, va="center", ha="center", zorder=5)
    else:
        show_w = waiting[:6]
        for i, p in enumerate(show_w):
            ry = 0.648 - i * 0.080
            pull_val = p["pull_pct"] if p["pull_pct"] is not None else 0.0
            ax.text(0.532, ry + 0.012, p["name"][:9], fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
            ax.text(0.948, ry + 0.012, f"{pull_val:+.1f}%", fontsize=FS_BODY, fontweight="bold", color=C_ACCENT, va="center", ha="right", zorder=5)
            ax.text(0.532, ry - 0.022, f"{p['cur']:,.0f}원 -> 상단 {p['band_high']:,}원", fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)
            if i < len(show_w) - 1:
                ax.plot([0.528, 0.952], [ry - 0.042, ry - 0.042], color=C_GRID, lw=0.9, zorder=3)
        extra_notes = []
        if len(waiting) > 6:
            extra_notes.append(f"외 {len(waiting) - 6}종목")
        if below:
            b_names = ", ".join(p["name"] for p in below)
            extra_notes.append(f"방어선 하회 {len(below)}: {b_names}")
        if extra_notes:
            ax.text(0.532, 0.140, "  ·  ".join(extra_notes), fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)

    _draw_footer(ax, "눌림% = (밴드상단 - 현재가) / 현재가 · 음수는 밴드 상단까지 필요한 하락폭 (방어선 11% 리스크 상한 기준)")
    _save_fig(fig, out_path, ctx, chart_key="04")


# ---------- 장표 5: 방어선 거리 + 시장 폭 (8.0% · 좁은 장 유일 표기 장표) ----------
def render_chart_05_defense_and_breadth(ctx: dict, out_path: str):
    fig, ax = _new_canvas()
    stops = ctx["candidate_stops"]
    br = ctx["breadth_total"]
    cycle_tag, cycle_line = classify_breadth_cycle(br, ctx["breadth_series"])

    _draw_header(
        ax,
        title="방어선 거리 · 시장 폭",
        date_str=ctx["date_str"],
        section_tag="방어선 · 정배열",
        sub_line=f"방어선 모집단: 초입 {ctx['onset_count']} + 진행 {ctx['progress_count']} = {len(stops)}종목",
    )

    # 좌측 카드: 종목명 · 현재가 · 방어선 · 거리% (+ 신규+이탈 시 사실 사유)
    _card(ax, 0.032, 0.115, 0.546, 0.665, fc=C_CARD, ec=C_BORDER, lw=1.4)
    ax.text(0.052, 0.742, "주봉 ATR 방어선 거리 (가까운 순)", fontsize=FS_HEAD, fontweight="bold", color=C_TXT, va="center", zorder=5)
    ax.plot([0.048, 0.562], [0.705, 0.705], color=C_BORDER, lw=1.2, zorder=4)

    show = stops[:6]
    remain = len(stops) - len(show)
    for i, s in enumerate(show):
        ry = 0.648 - i * 0.082
        st = s["stop_status"]
        col = C_ACCENT if st in ("breach", "border", "near") else C_TXT
        status_txt = f"{s['stop_dist_display']} {s['stop_status_label']}" if st != "safe" else s["stop_dist_display"]
        ax.text(0.052, ry + 0.013, s["name"][:9], fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
        ax.text(0.560, ry + 0.013, status_txt, fontsize=FS_BODY, fontweight="bold", color=col, va="center", ha="right", zorder=5)
        price_line = f"현재 {s['cur']:,.0f}원 · 방어선 {s['stop']:,.0f}원"
        if s.get("entry_breach_reason"):
            price_line = f"{price_line} ({s['entry_breach_reason']})"
        ax.text(0.052, ry - 0.023, price_line, fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)
        if i < len(show) - 1:
            ax.plot([0.048, 0.562], [ry - 0.044, ry - 0.044], color=C_GRID, lw=0.9, zorder=3)

    note_line = f"외 {remain}종목 여유 · 거리% = (현재가-방어선)/현재가 · 이탈=재점검" if remain > 0 else "거리% = (현재가-방어선)/현재가 · 이탈=재점검"
    ax.text(0.052, 0.140, note_line, fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)

    # 우측 카드: 시장 폭 — 주봉 정배열 비율 (전체 장표 중 유일한 표기 위치)
    _card(ax, 0.598, 0.115, 0.370, 0.665, fc=C_CARD, ec=C_BORDER, lw=1.4)
    ax.text(0.618, 0.742, "시장 폭 — 주봉 정배열", fontsize=FS_HEAD, fontweight="bold", color=C_TXT, va="center", zorder=5)
    ax.plot([0.612, 0.954], [0.705, 0.705], color=C_BORDER, lw=1.2, zorder=4)

    bseries = ctx["breadth_series"][-40:]
    if len(bseries) >= 2:
        inset = fig.add_axes([0.646, 0.305, 0.302, 0.355], facecolor=C_CARD)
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

    # 시장 폭 요약 박스 (순환 위치 1회만 표기)
    _card(ax, 0.616, 0.135, 0.334, 0.115, fc=C_CARD, ec=C_ACCENT, lw=1.3, radius=0.008)
    ax.text(0.632, 0.214, f"{cycle_tag} · 전체 {br:.1f}%", fontsize=FS_BODY, fontweight="bold", color=C_ACCENT, va="center", zorder=5)
    ax.text(
        0.632, 0.165,
        f"코스피 {ctx['breadth_kospi']:.1f}% · 코스닥 {ctx['breadth_kosdaq']:.1f}%",
        fontsize=FS_SMALL, color=C_TXT, va="center", zorder=5,
    )

    fx = ctx.get("fx_1530")
    fx_txt = (
        f"원/달러 {fx['last']:,.1f}원 ({fx['diff_won']:+.1f}원, {fx['chg_pct']:+.2f}%, 15:30 종가)"
        if (fx and fx.get("available"))
        else "원/달러 15:30 종가 미확보로 생략"
    )
    _draw_footer(ax, f"주봉 종가 확정 기준 · {fx_txt}")
    _save_fig(fig, out_path, ctx, chart_key="05")


# ---------- 장표 6 (금요일 전용): 주간 복기 ----------
def render_chart_06_weekly_review(ctx: dict, out_path: str):
    fig, ax = _new_canvas()
    sv = ctx["signal_verify"]
    live = sv["live"]
    retro = sv["retro"]
    wk = ctx["weekly_plan_stats"]

    _draw_header(
        ax,
        title="이번 주 복기",
        date_str=ctx["date_str"],
        section_tag="금요일 복기",
        sub_line=f"신호 {sv['total_n']}건 · 계획 기록 {wk['days']}일",
    )

    _card(ax, 0.032, 0.505, 0.454, 0.265, fc=C_CARD, ec=C_BORDER, lw=1.4)
    ax.text(0.056, 0.728, "주간 계획 대조", fontsize=FS_HEAD, fontweight="bold", color=C_TXT, va="center", zorder=5)
    if wk["checked"] > 0:
        ax.text(0.056, 0.640, f"이행·유지 {wk['rate']:.0f}% ({wk['ok']}/{wk['checked']})", fontsize=FS_HEAD, fontweight="bold", color=C_ACCENT, va="center", zorder=5)
        ax.text(0.056, 0.562, f"빗나감 {wk['missed']}건 포함 누적 기록", fontsize=FS_BODY, color=C_SUB, va="center", zorder=5)
    else:
        ax.text(0.056, 0.640, f"기록 {wk['days']}일 — 대조 표본 축적 중", fontsize=FS_BODY, fontweight="bold", color=C_ACCENT, va="center", zorder=5)
        ax.text(0.056, 0.562, "전일 저장 원문과 익일 자동 대조", fontsize=FS_BODY, color=C_SUB, va="center", zorder=5)

    _card(ax, 0.514, 0.505, 0.454, 0.265, fc=C_CARD, ec=C_BORDER, lw=1.4)
    ax.text(0.538, 0.728, f"신호 기록 (실측 {live['n']} · 소급 {retro['n']})", fontsize=FS_HEAD, fontweight="bold", color=C_TXT, va="center", zorder=5)
    r20 = f"{retro['med_d20']:+.2f}%" if retro["med_d20"] is not None else "—"
    if live["n_d5"] == 0:
        ax.text(0.538, 0.640, f"실측 D+5 완료 0건 (진행 {live['n']}건)", fontsize=FS_BODY, fontweight="bold", color=C_ACCENT, va="center", zorder=5)
    else:
        d5 = f"{live['med_d5']:+.2f}%" if live["med_d5"] is not None else "—"
        ax.text(0.538, 0.640, f"실측 D+5 중앙값 {d5} (n={live['n_d5']})", fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
    ax.text(0.538, 0.562, f"소급 D+20 중앙값 {r20} (음수 포함 · 실측 아님)", fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)

    _card(ax, 0.032, 0.115, 0.936, 0.365, fc=C_CARD, ec=C_BORDER, lw=1.4)
    ax.text(0.056, 0.442, "최근 실측 신호 5건 경과", fontsize=FS_HEAD, fontweight="bold", color=C_TXT, va="center", zorder=5)
    ax.plot([0.050, 0.950], [0.405, 0.405], color=C_BORDER, lw=1.2, zorder=4)

    for i, ev in enumerate(sv["recent_live"][:5]):
        ry = 0.358 - i * 0.054
        ax.text(0.056, ry, ev["date"][5:], fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)
        ax.text(0.175, ry, ev["name"][:10], fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
        ax.text(0.520, ry, f"D+{ev['elapsed']}", fontsize=FS_SMALL, color=C_SUB, va="center", ha="right", zorder=5)
        val = ev["ret_d5"] if ev["ret_d5"] is not None else ev["ret_cur"]
        tag = "D+5" if ev["ret_d5"] is not None else "진행중"
        vtxt = f"{val:+.2f}% ({tag})" if val is not None else "집계 전"
        ax.text(0.944, ry, vtxt, fontsize=FS_BODY, fontweight="bold", color=C_ACCENT if (val or 0) < 0 else C_TXT, va="center", ha="right", zorder=5)
        if i < min(len(sv["recent_live"]), 5) - 1:
            ax.plot([0.050, 0.950], [ry - 0.027, ry - 0.027], color=C_GRID, lw=0.8, zorder=3)

    _draw_footer(ax, "과거 기록은 규칙 점검용이며 수익을 보장하지 않음")
    _save_fig(fig, out_path, ctx, chart_key="06")


# ---------- 원고 생성 (사실 나열형 · 중복 최소화 · 판정 문구 최대 1회) ----------
def build_title_and_verdict(ctx: dict) -> tuple[str, str]:
    title = f"{ctx['date_str']} 모모포트 규칙 일지 — 초입 {ctx['onset_count']} · 진행 {ctx['progress_count']}"
    cycle_tag, _ = classify_breadth_cycle(ctx["breadth_total"], ctx["breadth_series"])
    return title, cycle_tag


def build_post_markdown(ctx: dict) -> tuple[str, str]:
    """간결한 사실 나열형 원고 (장표 숫자 반복 금지 · 중복 문구 제거 · 판정 문구 최대 1회)."""
    title = ctx["title"]
    plan = ctx["plan"]
    cmp_data = ctx["plan_compare"]
    entered = ctx["entered"]
    exited = ctx["exited"]
    in_band = [p for p in ctx["buy_plans"] if p["position"] == "in"]
    kp, kq = ctx["kospi"], ctx["kosdaq"]
    fx = ctx.get("fx_1530")
    cycle_tag, _ = classify_breadth_cycle(ctx["breadth_total"], ctx["breadth_series"])

    lines = [f"# {title}", ""]

    # 1. 핵심 현황 1줄 (판정 문구 1회만 사용)
    lines.append(
        f"- **시장 폭**: 주봉 정배열 {ctx['breadth_total']:.1f}% "
        f"(코스피 {ctx['breadth_kospi']:.1f}% · 코스닥 {ctx['breadth_kosdaq']:.1f}%, {cycle_tag})"
    )
    lines.append(
        f"- **모집단**: 초입 {ctx['onset_count']} · 진행 {ctx['progress_count']} "
        f"(합계 {ctx['total_candidates']})"
    )

    # 2. 내일 할 것 / 안 할 것 (원문 요약)
    lines.append(f"- **내일 할 것**: {' / '.join(plan['do_list'])}")
    lines.append(f"- **내일 안 할 것**: {' / '.join(plan['dont_list'])}")

    # 3. 전일 대조 1줄
    if cmp_data["has_prev"]:
        lines.append(
            f"- **전일({cmp_data['prev_date']}) 대조**: {len(cmp_data['rows'])}건 원문 대조 "
            f"(이행·유지 {cmp_data['pass_rate_pct']:.0f}%)"
        )
    else:
        lines.append(f"- **계획 기록**: 첫 기록 ({plan['item_count']}건 원문 저장)")

    # 4. 신규·이탈·밴드 안 종목명만 간결 나열
    in_txt = ", ".join(e["name"] for e in entered) if entered else "없음"
    ex_txt = ", ".join(f"{e['name']}({e['reason_word']})" for e in exited) if exited else "없음"
    band_txt = ", ".join(p["name"] for p in in_band) if in_band else "없음"
    lines.append(f"- **신규 진입({len(entered)})**: {in_txt}")
    lines.append(f"- **이탈({len(exited)})**: {ex_txt}")
    lines.append(f"- **매수밴드 안({len(in_band)})**: {band_txt}")

    # 5. 방어선 특이사항 (신규+이탈 또는 경계)
    alerts = [s for s in ctx["candidate_stops"] if s["stop_status"] in ("breach", "border")]
    if alerts:
        al_txt = ", ".join(
            f"{s['name']} {s['stop_dist_display']} {s['stop_status_label']}"
            + (f"({s['entry_breach_reason']})" if s.get("entry_breach_reason") else "")
            for s in alerts
        )
        lines.append(f"- **방어선 점검**: {al_txt}")

    if ctx["is_friday"]:
        sv = ctx["signal_verify"]
        lines.append(f"- **주간 복기**: 실측 {sv['live']['n']}건 · 소급 {sv['retro']['n']}건")

    # 6. 참고 지수 1줄
    foot_parts = [
        f"코스피 {kp['last']:,.2f}({kp['chg']:+.2f}%, {sign_word(kp['chg'])})",
        f"코스닥 {kq['last']:,.2f}({kq['chg']:+.2f}%, {sign_word(kq['chg'])})",
    ]
    if fx and fx.get("available"):
        foot_parts.append(f"원/달러 {fx['last']:,.1f}원({fx['diff_won']:+.1f}원, {fx['chg_pct']:+.2f}%, 15:30 종가)")
    lines.append("")
    lines.append("참고 지수: " + " · ".join(foot_parts) + ".")

    md = "\n".join(lines).strip() + "\n"

    html_parts = [f"<h2>{html.escape(title)}</h2>"]
    for idx, fn in enumerate(ctx["chart_files"], 1):
        html_parts.append(f'<p><img src="{html.escape(fn)}" alt="규칙 일지 {idx}" style="max-width:100%;height:auto;"></p>')
    for line in lines[2:]:
        s = line.strip()
        if not s:
            continue
        p_html = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", html.escape(s))
        html_parts.append(f"<p>{p_html}</p>")
    return md, "\n".join(html_parts) + "\n"


# ---------- 발행 전 11항목 수치·정확성·비공개 검증 게이트 ----------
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

    # 3. 고정 모집단 소계=총계 + entered/exited 집합 정합성 + 7주+ 초입 오표기 차단
    raw_all_tickers = {
        str(s.get("ticker", ""))
        for s in (momo.get("STOCKS_DATA") or [])
        if s.get("stage") in ("onset", "progress")
    }
    ot = momo.get("ONSET_TRANSITIONS") or {}
    ent_raw = ot.get("entered") or []
    ext_raw = ot.get("exited") or []
    ent_in_set = all(str(e.get("ticker", "")) in raw_all_tickers for e in ent_raw)
    ext_not_set = all(str(e.get("ticker", "")) not in raw_all_tickers for e in ext_raw)
    add("entered_in_onset_set", ent_in_set, f"entered={len(ent_raw)} all in onset+progress")
    add("exited_outside_onset_set", ext_not_set, f"exited={len(ext_raw)} all outside onset+progress")
    add("entered_count_match", len(ctx["entered"]) == len(ent_raw), f"{len(ctx['entered'])} == {len(ent_raw)}")
    add("exited_count_match", len(ctx["exited"]) == len(ext_raw), f"{len(ctx['exited'])} == {len(ext_raw)}")

    pop_sum_ok = (
        ctx["onset_count"] + ctx["progress_count"] == ctx["total_candidates"]
        and len(ctx["entered"]) + len(ctx["staying"]) == ctx["total_candidates"]
        and ctx["in_band_count"] + ctx["waiting_count"] + ctx["below_count"] == ctx["onset_count"]
    )
    add(
        "population_subtotal_equals_total",
        pop_sum_ok,
        f"onset({ctx['onset_count']})+prog({ctx['progress_count']})={ctx['total_candidates']}, "
        f"in({len(ctx['entered'])})+stay({len(ctx['staying'])})={ctx['total_candidates']}, "
        f"band({ctx['in_band_count']})+wait({ctx['waiting_count']})+below({ctx['below_count']})={ctx['onset_count']}",
    )

    chart_blob = "\n".join(ctx.get("chart_texts") or [])
    bad_onset_week = re.findall(r"초입\s*(?:[7-9]|\d{2,})주차?", chart_blob + "\n" + md)
    add("no_onset_7plus_mislabel", len(bad_onset_week) == 0, f"hits={bad_onset_week}")

    # 4. 신규 진입 + 방어선 이탈 모순 검증 + '+0.0% 이탈' / '-0.0%' 원천 차단
    unexplained_entry_breach = [
        s["name"] for s in ctx["all_states"]
        if s["is_entered"] and s["stop_status"] == "breach" and (
            not s.get("entry_breach_reason") or s["entry_breach_reason"] not in chart_blob
        )
    ]
    add("no_unexplained_entry_breach", len(unexplained_entry_breach) == 0, f"unexplained={unexplained_entry_breach}")

    zero_breach_hits = re.findall(r"[+-]?0\.0%\s*이탈|-0\.0%", chart_blob + "\n" + md)
    breach_math_ok = all(
        (s["cur"] < s["stop"]) for s in ctx["candidate_stops"] if s["stop_status"] == "breach"
    )
    add("stop_distance_zero_and_sign_guard", len(zero_breach_hits) == 0 and breach_math_ok, f"zero_hits={zero_breach_hits}, breach_math_ok={breach_math_ok}")

    # 5. 매수밴드 위치 정합성 + 눌림 거리 재계산(<=0.05%p) + 동일 수치 4개 이상 반복 차단
    band_pos_bad = []
    pull_recalc_bad = []
    pull_1dec_counts: dict[str, int] = {}
    buy_band_audit = []
    for p in ctx["buy_plans"]:
        cur, bl, bh, pos = p["cur"], p["band_low"], p["band_high"], p["position"]
        buy_band_audit.append({
            "ticker": p["ticker"],
            "name": p["name"],
            "population": p["population"],
            "cur": cur,
            "band_low": bl,
            "band_high": bh,
            "position": pos,
            "pull_pct": p["pull_pct"],
            "stop": p["stop"],
            "stop_dist_exact": p["stop_dist_exact"],
            "stop_status": p["stop_status"],
        })
        if pos == "in" and not (bl <= cur <= bh):
            band_pos_bad.append(f"{p['name']}(in: {cur} not in {bl}~{bh})")
        elif pos == "above":
            if not (cur > bh):
                band_pos_bad.append(f"{p['name']}(above: {cur} <= {bh})")
            recalc = (bh - cur) / cur * 100.0 if cur > 0 else 0.0
            if p["pull_pct"] is None or abs(recalc - p["pull_pct"]) > 0.05:
                pull_recalc_bad.append(f"{p['name']}({p['pull_pct']} vs {recalc:.2f})")
            key_1dec = f"{recalc:.1f}"
            pull_1dec_counts[key_1dec] = pull_1dec_counts.get(key_1dec, 0) + 1
        elif pos == "below" and not (cur < bl or (p["stop"] > 0 and cur < p["stop"])):
            band_pos_bad.append(f"{p['name']}(below: {cur} >= {bl})")

    add("buy_band_position_consistency", len(band_pos_bad) == 0, f"bad={band_pos_bad}")
    add("pullback_distance_recalc_005p", len(pull_recalc_bad) == 0, f"bad={pull_recalc_bad}")
    repeated_pulls = {k: v for k, v in pull_1dec_counts.items() if v >= 4}
    add("pullback_no_4plus_repeat", len(repeated_pulls) == 0, f"repeated={repeated_pulls}, dist={pull_1dec_counts}")

    # 6. 밴드 안 전체 종목명 누락 금지
    c4_blob = "\n".join((ctx.get("chart_texts_by_key") or {}).get("04") or [])
    in_band_names = [p["name"] for p in ctx["buy_plans"] if p["position"] == "in"]
    missing_in_band = [nm for nm in in_band_names if nm not in c4_blob]
    add("all_in_band_names_displayed", len(missing_in_band) == 0, f"missing={missing_in_band}, total_in_band={len(in_band_names)}")

    # 7. 계획 저장 및 원문 전수 대조 검증
    c2_blob = "\n".join((ctx.get("chart_texts_by_key") or {}).get("02") or [])
    cmp_data = ctx["plan_compare"]
    if cmp_data["has_prev"]:
        plan_full_ok = (
            len(cmp_data["rows"]) == cmp_data["prev_item_count"]
            and all(r["plan"] in c2_blob for r in cmp_data["rows"])
        )
        add("plan_verbatim_full_compare", plan_full_ok, f"rows={len(cmp_data['rows'])} == prev={cmp_data['prev_item_count']}")
    else:
        all_today_plans = ctx["plan"]["do_list"] + ctx["plan"]["dont_list"]
        plan_full_ok = all(t in c2_blob for t in all_today_plans)
        add("plan_verbatim_full_compare", plan_full_ok, f"first_record_items={len(all_today_plans)} all in chart02")

    # 8. 우상단 도장/배지 제거 + 장표 간 중복 제거 (8.0% 1장표만, '좁은 장' 전체 1회 이하)
    stamp_hits = [st for st in STAMP_FORBIDDEN_TEXTS if st in chart_blob]
    add("no_top_right_stamps", len(stamp_hits) == 0, f"hits={stamp_hits}")

    br_token = f"{ctx['breadth_total']:.1f}%"
    charts_with_br = [
        k for k, texts in (ctx.get("chart_texts_by_key") or {}).items()
        if br_token in "\n".join(texts)
    ]
    add("breadth_only_in_one_chart", len(charts_with_br) <= 1, f"charts_with_{br_token}={charts_with_br}")

    narrow_in_charts = chart_blob.count("좁은 장")
    narrow_in_post = md.count("좁은 장")
    add("verdict_phrase_max_once", narrow_in_charts <= 1 and narrow_in_post <= 1, f"charts={narrow_in_charts}, post={narrow_in_post}")

    # 9. 환율 15:30 종가 고정 + 외부 대조 검증
    fx = ctx.get("fx_1530")
    if fx and fx.get("available"):
        fx_printed = f"{fx['last']:,.1f}원" in md and f"{fx['diff_won']:+.1f}원" in md
        add("fx_1530_external_crosscheck", fx["ext_diff_pct"] <= 0.5, f"Naver={fx['last']} vs Yahoo={fx['ext_yahoo_1530']} (diff {fx['ext_diff_pct']}%)")
        add("fx_1530_in_post", fx_printed, f"{fx['last']:,.1f}원 ({fx['diff_won']:+.1f}원)")
    else:
        add("fx_omitted_when_unavailable", "원/달러" not in md, f"reason={fx.get('reason') if fx else 'none'}")

    # 10. 평일 5장 / 금요일 6장 + 결측/금지어/이모지/비공개
    expected_charts = 6 if ctx["is_friday"] else 5
    add("chart_count_by_weekday", len(ctx["chart_files"]) == expected_charts, f"files={len(ctx['chart_files'])}, expected={expected_charts}")
    if ctx["is_friday"]:
        sv = momo.get("SIGNAL_VERIFY") or {}
        add("signal_live_retro_count",
            ctx["signal_verify"]["live"]["n"] == len(sv.get("liveEvents") or []) and
            ctx["signal_verify"]["retro"]["n"] == len(sv.get("retroEvents") or []),
            f"live={ctx['signal_verify']['live']['n']}, retro={ctx['signal_verify']['retro']['n']}")

    bad_tokens = ["NaN", "undefined", "None", "null", "교육용 자료", "장중 스냅샷"]
    found_bad = [t for t in bad_tokens if t in md or t in chart_blob]
    add("no_broken_or_forbidden_tokens", len(found_bad) == 0, f"found={found_bad}")
    has_emoji = bool(re.search(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", md + chart_blob))
    add("no_emoji_in_post", not has_emoji, f"has_emoji={has_emoji}")

    def _scan_privacy(text: str) -> list[str]:
        cleaned = text
        for allow in PRIVACY_ALLOWED_CONTEXTS:
            cleaned = cleaned.replace(allow, "")
        return [w for w in PRIVACY_FORBIDDEN_WORDS if w in cleaned]

    post_priv_hits = _scan_privacy(md)
    chart_priv_hits = _scan_privacy(chart_blob)
    fn_priv_hits = [fn for fn in ctx["chart_files"] if any(tok in fn.lower() for tok in PRIVACY_FILENAME_FORBIDDEN)]
    has_holdings_path = ("holdings" in ctx) or hasattr(sys.modules[__name__], "extract_my_positions")
    add("privacy_no_forbidden_in_post", len(post_priv_hits) == 0, f"hits={post_priv_hits}")
    add("privacy_no_forbidden_in_charts", len(chart_priv_hits) == 0, f"hits={chart_priv_hits}")
    add("privacy_no_forbidden_in_filenames", len(fn_priv_hits) == 0, f"hits={fn_priv_hits}")
    add("privacy_no_holdings_data_path", not has_holdings_path, f"clean={not has_holdings_path}")

    # 11. 종이 데이 모드 · 번호 배지 없음 · 범용 지표 배제
    page_badge_hits = [t for t in (ctx.get("chart_texts") or []) if re.fullmatch(r"\d+\s*/\s*[567]", t)]
    add("journal_paper_theme_and_no_badge", C_BG.upper() == "#FCFBF8" and C_ACCENT.upper() == "#D94E1F" and len(page_badge_hits) == 0, f"bg={C_BG}, badges={page_badge_hits}")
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
        "population_summary": {
            "onset_count": ctx["onset_count"],
            "progress_count": ctx["progress_count"],
            "total_candidates": ctx["total_candidates"],
            "entered_count": len(ctx["entered"]),
            "staying_count": len(ctx["staying"]),
            "exited_count": len(ctx["exited"]),
            "in_band_count": ctx["in_band_count"],
            "waiting_count": ctx["waiting_count"],
            "below_count": ctx["below_count"],
        },
        "plan_persistence": {
            "history_file": ctx.get("history_path", "journal_history.json"),
            "item_count": ctx["plan"]["item_count"],
            "plan_sha256": ctx["plan"]["plan_sha256"],
        },
        "buy_band_audit": buy_band_audit,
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
                  history: list[dict] | None = None,
                  history_path: str = "journal_history.json") -> dict:
    td = date.fromisoformat(date_str)
    is_friday = force_friday or (td.weekday() == 4)

    kp = series_stats(kospi_rows, target_date=date_str, check_krx_prev_day=True, name="코스피")
    kq = series_stats(kosdaq_rows, target_date=date_str, check_krx_prev_day=True, name="코스닥")

    part = momo.get("PARTICIPATION") or {}
    unified = build_unified_stock_states(momo)
    exited = extract_exited_enriched(momo)
    for ex in exited:
        ex["reason_word"] = classify_exit_one_word({"reason": ex.get("reason_short", "")})

    buy_plans = unified["buy_plans"]
    in_band_count = sum(1 for p in buy_plans if p["position"] == "in")
    waiting_count = sum(1 for p in buy_plans if p["position"] == "above")
    below_count = sum(1 for p in buy_plans if p["position"] == "below")

    ctx = {
        "date_str": date_str,
        "is_friday": is_friday,
        "history_path": history_path,
        "kospi": kp,
        "kosdaq": kq,
        "fx_1530": fx_1530,
        "all_states": unified["all_states"],
        "onset_count": len(unified["onset_states"]),
        "progress_count": len(unified["progress_states"]),
        "total_candidates": len(unified["all_states"]),
        "entered": unified["entered"],
        "staying": unified["staying"],
        "exited": exited,
        "buy_plans": buy_plans,
        "in_band_count": in_band_count,
        "waiting_count": waiting_count,
        "below_count": below_count,
        "candidate_stops": unified["candidate_stops"],
        "breadth_total": float(_num(part.get("weeklyAlignedRatio"), 0.0) or 0.0),
        "breadth_kospi": float(_num((part.get("kospiBreakdown") or {}).get("alignedRatio"), 0.0) or 0.0),
        "breadth_kosdaq": float(_num((part.get("kosdaqBreakdown") or {}).get("alignedRatio"), 0.0) or 0.0),
        "breadth_series": part.get("breadthSeries") or [],
        "signal_verify": summarize_signal_verify(momo),
        "chart_files": [],
        "chart_texts": [],
        "chart_texts_by_key": {},
    }
    ctx["plan"] = build_daily_plan(ctx)
    hist_list = history if history is not None else []
    ctx["plan_compare"] = compare_with_yesterday(ctx, hist_list)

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
        "do_list": ctx["plan"]["do_list"],
        "dont_list": ctx["plan"]["dont_list"],
        "item_count": ctx["plan"]["item_count"],
        "plan_sha256": ctx["plan"]["plan_sha256"],
        "onset_count": ctx["onset_count"],
        "progress_count": ctx["progress_count"],
        "in_band_count": ctx["in_band_count"],
        "breadth_total": ctx["breadth_total"],
        "compare_ok": sum(1 for r in cmp_rows if r["status"] in ("이행", "유지")),
        "compare_checked": len(cmp_rows),
        "compare_missed": sum(1 for r in cmp_rows if r["status"] == "빗나감"),
    }


def main():
    parser = argparse.ArgumentParser(description="MOMOFORT 숫자보장 규칙 일지 생성기 v6")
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
        history_path=args.history,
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

    history.append(make_history_record(ctx))
    save_journal_history(args.history, history)

    print(f"[OK] {date_str} 규칙 일지 생성·검증 완료 ({report['passed_checks']}/{report['total_checks']} PASSED, 장표 {len(chart_specs)}장) -> {final_dir}")


if __name__ == "__main__":
    main()
