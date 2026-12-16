#!/usr/bin/env python3
"""MOMOFORT 숫자보장 — 4장 고정 요약 일지 (v9 장표 축소·고급화).

핵심 방향: 하루를 정리하는 정제된 기록. 전체 나열 대신 핵심만 4장에 담고 상세 수치는 홈피로 넘긴다.
- 고정 4장:
  1. 01_entered_exited.png : 진입 · 이탈 (신규 진입·이탈 핵심 표시, 유지 종목은 개수 1줄 요약)
  2. 02_buy_band.png       : 매수밴드 안 (B등급 초입 밴드 안 표시, 눌림 대기는 개수·최근접 요약)
  3. 03_defense_check.png  : 방어선 점검 (이탈·경계·근접 5% 이내만 표시, 이탈 사유 1줄, 정상 유지 개수 요약)
  4. 04_market_breadth.png : 시장 폭 (주봉 정배열 코스피·코스닥 구분 및 기준선 위치, 동일 수치 반복 금지)

원칙:
- 데이 모드 여백 중심 레이아웃(먹색·네이비 글자 + 단일 강조색, 박스 남발 금지, 얇은 구분선 정렬)
- 모모포트 대표 아이콘(40×40px) + 워드마크 모든 장표 상단 좌측 동일 위치·크기, 번호·배지 없음
- 한 장당 종목 행 최대 8개, 표시 종목 수 + 요약 개수 = 모집단 총수 자동 검증
- 홈피 안내 한 줄(momofort.com)은 장표·원고 합쳐 정확히 1회, 원고 4문단 이내(문단당 1~2문장)
- 홈피 stage 모집단 100% 일치 · 보유 비공개 · 수치 검증 게이트 실패 시 업로드·발행 중단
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
from PIL import Image, ImageDraw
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


# ---------- 모모포트 고유 지표 산출 (단일 상태 객체 · v7 잔여문제 완전 해결) ----------
STAMP_FORBIDDEN_TEXTS = (
    "좁은 장 · 분할만", "좁은 장 · 추격 금지", "과열 경계 · 추격 금지",
    "확산 · 분할만", "확산 · 추격 금지", "기준점 기록", "생애주기",
    "기다림의 지도", "주간 복기", "빗나감 기록",
)

INTERNAL_FORBIDDEN_PATTERNS = (
    ".json", "SHA", "SHA-256", "저장 완료", "업로드 완료",
    "PASSED", "FAILED", "assert", "journal_history", "verification_log",
    "momofort_daily", "icon-512.png", "momofort-icon.png",
)

VERDICT_PHRASES = ("좁은 장",)
COMMENT_FORBIDDEN_ADJECTIVES = ("주목할 만한", "의미 있는", "강한 흐름", "뚜렷한 강세", "매우 강한")
COMMENT_FORBIDDEN_PREACHING = ("할 것이다", "사야 한다", "매수해야 한다", "조심해야 한다", "주의해야 한다", "권장한다")

ICON_SIZE_PX = 40  # 1600x1000 기준 36~44px 고정
ICON_POS = (0.048, 0.942)
_ICON_CACHE: dict = {}

# 고정 각주 상수 (최대 2줄, 약어 RS·ATR은 첫 등장 장표 1회만 정의)
FOOTNOTE_STAYING = "홈피 stage 기준 유지 종목 전체 표시 (신규 진입 제외)"
FOOTNOTE_DEFENSE_FIRST = "거리% = (현재가 - 방어선) / 현재가 (음수=이탈 · ±0.05% 미만=경계 · ATR = 주봉 평균진폭)"
FOOTNOTE_DEFENSE_CONT = "거리% = (현재가 - 방어선) / 현재가 (이탈은 자동 매도가 아닌 근거 재점검 신호)"

HOMEPAGE_ACTIVE_STAGES = ("onset", "progress", "warning", "longterm")
HOMEPAGE_PROGRESS_STAGES = ("progress", "warning", "longterm")


def resolve_icon_path() -> str:
    """기존 모모포트 대표 아이콘 자산 탐색 (미발견 시 이모지·도형 대체 금지, 즉시 중단)."""
    script_dir = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.join(script_dir, "assets", "momofort-icon.png"),
        os.path.join(os.getcwd(), "assets", "momofort-icon.png"),
        os.path.join(script_dir, "icon-512.png"),
        os.path.join(os.getcwd(), "icon-512.png"),
        os.path.join(script_dir, "momofort-icon.png"),
        os.path.join(os.getcwd(), "momofort-icon.png"),
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    raise FileNotFoundError(
        "모모포트 대표 아이콘 자산(assets/momofort-icon.png 또는 icon-512.png)을 찾을 수 없습니다. "
        "이모지·도형 대체가 금지되어 장표 생성을 중단합니다."
    )


def load_brand_icon_rgba() -> tuple[np.ndarray, str]:
    """원본 512px 아이콘을 색 변경 없이 40x40px 둥근 모서리 클리핑으로 로드 (그림자·테두리 없음)."""
    path = resolve_icon_path()
    if _ICON_CACHE.get("path") == path and "arr" in _ICON_CACHE:
        return _ICON_CACHE["arr"], os.path.basename(path)
    im = Image.open(path).convert("RGBA")
    hi = ICON_SIZE_PX * 2
    im_hi = im.resize((hi, hi), Image.LANCZOS)
    mask = Image.new("L", (hi, hi), 0)
    draw = ImageDraw.Draw(mask)
    draw.rounded_rectangle([0, 0, hi - 1, hi - 1], radius=18, fill=255)
    im_hi.putalpha(mask)
    im_out = im_hi.resize((ICON_SIZE_PX, ICON_SIZE_PX), Image.LANCZOS)
    arr = np.asarray(im_out)
    _ICON_CACHE["path"] = path
    _ICON_CACHE["arr"] = arr
    return arr, os.path.basename(path)


def classify_population(stock: dict) -> str:
    """홈피 stage 기준 그대로 사용 (임의 재분류 금지):
    - 초입: stage == 'onset' 전체 (B + W + 확산)
    - 진행: stage in ('progress', 'warning', 'longterm') 합산 (순수 진행 + 경계 + 장기)
    """
    raw_stage = str(stock.get("stage") or "")
    if raw_stage == "onset":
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
    """실제 가격·4주선·방어선(손실폭 11% 상한 = 방어선/0.89) 기반 매수밴드 및 눌림 거리 산출."""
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
        "pull_pct": pull_pct,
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
        if s.get("stage") not in HOMEPAGE_ACTIVE_STAGES:
            continue
        st = compute_onset_buy_plan(s)
        tk = st["ticker"]
        if tk in entered_tickers:
            st["is_entered"] = True
            if st["stop_status"] == "breach":
                st["entry_breach_reason"] = "재편입 당일 주봉 ATR 하회"
        states.append(st)
        state_by_tk[tk] = st

    entered = []
    for e in entered_raw:
        st = state_by_tk.get(e["ticker"])
        if st:
            e["population"] = st["population"]
            e["raw_stage"] = st["raw_stage"]
            e["grade"] = st["grade"]
            e["align_weeks"] = st["align_weeks"]
            e["stop_status"] = st["stop_status"]
            e["stop_dist"] = st["stop_dist"]
            e["stop_dist_display"] = st["stop_dist_display"]
            e["entry_breach_reason"] = st["entry_breach_reason"]
        entered.append(e)

    onset_states = [s for s in states if s["raw_stage"] == "onset"]
    progress_states = [s for s in states if s["raw_stage"] in HOMEPAGE_PROGRESS_STAGES]
    onset_b_states = [s for s in onset_states if s["grade"] == "B"]
    onset_w_count = sum(1 for s in onset_states if s["grade"] == "W")
    onset_spread_count = len(onset_states) - len(onset_b_states) - onset_w_count
    progress_pure_count = sum(1 for s in progress_states if s["raw_stage"] == "progress")
    progress_warning_count = sum(1 for s in progress_states if s["raw_stage"] == "warning")
    progress_longterm_count = sum(1 for s in progress_states if s["raw_stage"] == "longterm")

    staying_states = sorted(
        [s for s in states if not s["is_entered"]],
        key=lambda x: (-x["rs"], -x["align_weeks"], x["name"]),
    )
    candidate_stops = sorted(
        [s for s in states if s["stop"] > 0 and s["stop_dist_exact"] is not None],
        key=lambda x: (x["stop_dist_exact"], x["name"]),
    )

    return {
        "all_states": states,
        "onset_states": onset_states,
        "progress_states": progress_states,
        "onset_b_states": onset_b_states,
        "onset_b_count": len(onset_b_states),
        "onset_w_count": onset_w_count,
        "onset_spread_count": onset_spread_count,
        "progress_pure_count": progress_pure_count,
        "progress_warning_count": progress_warning_count,
        "progress_longterm_count": progress_longterm_count,
        "entered": entered,
        "staying": staying_states,
        "buy_plans": onset_b_states,
        "candidate_stops": candidate_stops,
    }


def classify_exit_one_word(item: dict) -> str:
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
    """사실 기반 기준선 대비 위치 반환 (판정 형용사 제거)."""
    if br >= 45.0:
        return "기준 상회", f"전체 {br:.1f}% (45% 이상)"
    if br >= 15.0:
        return "기준 상회", f"전체 {br:.1f}% (기준선 15% 이상)"
    return "기준 하회", f"전체 {br:.1f}% (기준선 15% 미만)"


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
    """내부 기록용 조건·행동 스냅샷 (장표에는 계획 선언을 기본 출력하지 않음)."""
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
        f"밴드 안 {n_band}종목 분할 접근" if n_band > 0 else "밴드 안 종목 출현 대기",
        f"신규 초입 {n_in}종목 정배열·방어선 확인" if n_in > 0 else f"초입 {n_onset}종목 정배열 유지 확인",
        f"방어선 {'·'.join(alert_parts)}종목 재점검" if alert_parts else "방어선 5% 이내 진입 시 재점검",
    ]
    dont_list = [
        f"밴드 밖 {n_wait}종목 추격 매수 제외" if n_wait > 0 else "매수밴드 상단 돌파 추격 제외",
        "레버리지·공격적 확대 제외",
        "방어선 이탈 시 자동 매도 제외",
    ]
    plan_sha256 = compute_plan_sha256(ctx["date_str"], do_list, dont_list)
    return {
        "do_list": do_list,
        "dont_list": dont_list,
        "item_count": len(do_list) + len(dont_list),
        "plan_sha256": plan_sha256,
    }


def compare_with_yesterday(ctx: dict, history: list[dict]) -> dict:
    """전일 저장본이 있을 때만 전수 원문과 오늘 수치 대응을 생성 (평가·반성 코멘트 없음)."""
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
    n_in = len(ctx["entered"])
    n_out = len(ctx["exited"])
    n_wait = ctx["waiting_count"]
    breached_n = sum(1 for s in ctx["candidate_stops"] if s["stop_status"] == "breach")
    border_n = sum(1 for s in ctx["candidate_stops"] if s["stop_status"] == "border")
    near_n = sum(1 for s in ctx["candidate_stops"] if s["stop_status"] == "near")

    rows = []
    for idx, txt in enumerate(prev_do):
        if idx == 0:
            res = f"오늘 밴드 안 {n_band}종목"
        elif idx == 1:
            res = f"신규 {n_in} · 이탈 {n_out}"
        else:
            res = f"이탈 {breached_n} · 경계 {border_n} · 근접 {near_n}"
        rows.append({"kind": "할 것", "plan": txt, "result": res})

    for idx, txt in enumerate(prev_dont):
        if idx == 0:
            res = f"눌림 대기 {n_wait}종목"
        elif idx == 1:
            res = "주봉 정배열 기준선(15%) 하회" if ctx["breadth_total"] < 15.0 else "주봉 정배열 기준선(15%) 상회"
        else:
            res = f"방어선 이탈 {breached_n}종목"
        rows.append({"kind": "안 할 것", "plan": txt, "result": res})

    return {
        "has_prev": True,
        "prev_date": prev["date"],
        "prev_item_count": len(prev_do) + len(prev_dont),
        "prev_sha256": prev.get("plan_sha256"),
        "rows": rows,
        "pass_rate_pct": None,
    }


# ---------- 공통 종이/도면 장표 프레임 (도장·배지 없음 · 번호 없음 · 데이 모드) ----------
def _new_canvas():
    """데이 모드 여백 중심 캔버스 (박스 남발 배제 · 얇은 구분선과 타이포 위계)."""
    fig = plt.figure(figsize=(16, 10), dpi=100, facecolor=C_BG)
    ax = fig.add_axes([0, 0, 1, 1], facecolor=C_BG)
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")
    return fig, ax


def _card(ax, x, y, w, h, fc=C_CARD, ec=C_BORDER, lw=1.2, radius=0.008):
    patch = FancyBboxPatch(
        (x, y), w, h,
        boxstyle=f"round,pad=0,rounding_size={radius}",
        facecolor=fc, edgecolor=ec, linewidth=lw, zorder=2,
    )
    ax.add_patch(patch)
    return patch


def _draw_brand_icon(ax, ctx: dict | None = None, chart_key: str = ""):
    icon_arr, asset_name = load_brand_icon_rgba()
    x0, y_mid = ICON_POS
    w = ICON_SIZE_PX / 1600.0
    h = ICON_SIZE_PX / 1000.0
    ax.imshow(
        icon_arr,
        extent=[x0, x0 + w, y_mid - h / 2.0, y_mid + h / 2.0],
        aspect="auto",
        interpolation="lanczos",
        zorder=6,
    )
    if ctx is not None:
        ctx.setdefault("icon_renders", []).append({
            "chart_key": chart_key,
            "asset_file": asset_name,
            "size_px": ICON_SIZE_PX,
            "pos": list(ICON_POS),
        })


def _draw_header(ax, title: str, date_str: str, section_tag: str = "숫자보장", sub_line: str = "",
                 ctx: dict | None = None, chart_key: str = ""):
    _draw_brand_icon(ax, ctx=ctx, chart_key=chart_key)
    ax.text(
        0.082, 0.942, "MOMOFORT",
        fontsize=19, fontweight="bold", color=C_TXT, va="center", ha="left", zorder=5,
    )
    ax.text(
        0.952, 0.942, f"{date_str}  ·  15:30 KST",
        fontsize=17, color=C_MUTED, va="center", ha="right", zorder=5,
    )
    ax.plot([0.048, 0.952], [0.902, 0.902], color=C_RULE, lw=1.4, zorder=4)

    ax.text(
        0.048, 0.842, title,
        fontsize=FS_TITLE, fontweight="bold", color=C_TXT, va="center", ha="left", zorder=5,
    )
    if sub_line:
        ax.text(
            0.952, 0.840, sub_line,
            fontsize=FS_SMALL, color=C_SUB, va="center", ha="right", zorder=5,
        )
    ax.plot([0.048, 0.952], [0.790, 0.790], color=C_BORDER, lw=1.0, zorder=4)


def _draw_footer(ax, text: str):
    lines = [l for l in text.split("\n") if l.strip()]
    ax.plot([0.048, 0.952], [0.100, 0.100], color=C_BORDER, lw=1.0, zorder=4)
    if len(lines) == 1:
        ax.text(0.048, 0.054, lines[0], fontsize=FS_SMALL, color=C_MUTED, va="center", ha="left", zorder=5)
    else:
        ax.text(0.048, 0.070, lines[0], fontsize=FS_SMALL, color=C_MUTED, va="center", ha="left", zorder=5)
        ax.text(0.048, 0.034, lines[1], fontsize=FS_SMALL, color=C_MUTED, va="center", ha="left", zorder=5)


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


def _record_chart_audit(ctx: dict, chart_key: str, displayed_rows: int, summary_count: int, population_total: int,
                        extra: dict | None = None):
    rec = {
        "chart_key": chart_key,
        "displayed_rows": int(displayed_rows),
        "summary_count": int(summary_count),
        "population_total": int(population_total),
    }
    if extra:
        rec.update(extra)
    ctx.setdefault("chart_row_audits", []).append(rec)


# ---------- 장표 1: 진입 · 이탈 (최대 8행, 유지 종목은 개수 1줄 요약) ----------
def render_chart_entered_exited(ctx: dict, out_path: str, chart_key: str = "01_entered_exited"):
    fig, ax = _new_canvas()
    entered = ctx["entered"]
    exited = ctx["exited"]
    n_in, n_stay, n_out = len(entered), len(ctx["staying"]), len(exited)
    n_total = ctx["total_candidates"]

    # 한 장당 종목 행 최대 8개 배분 (진입 우선, 이탈 최소 3칸 보장)
    max_rows = 8
    disp_out_cap = min(n_out, max(3, max_rows - min(n_in, 5)))
    disp_in_cap = min(n_in, max_rows - disp_out_cap)
    disp_entered = entered[:disp_in_cap]
    disp_exited = exited[:disp_out_cap]
    rem_in = n_in - len(disp_entered)
    rem_out = n_out - len(disp_exited)

    _draw_header(
        ax,
        title="진입 · 이탈",
        date_str=ctx["date_str"],
        sub_line=f"초입 {ctx['onset_count']} + 진행 {ctx['progress_count']} = {n_total}종목",
        ctx=ctx,
        chart_key=chart_key,
    )

    # 좌측 열: 신규 진입 (박스 없이 얇은 구분선 + 여백 정렬)
    ax.text(0.048, 0.742, "신규 진입", fontsize=FS_HEAD, fontweight="bold", color=C_ACCENT, va="center", zorder=5)
    ax.text(0.560, 0.742, f"{n_in}종목", fontsize=FS_HEAD, fontweight="bold", color=C_ACCENT, va="center", ha="right", zorder=5)
    ax.plot([0.048, 0.560], [0.706, 0.706], color=C_ACCENT, lw=1.4, zorder=4)

    if not disp_entered:
        ax.text(0.304, 0.480, "신규 진입 없음", fontsize=FS_BODY, color=C_MUTED, va="center", ha="center", zorder=5)
    else:
        step = min(0.088, 0.455 / max(len(disp_entered), 1))
        y0 = 0.654
        for i, it in enumerate(disp_entered):
            ry = y0 - i * step
            ax.text(0.048, ry, it["name"], fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
            right_txt = f"{it['population']} {it['align_weeks']}주차 · RS {it['rs']}"
            if it.get("entry_breach_reason"):
                right_txt += " · ATR하회"
            ax.text(0.560, ry, right_txt, fontsize=FS_SMALL, color=C_SUB, va="center", ha="right", zorder=5)
            if i < len(disp_entered) - 1:
                ax.plot([0.048, 0.560], [ry - step / 2.0, ry - step / 2.0], color=C_GRID, lw=0.9, zorder=3)

    # 수직 구분선
    ax.plot([0.592, 0.592], [0.220, 0.758], color=C_BORDER, lw=0.9, zorder=3)

    # 우측 열: 이탈
    ax.text(0.624, 0.742, "이탈", fontsize=FS_HEAD, fontweight="bold", color=C_TXT, va="center", zorder=5)
    ax.text(0.952, 0.742, f"{n_out}종목", fontsize=FS_HEAD, fontweight="bold", color=C_TXT, va="center", ha="right", zorder=5)
    ax.plot([0.624, 0.952], [0.706, 0.706], color=C_RULE, lw=1.2, zorder=4)

    if not disp_exited:
        ax.text(0.788, 0.480, "이탈 없음", fontsize=FS_BODY, color=C_MUTED, va="center", ha="center", zorder=5)
    else:
        step = min(0.105, 0.455 / max(len(disp_exited), 1))
        y0 = 0.648
        for i, it in enumerate(disp_exited):
            ry = y0 - i * step
            ax.text(0.624, ry + 0.014, it["name"], fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
            ax.text(0.952, ry + 0.014, it["reason_word"], fontsize=FS_BODY, fontweight="bold", color=C_ACCENT, va="center", ha="right", zorder=5)
            ax.text(0.624, ry - 0.022, it["change_text"], fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)
            if i < len(disp_exited) - 1:
                ax.plot([0.624, 0.952], [ry - step / 2.0, ry - step / 2.0], color=C_GRID, lw=0.9, zorder=3)

    # 하단 유지 종목 개수 1줄 요약 (전체 나열 없음)
    ax.plot([0.048, 0.952], [0.195, 0.195], color=C_BORDER, lw=1.0, zorder=4)
    summary_parts = [f"유지 {n_stay}종목"]
    if rem_in > 0:
        summary_parts.append(f"추가 신규 진입 {rem_in}종목")
    if rem_out > 0:
        summary_parts.append(f"추가 이탈 {rem_out}종목")
    ax.text(
        0.048, 0.148, "  ·  ".join(summary_parts),
        fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", ha="left", zorder=5,
    )
    ax.text(
        0.952, 0.148, f"신규 {n_in} + 유지 {n_stay} = {n_total}종목",
        fontsize=FS_SMALL, color=C_SUB, va="center", ha="right", zorder=5,
    )

    _draw_footer(
        ax,
        f"초입 {ctx['onset_count']}(B {ctx['onset_b_count']}·W {ctx['onset_w_count']}·확산 {ctx['onset_spread_count']}) + "
        f"진행 {ctx['progress_count']}(진행 {ctx['progress_pure_count']}·경계 {ctx['progress_warning_count']}·장기 {ctx['progress_longterm_count']}) = {n_total}종목 · RS = 최근 주가 상대강도 백분위(1~99)",
    )
    _record_chart_audit(
        ctx,
        chart_key=chart_key,
        displayed_rows=len(disp_entered) + len(disp_exited),
        summary_count=n_stay + rem_in + rem_out,
        population_total=n_total + n_out,
        extra={"disp_entered": len(disp_entered), "disp_exited": len(disp_exited), "staying": n_stay},
    )
    _save_fig(fig, out_path, ctx, chart_key=chart_key)


# ---------- 장표 2: 매수밴드 안 (B등급 초입 기준 · 최대 8행 · 눌림 대기는 개수+최근접 요약) ----------
def render_chart_buy_band(ctx: dict, out_path: str, chart_key: str = "02_buy_band"):
    fig, ax = _new_canvas()
    plans = ctx["buy_plans"]
    in_band = sorted([p for p in plans if p["position"] == "in"], key=lambda x: (-x["rs"], x["name"]))
    waiting = sorted([p for p in plans if p["position"] == "above"], key=lambda x: (-(x["pull_pct"] or -999.0), -x["rs"], x["name"]))
    below = [p for p in plans if p["position"] == "below"]

    # 한 장당 최대 8행: 밴드 안 우선(최대 6행) + 눌림 대기 최근접(남는 칸 중 최대 2행)
    disp_in = in_band[:6]
    rem_in = len(in_band) - len(disp_in)
    wait_preview_cap = min(len(waiting), 2, 8 - len(disp_in))
    disp_wait = waiting[:wait_preview_cap]
    rem_wait = len(waiting) - len(disp_wait)

    excl_parts = []
    if ctx["onset_w_count"] > 0:
        excl_parts.append(f"W등급 {ctx['onset_w_count']}")
    if ctx["onset_spread_count"] > 0:
        excl_parts.append(f"확산 {ctx['onset_spread_count']}")
    excl_txt = (" · ".join(excl_parts) + " 제외") if excl_parts else "제외 종목군 없음"

    _draw_header(
        ax,
        title="매수밴드 안",
        date_str=ctx["date_str"],
        sub_line=f"B등급 초입 {len(plans)}종목 기준",
        ctx=ctx,
        chart_key=chart_key,
    )

    # 상단 본문: 밴드 안 종목 (이름 · 현재가 · 매수밴드 가격대)
    ax.text(0.048, 0.742, "밴드 안", fontsize=FS_HEAD, fontweight="bold", color=C_ACCENT, va="center", zorder=5)
    ax.text(0.952, 0.742, f"{len(in_band)}종목", fontsize=FS_HEAD, fontweight="bold", color=C_ACCENT, va="center", ha="right", zorder=5)
    ax.plot([0.048, 0.952], [0.706, 0.706], color=C_ACCENT, lw=1.4, zorder=4)

    if not disp_in:
        ax.text(0.500, 0.540, "밴드 안 종목 없음", fontsize=FS_BODY, color=C_MUTED, va="center", ha="center", zorder=5)
    else:
        step = min(0.082, 0.360 / max(len(disp_in), 1))
        y0 = 0.656
        for i, p in enumerate(disp_in):
            ry = y0 - i * step
            tag = " (경계)" if p["stop_status"] == "border" else ""
            ax.text(0.048, ry, f"{p['name']}{tag}", fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
            ax.text(0.540, ry, f"{p['cur']:,.0f}원", fontsize=FS_BODY, fontweight="bold", color=C_ACCENT, va="center", ha="right", zorder=5)
            ax.text(0.952, ry, f"밴드 {p['band_low']:,} ~ {p['band_high']:,}원", fontsize=FS_SMALL, color=C_SUB, va="center", ha="right", zorder=5)
            if i < len(disp_in) - 1:
                ax.plot([0.048, 0.952], [ry - step / 2.0, ry - step / 2.0], color=C_GRID, lw=0.9, zorder=3)

    # 하단 요약 영역: 눌림 대기 개수 + 최근접 소수 요약 (전체 나열 없음)
    ax.plot([0.048, 0.952], [0.335, 0.335], color=C_BORDER, lw=1.1, zorder=4)
    wait_head = f"눌림 대기 {len(waiting)}종목"
    if disp_wait:
        wait_head += " (최근접)"
    ax.text(0.048, 0.292, wait_head, fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
    right_sum_parts = []
    if rem_in > 0:
        right_sum_parts.append(f"추가 밴드 안 {rem_in}종목")
    if rem_wait > 0:
        right_sum_parts.append(f"나머지 눌림 대기 {rem_wait}종목")
    if len(below) > 0:
        right_sum_parts.append(f"방어선 하회 {len(below)}종목")
    if right_sum_parts:
        ax.text(0.952, 0.292, "  ·  ".join(right_sum_parts), fontsize=FS_SMALL, color=C_SUB, va="center", ha="right", zorder=5)

    if disp_wait:
        y_w = 0.232
        for i, p in enumerate(disp_wait):
            ry = y_w - i * 0.058
            ax.text(0.048, ry, p["name"], fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
            ax.text(0.540, ry, f"{p['cur']:,.0f}원", fontsize=FS_SMALL, color=C_SUB, va="center", ha="right", zorder=5)
            ax.text(0.952, ry, f"밴드 상단 {p['band_high']:,}원 ({p['pull_pct']:+.1f}%)", fontsize=FS_SMALL, color=C_SUB, va="center", ha="right", zorder=5)
    else:
        ax.text(0.048, 0.220, "눌림 대기 종목 없음", fontsize=FS_SMALL, color=C_MUTED, va="center", zorder=5)

    _draw_footer(
        ax,
        f"B등급 초입 {len(plans)}종목 기준 (초입 {ctx['onset_count']} 중 {excl_txt}) · 밴드 안 {len(in_band)} + 눌림 대기 {len(waiting)} + 방어선 하회 {len(below)} = {len(plans)}",
    )
    _record_chart_audit(
        ctx,
        chart_key=chart_key,
        displayed_rows=len(disp_in) + len(disp_wait),
        summary_count=rem_in + rem_wait + len(below),
        population_total=len(plans),
        extra={"in_band": len(in_band), "waiting": len(waiting), "below": len(below)},
    )
    _save_fig(fig, out_path, ctx, chart_key=chart_key)


# ---------- 장표 3: 방어선 점검 (이탈·경계·근접 5% 이내만 표시, 최대 8행, 정상 유지 개수 요약) ----------
def render_chart_defense_check(ctx: dict, out_path: str, chart_key: str = "03_defense_check"):
    fig, ax = _new_canvas()
    stops = ctx["candidate_stops"]
    n_total = len(stops)

    # 이탈 · 경계 · 근접(방어선 거리 5% 이내)만 선별
    def _is_check_target(s: dict) -> bool:
        if s["stop_status"] in ("breach", "border", "near"):
            return True
        return abs(float(s.get("stop_dist_exact", 99.0))) <= 5.0

    check_targets = [s for s in stops if _is_check_target(s)]
    n_safe = n_total - len(check_targets)
    disp_targets = check_targets[:8]
    rem_targets = len(check_targets) - len(disp_targets)

    _draw_header(
        ax,
        title="방어선 점검",
        date_str=ctx["date_str"],
        sub_line=f"이탈 · 경계 · 근접(5% 이내) {len(check_targets)}종목",
        ctx=ctx,
        chart_key=chart_key,
    )

    if not disp_targets:
        ax.text(0.500, 0.500, "방어선 이탈 · 경계 · 근접(5% 이내) 종목 없음", fontsize=FS_HEAD, fontweight="bold", color=C_SUB, va="center", ha="center", zorder=5)
    else:
        avail_h = 0.520
        step = min(0.095, avail_h / max(len(disp_targets), 1))
        y0 = 0.728
        for i, s in enumerate(disp_targets):
            ry = y0 - i * step
            st = s["stop_status"]
            col = C_ACCENT if st in ("breach", "border") else C_TXT
            status_txt = f"{s['stop_dist_display']} {s['stop_status_label']}" if st != "safe" else f"{s['stop_dist_display']} 근접"
            price_txt = f"현재 {s['cur']:,.0f}원 · 방어선 {s['stop']:,.0f}원"

            reason_line = ""
            if st == "breach":
                reason_line = s.get("entry_breach_reason") or "주봉 ATR 방어선 하회"

            if reason_line:
                ax.text(0.048, ry + 0.015, s["name"], fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
                ax.text(0.660, ry + 0.015, price_txt, fontsize=FS_SMALL, color=C_SUB, va="center", ha="right", zorder=5)
                ax.text(0.952, ry + 0.015, status_txt, fontsize=FS_BODY, fontweight="bold", color=col, va="center", ha="right", zorder=5)
                ax.text(0.048, ry - 0.020, reason_line, fontsize=FS_SMALL, color=C_ACCENT, va="center", zorder=5)
            else:
                ax.text(0.048, ry, s["name"], fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
                ax.text(0.660, ry, price_txt, fontsize=FS_SMALL, color=C_SUB, va="center", ha="right", zorder=5)
                ax.text(0.952, ry, status_txt, fontsize=FS_BODY, fontweight="bold", color=col, va="center", ha="right", zorder=5)
            if i < len(disp_targets) - 1:
                ax.plot([0.048, 0.952], [ry - step / 2.0, ry - step / 2.0], color=C_GRID, lw=0.9, zorder=3)

    # 하단 요약 1줄 (방어선 전체 나열 없음)
    ax.plot([0.048, 0.952], [0.195, 0.195], color=C_BORDER, lw=1.0, zorder=4)
    sum_parts = [f"정상 유지(여유 5% 초과) {n_safe}종목"]
    if rem_targets > 0:
        sum_parts.append(f"추가 점검 대상 {rem_targets}종목")
    ax.text(0.048, 0.148, "  ·  ".join(sum_parts), fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", zorder=5)
    ax.text(0.952, 0.148, f"점검 {len(check_targets)} + 정상 {n_safe} = {n_total}종목", fontsize=FS_SMALL, color=C_SUB, va="center", ha="right", zorder=5)

    _draw_footer(ax, "ATR = 최근 14주 평균 변동폭 · 1차 방어선(2.5×ATR) 이탈 시 근거 재점검")
    _record_chart_audit(
        ctx,
        chart_key=chart_key,
        displayed_rows=len(disp_targets),
        summary_count=n_safe + rem_targets,
        population_total=n_total,
        extra={"check_targets": len(check_targets), "safe": n_safe},
    )
    _save_fig(fig, out_path, ctx, chart_key=chart_key)


# ---------- 장표 4: 시장 폭 (코스피·코스닥 구분 + 기준선 대비 위치 · 핵심 수치 중복 표기 금지) ----------
def render_chart_market_breadth(ctx: dict, out_path: str, chart_key: str = "04_market_breadth"):
    fig, ax = _new_canvas()
    br = ctx["breadth_total"]
    kp, kq = ctx["kospi"], ctx["kosdaq"]
    pos_txt = "기준선 15% 아래" if br < 15.0 else "기준선 15% 위"

    _draw_header(
        ax,
        title="시장 폭",
        date_str=ctx["date_str"],
        sub_line=f"주봉 정배열 · {pos_txt}",
        ctx=ctx,
        chart_key=chart_key,
    )

    # 상단 히어로 수치 영역 (각 핵심 수치는 이 장표에서 단 1회만 표기)
    ax.text(0.048, 0.728, "전체 주봉 정배열", fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)
    ax.text(0.048, 0.658, f"{br:.1f}%", fontsize=FS_KPI, fontweight="bold", color=C_ACCENT if br < 15.0 else C_TXT, va="center", zorder=5)

    ax.text(0.380, 0.728, "코스피", fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)
    ax.text(0.380, 0.658, f"{ctx['breadth_kospi']:.1f}%", fontsize=FS_KPI - 6, fontweight="bold", color=C_TXT, va="center", zorder=5)

    ax.text(0.640, 0.728, "코스닥", fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)
    ax.text(0.640, 0.658, f"{ctx['breadth_kosdaq']:.1f}%", fontsize=FS_KPI - 6, fontweight="bold", color=C_TXT, va="center", zorder=5)

    ax.plot([0.048, 0.952], [0.592, 0.592], color=C_BORDER, lw=0.9, zorder=4)

    # 추세 라인 차트 (끝점 수치 중복 라벨 생략 — 동일 수치 반복 금지)
    bseries = ctx["breadth_series"][-40:]
    if len(bseries) >= 2:
        inset = fig.add_axes([0.085, 0.255, 0.860, 0.305], facecolor=C_BG)
        xs = np.arange(len(bseries))
        ys = np.array([float(x["alignedPct"]) for x in bseries])
        inset.plot(xs, ys, color=C_RULE, lw=2.8, zorder=4)
        inset.fill_between(xs, ys, 0, color=C_BORDER, alpha=0.20, zorder=3)
        inset.axhline(15.0, color=C_ACCENT, ls="--", lw=1.6, zorder=3)
        inset.scatter([xs[-1]], [ys[-1]], color=C_ACCENT, s=85, zorder=6)
        ymax = max(24.0, float(np.max(ys)) + 4.0)
        inset.set_ylim(0, ymax)
        inset.set_xlim(0, len(xs) - 1)
        tick_idx = sorted(set([0, len(xs) // 2, len(xs) - 1]))
        inset.set_xticks(tick_idx)
        inset.set_xticklabels([bseries[i]["time"][5:] for i in tick_idx], fontsize=17, color=C_MUTED)
        inset.tick_params(axis="y", labelsize=17, colors=C_MUTED)
        for sp in ("top", "right"):
            inset.spines[sp].set_visible(False)
        for sp in ("left", "bottom"):
            inset.spines[sp].set_color(C_BORDER)
        inset.grid(axis="y", color=C_GRID, lw=0.8)

    # 하단 지수·환율 1줄 요약 (얇은 구분선)
    ax.plot([0.048, 0.952], [0.195, 0.195], color=C_BORDER, lw=1.0, zorder=4)
    ax.text(
        0.048, 0.148,
        f"코스피 {kp['last']:,.2f} ({kp['chg']:+.2f}%)  ·  코스닥 {kq['last']:,.2f} ({kq['chg']:+.2f}%)",
        fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", ha="left", zorder=5,
    )

    fx = ctx.get("fx_1530")
    fx_txt = (
        f"원/달러 {fx['last']:,.1f}원 ({fx['diff_won']:+.1f}원, {fx['chg_pct']:+.2f}%, 서울외환시장 15:30 종가)"
        if (fx and fx.get("available"))
        else "원/달러 15:30 종가 미확보로 생략"
    )
    _draw_footer(ax, f"주봉 종가 확정 기준 · 점선 기준선 15% · {fx_txt}")
    _save_fig(fig, out_path, ctx, chart_key=chart_key)


# ---------- 4장 고정 오케스트레이터 ----------
FIXED_FOUR_CHARTS = (
    "01_entered_exited.png",
    "02_buy_band.png",
    "03_defense_check.png",
    "04_market_breadth.png",
)


def render_all_charts(ctx: dict, out_dir: str) -> list[str]:
    """장표 축소·고급화 규칙: 정확히 4장(진입·이탈, 매수밴드 안, 방어선 점검, 시장 폭) 고정 렌더링."""
    ctx["chart_texts"] = []
    ctx["chart_texts_by_key"] = {}
    ctx["chart_row_audits"] = []
    ctx["icon_renders"] = []
    ctx["plan_chart_count"] = 0

    files = list(FIXED_FOUR_CHARTS)
    render_chart_entered_exited(ctx, os.path.join(out_dir, files[0]), chart_key="01_entered_exited")
    render_chart_buy_band(ctx, os.path.join(out_dir, files[1]), chart_key="02_buy_band")
    render_chart_defense_check(ctx, os.path.join(out_dir, files[2]), chart_key="03_defense_check")
    render_chart_market_breadth(ctx, os.path.join(out_dir, files[3]), chart_key="04_market_breadth")

    ctx["chart_files"] = files
    return files


# ---------- 축약 원고 생성 (4문단 이내 · 문단당 1~2문장 · 맺음 홈피 안내 1회) ----------
HOMEPAGE_GUIDE_TEXT = "전체 종목과 종목별 수치는 모모포트에 정리해뒀다."
HOMEPAGE_DOMAIN = "momofort.com"
HOMEPAGE_URL = "https://momofort.com"


def build_title_and_verdict(ctx: dict) -> tuple[str, str]:
    title = f"{ctx['date_str']} 모모포트 기록"
    return title, ""


def build_post_markdown(ctx: dict) -> tuple[str, str]:
    """4문단 이내, 문단당 1~2문장 축약 원고. 장표 숫자 재나열 금지, 맺음은 홈피 안내 한 줄."""
    title = ctx["title"]
    entered = ctx["entered"]
    exited = ctx["exited"]
    in_band = [p for p in ctx["buy_plans"] if p["position"] == "in"]
    alerts = [s for s in ctx["candidate_stops"] if s["stop_status"] in ("breach", "border")]
    fx = ctx.get("fx_1530")

    paras = []

    # 문단 1: 진입·이탈 핵심 한 가지
    ex_part = f"이탈은 {len(exited)}종목이다." if exited else "이탈 종목은 없다."
    paras.append(
        f"오늘은 신규 진입 {len(entered)}종목이 들어왔고 유지 {len(ctx['staying'])}종목이 남았다. {ex_part}"
    )

    # 문단 2: 매수밴드 안 + 방어선 점검 핵심 한 가지
    band_part = f"B등급 초입 중 매수밴드 안은 {len(in_band)}종목이다." if in_band else "B등급 초입 중 매수밴드 안 종목은 없다."
    if alerts:
        al_names = ", ".join(s["name"] for s in alerts[:3])
        if len(alerts) > 3:
            al_names += f" 포함 {len(alerts)}종목"
        def_part = f"방어선 점검 대상({al_names})은 매도 전 근거를 다시 확인한다."
    else:
        def_part = "방어선 이탈이나 경계에 걸린 종목은 없다."
    paras.append(f"{band_part} {def_part}")

    # 문단 3: 시장 폭 위치 + 환율(확보 시)
    br_rel = "아래" if ctx["breadth_total"] < 15.0 else "위"
    fx_sent = (
        f" 원/달러는 {fx['last']:,.1f}원({fx['diff_won']:+.1f}원, 서울외환시장 15:30 종가)에 마감했다."
        if (fx and fx.get("available"))
        else ""
    )
    paras.append(
        f"시장 폭은 기준선 15% {br_rel}에 머물러 있다.{fx_sent}"
    )

    # 문단 4: 맺음 — 홈피 안내 한 줄 (링크 포함, 재촉 없는 톤, 단 1회)
    paras.append(f"{HOMEPAGE_GUIDE_TEXT} [{HOMEPAGE_DOMAIN}]({HOMEPAGE_URL})")

    lines = [f"# {title}", ""]
    for p in paras:
        lines.append(p)
        lines.append("")
    md = "\n".join(lines).strip() + "\n"

    html_parts = [f"<h2>{html.escape(title)}</h2>"]
    for idx, fn in enumerate(ctx["chart_files"], 1):
        html_parts.append(f'<p><img src="{html.escape(fn)}" alt="장표 {idx}" style="max-width:100%;height:auto;"></p>')
    for line in lines[2:]:
        s = line.strip()
        if not s:
            continue
        p_html = html.escape(s)
        p_html = re.sub(
            r"\[([^\]]+)\]\((https?://[^)]+)\)",
            r'<a href="\2" target="_blank" rel="noopener noreferrer">\1</a>',
            p_html,
        )
        p_html = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", p_html)
        html_parts.append(f"<p>{p_html}</p>")
    return md, "\n".join(html_parts) + "\n"


# ---------- 발행 전 검증 게이트 (v9 축소·고급화 게이트 + 기존 전체 게이트) ----------
def run_verification_gate(ctx: dict, md: str, momo: dict) -> dict:
    checks = []

    def add(name: str, passed: bool, detail: str):
        checks.append({"check": name, "passed": bool(passed), "detail": detail})

    meta = momo.get("meta") or {}
    add("price_session_closed", meta.get("priceSession") == "CLOSED", f"priceSession={meta.get('priceSession')}")
    add("price_date_match", meta.get("priceDate") == ctx["date_str"], f"priceDate={meta.get('priceDate')} vs {ctx['date_str']}")

    kp, kq = ctx["kospi"], ctx["kosdaq"]
    exp_prev = expected_prev_krx_trading_day(date.fromisoformat(ctx["date_str"])).isoformat()
    add("kospi_prev_trading_day", kp["prev_date"] == exp_prev, f"prev={kp['prev_date']} vs exp={exp_prev}")
    add("kosdaq_prev_trading_day", kq["prev_date"] == exp_prev, f"prev={kq['prev_date']} vs exp={exp_prev}")
    add("kospi_chg_recalc", abs(calc_pct_change(kp["last"], kp["prev"]) - kp["chg"]) < 1e-6, f"chg={kp['chg']}%")
    add("kosdaq_chg_recalc", abs(calc_pct_change(kq["last"], kq["prev"]) - kq["chg"]) < 1e-6, f"chg={kq['chg']}%")

    br = ctx["breadth_total"]
    add("breadth_series_last_date", bool(ctx["breadth_series"]) and ctx["breadth_series"][-1]["time"] == ctx["date_str"],
        f"last={ctx['breadth_series'][-1]['time'] if ctx['breadth_series'] else None}")
    add("breadth_range", 0.0 <= br <= 100.0, f"breadth={br}%")

    sc = momo.get("STAGE_COUNTS") or {}
    home_onset = int(sc.get("onset", 0))
    home_prog = int(sc.get("progress", 0)) + int(sc.get("warning", 0)) + int(sc.get("longterm", 0))
    home_total = home_onset + home_prog
    add(
        "homepage_stage_parity",
        (
            ctx["onset_count"] == home_onset
            and ctx["progress_count"] == home_prog
            and ctx["total_candidates"] == home_total
            and (len(ctx["entered"]) + len(ctx["staying"]) == home_total)
        ),
        f"ctx=({ctx['onset_count']}+{ctx['progress_count']}={ctx['total_candidates']}, in={len(ctx['entered'])}+stay={len(ctx['staying'])}) vs home=({home_onset}+{home_prog}={home_total})",
    )

    chart_files = ctx.get("chart_files") or []
    chart_blob = "\n".join(ctx.get("chart_texts") or [])
    by_key = ctx.get("chart_texts_by_key") or {}
    combined_text = chart_blob + "\n" + md

    # [v9 신규 게이트 1] 장표 수 정확히 4장 고정 (5장 이상이면 중단)
    add(
        "exact_four_charts",
        len(chart_files) == 4 and tuple(chart_files) == FIXED_FOUR_CHARTS,
        f"count={len(chart_files)}, files={chart_files}",
    )

    # [v9 신규 게이트 2] 유지 전체·방어선 전체·눌림 대기 전체 나열 장표 금지
    forbidden_list_slugs = ("staying", "buy_band_waiting", "defense_0", "defense_all", "plan_compare", "weekly_review")
    full_list_hits = [fn for fn in chart_files if any(tok in fn for tok in forbidden_list_slugs)]
    add("no_full_list_charts", len(full_list_hits) == 0, f"hits={full_list_hits}")

    # [v9 신규 게이트 3] 장표당 종목 행 <= 8개 및 표시 종목 수 + 요약 개수 = 모집단 총수
    row_audits = ctx.get("chart_row_audits") or []
    row_over = [a["chart_key"] for a in row_audits if a["displayed_rows"] > 8]
    parity_bad = [
        f"{a['chart_key']}({a['displayed_rows']}+{a['summary_count']}!={a['population_total']})"
        for a in row_audits
        if (a["displayed_rows"] + a["summary_count"]) != a["population_total"]
    ]
    add(
        "chart_max_8_rows_and_population_parity",
        len(row_audits) == 3 and len(row_over) == 0 and len(parity_bad) == 0,
        f"audits={len(row_audits)}, over8={row_over}, parity_bad={parity_bad}",
    )

    # [v9 신규 게이트 4] 홈피 안내 문구는 장표·원고 합쳐 정확히 1회 (0회 또는 2회 이상 중단)
    hp_visible = re.sub(r"\[([^\]]+)\]\(https?://[^)]+\)", r"\1", combined_text)
    hp_count = hp_visible.lower().count(HOMEPAGE_DOMAIN)
    add("homepage_guide_exact_once", hp_count == 1, f"momofort.com_count={hp_count}")

    # [v9 신규 게이트 5] 시장 폭 장표 내 핵심 수치 중복 표기 금지
    mb_texts = by_key.get("04_market_breadth") or []
    mb_blob = "\n".join(mb_texts)
    _br_vals = (f"{br:.1f}%", f"{ctx['breadth_kospi']:.1f}%", f"{ctx['breadth_kosdaq']:.1f}%")
    dup_metrics = {}
    for tok in set(_br_vals):
        allowed = sum(1 for v in _br_vals if v == tok)
        c = mb_blob.count(tok)
        if c > allowed:
            dup_metrics[tok] = f"{c}>{allowed}"
    add("no_duplicate_key_metric_in_breadth_chart", len(dup_metrics) == 0, f"dups={dup_metrics}")

    # [v9 신규 게이트 6] 원고 4문단 이내, 문단당 1~2문장, 계획 선언 금지
    post_paras = [p.strip() for p in md.split("\n\n")[1:] if p.strip()]
    long_paras = []
    for p in post_paras:
        cleaned_p = re.sub(r"https?://\S+", "", p)
        cleaned_p = cleaned_p.replace("momofort.com", "momofort")
        sents = [s for s in re.split(r"(?<=[.!?다])\s+", cleaned_p) if s.strip()]
        if len(sents) > 2:
            long_paras.append(len(sents))
    add(
        "post_max_4_paras_and_2_sentences",
        1 <= len(post_paras) <= 4 and len(long_paras) == 0,
        f"paras={len(post_paras)}, over_2_sent={long_paras}",
    )
    post_has_plan_decl = ("내일 할 것" in md) or ("내일 안 할 것" in md)
    add("post_no_plan_declaration", not post_has_plan_decl, f"has_plan_decl={post_has_plan_decl}")

    # 내부 문구 노출 전면 차단
    fn_blob = " ".join(chart_files)
    internal_hits = [
        pat for pat in INTERNAL_FORBIDDEN_PATTERNS
        if (pat in combined_text) or (pat in ctx.get("title", "")) or (pat in fn_blob)
    ]
    add("no_internal_text_exposure", len(internal_hits) == 0, f"hits={internal_hits}")

    # 뭉뚱그린 "외 N종목" 금지 (사실 요약 "유지 N종목" 등은 허용)
    omission_hits = re.findall(r"외\s*\d+\s*종목", chart_blob)
    add("no_vague_omission_pattern", len(omission_hits) == 0, f"hits={omission_hits}")

    # B등급 초입 명시 및 제외 종목군 표기 검증
    bb_blob = "\n".join(by_key.get("02_buy_band") or [])
    has_b_label = ("B등급 초입" in bb_blob) if bb_blob.strip() else True
    has_excl = ("제외" in bb_blob) if (ctx["onset_w_count"] + ctx["onset_spread_count"] > 0 and bb_blob.strip()) else True
    bare_onset_b = re.findall(rf"(?<!B등급 )초입\s*{ctx['onset_b_count']}\b", bb_blob) if ctx["onset_b_count"] != ctx["onset_count"] else []
    add(
        "b_grade_onset_explicitly_labeled",
        has_b_label and has_excl and len(bare_onset_b) == 0,
        f"has_b={has_b_label}, has_excl={has_excl}, bare={bare_onset_b}",
    )

    # 모모포트 대표 아이콘 자산 전 장표 동일 위치·크기 1회 반영 검증
    icon_renders = ctx.get("icon_renders") or []
    n_charts = len(chart_files)
    icon_sizes = {r["size_px"] for r in icon_renders}
    icon_positions = {tuple(r["pos"]) for r in icon_renders}
    icon_assets = {r["asset_file"] for r in icon_renders}
    icon_ok = (
        len(icon_renders) == n_charts
        and n_charts == 4
        and len(icon_sizes) == 1
        and 36 <= next(iter(icon_sizes)) <= 44
        and len(icon_positions) == 1
        and len(icon_assets) == 1
    )
    add(
        "icon_rendered_all_charts_uniform",
        icon_ok,
        f"rendered={len(icon_renders)}/{n_charts}, sizes={sorted(icon_sizes)}, assets={sorted(icon_assets)}",
    )

    # 금지 형용사/전망/훈계, 약어(RS/ATR) 정의 1회, 판정 표현 겹침 금지
    adj_hits = [w for w in COMMENT_FORBIDDEN_ADJECTIVES if w in combined_text]
    preach_hits = [w for w in COMMENT_FORBIDDEN_PREACHING if w in combined_text]
    add("comment_no_forbidden_adjectives_or_preaching", len(adj_hits) == 0 and len(preach_hits) == 0, f"adj={adj_hits}, preach={preach_hits}")

    rs_def_cnt = chart_blob.count("RS =")
    atr_def_cnt = chart_blob.count("ATR =")
    add("comment_abbrev_defined_once", rs_def_cnt <= 1 and atr_def_cnt <= 1, f"rs_def={rs_def_cnt}, atr_def={atr_def_cnt}")

    verdict_counts = {ph: combined_text.count(ph) for ph in VERDICT_PHRASES}
    verdict_over = {k: v for k, v in verdict_counts.items() if v > 1}
    add("verdict_phrase_combined_max_once", len(verdict_over) == 0, f"counts={verdict_counts}")

    unexplained_entry_breach = [
        s["name"] for s in ctx["all_states"]
        if s["is_entered"] and s["stop_status"] == "breach" and (
            not s.get("entry_breach_reason") or s["entry_breach_reason"] not in chart_blob
        )
    ]
    add("no_unexplained_entry_breach", len(unexplained_entry_breach) == 0, f"unexplained={unexplained_entry_breach}")

    zero_breach_hits = re.findall(r"[+-]?0\.0%\s*이탈|-0\.0%", combined_text)
    breach_math_ok = all((s["cur"] < s["stop"]) for s in ctx["candidate_stops"] if s["stop_status"] == "breach")
    add("stop_distance_zero_and_sign_guard", len(zero_breach_hits) == 0 and breach_math_ok, f"zero_hits={zero_breach_hits}")

    band_pos_bad, pull_recalc_bad = [], []
    pull_1dec_counts: dict[str, int] = {}
    buy_band_audit = []
    for p in ctx["buy_plans"]:
        cur, bl, bh, pos = p["cur"], p["band_low"], p["band_high"], p["position"]
        buy_band_audit.append({
            "ticker": p["ticker"], "name": p["name"], "population": p["population"],
            "cur": cur, "band_low": bl, "band_high": bh, "position": pos,
            "pull_pct": p["pull_pct"], "stop": p["stop"],
            "stop_dist_exact": p["stop_dist_exact"], "stop_status": p["stop_status"],
        })
        if pos == "in" and not (bl <= cur <= bh):
            band_pos_bad.append(f"{p['name']}(in)")
        elif pos == "above":
            if not (cur > bh):
                band_pos_bad.append(f"{p['name']}(above)")
            recalc = (bh - cur) / cur * 100.0 if cur > 0 else 0.0
            if p["pull_pct"] is None or abs(recalc - p["pull_pct"]) > 0.05:
                pull_recalc_bad.append(f"{p['name']}")
            k1 = f"{recalc:.1f}"
            pull_1dec_counts[k1] = pull_1dec_counts.get(k1, 0) + 1
        elif pos == "below" and not (cur < bl or (p["stop"] > 0 and cur < p["stop"])):
            band_pos_bad.append(f"{p['name']}(below)")

    add("buy_band_position_consistency", len(band_pos_bad) == 0, f"bad={band_pos_bad}")
    add("pullback_distance_recalc_005p", len(pull_recalc_bad) == 0, f"bad={pull_recalc_bad}")
    repeated_pulls = {k: v for k, v in pull_1dec_counts.items() if v >= 4}
    add("pullback_no_4plus_repeat", len(repeated_pulls) == 0, f"repeated={repeated_pulls}")

    stamp_hits = [st for st in STAMP_FORBIDDEN_TEXTS if st in chart_blob]
    add("no_top_right_stamps", len(stamp_hits) == 0, f"hits={stamp_hits}")

    br_token = f"{br:.1f}%"
    charts_with_br = [k for k, texts in by_key.items() if br_token in "\n".join(texts)]
    add("breadth_only_in_one_chart", len(charts_with_br) <= 1, f"charts_with_{br_token}={charts_with_br}")

    fx = ctx.get("fx_1530")
    if fx and fx.get("available"):
        fx_printed = f"{fx['last']:,.1f}원" in md and f"{fx['diff_won']:+.1f}원" in md
        add("fx_1530_external_crosscheck", fx["ext_diff_pct"] <= 0.5, f"diff={fx['ext_diff_pct']}%")
        add("fx_1530_in_post", fx_printed, f"{fx['last']:,.1f}원")
    else:
        add("fx_omitted_when_unavailable", "원/달러" not in md, f"reason={fx.get('reason') if fx else 'none'}")

    bad_tokens = ["NaN", "undefined", "None", "null", "교육용 자료", "장중 스냅샷"]
    found_bad = [t for t in bad_tokens if t in combined_text]
    add("no_broken_or_forbidden_tokens", len(found_bad) == 0, f"found={found_bad}")
    has_emoji = bool(re.search(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", combined_text))
    add("no_emoji_in_post", not has_emoji, f"has_emoji={has_emoji}")

    def _scan_privacy(text: str) -> list[str]:
        cleaned = text
        for allow in PRIVACY_ALLOWED_CONTEXTS:
            cleaned = cleaned.replace(allow, "")
        return [w for w in PRIVACY_FORBIDDEN_WORDS if w in cleaned]

    add("privacy_no_forbidden_in_post", len(_scan_privacy(md)) == 0, f"hits={_scan_privacy(md)}")
    add("privacy_no_forbidden_in_charts", len(_scan_privacy(chart_blob)) == 0, f"hits={_scan_privacy(chart_blob)}")
    fn_priv_hits = [fn for fn in chart_files if any(tok in fn.lower() for tok in PRIVACY_FILENAME_FORBIDDEN)]
    add("privacy_no_forbidden_in_filenames", len(fn_priv_hits) == 0, f"hits={fn_priv_hits}")
    has_holdings_path = ("holdings" in ctx) or hasattr(sys.modules[__name__], "extract_my_positions")
    add("privacy_no_holdings_data_path", not has_holdings_path, f"clean={not has_holdings_path}")

    page_badge_hits = [t for t in (ctx.get("chart_texts") or []) if re.fullmatch(r"\d+\s*/\s*[4567]", t)]
    add("journal_paper_theme_and_no_badge", C_BG.upper() == "#FCFBF8" and C_ACCENT.upper() == "#D94E1F" and len(page_badge_hits) == 0, f"bg={C_BG}")
    generic_hits = [g for g in GENERIC_METRIC_FORBIDDEN if g in combined_text]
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
            "onset_b_count": ctx["onset_b_count"],
            "onset_w_count": ctx["onset_w_count"],
            "onset_spread_count": ctx["onset_spread_count"],
            "progress_count": ctx["progress_count"],
            "progress_pure_count": ctx["progress_pure_count"],
            "progress_warning_count": ctx["progress_warning_count"],
            "progress_longterm_count": ctx["progress_longterm_count"],
            "total_candidates": ctx["total_candidates"],
            "entered_count": len(ctx["entered"]),
            "staying_count": len(ctx["staying"]),
            "exited_count": len(ctx["exited"]),
            "in_band_count": ctx["in_band_count"],
            "waiting_count": ctx["waiting_count"],
            "below_count": ctx["below_count"],
        },
        "chart_row_audits": row_audits,
        "icon_audit": {
            "asset_file": icon_renders[0]["asset_file"] if icon_renders else None,
            "size_px": icon_renders[0]["size_px"] if icon_renders else None,
            "charts_rendered": len(icon_renders),
        },
        "internal_pattern_scan": {
            "checked_patterns": list(INTERNAL_FORBIDDEN_PATTERNS),
            "hits": internal_hits,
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
        "onset_b_count": unified["onset_b_count"],
        "onset_w_count": unified["onset_w_count"],
        "onset_spread_count": unified["onset_spread_count"],
        "progress_count": len(unified["progress_states"]),
        "progress_pure_count": unified["progress_pure_count"],
        "progress_warning_count": unified["progress_warning_count"],
        "progress_longterm_count": unified["progress_longterm_count"],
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
        "icon_renders": [],
        "plan_chart_count": 0,
        "chart_files": [],
        "chart_texts": [],
        "chart_texts_by_key": {},
    }
    ctx["plan"] = build_daily_plan(ctx)
    hist_list = history if history is not None else []
    ctx["plan_compare"] = compare_with_yesterday(ctx, hist_list)

    title, verdict = build_title_and_verdict(ctx)
    ctx["title"] = title
    ctx["verdict_line"] = verdict
    return ctx


def make_history_record(ctx: dict) -> dict:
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
    }


def main():
    parser = argparse.ArgumentParser(description="MOMOFORT 숫자보장 장표 생성기 v7")
    parser.add_argument("--out", default="output", help="출력 루트 디렉토리")
    parser.add_argument("--date", default="", help="대상 거래일 YYYY-MM-DD (기본: 오늘 KST)")
    parser.add_argument("--history", default="journal_history.json", help="전일 계획 대조용 기록 JSON 경로")
    parser.add_argument("--force-friday", action="store_true", help="금요일 주간 복기 포함 강제 생성")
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

    render_all_charts(ctx, staging_dir)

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

    print(f"[OK] {date_str} 숫자보장 장표 생성·검증 완료 ({report['passed_checks']}/{report['total_checks']} PASSED, 장표 {len(ctx['chart_files'])}장) -> {final_dir}")


if __name__ == "__main__":
    main()
