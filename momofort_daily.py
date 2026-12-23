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
GENERIC_METRIC_FORBIDDEN = ("밸류에이션", "업종 강세", "업종 약세")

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
def fetch_momofort(local_path: str = "data.json") -> dict:
    """체크아웃된 로컬 data.json을 우선 읽어 GitHub Pages/CDN 배포 지연(레이스)을 방지하고, 없으면 웹 URL로 fallback."""
    candidates = [local_path, os.path.join(os.path.dirname(os.path.abspath(__file__)), "data.json")]
    for cand in candidates:
        if cand and os.path.isfile(cand):
            try:
                with open(cand, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict) and data.get("meta"):
                    return data
            except Exception:
                pass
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


def fetch_stock_close_fallback(ticker: str, target_date: str = "") -> float:
    """개별 종목 현재가가 0원일 때 Naver fchart에서 최근 종가를 재조회 (실패 시 0.0)."""
    tk = re.sub(r"[^0-9A-Za-z]", "", str(ticker or ""))
    if not tk or len(tk) != 6:
        return 0.0
    try:
        rows = fetch_naver_fchart(tk, count=10)
        if not rows:
            return 0.0
        if target_date:
            filtered = [r for r in rows if r["date"] <= target_date and (r.get("c") or 0) > 0]
            if filtered:
                return float(filtered[-1]["c"])
        valid = [r for r in rows if (r.get("c") or 0) > 0]
        return float(valid[-1]["c"]) if valid else 0.0
    except Exception:
        return 0.0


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
HOMEPAGE_PROGRESS_STAGES = ("progress",)  # [v82.22 P1-2] 브리핑 '진행' 정의와 통일 (경계·장기는 별도 집계)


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
    """홈피·브리핑 stage 기준 통일:
    - 초입: stage == 'onset'
    - 진행: stage == 'progress'
    - 경계: stage == 'warning'
    - 장기: stage == 'longterm'
    """
    raw_stage = str(stock.get("stage") or "")
    if raw_stage == "onset":
        return "초입"
    if raw_stage == "progress":
        return "진행"
    if raw_stage == "warning":
        return "경계"
    if raw_stage == "longterm":
        return "장기"
    return "진행"


def validate_population_consistency(
    prev_count: int | None,
    entered_count: int,
    exited_count: int,
    today_count: int,
    stage_moved_out: int = 0,
    stage_moved_in: int = 0,
) -> dict:
    """[v82.22 P1-2] '전일 + 들어옴 - 나감 = 오늘' 동일 모집단 정합성 검증 (불일치 시 발행 중단)."""
    if prev_count is None:
        return {"ok": True, "skipped": True, "expected": today_count, "actual": today_count, "diff": 0}
    expected = int(prev_count) + int(entered_count) + int(stage_moved_in) - int(exited_count) - int(stage_moved_out)
    diff = int(today_count) - expected
    return {
        "ok": diff == 0,
        "skipped": False,
        "prev": int(prev_count),
        "entered": int(entered_count),
        "stage_moved_in": int(stage_moved_in),
        "stage_moved_out": int(stage_moved_out),
        "exited": int(exited_count),
        "expected": expected,
        "actual": int(today_count),
        "diff": diff,
    }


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
    raw_neg_stripped = raw.replace("이탈신호 없음", "").replace("이탈 신호 없음", "")
    to_stage = str(item.get("toStage") or "").lower()
    mdd_m = re.search(r"MDD\s*\d+%", raw)

    # 정배열 유지 + 건강도 경계(warning 전환)는 '정배열 붕괴'가 아님
    if ("정배열 유지" in raw) and ("건강도 경계" in raw or to_stage == "warning"):
        if mdd_m:
            return f"정배열 유지 · 건강도 경계({mdd_m.group(0)})"
        return "정배열 유지 · 건강도 경계"

    parts = []
    if "방어선" in raw or "손절" in raw:
        parts.append("방어선 이탈")
    if ("정배열 유지" not in raw) and ("정배열" in raw_neg_stripped) and (
        "붕괴" in raw_neg_stripped or "이탈" in raw_neg_stripped or "미달" in raw_neg_stripped
    ):
        parts.append("정배열 붕괴")
    if "등급" in raw:
        parts.append("등급 하락")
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
        cur_price = (
            _num(st.get("price"))
            or _num(st.get("lastClose"))
            or _num(st.get("priceText"))
            or _num(item.get("price"))
            or _num(item.get("lastClose"))
            or 0.0
        )
        out.append({
            "ticker": tk,
            "name": str(item.get("name") or st.get("name") or ""),
            "cur": float(cur_price or 0.0),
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
            if (st.get("cur") or 0) > 0:
                e["cur"] = float(st["cur"])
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
    progress_pure_count = len(progress_states)
    progress_warning_count = sum(1 for s in states if s["raw_stage"] == "warning")
    progress_longterm_count = sum(1 for s in states if s["raw_stage"] == "longterm")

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
    raw_neg_stripped = raw.replace("이탈신호 없음", "").replace("이탈 신호 없음", "")
    to_stage = str(item.get("toStage") or "").lower()
    if "방어선" in raw or "손절" in raw:
        return "방어선"
    if ("정배열 유지" in raw) and ("건강도 경계" in raw or to_stage == "warning"):
        return "경계"
    if ("정배열 유지" not in raw) and ("정배열" in raw_neg_stripped) and (
        "붕괴" in raw_neg_stripped or "이탈" in raw_neg_stripped or "미달" in raw_neg_stripped
    ):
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


# ---------- 상위 종목 선별 (단일 장표용 · 최대 6~8행 · 중복 제거) ----------
def select_top_stocks(ctx: dict, max_rows: int = 6) -> list[dict]:
    """신규 진입 → B등급 매수밴드 안(RS 순) → 눌림 대기(RS 순) 순으로 상위 종목만 선별한다."""
    rows: list[dict] = []
    seen: set[str] = set()

    plan_by_ticker = {p["ticker"]: p for p in ctx.get("buy_plans") or []}
    state_by_ticker = {s["ticker"]: s for s in ctx.get("all_states") or []}
    target_date = str(ctx.get("date_str") or "")

    def _make_row(tag: str, state: dict, plan: dict | None) -> dict | None:
        tk = state["ticker"]
        full_st = state_by_ticker.get(tk) or {}
        cur = float(
            (plan["cur"] if plan and (plan.get("cur") or 0) > 0 else 0.0)
            or (state.get("cur") or 0.0)
            or (full_st.get("cur") or 0.0)
        )
        if cur <= 0:
            cur = fetch_stock_close_fallback(tk, target_date)
        if cur <= 0:
            return None
        grade = str(state.get("grade") or (plan.get("grade") if plan else "") or full_st.get("grade") or "B")
        disp_tag = f"신규·{grade}" if (tag == "신규" and grade and grade != "B") else tag
        return {
            "tag": disp_tag,
            "base_tag": tag,
            "grade": grade,
            "ticker": tk,
            "name": state["name"],
            "rs": int(state.get("rs") or full_st.get("rs") or 0),
            "align_weeks": int(state.get("align_weeks") or full_st.get("align_weeks") or 0),
            "cur": cur,
            "band_low": plan["band_low"] if plan else None,
            "band_high": plan["band_high"] if plan else None,
            "position": plan["position"] if plan else None,
            "pull_pct": plan["pull_pct"] if plan else None,
            "stop_dist_display": state.get("stop_dist_display") or full_st.get("stop_dist_display") or (plan["stop_dist_display"] if plan else "—"),
            "stop_status": state.get("stop_status") or full_st.get("stop_status") or (plan["stop_status"] if plan else "safe"),
            "entry_breach_reason": state.get("entry_breach_reason") or full_st.get("entry_breach_reason") or "",
        }

    # 1) 신규 진입 최우선 (RS 내림차순, 최대 4개 · 0원 종목 제외)
    entered_sorted = sorted(ctx.get("entered") or [], key=lambda s: (0 if s.get("stop_status") == "breach" else 1, -int(s.get("rs") or 0), s["name"]))
    for st in entered_sorted[:4]:
        if len(rows) >= max_rows:
            break
        row = _make_row("신규", st, plan_by_ticker.get(st["ticker"]))
        if row is None:
            continue
        seen.add(st["ticker"])
        rows.append(row)

    # 2) B등급 매수밴드 안 (RS 내림차순)
    in_band_sorted = sorted(
        [p for p in (ctx.get("buy_plans") or []) if p["position"] == "in" and p["ticker"] not in seen],
        key=lambda p: (-int(p.get("rs") or 0), p["name"]),
    )
    for p in in_band_sorted:
        if len(rows) >= max_rows:
            break
        row = _make_row("밴드 안", p, p)
        if row is None:
            continue
        seen.add(p["ticker"])
        rows.append(row)

    # 3) 여유 슬롯이 있으면 눌림 대기 RS 상위 종목으로 채움
    waiting_sorted = sorted(
        [p for p in (ctx.get("buy_plans") or []) if p["position"] == "above" and p["ticker"] not in seen],
        key=lambda p: (-int(p.get("rs") or 0), p["name"]),
    )
    for p in waiting_sorted:
        if len(rows) >= max_rows:
            break
        row = _make_row("눌림 대기", p, p)
        if row is None:
            continue
        seen.add(p["ticker"])
        rows.append(row)

    return rows


# ---------- 장표 1: 오늘의 모모포트 요약 (4대 핵심 숫자 + 한 줄 판정 · 데이 모드 무번호) ----------
def render_chart_today_overview(ctx: dict, out_path: str, chart_key: str = "01_today_overview"):
    fig, ax = _new_canvas()
    n_onset = ctx["onset_count"]
    n_prog = ctx["progress_count"]
    n_warn = int(ctx.get("progress_warning_count", 0))
    n_long = int(ctx.get("progress_longterm_count", 0))
    n_total = ctx["total_candidates"]
    n_in = len(ctx["entered"])
    n_stay = len(ctx["staying"])
    n_out = len(ctx["exited"])
    n_in_band = ctx["in_band_count"]
    n_wait = ctx["waiting_count"]

    stops = ctx["candidate_stops"]
    n_breach = sum(1 for s in stops if s["stop_status"] == "breach")
    n_border = sum(1 for s in stops if s["stop_status"] == "border")
    n_near = sum(1 for s in stops if s["stop_status"] == "near" or (s["stop_status"] == "safe" and abs(float(s.get("stop_dist_exact", 99.0))) <= 5.0))
    n_check = n_breach + n_border + n_near
    n_safe = max(0, len(stops) - n_check)

    _draw_header(
        ax,
        title="오늘의 모모포트 요약",
        date_str=ctx["date_str"],
        sub_line=ctx.get("verdict_line") or f"초입 {n_onset} · 진행 {n_prog} · 경계 {n_warn} · 장기 {n_long}",
        ctx=ctx,
        chart_key=chart_key,
    )

    # 2x2 핵심 지표 그리드 (넉넉한 여백, 얇은 테두리)
    tiles = [
        (0.048, 0.515, 0.435, 0.235, "모집단 (초입·진행·경계·장기)", f"{n_total}종목", f"초입 {n_onset} · 진행 {n_prog} · 경계 {n_warn} · 장기 {n_long}", C_TXT),
        (0.517, 0.515, 0.435, 0.235, "신규 진입 / 규칙 이탈", f"+{n_in}  /  -{n_out}", f"기존 유지 {n_stay}종목", C_ACCENT if n_in > 0 else C_TXT),
        (0.048, 0.250, 0.435, 0.235, "B등급 매수밴드 안", f"{n_in_band}종목", f"눌림 대기 {n_wait}종목 · B등급 초입 {ctx['onset_b_count']}종목", C_ACCENT if n_in_band > 0 else C_TXT),
        (0.517, 0.250, 0.435, 0.235, "방어선 점검 (5% 이내)", f"{n_check}종목", f"이탈 {n_breach} · 경계 {n_border} · 정상 여유 {n_safe}", C_ACCENT if (n_breach + n_border) > 0 else C_TXT),
    ]
    for x, y, w, h, label, val, sub, col in tiles:
        _card(ax, x, y, w, h, fc=C_CARD, ec=C_BORDER, lw=1.1, radius=0.010)
        ax.text(x + 0.024, y + h - 0.046, label, fontsize=FS_SMALL, color=C_SUB, va="center", ha="left", zorder=5)
        ax.text(x + 0.024, y + h * 0.47, val, fontsize=FS_KPI - 2, fontweight="bold", color=col, va="center", ha="left", zorder=5)
        ax.text(x + 0.024, y + 0.042, sub, fontsize=FS_SMALL, color=C_MUTED, va="center", ha="left", zorder=5)

    # 하단 요약 1줄 (신규 진입 · 이탈 핵심)
    ax.plot([0.048, 0.952], [0.205, 0.205], color=C_BORDER, lw=1.0, zorder=4)
    if ctx["entered"]:
        in_names = ", ".join(e["name"] for e in ctx["entered"][:4])
        in_tail = f" 등 총 {n_in}종목" if n_in > 4 else ""
        in_line = f"신규 진입: {in_names}{in_tail}"
    else:
        in_line = "신규 진입: 없음"
    if ctx["exited"]:
        ex_names = ", ".join(e["name"] for e in ctx["exited"][:3])
        ex_tail = f" 등 총 {n_out}종목" if n_out > 3 else ""
        ex_line = f"규칙 이탈: {ex_names}{ex_tail}"
    else:
        ex_line = "규칙 이탈: 없음"

    ax.text(0.048, 0.152, f"{in_line}   |   {ex_line}", fontsize=FS_SMALL, fontweight="bold", color=C_TXT, va="center", ha="left", zorder=5)
    _draw_footer(ax, "모모포트 규칙 기준 · 주봉 종가 확정 데이터")
    _save_fig(fig, out_path, ctx, chart_key=chart_key)


# ---------- 장표 2: 오늘의 상위 종목 (단일 장표 · 상위 종목만 선별 · 나머지 momofort.com 안내) ----------
def render_chart_top_stocks(ctx: dict, out_path: str, chart_key: str = "02_top_stocks"):
    fig, ax = _new_canvas()
    rows = select_top_stocks(ctx, max_rows=6)
    ctx["top_stocks_rows"] = rows
    n_total = ctx["total_candidates"]
    rem = max(0, n_total - len(rows))
    plans = ctx["buy_plans"]

    excl_parts = []
    if ctx["onset_w_count"] > 0:
        excl_parts.append(f"W등급 {ctx['onset_w_count']}")
    if ctx["onset_spread_count"] > 0:
        excl_parts.append(f"이격 {ctx['onset_spread_count']}")
    excl_txt = ", ".join(excl_parts) + " 제외" if excl_parts else "제외 없음"

    non_b_rows = [r for r in rows if r.get("grade") and r.get("grade") != "B"]
    if non_b_rows:
        non_b_labels = "·".join(
            f"{g}등급" if g in ("W", "A", "B", "C") else g
            for g in dict.fromkeys(r["grade"] for r in non_b_rows)
        )
        sub_line = f"신규 진입({non_b_labels} 포함) + B등급 초입 {len(plans)}종목 · 상위 {len(rows)}종목"
        footer_pop = f"매수밴드 기준: B등급 초입 {len(plans)}종목({excl_txt})"
    else:
        sub_line = f"B등급 초입 {len(plans)}종목 기준 · 상위 {len(rows)}종목 선별"
        footer_pop = f"B등급 초입 {len(plans)}종목({excl_txt})"

    _draw_header(
        ax,
        title="오늘의 상위 종목",
        date_str=ctx["date_str"],
        sub_line=sub_line,
        ctx=ctx,
        chart_key=chart_key,
    )

    if not rows:
        ax.text(0.500, 0.500, "조건에 해당하는 상위 종목 없음", fontsize=FS_HEAD, fontweight="bold", color=C_SUB, va="center", ha="center", zorder=5)
    else:
        # 칼럼 헤더
        ax.text(0.048, 0.745, "구분 · 종목명", fontsize=FS_SMALL, color=C_MUTED, va="center", ha="left", zorder=5)
        ax.text(0.382, 0.745, "RS · 주차", fontsize=FS_SMALL, color=C_MUTED, va="center", ha="left", zorder=5)
        ax.text(0.795, 0.745, "현재가 · 매수밴드", fontsize=FS_SMALL, color=C_MUTED, va="center", ha="right", zorder=5)
        ax.text(0.952, 0.745, "방어선", fontsize=FS_SMALL, color=C_MUTED, va="center", ha="right", zorder=5)
        ax.plot([0.048, 0.952], [0.715, 0.715], color=C_BORDER, lw=0.9, zorder=4)

        avail_h = 0.460
        step = min(0.084, avail_h / max(len(rows), 1))
        y0 = 0.668
        for i, r in enumerate(rows):
            ry = y0 - i * step
            tag = r["tag"]
            base_tag = r.get("base_tag") or tag
            tag_col = C_ACCENT if base_tag in ("신규", "밴드 안") else C_SUB
            stop_col = C_ACCENT if r["stop_status"] in ("breach", "border") else C_TXT

            if r["position"] == "in" and r["band_low"] and r["band_high"]:
                price_txt = f"{r['cur']:,.0f}원  (밴드 {r['band_low']:,}~{r['band_high']:,})"
            elif r["position"] == "above" and r["band_high"] and r["pull_pct"] is not None:
                price_txt = f"{r['cur']:,.0f}원  (상단 {r['band_high']:,} · {r['pull_pct']:+.1f}%)"
            else:
                price_txt = f"{r['cur']:,.0f}원"

            reason_line = r.get("entry_breach_reason") if (base_tag == "신규" and r["stop_status"] == "breach") else ""
            y_main = ry + 0.012 if reason_line else ry
            x_name = 0.168

            ax.text(0.048, y_main, f"[{tag}]", fontsize=FS_SMALL, fontweight="bold", color=tag_col, va="center", ha="left", zorder=5)
            ax.text(x_name, y_main, r["name"], fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", ha="left", zorder=5)
            ax.text(0.382, y_main, f"RS {r['rs']} · {r['align_weeks']}주차", fontsize=FS_SMALL, color=C_SUB, va="center", ha="left", zorder=5)
            ax.text(0.795, y_main, price_txt, fontsize=FS_SMALL, color=C_SUB, va="center", ha="right", zorder=5)
            ax.text(0.952, y_main, r["stop_dist_display"], fontsize=FS_BODY, fontweight="bold", color=stop_col, va="center", ha="right", zorder=5)

            if reason_line:
                ax.text(x_name, ry - 0.018, reason_line, fontsize=15, color=C_ACCENT, va="center", ha="left", zorder=5)

            if i < len(rows) - 1:
                ax.plot([0.048, 0.952], [ry - step / 2.0, ry - step / 2.0], color=C_GRID, lw=0.9, zorder=3)

    # 하단 모집단 대조 + 홈페이지 유도 1줄
    ax.plot([0.048, 0.952], [0.205, 0.205], color=C_BORDER, lw=1.0, zorder=4)
    ax.text(
        0.048, 0.152,
        f"표시 {len(rows)}종목 · 나머지 {rem}종목 (초입 {ctx['onset_count']} · 진행 {ctx['progress_count']} · 경계 {ctx.get('progress_warning_count', 0)} · 장기 {ctx.get('progress_longterm_count', 0)} = 총 {n_total}종목)",
        fontsize=FS_SMALL, fontweight="bold", color=C_TXT, va="center", ha="left", zorder=5,
    )
    ax.text(
        0.952, 0.152,
        "나머지 종목은 momofort.com에서 확인",
        fontsize=FS_SMALL, fontweight="bold", color=C_ACCENT, va="center", ha="right", zorder=5,
    )

    _draw_footer(
        ax,
        f"RS = 시장 대비 상대강도(1~99) · ATR = 최근 14주 평균 변동폭 · {footer_pop}",
    )
    _record_chart_audit(
        ctx,
        chart_key=chart_key,
        displayed_rows=len(rows),
        summary_count=rem,
        population_total=n_total,
        extra={"in_band": ctx["in_band_count"], "waiting": ctx["waiting_count"], "below": ctx["below_count"]},
    )
    _save_fig(fig, out_path, ctx, chart_key=chart_key)


# ---------- 장표 3: 시장 폭 · 시장 배경 (코스피·코스닥 구분 + 시장 체온 + 지수·환율) ----------
def render_chart_market_breadth(ctx: dict, out_path: str, chart_key: str = "03_market_breadth"):
    fig, ax = _new_canvas()
    br = ctx["breadth_total"]
    kp, kq = ctx["kospi"], ctx["kosdaq"]
    pos_txt = "기준선 15% 아래" if br < 15.0 else "기준선 15% 위"

    _draw_header(
        ax,
        title="시장 폭 · 시장 배경",
        date_str=ctx["date_str"],
        sub_line=f"주봉 정배열 · {pos_txt}",
        ctx=ctx,
        chart_key=chart_key,
    )

    # 상단 히어로 수치 4열 (각 핵심 수치는 이 장표에서 단 1회만 표기)
    ax.text(0.048, 0.728, "전체 주봉 정배열", fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)
    ax.text(0.048, 0.658, f"{br:.1f}%", fontsize=FS_KPI, fontweight="bold", color=C_ACCENT if br < 15.0 else C_TXT, va="center", zorder=5)

    ax.text(0.320, 0.728, "코스피", fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)
    ax.text(0.320, 0.658, f"{ctx['breadth_kospi']:.1f}%", fontsize=FS_KPI - 6, fontweight="bold", color=C_TXT, va="center", zorder=5)

    ax.text(0.540, 0.728, "코스닥", fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)
    ax.text(0.540, 0.658, f"{ctx['breadth_kosdaq']:.1f}%", fontsize=FS_KPI - 6, fontweight="bold", color=C_TXT, va="center", zorder=5)

    ax.text(0.760, 0.728, "시장 체온", fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)
    ax.text(0.760, 0.658, f"{ctx['market_temp']:.1f}pt", fontsize=FS_KPI - 6, fontweight="bold", color=C_TXT, va="center", zorder=5)

    ax.plot([0.048, 0.952], [0.592, 0.592], color=C_BORDER, lw=0.9, zorder=4)

    # 40주 추세 라인 차트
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

    # 하단 지수·환율 1줄 요약
    ax.plot([0.048, 0.952], [0.195, 0.195], color=C_BORDER, lw=1.0, zorder=4)
    ax.text(
        0.048, 0.148,
        f"코스피 {kp['last']:,.2f} ({kp['chg']:+.2f}%, {sign_word(kp['chg'])})  ·  코스닥 {kq['last']:,.2f} ({kq['chg']:+.2f}%, {sign_word(kq['chg'])})",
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


# ---------- 장표 4 (금요일 전용): 주간 신호 기록 ----------
def render_chart_signal_record(ctx: dict, out_path: str, chart_key: str = "04_signal_record"):
    fig, ax = _new_canvas()
    sv = ctx["signal_verify"]
    live, retro = sv["live"], sv["retro"]

    _draw_header(
        ax,
        title="주간 신호 기록",
        date_str=ctx["date_str"],
        sub_line="금요일 주봉 확정 기준 · 실측과 소급 분리",
        ctx=ctx,
        chart_key=chart_key,
    )

    _card(ax, 0.048, 0.310, 0.435, 0.415, fc=C_CARD, ec=C_BORDER, lw=1.1, radius=0.010)
    ax.text(0.074, 0.675, "실측 기록 (라이브 누적)", fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)
    ax.text(0.074, 0.565, f"{live['n']}건", fontsize=FS_KPI, fontweight="bold", color=C_ACCENT, va="center", zorder=5)
    l5 = f"{live['med_d5']:+.2f}%" if live.get("med_d5") is not None else "표본 누적 중"
    l20 = f"{live['med_d20']:+.2f}%" if live.get("med_d20") is not None else "표본 누적 중"
    ax.text(0.074, 0.440, f"D+5 중앙값: {l5}", fontsize=FS_BODY, color=C_TXT, va="center", zorder=5)
    ax.text(0.074, 0.375, f"D+20 중앙값: {l20}", fontsize=FS_BODY, color=C_TXT, va="center", zorder=5)

    _card(ax, 0.517, 0.310, 0.435, 0.415, fc=C_CARD, ec=C_BORDER, lw=1.1, radius=0.010)
    ax.text(0.543, 0.675, "소급 참고 (기술 조건 재현)", fontsize=FS_SMALL, color=C_SUB, va="center", zorder=5)
    ax.text(0.543, 0.565, f"{retro['n']}건", fontsize=FS_KPI, fontweight="bold", color=C_TXT, va="center", zorder=5)
    r5 = f"{retro['med_d5']:+.2f}%" if retro.get("med_d5") is not None else "—"
    r20 = f"{retro['med_d20']:+.2f}%" if retro.get("med_d20") is not None else "—"
    ax.text(0.543, 0.440, f"D+5 중앙값: {r5}", fontsize=FS_BODY, color=C_TXT, va="center", zorder=5)
    ax.text(0.543, 0.375, f"D+20 중앙값: {r20}", fontsize=FS_BODY, color=C_TXT, va="center", zorder=5)

    ax.text(
        0.048, 0.215,
        "실측과 소급은 섞어 보지 않으며, 손실 구간까지 삭제 없이 그대로 남긴다.",
        fontsize=FS_BODY, fontweight="bold", color=C_TXT, va="center", ha="left", zorder=5,
    )
    _draw_footer(ax, "금요일 주봉 확정 기준 · 과거 기록은 미래 수익을 보장하지 않음")
    _save_fig(fig, out_path, ctx, chart_key=chart_key)


# ---------- 장표 오케스트레이터 (평일 3장 · 금요일 4장 · 상위 종목 단일 장표) ----------
WEEKDAY_CHARTS = (
    "01_today_overview.png",
    "02_top_stocks.png",
    "03_market_breadth.png",
)
FRIDAY_CHARTS = WEEKDAY_CHARTS + ("04_signal_record.png",)


def render_all_charts(ctx: dict, out_dir: str) -> list[str]:
    """v10 확정 형식: 요약 + 상위 종목 단일 장표 + 시장 폭(금요일은 신호 기록 추가)."""
    ctx["chart_texts"] = []
    ctx["chart_texts_by_key"] = {}
    ctx["chart_row_audits"] = []
    ctx["icon_renders"] = []
    ctx["plan_chart_count"] = 0

    files = list(FRIDAY_CHARTS if ctx.get("is_friday") else WEEKDAY_CHARTS)
    render_chart_today_overview(ctx, os.path.join(out_dir, files[0]), chart_key="01_today_overview")
    render_chart_top_stocks(ctx, os.path.join(out_dir, files[1]), chart_key="02_top_stocks")
    render_chart_market_breadth(ctx, os.path.join(out_dir, files[2]), chart_key="03_market_breadth")
    if ctx.get("is_friday"):
        render_chart_signal_record(ctx, os.path.join(out_dir, files[3]), chart_key="04_signal_record")

    ctx["chart_files"] = files
    return files


# ---------- v4 기준 원고 생성 (현재 네이버 블로그 글밥 유지 + 홈피 안내 1줄 + 보유 비공개) ----------
HOMEPAGE_DOMAIN = "momofort.com"
HOMEPAGE_URL = "https://momofort.com"
HOMEPAGE_GUIDE_LINE = (
    "이번 글에서는 상위 종목 위주로만 추렸다. "
    f"나머지 전체 종목과 종목별 매수밴드·방어선 수치는 모모포트 홈페이지([{HOMEPAGE_DOMAIN}]({HOMEPAGE_URL}))에서 확인할 수 있다."
)


def build_title_and_verdict(ctx: dict) -> tuple[str, str]:
    n_in = len(ctx["entered"])
    n_out = len(ctx["exited"])
    br = ctx["breadth_total"]
    prev_onset = ctx.get("prev_onset_count")
    onset_actually_increased = (
        (prev_onset is not None and int(ctx["onset_count"]) > int(prev_onset))
        or (prev_onset is None and n_in > n_out and n_in >= 3)
    )
    near_n = sum(1 for s in ctx["candidate_stops"] if abs(float(s.get("stop_dist_exact", 99.0))) <= 5.0 or s["stop_status"] in ("breach", "border"))

    stage_txt = f"초입 {ctx['onset_count']} · 진행 {ctx['progress_count']} · 경계 {ctx.get('progress_warning_count', 0)} · 장기 {ctx.get('progress_longterm_count', 0)}"
    if onset_actually_increased and br < 15.0:
        title = "초입은 늘었는데 시장은 아직 좁다"
        verdict = f"{stage_txt} · 신규 {n_in} · 기준선 15% 아래"
    elif n_in == 0 and n_out > 0:
        title = "새로 들어온 종목 없이 자리만 비워진 날"
        verdict = f"{stage_txt} · 신규 0 · 이탈 {n_out}"
    elif near_n >= 4:
        title = "방어선 근처 종목이 늘어난 날"
        verdict = f"방어선 5% 이내 {near_n}종목 · 지킬 자리부터 점검"
    elif br >= 15.0 and n_in >= 1:
        title = "시장이 넓어지면서 초입도 붙기 시작했다"
        verdict = f"{stage_txt} · 신규 {n_in} · 기준선 15% 위"
    else:
        title = f"초입 {ctx['onset_count']}개, 규칙 안에서 자리만 확인한 날"
        verdict = f"{stage_txt} · 신규 {n_in} · 이탈 {n_out}"
    return title, verdict


def build_post_markdown(ctx: dict) -> tuple[str, str]:
    """안내서·길잡이 톤 원고: 모모포트 판정 → 진입·이탈 → 매수밴드·방어선 조건별 계획 → 시장 배경 한 줄 → 홈피 안내 → 촌철살인 마무리."""
    title = ctx["title"]
    n_onset = ctx["onset_count"]
    n_prog = ctx["progress_count"]
    n_warn = int(ctx.get("progress_warning_count", 0))
    n_long = int(ctx.get("progress_longterm_count", 0))
    n_total = ctx["total_candidates"]
    entered = ctx["entered"]
    exited = ctx["exited"]
    in_band = [p for p in ctx["buy_plans"] if p["position"] == "in"]
    waiting = [p for p in ctx["buy_plans"] if p["position"] == "above"]
    stops = ctx["candidate_stops"]
    breached = [s for s in stops if s["stop_status"] == "breach"]
    bordered = [s for s in stops if s["stop_status"] == "border"]
    within5 = [s for s in stops if s["stop_status"] not in ("breach", "border") and abs(float(s.get("stop_dist_exact", 99.0))) <= 5.0]
    kp, kq = ctx["kospi"], ctx["kosdaq"]
    fx = ctx.get("fx_1530")

    lines = [f"# {title}", ""]

    # 1. 오늘의 모모포트 판정 (모집단 4단계 명시)
    lines.append(
        f"{ctx['date_str']} 모모포트 모집단은 초입 {n_onset} · 진행 {n_prog} · 경계 {n_warn} · 장기 {n_long}으로 총 {n_total}종목이다. "
        f"오늘 {len(entered)}종목이 새로 들어오고 {len(exited)}종목이 규칙 밖으로 나갔다. "
        f"주봉 정배열 비율은 {ctx['breadth_total']:.1f}%(코스피 {ctx['breadth_kospi']:.1f}% · 코스닥 {ctx['breadth_kosdaq']:.1f}%)로 "
        f"{'기준선 15% 아래에 머물러 있다.' if ctx['breadth_total'] < 15.0 else '기준선 15% 위로 올라섰다.'}"
    )
    lines.append("")

    # 2. 신규 진입 · 초입 이탈
    if entered:
        in_names = ", ".join(f"{e['name']}(RS {e['rs']} · {e['align_weeks']}주차)" for e in entered)
        lines.append(f"**신규 진입({len(entered)})**: {in_names}.")
    else:
        lines.append("**신규 진입(0)**: 오늘은 새로 들어온 종목이 없다.")
    to_prog = ctx.get("to_progress") or []
    if to_prog:
        tp_names = ", ".join(str(x.get("name") or x.get("ticker") or "") for x in to_prog)
        lines.append(f"**초입→진행 이동({len(to_prog)})**: {tp_names}.")
    if exited:
        ex_names = ", ".join(f"{e['name']}({e['reason_short']})" for e in exited)
        lines.append(f"**규칙 이탈({len(exited)})**: {ex_names}.")
    else:
        lines.append("**규칙 이탈(0)**: 오늘 규칙 밖으로 밀려난 종목은 없다.")
    lines.append("")

    # 3. 매수밴드 · 방어선 조건별 계획 안내 (보유 여부 비공개, 조건문 작성)
    if in_band:
        b_names = ", ".join(p["name"] for p in in_band[:5])
        more = f" 등 총 {len(in_band)}개" if len(in_band) > 5 else ""
        lines.append(
            f"B등급 초입 {ctx['onset_b_count']}개 가운데 현재가가 매수밴드 안에 들어온 종목은 {len(in_band)}개({b_names}{more})다. "
            f"나머지 눌림 대기 {len(waiting)}개는 이격이 벌어져 가격이 눌릴 때 다시 살필 구간이다. "
            f"규칙상 밴드 안에 들어온 후보는 RS와 정배열 주차를 확인한 뒤 분할로 접근하는 계획이 기본이다."
        )
    else:
        lines.append(
            f"B등급 초입 {ctx['onset_b_count']}개 가운데 매수밴드 안에 들어온 종목이 없다. "
            f"가격이 밴드 안으로 내려오면 RS와 정배열 주차를 확인해 분할로 볼 계획이다."
        )

    alert_parts = []
    if breached:
        alert_parts.append(f"방어선 이탈(재점검 대상) {len(breached)}개")
    if bordered:
        alert_parts.append(f"방어선 경계 {len(bordered)}개")
    if within5:
        alert_parts.append(f"5% 이내 근접 {len(within5)}개")
    if alert_parts:
        joined = " · ".join(alert_parts)
        lines.append(
            f"모집단 후보 {n_total}개 전체 중 {joined}다. "
            f"주봉 종가로 방어선을 이탈하면 자동 매도가 아니라 투자 근거를 다시 점검하는 규칙이다."
        )
    else:
        lines.append(
            f"모집단 후보 {n_total}개 전체가 방어선에서 5% 이상 여유를 두고 있다. "
            f"주봉 종가로 방어선을 이탈하면 자동 매도가 아니라 투자 근거를 다시 점검하는 규칙이다."
        )
    lines.append("")

    # 4. 시장 배경 한 줄 (지수 방향 + 체온 + 15:30 종가 환율)
    bg_parts = [
        f"코스피 {kp['last']:,.2f}({kp['chg']:+.2f}%, {sign_word(kp['chg'])})",
        f"코스닥 {kq['last']:,.2f}({kq['chg']:+.2f}%, {sign_word(kq['chg'])})",
        f"시장 체온 {ctx['market_temp']:.1f}pt",
    ]
    if fx and fx.get("available"):
        bg_parts.append(f"원/달러 {fx['last']:,.1f}원({fx['diff_won']:+.1f}원, {fx['chg_pct']:+.2f}%, 서울외환시장 15:30 종가)")
    lines.append("시장 배경은 한 줄이면 족하다. " + " · ".join(bg_parts) + ".")
    lines.append("")

    # 5. 금요일 전용 신호 기록 문단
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

    # 6. 상위 종목 선별 안내 + 홈페이지 유도 한 줄
    lines.append(HOMEPAGE_GUIDE_LINE)
    lines.append("")

    # 7. 촌철살인 마무리 (길잡이 톤 · 보유 여부 비공개)
    if ctx["breadth_total"] < 15.0:
        lines.append("종목이 몇 개 떴다고 장이 바뀐 건 아니다. 좁은 판에서는 기준을 더 엄격하게 두고 지킬 선부터 확인한다.")
    else:
        lines.append("판이 넓어질수록 기준이 느슨해지기 쉽다. 진입 조건보다 지킬 선을 먼저 적는다.")

    md = "\n".join(lines).strip() + "\n"

    # 네이버 블로그 복붙용 HTML
    html_parts = [f"<h2>{html.escape(title)}</h2>"]
    for idx, fn in enumerate(ctx["chart_files"], 1):
        html_parts.append(f'<p><img src="{html.escape(fn)}" alt="장표 {idx}" style="max-width:100%;height:auto;"></p>')
    for p in md.split("\n\n")[1:]:
        p_clean = p.strip()
        if not p_clean:
            continue
        p_html = html.escape(p_clean)
        p_html = re.sub(
            r"\[([^\]]+)\]\((https?://[^)]+)\)",
            r'<a href="\2" target="_blank" rel="noopener noreferrer">\1</a>',
            p_html,
        )
        p_html = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", p_html)
        p_html = p_html.replace("\n", "<br>")
        html_parts.append(f"<p>{p_html}</p>")
    return md, "\n".join(html_parts) + "\n"


# ---------- 발행 전 검증 게이트 (지수 방향 · 신규 진입 · 모집단 대조 + 형식·비공개 게이트) ----------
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

    kp_dir_tok = f"코스피 {kp['last']:,.2f}({kp['chg']:+.2f}%, {sign_word(kp['chg'])})"
    kq_dir_tok = f"코스닥 {kq['last']:,.2f}({kq['chg']:+.2f}%, {sign_word(kq['chg'])})"
    add("index_direction_match", (kp_dir_tok in md) and (kq_dir_tok in md), f"kp={sign_word(kp['chg'])}, kq={sign_word(kq['chg'])}")

    br = ctx["breadth_total"]
    add("breadth_series_last_date", bool(ctx["breadth_series"]) and ctx["breadth_series"][-1]["time"] == ctx["date_str"],
        f"last={ctx['breadth_series'][-1]['time'] if ctx['breadth_series'] else None}")
    add("breadth_range", 0.0 <= br <= 100.0, f"breadth={br}%")
    add("market_temp_valid", (ctx["market_temp"] <= 0) or (f"시장 체온 {ctx['market_temp']:.1f}pt" in md), f"market_temp={ctx['market_temp']:.1f}")

    # 모집단(초입 · 진행 · 경계 · 장기) 4단계 개별 대조 — 틀리면 중단
    sc = momo.get("STAGE_COUNTS") or {}
    home_onset = int(sc.get("onset", 0))
    home_prog = int(sc.get("progress", 0))
    home_warn = int(sc.get("warning", 0))
    home_long = int(sc.get("longterm", 0))
    home_total = home_onset + home_prog + home_warn + home_long
    ctx_warn = int(ctx.get("progress_warning_count", 0))
    ctx_long = int(ctx.get("progress_longterm_count", 0))
    ctx_4stage_sum = int(ctx["onset_count"]) + int(ctx["progress_count"]) + ctx_warn + ctx_long
    add(
        "homepage_stage_parity",
        (
            ctx["onset_count"] == home_onset
            and ctx["progress_count"] == home_prog
            and ctx_warn == home_warn
            and ctx_long == home_long
            and ctx_4stage_sum == home_total
            and ctx["total_candidates"] == home_total
            and (len(ctx["entered"]) + len(ctx["staying"]) == home_total)
        ),
        f"ctx=({ctx['onset_count']}+{ctx['progress_count']}+{ctx_warn}+{ctx_long}={ctx['total_candidates']}, in={len(ctx['entered'])}+stay={len(ctx['staying'])}) vs home=({home_onset}+{home_prog}+{home_warn}+{home_long}={home_total})",
    )

    chart_files = ctx.get("chart_files") or []
    chart_blob = "\n".join(ctx.get("chart_texts") or [])
    by_key = ctx.get("chart_texts_by_key") or {}
    combined_text = chart_blob + "\n" + md

    # [v82.22 P1-2] 동일 모집단 정합성 검증 (전일 + 들어옴 - 이동 - 나감 = 오늘; 불일치 시 발행 중단)
    pop_chk = ctx.get("population_consistency") or validate_population_consistency(
        ctx.get("prev_onset_count"), len(ctx["entered"]), len(ctx["exited"]), ctx["onset_count"],
        stage_moved_out=len(ctx.get("to_progress") or []),
    )
    add("population_arithmetic_consistent", bool(pop_chk.get("ok")), f"pop_check={pop_chk}")

    # 신규 진입 종목 대조 — 원고에 전원 반영 확인
    missing_entered = [e["name"] for e in ctx["entered"] if e["name"] not in md]
    add("entered_stocks_verified", len(missing_entered) == 0, f"entered={len(ctx['entered'])}, missing={missing_entered}")

    # 장표 구성 검증 (평일 3장, 금요일 4장)
    expected_charts = FRIDAY_CHARTS if ctx.get("is_friday") else WEEKDAY_CHARTS
    add("chart_set_valid", tuple(chart_files) == expected_charts, f"files={chart_files}")

    # 상위 종목 단일 장표 검증 (8행 이하 + 표시 종목 + 나머지 = 모집단 총수)
    row_audits = ctx.get("chart_row_audits") or []
    row_over = [a["chart_key"] for a in row_audits if a["displayed_rows"] > 8]
    parity_bad = [
        f"{a['chart_key']}({a['displayed_rows']}+{a['summary_count']}!={a['population_total']})"
        for a in row_audits
        if (a["displayed_rows"] + a["summary_count"]) != a["population_total"]
    ]
    add(
        "single_top_stocks_chart",
        len(row_audits) == 1 and row_audits[0]["chart_key"] == "02_top_stocks" and len(row_over) == 0 and len(parity_bad) == 0,
        f"audits={row_audits}, over8={row_over}, parity_bad={parity_bad}",
    )

    # 원고 글밥 유지 검증 (너무 짧게 축약 방지: 5문단 이상, 본문 350자 이상)
    post_paras = [p.strip() for p in md.split("\n\n")[1:] if p.strip()]
    body_chars = sum(len(p) for p in post_paras)
    add("post_substantive_length", len(post_paras) >= 5 and body_chars >= 350, f"paras={len(post_paras)}, chars={body_chars}")

    # 홈페이지 유도 한 줄 포함 확인
    add(
        "homepage_guide_present",
        (HOMEPAGE_DOMAIN in md) and (HOMEPAGE_URL in md),
        f"in_post={HOMEPAGE_DOMAIN in md}",
    )

    # 시장 폭 장표 내 핵심 수치 중복 표기 금지
    mb_texts = by_key.get("03_market_breadth") or []
    mb_blob = "\n".join(mb_texts)
    _br_vals = (f"{br:.1f}%", f"{ctx['breadth_kospi']:.1f}%", f"{ctx['breadth_kosdaq']:.1f}%")
    dup_metrics = {}
    for tok in set(_br_vals):
        allowed = sum(1 for v in _br_vals if v == tok)
        c = mb_blob.count(tok)
        if c > allowed:
            dup_metrics[tok] = f"{c}>{allowed}"
    add("no_duplicate_key_metric_in_breadth_chart", len(dup_metrics) == 0, f"dups={dup_metrics}")

    # 내부 문구 노출 전면 차단
    fn_blob = " ".join(chart_files)
    internal_hits = [
        pat for pat in INTERNAL_FORBIDDEN_PATTERNS
        if (pat in combined_text) or (pat in ctx.get("title", "")) or (pat in fn_blob)
    ]
    add("no_internal_text_exposure", len(internal_hits) == 0, f"hits={internal_hits}")

    # 뭉뚱그린 "외 N종목" 금지
    omission_hits = re.findall(r"외\s*\d+\s*종목", chart_blob)
    add("no_vague_omission_pattern", len(omission_hits) == 0, f"hits={omission_hits}")

    # B등급 초입 명시 및 제외 종목군 표기 검증
    ts_blob = "\n".join(by_key.get("02_top_stocks") or [])
    has_b_label = ("B등급 초입" in ts_blob) if ts_blob.strip() else True
    has_excl = ("제외" in ts_blob) if (ctx["onset_w_count"] + ctx["onset_spread_count"] > 0 and ts_blob.strip()) else True
    bare_onset_b = re.findall(rf"(?<!B등급 )초입\s*{ctx['onset_b_count']}\b", ts_blob) if ctx["onset_b_count"] != ctx["onset_count"] else []
    add(
        "b_grade_onset_explicitly_labeled",
        has_b_label and has_excl and len(bare_onset_b) == 0,
        f"has_b={has_b_label}, has_excl={has_excl}, bare={bare_onset_b}",
    )

    # 장표 가격 0원 차단 및 비-B등급 포함 시 모집단 표기 일치 검증
    top_rows = ctx.get("top_stocks_rows") or []
    zero_price_rows = [r["name"] for r in top_rows if float(r.get("cur") or 0) <= 0]
    zero_won_hits = re.findall(r"(?<![0-9,])0원", ts_blob)
    add(
        "no_zero_price_in_top_stocks",
        len(zero_price_rows) == 0 and len(zero_won_hits) == 0,
        f"zero_rows={zero_price_rows}, zero_won_hits={zero_won_hits}",
    )
    non_b_in_top = [r for r in top_rows if r.get("grade") and r.get("grade") != "B"]
    missing_grade_labels = []
    for r in non_b_in_top:
        g = r["grade"]
        tok = f"{g}등급" if g in ("W", "A", "B", "C") else g
        if tok not in ts_blob or "포함" not in ts_blob:
            missing_grade_labels.append(f"{r['name']}({g})")
    add(
        "top_stocks_population_label_match",
        len(missing_grade_labels) == 0,
        f"non_b_rows={len(non_b_in_top)}, missing_labels={missing_grade_labels}",
    )

    # 모모포트 대표 아이콘 자산 전 장표 동일 위치·크기 1회 반영 검증
    icon_renders = ctx.get("icon_renders") or []
    n_charts = len(chart_files)
    icon_sizes = {r["size_px"] for r in icon_renders}
    icon_positions = {tuple(r["pos"]) for r in icon_renders}
    icon_assets = {r["asset_file"] for r in icon_renders}
    icon_ok = (
        len(icon_renders) == n_charts
        and n_charts in (3, 4)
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

    page_badge_hits = [t for t in (ctx.get("chart_texts") or []) if re.fullmatch(r"\d+\s*/\s*[34567]", t)]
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
        "market_temp": float(_num((momo.get("meta") or {}).get("thermometerScore") or (momo.get("meta") or {}).get("marketTemp") or ((momo.get("meta") or {}).get("pulseSnapshot") or {}).get("thermometerScore"), 0.0) or 0.0),
        "signal_verify": summarize_signal_verify(momo),
        "icon_renders": [],
        "plan_chart_count": 0,
        "chart_files": [],
        "chart_texts": [],
        "chart_texts_by_key": {},
    }
    ot_raw = momo.get("ONSET_TRANSITIONS") or {}
    to_progress_list = list(ot_raw.get("toProgress") or [])
    ctx["to_progress"] = to_progress_list
    hist_list = history if history is not None else []
    prev_onset_cnt = ot_raw.get("prevOnsetCount")
    if prev_onset_cnt is None and hist_list:
        for _hr in reversed(hist_list):
            if str(_hr.get("date") or "") < date_str and _hr.get("onset_count") is not None:
                prev_onset_cnt = int(_hr["onset_count"])
                break
    ctx["prev_onset_count"] = int(prev_onset_cnt) if prev_onset_cnt is not None else None
    ctx["population_consistency"] = validate_population_consistency(
        prev_count=ctx["prev_onset_count"],
        entered_count=len(ctx["entered"]),
        exited_count=len(ctx["exited"]),
        today_count=ctx["onset_count"],
        stage_moved_out=len(to_progress_list),
    )
    ctx["plan"] = build_daily_plan(ctx)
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
    parser = argparse.ArgumentParser(description="MOMOFORT 숫자보장 장표 생성기 v10")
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
            f"[MOMOFORT 스킵] 종가 미확정: priceSession={meta_before.get('priceSession')}, "
            f"priceDate={meta_before.get('priceDate')} (기대={date_str}) — 장중 실행 정상 스킵"
        )
        print(msg)
        sys.exit(0)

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
