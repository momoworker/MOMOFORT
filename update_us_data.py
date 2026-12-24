#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MOMOFORT 미국 주도주 탐색기 — S&P 500 + Nasdaq 100 주봉 정배열 스크리너 (v71.10)
- Yahoo Finance v8 Chart API 기반 16-Thread 병렬 수집 (무료 · 해외 IP 차단 없음)
- Starfolio 공식 주봉 4·13·26·52주 정배열 + 준비기간 20주+ + 과열 필터 + VCP + RS 백분위 + ATR 방어선
- [v71.10] 숫자 시총(mc, USD 백만 달러) · GICS 11대 섹터 업종 매핑 · 트리맵 시가총액 면적 대응
- 결과물: us_data.json (한국장 data.json과 완전 분리)
"""

import io
import json
import math
import os
import re
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

KST = timezone(timedelta(hours=9))
NOW_KST = datetime.now(KST)
TODAY_STR = NOW_KST.strftime("%Y-%m-%d")

# [v81.60] 단계 분류 규칙 프리셋 (중기 3선 52주 장기주도주 + 경계 MDD 20% 원본 복귀)
# 원복(스타폴리오 원본) 시: LONGTERM_USE_MID3=False, LONGTERM_MIN_WEEKS=53, WARNING_MDD_PCT=20
LONGTERM_USE_MID3 = True
LONGTERM_MIN_WEEKS = 52
WARNING_MDD_PCT = 20
# [v81.85] 한·미 동일 ATR 방어선(B안 20주 단조 추적 2.5×ATR / 3.5×ATR 급락 백스톱) + 와리가리 방지 필터
# 주의: 아래 상수는 update_data.py 및 worker.js와 반드시 동일한 이름·값을 유지해야 함 (한쪽만 변경 시 판정 불일치 발생)
ATR_STOP_BUFFER_PCT = 0.005       # 정규장 종가 방어선 하향 버퍼 0.5% (close < tstop * 0.995)
ATR_STOP_CONFIRM_DAYS = 2         # 정규장 종가 기준 2거래일 연속 하향 시 이탈 확정
ATR_HARD_STOP_MULT = 3.5          # 3.5×ATR 급락 백스톱 (1일/장중 즉시 이탈)


def is_us_regular_session_open(now_utc: datetime = None) -> tuple:
    """[v81.85] 미국 정규장(NYSE/NASDAQ 09:30~16:05 America/New_York, 정산 여유 5분 포함) 개장 여부와 ET 날짜(YYYY-MM-DD)를 반환."""
    try:
        from zoneinfo import ZoneInfo
        et_tz = ZoneInfo("America/New_York")
    except Exception:
        et_tz = timezone(timedelta(hours=-5))
    now_et = (now_utc or datetime.now(timezone.utc)).astimezone(et_tz)
    today_et = now_et.strftime("%Y-%m-%d")
    if now_et.weekday() >= 5:
        return False, today_et
    hm = now_et.hour * 100 + now_et.minute
    return (930 <= hm < 1605), today_et
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "application/json,text/html,*/*",
}

GICS_KO_MAP = {
    # [v71.10] 미국장 업종은 GICS 11대 섹터를 그대로 사용 (한국식 테마 버킷으로 변환하지 않음)
    "Information Technology": "정보기술",
    "Communication Services": "커뮤니케이션",
    "Industrials": "산업재",
    "Health Care": "헬스케어",
    "Consumer Discretionary": "임의소비재",
    "Consumer Staples": "필수소비재",
    "Financials": "금융",
    "Energy": "에너지",
    "Materials": "소재",
    "Utilities": "유틸리티",
    "Real Estate": "부동산",
}

GICS_SECTOR_KO = GICS_KO_MAP

# [v71.10] 나스닥100 표는 ICB 분류를 쓰므로 GICS 섹터로 정규화 (예: Technology → Information Technology)
ICB_TO_GICS_SECTOR = {
    "Technology": "Information Technology",
    "Telecommunications": "Communication Services",
    "Health Care": "Health Care",
    "Financials": "Financials",
    "Consumer Discretionary": "Consumer Discretionary",
    "Consumer Staples": "Consumer Staples",
    "Industrials": "Industrials",
    "Basic Materials": "Materials",
    "Energy": "Energy",
    "Utilities": "Utilities",
    "Real Estate": "Real Estate",
    "Oil & Gas": "Energy",
    "Chemicals": "Materials",
    "Banks": "Financials",
    "Insurance": "Financials",
}


FALLBACK_US_UNIVERSE = [
    ("NVDA", "NVIDIA", "Information Technology"), ("AAPL", "Apple", "Information Technology"),
    ("MSFT", "Microsoft", "Information Technology"), ("AMZN", "Amazon", "Consumer Discretionary"),
    ("GOOGL", "Alphabet", "Communication Services"), ("META", "Meta Platforms", "Communication Services"),
    ("AVGO", "Broadcom", "Information Technology"), ("TSLA", "Tesla", "Consumer Discretionary"),
    ("LLY", "Eli Lilly", "Health Care"), ("WMT", "Walmart", "Consumer Staples"),
    ("JPM", "JPMorgan Chase", "Financials"), ("V", "Visa", "Financials"),
    ("MA", "Mastercard", "Financials"), ("ORCL", "Oracle", "Information Technology"),
    ("COST", "Costco", "Consumer Staples"), ("NFLX", "Netflix", "Communication Services"),
    ("AMD", "AMD", "Information Technology"), ("MU", "Micron Technology", "Information Technology"),
    ("PLTR", "Palantir", "Information Technology"), ("CRWD", "CrowdStrike", "Information Technology"),
    ("PANW", "Palo Alto Networks", "Information Technology"), ("GEV", "GE Vernova", "Industrials"),
    ("CEG", "Constellation Energy", "Utilities"), ("VST", "Vistra", "Utilities"),
    ("ANET", "Arista Networks", "Information Technology"), ("KLAC", "KLA Corp", "Information Technology"),
    ("LRCX", "Lam Research", "Information Technology"), ("AMAT", "Applied Materials", "Information Technology"),
    ("ASML", "ASML Holding", "Information Technology"), ("TSM", "TSMC ADR", "Information Technology"),
    ("APP", "AppLovin", "Information Technology"), ("NET", "Cloudflare", "Information Technology"),
    ("DDOG", "Datadog", "Information Technology"), ("SNOW", "Snowflake", "Information Technology"),
    ("AXON", "Axon Enterprise", "Industrials"), ("RKLB", "Rocket Lab", "Industrials"),
    ("HWM", "Howmet Aerospace", "Industrials"), ("PWR", "Quanta Services", "Industrials"),
    ("ETN", "Eaton Corp", "Industrials"), ("URI", "United Rentals", "Industrials"),
    ("ISRG", "Intuitive Surgical", "Health Care"), ("BSX", "Boston Scientific", "Health Care"),
    ("VRTX", "Vertex Pharmaceuticals", "Health Care"), ("SPOT", "Spotify", "Communication Services"),
    ("UBER", "Uber Technologies", "Industrials"), ("DASH", "DoorDash", "Consumer Discretionary"),
    ("COIN", "Coinbase", "Financials"), ("HOOD", "Robinhood", "Financials"),
    ("GS", "Goldman Sachs", "Financials"), ("MS", "Morgan Stanley", "Financials"),
]


def fetch_us_universe() -> list:
    """Wikipedia S&P 500 + Nasdaq 100 구성 종목과 GICS 섹터·세부 업종·지수 태그를 자동 수집합니다."""
    by_tk = {}
    sources = (
        ("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies", "SP500"),
        # [v70.20] Nasdaq-100 본문에서는 구성종목 표가 사라져 '구성종목 목록' 문서로 변경
        ("https://en.wikipedia.org/wiki/List_of_NASDAQ-100_companies", "NDX100"),
    )
    for wiki_url, idx_tag in sources:
        try:
            req = urllib.request.Request(wiki_url, headers={"User-Agent": HEADERS["User-Agent"]})
            with urllib.request.urlopen(req, timeout=15) as resp:
                html = resp.read().decode("utf-8", errors="ignore")
            tables = pd.read_html(io.StringIO(html))
            matched = 0
            for tbl in tables:
                cols = [str(c).strip() for c in tbl.columns]
                sym_col = next((c for c in cols if c in ("Symbol", "Ticker")), None)
                name_col = next((c for c in cols if c in ("Security", "Company")), None)
                sec_col = next((c for c in cols if "GICS Sector" in c or "Sector" in c or "ICB Industry" in c), None)
                sub_col = next((c for c in cols if "Sub-Industry" in c or "Subsector" in c or "ICB Subsector" in c), None)
                if not sym_col or not name_col:
                    continue
                for _, row in tbl.iterrows():
                    tk = str(row[sym_col]).strip().upper().replace(".", "-")
                    if not re.match(r"^[A-Z]{1,5}(-[A-Z])?$", tk):
                        continue
                    nm = str(row[name_col]).strip()
                    sec_en = str(row[sec_col]).strip() if sec_col and pd.notna(row[sec_col]) else "Information Technology"
                    sub_en = str(row[sub_col]).strip() if sub_col and pd.notna(row[sub_col]) else sec_en
                    if sec_en.lower() in ("nan", "none", ""):
                        sec_en = "Information Technology"
                    sec_en = ICB_TO_GICS_SECTOR.get(sec_en, sec_en)
                    if sub_en.lower() in ("nan", "none", ""):
                        sub_en = sec_en
                    if tk not in by_tk:
                        by_tk[tk] = {
                            "ticker": tk,
                            "name": nm,
                            "sectorEn": sec_en,
                            "subIndustry": sub_en,
                            "indices": [idx_tag],
                        }
                    else:
                        if idx_tag not in by_tk[tk]["indices"]:
                            by_tk[tk]["indices"].append(idx_tag)
                        if by_tk[tk]["subIndustry"] == by_tk[tk]["sectorEn"] and sub_en != sec_en:
                            by_tk[tk]["subIndustry"] = sub_en
                    matched += 1
                if matched >= 80:
                    break
        except Exception as e:
            print(f"[US Universe Warn] {wiki_url}: {e}")

    NDX_KNOWN = {
        "NVDA","AAPL","MSFT","AMZN","GOOGL","GOOG","META","AVGO","TSLA","COST","NFLX","AMD","MU",
        "PLTR","CRWD","PANW","CEG","KLAC","LRCX","AMAT","ASML","APP","DDOG","AXON","ISRG","INTU",
        "QCOM","TXN","AMGN","BKNG","ADBE","CSCO","PEP","LIN","GILD","VRTX","REGN","MELI","SNPS",
        "CDNS","MRVL","FTNT","ZS","TEAM","ADSK","MNST","ORLY","CTAS","PAYX","FAST","PCAR","ODFL"
    }
    for tk, nm, sec_en in FALLBACK_US_UNIVERSE:
        if tk not in by_tk:
            tags = ["SP500", "NDX100"] if tk in NDX_KNOWN else ["SP500"]
            by_tk[tk] = {
                "ticker": tk,
                "name": nm,
                "sectorEn": sec_en,
                "subIndustry": sec_en,
                "indices": tags,
            }

    out = list(by_tk.values())
    print(f"[US Step 1] 미국 유니버스 {len(out)}종목 확보 완료")
    return out


def fetch_us_finra_margin_debt() -> dict:
    """FINRA 공식 월간 Margin Statistics(미국 신용잔고)를 수집합니다."""
    FINRA_URL = "https://www.finra.org/rules-guidance/key-topics/margin-accounts/margin-statistics"
    # 검증된 FINRA 공식 데이터 백업 (네트워크 일시 장애 시 폴백용 · 단위: $ millions)
    FALLBACK_ROWS = [
        ("2026-10", 1448360.0, 210290.0, 212890.0),
        ("2026-09", 1480054.0, 215328.0, 218581.0),
        ("2026-08", 1453832.0, 207641.0, 217499.0),
        ("2026-07", 1417225.0, 205132.0, 217305.0),
        ("2026-06", 1502072.0, 217441.0, 223412.0),
        ("2026-05", 1415557.0, 206600.0, 217256.0),
        ("2026-04", 1304281.0, 217836.0, 215445.0),
        ("2026-03", 1220922.0, 221860.0, 205600.0),
        ("2026-02", 1253192.0, 205060.0, 200047.0),
        ("2026-01", 1279042.0, 203700.0, 196911.0),
        ("2025-12", 1225597.0, 211720.0, 199762.0),
        ("2025-11", 1214321.0, 202131.0, 194418.0),
        ("2025-10", 1183654.0, 197923.0, 195376.0),
    ]

    def _parse_month(raw: str):
        s = str(raw or "").strip()
        if re.match(r"^\d{4}-\d{2}$", s):
            return s
        for fmt in ("%b-%y", "%b-%Y", "%B-%y", "%B %Y", "%b %Y"):
            try:
                return datetime.strptime(s, fmt).strftime("%Y-%m")
            except Exception:
                pass
        return None

    def _to_num(v):
        try:
            s = re.sub(r"[^0-9.\-]", "", str(v or ""))
            return float(s) if s else None
        except Exception:
            return None

    parsed = []
    try:
        req = urllib.request.Request(FINRA_URL, headers={"User-Agent": HEADERS["User-Agent"], "Accept": "text/html,*/*"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
        tables = pd.read_html(html)
        for tbl in tables:
            if tbl.shape[1] < 4 or tbl.shape[0] < 6:
                continue
            for _, row in tbl.iterrows():
                ym = _parse_month(row.iloc[0])
                debit = _to_num(row.iloc[1])
                cash_fc = _to_num(row.iloc[2])
                marg_fc = _to_num(row.iloc[3])
                if ym and debit and debit > 100000:
                    parsed.append((ym, debit, cash_fc or 0.0, marg_fc or 0.0))
            if len(parsed) >= 12:
                break
        if parsed:
            print(f"[US FINRA] 공식 Margin Statistics {len(parsed)}개월 수집 완료 (최신 {parsed[0][0]})")
    except Exception as e:
        print(f"[US FINRA Warn] 라이브 수집 실패, 공식 백업 사용: {e}")

    if len(parsed) < 6:
        parsed = FALLBACK_ROWS[:]

    dedup = {}
    for ym, d, c_fc, m_fc in parsed:
        if ym not in dedup:
            dedup[ym] = (ym, d, c_fc, m_fc)
    ordered = sorted(dedup.values(), key=lambda x: x[0], reverse=True)

    recent = ordered[:24]
    cur_ym, cur_d_m, _, _ = recent[0]
    cur_b = cur_d_m / 1000.0

    peak_row = max(ordered[:120], key=lambda x: x[1])
    peak_ym, peak_d_m = peak_row[0], peak_row[1]
    peak_b = peak_d_m / 1000.0

    def _pct_vs(idx):
        if idx < len(recent) and recent[idx][1] > 0:
            v = (cur_d_m / recent[idx][1] - 1.0) * 100.0
            return f"{v:+.1f}%"
        return "—"

    chg_peak = (cur_d_m / peak_d_m - 1.0) * 100.0 if peak_d_m > 0 else 0.0

    rows_out = []
    for i, (ym, d_m, c_m, m_m) in enumerate(recent[:18]):
        d_b = round(d_m / 1000.0, 1)
        c_b = round(c_m / 1000.0, 1)
        m_b = round(m_m / 1000.0, 1)
        if i + 1 < len(recent):
            diff_b = round((d_m - recent[i + 1][1]) / 1000.0, 1)
        else:
            diff_b = 0.0
        rows_out.append({
            "date": ym,
            "total": f"${d_b:,.1f}B",
            "kospi": f"${c_b:,.1f}B",
            "kosdaq": f"${m_b:,.1f}B",
            "diff": f"{'+' if diff_b >= 0 else '-'}${abs(diff_b):,.1f}B",
            "totalNum": d_b,
            "cashNum": c_b,
            "marginFreeNum": m_b,
            "diffNum": diff_b,
        })

    return {
        "market": "US",
        "unit": "B",
        "date": cur_ym,
        "totalTrillion": f"${cur_b:,.1f}B",
        "curVal": round(cur_b, 1),
        "chg1w": _pct_vs(1),
        "chg1m": _pct_vs(3),
        "chg1y": _pct_vs(12),
        "chgPeak": f"{chg_peak:+.1f}%",
        "peakDate": peak_ym,
        "peakInfo": f"${peak_b:,.1f}B",
        "peakVal": round(peak_b, 1),
        "rows": rows_out,
    }


def fetch_us_weekly_ohlcv(ticker: str) -> pd.DataFrame:
    """Yahoo Finance v8 API에서 최근 3년 주봉 OHLCV를 조회합니다."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(ticker)}?range=3y&interval=1wk"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": HEADERS["User-Agent"], "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            j = json.loads(resp.read().decode("utf-8", errors="ignore"))
        res = ((j.get("chart") or {}).get("result") or [None])[0]
        if not res:
            return pd.DataFrame()
        ts = res.get("timestamp") or []
        q = ((res.get("indicators") or {}).get("quote") or [{}])[0]
        meta = res.get("meta") or {}
        rows = []
        for i, t in enumerate(ts):
            c = (q.get("close") or [None] * len(ts))[i]
            if c is None or not math.isfinite(c) or c <= 0:
                continue
            o = (q.get("open") or [c] * len(ts))[i]
            h = (q.get("high") or [c] * len(ts))[i]
            l = (q.get("low") or [c] * len(ts))[i]
            v = (q.get("volume") or [0] * len(ts))[i]
            o = c if (o is None or not math.isfinite(o)) else o
            h = max(o, c) if (h is None or not math.isfinite(h)) else h
            l = min(o, c) if (l is None or not math.isfinite(l)) else l
            v = 0 if (v is None or not math.isfinite(v)) else v
            dt_s = datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m-%d")
            rows.append((dt_s, float(o), float(h), float(l), float(c), float(v)))
        # [v71.10] 마지막 거래일 봉의 종가가 null로 내려오는 Yahoo 정산 지연 보완
        #  (meta.regularMarketPrice가 실제 종가를 갖고 있어 이 값으로 마지막 봉을 채움)
        try:
            last_c_raw = (q.get("close") or [None])[-1] if ts else None
            rmp = meta.get("regularMarketPrice")
            rmt = meta.get("regularMarketTime")
            if ts and (last_c_raw is None or not math.isfinite(last_c_raw)) and rmp and rmt:
                dt_m = datetime.fromtimestamp(int(rmt), tz=timezone.utc).strftime("%Y-%m-%d")
                if rows and dt_m > rows[-1][0]:
                    _o = float(meta.get("regularMarketOpen") or rmp)
                    _h = float(meta.get("regularMarketDayHigh") or max(_o, float(rmp)))
                    _l = float(meta.get("regularMarketDayLow") or min(_o, float(rmp)))
                    rows.append((dt_m, _o, _h, _l, float(rmp), float(meta.get("regularMarketVolume") or 0)))
                    print(f"[US 보완] {ticker} 마지막 봉 종가 null → meta 종가 {rmp} ({dt_m})로 채움")
        except Exception:
            pass
        if not rows:
            return pd.DataFrame()
        df = pd.DataFrame(rows, columns=["date", "Open", "High", "Low", "Close", "Volume"])
        df = df.drop_duplicates("date", keep="last").sort_values("date").reset_index(drop=True)
        # Yahoo 1wk 응답에서 같은 주(ISO week)에 2개 바가 중복 내려오는 현상(등락률 0.0% 원인) 제거
        _iso = pd.to_datetime(df["date"]).dt.isocalendar()
        df["_iso_wk"] = _iso["year"].astype(str) + "-" + _iso["week"].astype(str).str.zfill(2)
        df = df.drop_duplicates("_iso_wk", keep="last").drop(columns=["_iso_wk"]).reset_index(drop=True)
        return df
    except Exception:
        return pd.DataFrame()


def fetch_us_daily_change(ticker: str) -> dict:
    """직전 거래일 일봉 종가로 당일 등락률·기준일을 구합니다.
    주봉(1wk)만 쓰면 등락률이 '주간' 값이 되어 카드의 '금일' 표기와 어긋나는 문제를 없앱니다."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(ticker)}?range=1mo&interval=1d"
    for _ in range(2):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": HEADERS["User-Agent"], "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                j = json.loads(resp.read().decode("utf-8", errors="ignore"))
            res = ((j.get("chart") or {}).get("result") or [None])[0]
            if not res:
                return {}
            ts = res.get("timestamp") or []
            q = ((res.get("indicators") or {}).get("quote") or [{}])[0]
            meta = res.get("meta") or {}
            closes = q.get("close") or []
            rows = []
            for i, t in enumerate(ts):
                c = closes[i] if i < len(closes) else None
                if c is None or not math.isfinite(c) or c <= 0:
                    continue
                rows.append((datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m-%d"), float(c)))
            # [v71.10] 마지막 일봉 종가 null(Yahoo 정산 지연) → meta 종가로 보완
            try:
                last_c_raw = closes[-1] if closes else None
                rmp = meta.get("regularMarketPrice")
                rmt = meta.get("regularMarketTime")
                if closes and (last_c_raw is None or not math.isfinite(last_c_raw)) and rmp and rmt:
                    dt_m = datetime.fromtimestamp(int(rmt), tz=timezone.utc).strftime("%Y-%m-%d")
                    if rows and dt_m > rows[-1][0]:
                        rows.append((dt_m, float(rmp)))
            except Exception:
                pass
            if len(rows) < 2:
                return {}
            rows = list({d: v for d, v in rows}.items())
            rows.sort(key=lambda x: x[0])
            last_d, last_c = rows[-1]
            prev_c = rows[-2][1]
            if prev_c <= 0:
                return {}
            _us_open, _today_et = is_us_regular_session_open()
            _is_intraday_bar = bool(_us_open and last_d == _today_et)
            return {
                "dayDate": last_d,
                "dayClose": round(last_c, 2),
                "dayChangePct": round((last_c / prev_c - 1.0) * 100.0, 2),
                "recentCloses": [round(v, 4) for _, v in rows[-5:]],
                "isIntradayBar": _is_intraday_bar,
            }
        except Exception:
            time.sleep(0.5)
    return {}


def evaluate_us_weekly_df(item: dict, df: pd.DataFrame) -> dict:
    """주봉 4·13·26·52주 정배열 + 준비기간 + 과열 + VCP + ATR 방어선을 판정합니다."""
    if df.empty or len(df) < 60:
        return {}
    c = df["Close"].astype(float)
    h = df["High"].astype(float)
    l = df["Low"].astype(float)
    o = df["Open"].astype(float)
    v = df["Volume"].astype(float)

    m4 = c.rolling(4).mean()
    m13 = c.rolling(13).mean()
    m26 = c.rolling(26).mean()
    m52 = c.rolling(52).mean()

    prev_c = c.shift(1).fillna(c)
    tr = pd.concat([(h - l), (h - prev_c).abs(), (l - prev_c).abs()], axis=1).max(axis=1)
    atr14 = tr.rolling(14, min_periods=5).mean().bfill()
    aligned = (m4 >= m13) & (m13 >= m26) & (m26 >= m52)
    # [v81.83] 한·미 동일 B안 방어선 (20주 종가 최고가 - 2.5×ATR14 단조 추적 래칫 + 3.5×ATR14 급락 백스톱)
    # [v82.25] 단일 규칙 모듈(momofort_rules) 우선 사용 + 미동기화 시 인라인 안전 폴백
    try:
        from momofort_rules import compute_weekly_atr_stops as _shared_compute_stops
        _stops, _stops_hard = _shared_compute_stops(
            c.tolist(), h.tolist(), l.tolist(), aligned.tolist(), is_us=True
        )
    except ImportError:
        close20 = c.rolling(20, min_periods=1).max()
        raw_stop = (close20 - atr14 * 2.5).clip(lower=0.01)
        raw_stop_hard = (close20 - atr14 * 3.5).clip(lower=0.01)
        _stops, _stops_hard = [], []
        _prev_s, _prev_h = 0.0, 0.0
        for _ii in range(len(df)):
            _cv = float(c.iloc[_ii])
            _al = bool(aligned.iloc[_ii])
            _rsv = float(raw_stop.iloc[_ii])
            _rhv = float(raw_stop_hard.iloc[_ii])
            _cs = _rsv if (not _al or _prev_s <= 0 or _cv < _prev_s) else max(_prev_s, _rsv)
            _ch = _rhv if (not _al or _prev_h <= 0 or _cv < _prev_h) else max(_prev_h, _rhv)
            _stops.append(round(_cs, 2))
            _stops_hard.append(round(min(_cs, _ch), 2))
            _prev_s, _prev_h = _cs, _ch
    tstop = pd.Series(_stops, index=df.index)
    tstop_hard = pd.Series(_stops_hard, index=df.index)
    cur_aligned = bool(aligned.iloc[-1])

    # 정배열 연속 주차 (4선 완전정배열 + [v74.3] 중기 3선 정배열)
    align_w = 0
    if cur_aligned:
        for flag in reversed(aligned.tolist()):
            if flag:
                align_w += 1
            else:
                break
        align_w = max(0, align_w - 1)  # 0주부터 시작 (Starfolio 기준)

    mid_aligned = (m13 >= m26) & (m26 >= m52)
    mid_align_w = 0
    if bool(mid_aligned.iloc[-1]):
        for flag in reversed(mid_aligned.tolist()):
            if flag:
                mid_align_w += 1
            else:
                break
        mid_align_w = max(0, mid_align_w - 1)

    # 최근 52주 저점 → 돌파 시점 준비기간(주)
    onset_idx = max(0, len(df) - 1 - align_w)
    win_start = max(0, onset_idx - 52)
    low_slice = l.iloc[win_start:onset_idx + 1]
    low_pos = int(low_slice.values.argmin()) + win_start if len(low_slice) else win_start
    prep_w = max(0, onset_idx - low_pos)

    last_c = float(c.iloc[-1])
    prev_w_c = float(c.iloc[-2]) if len(c) >= 2 else last_c
    chg_pct = round((last_c / prev_w_c - 1.0) * 100.0, 2) if prev_w_c > 0 else 0.0

    # 52주 고점 대비 이격 & MDD
    high52 = float(h.tail(52).max())
    dist_52w = round((last_c / high52 - 1.0) * 100.0, 1) if high52 > 0 else 0.0
    mdd_since_onset = 0.0
    if cur_aligned and onset_idx < len(df):
        pk_since = float(h.iloc[onset_idx:].max())
        mdd_since_onset = round((1.0 - last_c / pk_since) * 100.0, 1) if pk_since > 0 else 0.0

    # 과열·거래대금·VCP·MA52 기울기·돌파봉 종가강도
    not_overheated = (last_c <= float(m13.iloc[-1]) * 1.35) and (last_c <= float(m26.iloc[-1]) * 1.60)
    turn = c * v
    turn_ma4 = float(turn.tail(4).mean())
    turn_med26 = float(turn.tail(26).median())
    vol_recovered = (turn_med26 > 0) and (turn_ma4 >= turn_med26 * 1.15)
    cv12 = float(c.tail(12).std() / max(1e-6, c.tail(12).mean()))
    cv26 = float(c.tail(26).std() / max(1e-6, c.tail(26).mean()))
    cv_contracted = cv12 <= cv26 * 0.85
    ma52_now = float(m52.iloc[-1])
    ma52_4w = float(m52.iloc[-5]) if len(m52) >= 5 else ma52_now
    ma52_rising = ma52_now >= ma52_4w * 0.99
    bar_rng = max(1e-6, float(h.iloc[-1] - l.iloc[-1]))
    close_strength = float((c.iloc[-1] - l.iloc[-1]) / bar_rng)

    # RS 원점수 (3M 40% + 6M 30% + 12M 30%) + [v71.8] 기간별 RS 원수익률 (1M/3M/6M/12M)
    r1 = (last_c / float(c.iloc[-5]) - 1.0) if len(c) >= 5 and float(c.iloc[-5]) > 0 else 0.0
    r3 = (last_c / float(c.iloc[-13]) - 1.0) if len(c) >= 13 and float(c.iloc[-13]) > 0 else r1
    r6 = (last_c / float(c.iloc[-26]) - 1.0) if len(c) >= 26 and float(c.iloc[-26]) > 0 else r3
    r12 = (last_c / float(c.iloc[-52]) - 1.0) if len(c) >= 52 and float(c.iloc[-52]) > 0 else r6
    rs_raw = r3 * 0.4 + r6 * 0.3 + r12 * 0.3

    # [v71.8] 미너비니 트렌드 템플릿(MTT) 7개 가격·이평선 조건 (주봉 10w≈50d, 30w≈150d, 40w≈200d)
    m10_w = c.rolling(10).mean()
    m30_w = c.rolling(30).mean()
    m40_w = c.rolling(40).mean()
    ma50_eq = float(m10_w.iloc[-1]) if pd.notna(m10_w.iloc[-1]) else 0.0
    ma150_eq = float(m30_w.iloc[-1]) if pd.notna(m30_w.iloc[-1]) else 0.0
    ma200_eq = float(m40_w.iloc[-1]) if pd.notna(m40_w.iloc[-1]) else 0.0
    ma200_1m_eq = float(m40_w.iloc[-5]) if (len(m40_w) >= 5 and pd.notna(m40_w.iloc[-5])) else 0.0
    low52_mtt = float(l.tail(52).min()) if len(l) >= 10 else last_c
    mtt_c1 = (ma150_eq > 0 and ma200_eq > 0 and last_c > ma150_eq and last_c > ma200_eq)
    mtt_c2 = (ma150_eq > 0 and ma200_eq > 0 and ma150_eq > ma200_eq)
    mtt_c3 = (ma200_eq > 0 and ma200_1m_eq > 0 and ma200_eq > ma200_1m_eq)
    mtt_c4 = (ma50_eq > 0 and ma150_eq > 0 and ma200_eq > 0 and ma50_eq > ma150_eq and ma50_eq > ma200_eq)
    mtt_c5 = (ma50_eq > 0 and last_c > ma50_eq)
    mtt_c6 = (low52_mtt > 0 and last_c >= low52_mtt * 1.30)
    mtt_c7 = (high52 > 0 and last_c >= high52 * 0.75)
    mtt_base_score = int(mtt_c1) + int(mtt_c2) + int(mtt_c3) + int(mtt_c4) + int(mtt_c5) + int(mtt_c6) + int(mtt_c7)
    avg_turn_m = round((turn_ma4 / 5.0) / 1_000_000.0, 1) if turn_ma4 > 0 else 0.0

    # 단계 판정 (중기 3선 52주 장기주도주 + 경계 MDD 20%)
    mdd_52w_abs = max(0.0, -dist_52w)
    eff_mdd = max(mdd_since_onset, mdd_52w_abs)
    is_lt = (mid_align_w >= LONGTERM_MIN_WEEKS) if LONGTERM_USE_MID3 else (align_w >= LONGTERM_MIN_WEEKS)
    stage = None
    if cur_aligned:
        if (align_w > 6 or mid_align_w > 10) and eff_mdd >= float(WARNING_MDD_PCT):
            stage = "warning"
        elif is_lt:
            stage = "longterm"
        elif align_w <= 6 and prep_w >= 18 and not_overheated and ma52_rising:
            stage = "onset"
        else:
            stage = "progress"
    else:
        # 직전 4주 내에 정배열이었다가 이탈한 종목
        if aligned.iloc[-5:-1].any():
            stage = "exit"

    # 전 종목 시장 참여도(Breadth) 및 GICS 섹터 강도 계산용 수익률
    ret1w = round((last_c / float(c.iloc[-2]) - 1.0) * 100.0, 2) if len(c) >= 2 else 0.0
    ret4w = round((last_c / float(c.iloc[-5]) - 1.0) * 100.0, 2) if len(c) >= 5 else ret1w
    ret12w = round((last_c / float(c.iloc[-13]) - 1.0) * 100.0, 2) if len(c) >= 13 else ret4w
    ret40w = round((last_c / float(c.iloc[-41]) - 1.0) * 100.0, 2) if len(c) >= 41 else ret12w
    low52 = float(l.tail(52).min())
    near_low52 = (low52 > 0) and (last_c <= low52 * 1.08)
    near_high52 = dist_52w >= -6.0
    above_ma4 = bool(last_c >= float(m4.iloc[-1]))
    above_ma13 = bool(last_c >= float(m13.iloc[-1]))

    # 최근 100주 주간 시장 참여도(breadthSeries) 산출용 벡터
    n_len = len(c)
    start_b = max(52, n_len - 100)
    roll_hi52 = h.rolling(52, min_periods=20).max()
    roll_lo52 = l.rolling(52, min_periods=20).min()
    weekly_breadth = []
    for bi in range(start_b, n_len):
        c_v = float(c.iloc[bi])
        m4_v = float(m4.iloc[bi]) if pd.notna(m4.iloc[bi]) else c_v
        m13_v = float(m13.iloc[bi]) if pd.notna(m13.iloc[bi]) else c_v
        m26_v = float(m26.iloc[bi]) if pd.notna(m26.iloc[bi]) else c_v
        m52_v = float(m52.iloc[bi]) if pd.notna(m52.iloc[bi]) else c_v
        hi52_v = float(roll_hi52.iloc[bi]) if pd.notna(roll_hi52.iloc[bi]) else c_v
        lo52_v = float(roll_lo52.iloc[bi]) if pd.notna(roll_lo52.iloc[bi]) else c_v
        dt_s = str(df["date"].iloc[bi])
        weekly_breadth.append((
            dt_s,
            1 if c_v >= m4_v else 0,
            1 if (m4_v >= m13_v >= m26_v >= m52_v) else 0,
            1 if (hi52_v > 0 and c_v >= hi52_v * 0.92) else 0,
            1 if (lo52_v > 0 and c_v <= lo52_v * 1.12) else 0,
        ))

    base_metrics = {
        "valid": True,
        "ticker": item["ticker"],
        "weekly_breadth": weekly_breadth,
        "name": item["name"],
        "sectorEn": item["sectorEn"],
        "subIndustry": item.get("subIndustry") or item["sectorEn"],
        "indices": item.get("indices") or ["SP500"],
        "sectorKo": GICS_KO_MAP.get(item["sectorEn"], "기타 업종"),
        "rs_raw": rs_raw,
        "r1m_raw": round(r1 * 100.0, 2),
        "r3m_raw": round(r3 * 100.0, 2),
        "r6m_raw": round(r6 * 100.0, 2),
        "r12m_raw": round(r12 * 100.0, 2),
        "mtt_base_score": mtt_base_score,
        "avg_turn_m": avg_turn_m,
        "last_c": round(last_c, 2),
        "chg_pct": chg_pct,
        "ret1w": ret1w,
        "ret4w": ret4w,
        "ret12w": ret12w,
        "ret40w": ret40w,
        "cur_aligned": cur_aligned,
        "above_ma4": above_ma4,
        "above_ma13": above_ma13,
        "near_high52": near_high52,
        "near_low52": near_low52,
        "dist_52w": dist_52w,
        "priceDate": str(df["date"].iloc[-1]),
    }

    if not stage:
        base_metrics["stage"] = None
        return base_metrics

    # 주봉 캔들 105개 생성
    tail_df = df.tail(105).copy()
    tail_idx = tail_df.index.tolist()
    candles = []
    for idx_i in tail_idx:
        rec = {
            "time": str(df.loc[idx_i, "date"]),
            "open": round(float(o.loc[idx_i]), 2),
            "high": round(float(h.loc[idx_i]), 2),
            "low": round(float(l.loc[idx_i]), 2),
            "close": round(float(c.loc[idx_i]), 2),
            "volume": int(round(float(v.loc[idx_i]))),
            "ma4": round(float(m4.loc[idx_i]), 2) if pd.notna(m4.loc[idx_i]) else None,
            "ma13": round(float(m13.loc[idx_i]), 2) if pd.notna(m13.loc[idx_i]) else None,
            "ma26": round(float(m26.loc[idx_i]), 2) if pd.notna(m26.loc[idx_i]) else None,
            "ma52": round(float(m52.loc[idx_i]), 2) if pd.notna(m52.loc[idx_i]) else None,
            "tstop": round(float(tstop.loc[idx_i]), 2) if pd.notna(tstop.loc[idx_i]) else None,
        }
        if cur_aligned and idx_i == onset_idx:
            rec["marker"] = "ONSET"
        candles.append(rec)

    stop_p = round(float(tstop.iloc[-1]), 2)
    stop_hard_p = round(float(min(float(tstop.iloc[-1]), float(tstop_hard.iloc[-1]))), 2) if pd.notna(tstop_hard.iloc[-1]) else 0.0
    if candles and stop_hard_p > 0:
        candles[-1]["tstopHard"] = stop_hard_p  # [v81.49] 마지막 봉만 저장
    stop_pct = round((stop_p / last_c - 1.0) * 100.0, 1) if last_c > 0 else -10.0

    return {
        **base_metrics,
        "stage": stage,
        "rs_raw": rs_raw,
        "last_c": round(last_c, 2),
        "chg_pct": chg_pct,
        "align_w": align_w,
        "mid_align_w": mid_align_w,
        "prep_w": prep_w,
        "dist_52w": dist_52w,
        "mdd_since_onset": mdd_since_onset,
        "not_overheated": not_overheated,
        "vol_recovered": vol_recovered,
        "cv_contracted": cv_contracted,
        "ma52_rising": ma52_rising,
        "close_strength": close_strength,
        "stop_p": stop_p,
        "stop_hard_p": stop_hard_p,
        "stop_pct": stop_pct,
        "priceDate": str(df["date"].iloc[-1]),
        "candles": candles,
    }




def apply_us_atr_stop_rule(r: dict, recent_closes: list = None, is_intraday: bool = False, live_price: float = None) -> dict:
    """
    [v81.85] 미국장 ATR 방어선 이탈 판정 (한국장 v81.85와 100% 동일 규칙)
    - 3.5×ATR 급락 백스톱(stop_hard_p) 이하: 장중/1일 즉시 이탈 확정(HARD_EXIT)
    - 미국 정규장 개장 중(is_intraday=True): 마지막 미확정 봉은 종가 카운트에서 제외하고 장중 하향은 경계(INTRADAY_WARN)만 표시
    - 정규장 종가 기준 ATR 방어선 -0.5% 버퍼(stop_p * 0.995) 미만 2거래일 연속: 이탈 확정(CONFIRMED_EXIT)
    - 정규장 종가 기준 -0.5% 버퍼 미만 1일차: 경계(warning, DAY1_WARN, 1/2경계)
    - 버퍼 이내(-0.5% ~ 0%) 또는 방어선 상단: 기존 단계 유지(OK)
    """
    if not r or not r.get("stage"):
        return r
    st = r.get("stage")
    if st == "exit":
        r.setdefault("stopBreachDays", 0)
        r.setdefault("stopBreachStatus", "OK")
        return r

    tstop = float(r.get("stop_p") or 0.0)
    tstop_hard = float(r.get("stop_hard_p") or 0.0)
    buf_stop = tstop * (1.0 - ATR_STOP_BUFFER_PCT) if tstop > 0 else 0.0
    closes = [
        float(x) for x in (recent_closes or [])
        if x is not None and math.isfinite(float(x)) and float(x) > 0
    ]
    if not closes:
        lc = float(r.get("last_c") or 0.0)
        closes = [lc] if lc > 0 else []
    if not closes and not live_price:
        r["stopBreachDays"] = 0
        r["stopBreachStatus"] = "OK"
        return r

    cur_price = float(live_price) if (live_price is not None and math.isfinite(float(live_price)) and float(live_price) > 0) else closes[-1]

    # 1) 예외: 3.5×ATR 급락 백스톱 1일/장중 즉시 이탈
    if tstop_hard > 0 and cur_price <= tstop_hard:
        r["stage"] = "exit"
        r["stopBreachDays"] = 1
        r["stopBreachStatus"] = "HARD_EXIT"
        r["stopBadgeOverride"] = "백스톱EXIT"
        r["stopBadgeTypeOverride"] = "EXIT"
        r["stopVerdictNote"] = f"급락 백스톱(3.5×ATR ${tstop_hard:,.2f}) 즉시 이탈"
        return r

    # 2) 정규장 종가 기준 방어선 -0.5% 버퍼 연속 하향 일수 카운트
    # [v81.85] 장중 실행 시 미확정 마지막 봉을 제외해 장중가가 종가로 오확정되는 것을 차단
    confirmed_closes = closes[:-1] if (is_intraday and len(closes) >= 1) else closes
    # 참고(한계): breach_days는 과거 확정 종가를 현재 방어선(buf_stop)과 비교함(한국장 update_data.py와 동일 방식;
    # 방어선이 상향된 당일에는 과거 종가가 보수적으로 카운트될 수 있으며, 필요 시 후속 과제로 검토).
    breach_days = 0
    if buf_stop > 0:
        for v in reversed(confirmed_closes[-5:]):
            if v < buf_stop:
                breach_days += 1
            else:
                break

    r["stopBreachDays"] = breach_days
    if breach_days >= ATR_STOP_CONFIRM_DAYS:
        r["stage"] = "exit"
        r["stopBreachStatus"] = "CONFIRMED_EXIT"
        r["stopBadgeOverride"] = "EXIT"
        r["stopBadgeTypeOverride"] = "EXIT"
        r["stopVerdictNote"] = f"ATR 방어선(-0.5% 버퍼 ${buf_stop:,.2f}) {breach_days}거래일 연속 종가 이탈"
    elif is_intraday and buf_stop > 0 and cur_price < buf_stop:
        r["stage"] = "warning"
        r["stopBreachStatus"] = "INTRADAY_WARN"
        r["stopBadgeOverride"] = "장중경계"
        r["stopBadgeTypeOverride"] = "WARN"
        r["stopVerdictNote"] = f"장중 ATR 방어선(-0.5% 버퍼 ${buf_stop:,.2f}) 일시 하향 · 정규장 종가 확정 대기"
    elif breach_days == 1:
        r["stage"] = "warning"
        r["stopBreachStatus"] = "DAY1_WARN"
        r["stopBadgeOverride"] = "1/2경계"
        r["stopBadgeTypeOverride"] = "WARN"
        r["stopVerdictNote"] = f"ATR 방어선(-0.5% 버퍼 ${buf_stop:,.2f}) 1/2일 하향 · 2거래일 연속 시 이탈 확정"
    else:
        r["stopBreachStatus"] = "OK"
    return r


def _format_us_mcap_usd(v) -> str:
    """시가총액(USD)을 카드 표기 문자열로 변환합니다. (예: $5.08T · $511.5B · $36.5B)"""
    try:
        v = float(v or 0)
    except Exception:
        v = 0.0
    if v <= 0:
        return "US 대형주"
    if v >= 1e12:
        return f"${v / 1e12:.2f}T"
    if v >= 1e9:
        return f"${v / 1e9:.1f}B"
    return f"${v / 1e6:.0f}M"


def fetch_us_market_caps(tickers: list, workers: int = 12) -> dict:
    """yfinance info에서 미국 종목 시가총액(USD)을 병렬 수집합니다.

    [v71.10] 카드의 숫자 시총(mc, USD 백만 달러)과 INDUSTRY_BOARD.members.mc를 채워
    미국 트리맵이 '시가총액 면적' 기준으로 동작하도록 합니다. (tv와 같은 USD 백만 달러 단위)
    """
    out = {}
    tickers = [str(t).strip() for t in (tickers or []) if t and str(t).strip()]
    if not tickers:
        return out
    try:
        import yfinance as yf
    except Exception as e:
        print(f"[US 시총 경고] yfinance 미설치: {e}")
        return out

    def _one(tk):
        for _attempt in range(2):
            try:
                info = yf.Ticker(tk).info or {}
                mc = info.get("marketCap")
                if mc:
                    return tk, float(mc)
            except Exception:
                pass
        return tk, 0.0

    try:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for tk, mc in ex.map(_one, tickers):
                if mc and mc > 0:
                    out[tk] = mc
    except Exception as e:
        print(f"[US 시총 경고] 수집 실패: {e}")
    print(f"[US Step 1.6] 시가총액 확보 {len(out)}/{len(tickers)}종목")
    return out


def enrich_us_fundamentals_card(card: dict):
    """yfinance에서 미국 종목의 실제 분기 매출·영업이익(earningsDetail) 및 월가 컨센서스(consensusData)·시총을 채웁니다."""
    try:
        import yfinance as yf
    except Exception:
        return
    tk = card.get("ticker", "")
    if not tk:
        return
    try:
        t = yf.Ticker(tk)
        info = t.info or {}

        # 1) 시가총액 ($B / $T) + 숫자 시총 mc(USD 백만 달러)
        mcap = info.get("marketCap")
        if mcap and mcap > 0:
            mc_s = _format_us_mcap_usd(mcap)
            card["marketCap"] = mc_s
            card["mcapText"] = mc_s
            card["mc"] = round(float(mcap) / 1e6, 1)

        # 2) 월가 컨센서스 & 밸류에이션 (consensusData)
        cur_p = float(card.get("price") or 0)
        tp_mean = info.get("targetMeanPrice")
        tp_low = info.get("targetLowPrice")
        tp_high = info.get("targetHighPrice")
        fwd_pe = info.get("forwardPE")
        pbr = info.get("priceToBook")
        roe = info.get("returnOnEquity")
        div_y = info.get("dividendYield")
        n_analysts = info.get("numberOfAnalystOpinions")
        rec_key = str(info.get("recommendationKey") or "").upper()
        rec_map = {"STRONG_BUY": "강력매수", "BUY": "매수", "HOLD": "중립", "UNDERPERFORM": "비중축소", "SELL": "매도"}
        if tp_mean and cur_p > 0:
            upside = round((float(tp_mean) / cur_p - 1.0) * 100.0, 1)
            # 다음 실적 발표 예정일 추출 (yfinance calendar)
        try:
            cal = t.calendar
            ed_val = None
            if isinstance(cal, dict):
                ed_raw = cal.get("Earnings Date")
                if isinstance(ed_raw, (list, tuple)) and ed_raw:
                    ed_val = ed_raw[0]
                elif ed_raw is not None:
                    ed_val = ed_raw
            if ed_val is not None:
                ed_str = str(ed_val)[:10]
                if re.match(r"^\d{4}-\d{2}-\d{2}$", ed_str):
                    card["nextEarningsDate"] = ed_str
        except Exception:
            pass

        card["consensusData"] = {
                "targetPrice": f"${float(tp_mean):,.2f}",
                "targetPriceNum": round(float(tp_mean), 2),
                "targetLow": f"${float(tp_low):,.2f}" if tp_low else "—",
                "targetHigh": f"${float(tp_high):,.2f}" if tp_high else "—",
                "upsidePct": upside,
                "upsideText": f"{upside:+.1f}%",
                "rating": rec_map.get(rec_key, "매수"),
                "analystCount": int(n_analysts) if n_analysts else 0,
                "fwdPer": f"{float(fwd_pe):.1f}배" if fwd_pe and fwd_pe > 0 else "—",
                "pbr": f"{float(pbr):.2f}배" if pbr and pbr > 0 else "—",
                "roe": f"{float(roe) * 100:.1f}%" if roe is not None else "—",
                "divYield": f"{float(div_y):.2f}%" if div_y is not None else "—",
                "reportSummary": f"월가 애널리스트 {n_analysts or '-'}명 평균 목표가 ${float(tp_mean):,.2f} ({upside:+.1f}%)",
                "future4Q": [],
            }

        # 3) 분기별 매출액 & 영업이익 (earningsDetail.history12Q — 단위 $M)
        qdf = t.quarterly_income_stmt
        if qdf is None or qdf.empty:
            qdf = t.quarterly_financials
        if qdf is not None and not qdf.empty:
            rev_row = None
            op_row = None
            for idx_name in qdf.index:
                s_nm = str(idx_name).lower().strip()
                if rev_row is None and s_nm in ("total revenue", "operating revenue", "revenue"):
                    rev_row = qdf.loc[idx_name]
                if op_row is None and s_nm in ("operating income", "ebit", "net income"):
                    op_row = qdf.loc[idx_name]
            if rev_row is not None or op_row is not None:
                cols = sorted([c for c in qdf.columns], key=lambda x: str(x))
                hist_q = []
                for col in cols:
                    dt_s = str(col)[:10]
                    if len(dt_s) < 7:
                        continue
                    yr, mo = dt_s[:4], int(dt_s[5:7])
                    qnum = f"{(mo - 1) // 3 + 1}Q"
                    rv = rev_row.get(col) if rev_row is not None else None
                    ov = op_row.get(col) if op_row is not None else None
                    rv_m = round(float(rv) / 1e6, 1) if (rv is not None and pd.notna(rv)) else None
                    ov_m = round(float(ov) / 1e6, 1) if (ov is not None and pd.notna(ov)) else None
                    if rv_m is None and ov_m is None:
                        continue
                    hist_q.append({
                        "time": dt_s,
                        "label": f"{yr} {qnum}",
                        "rev": rv_m if rv_m is not None else 0.0,
                        "op": ov_m if ov_m is not None else 0.0,
                        "isEstimate": False,
                    })
                if hist_q:
                    last_q = hist_q[-1]
                    prev_y_q = hist_q[-5] if len(hist_q) >= 5 else (hist_q[0] if len(hist_q) >= 2 else None)
                    rev_yoy = round((last_q["rev"] / prev_y_q["rev"] - 1.0) * 100.0, 1) if (prev_y_q and prev_y_q["rev"] > 0 and last_q["rev"] > 0) else None
                    op_yoy = round((last_q["op"] / prev_y_q["op"] - 1.0) * 100.0, 1) if (prev_y_q and prev_y_q["op"] > 0 and last_q["op"] != 0) else None
                    opm = round((last_q["op"] / last_q["rev"]) * 100.0, 1) if (last_q["rev"] > 0) else None
                    op_badge = f"영익 {op_yoy:+.0f}%" if op_yoy is not None else (f"영익 ${last_q['op']:,.0f}M")
                    card["opBadge"] = op_badge
                    card["opPositive"] = (op_yoy is None or op_yoy >= 0)
                    if opm is not None:
                        card["opmBadge"] = f"OPM {opm:.1f}%"
                    card["earningsTitle"] = f"실적 {last_q['label']} · {op_badge}"
                    card["earningsDetail"] = {
                        "periodLabel": last_q["label"],
                        "opYoYText": op_badge,
                        "consolidation": "US GAAP",
                        "revValue": f"${last_q['rev']:,.0f}M",
                        "revYoY": f"{rev_yoy:+.1f}%" if rev_yoy is not None else "—",
                        "revPositive": (rev_yoy is None or rev_yoy >= 0),
                        "opValue": f"${last_q['op']:,.0f}M",
                        "opYoY": op_badge,
                        "opPositive": (op_yoy is None or op_yoy >= 0),
                        "history12Q": hist_q[-12:],
                        "future4Q": [],
                    }
    except Exception:
        pass



def generate_us_gemini_deep_briefings(stocks_out: list):
    """
    [v66] 미국 초입 상위 15종목 + 진행 상위 5종목 대상 무료 Gemini 한국어 심층 브리핑 (4파트)
    - 기존 us_data.json에 오늘자 동일 종가 캐시가 있으면 재호출 생략
    - API 키 미설정/실패 시 실적·컨센서스·ATR 기반 상세 4항목 한국어 요약 폴백
    """
    prev_cache = {}
    if os.path.exists("us_data.json"):
        try:
            with open("us_data.json", "r", encoding="utf-8") as f:
                old_j = json.load(f)
            for s in old_j.get("STOCKS_DATA", []):
                if s.get("ticker") and isinstance(s.get("aiBriefing"), dict):
                    prev_cache[s["ticker"]] = s["aiBriefing"]
        except Exception:
            pass

    onsets = [s for s in stocks_out if s.get("stage") == "onset"][:15]
    progs = [s for s in stocks_out if s.get("stage") == "progress"][:5]
    targets = onsets + progs
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    models = ["gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-4-hydrogen"]

    def _rule_fb(s: dict) -> dict:
        cd = s.get("consensusData") or {}
        ed = s.get("earningsDetail") or {}
        tp_s = f" 월가 목표가는 {cd.get('targetPrice')}({cd.get('upsideText','')}) 수준입니다." if cd.get("targetPrice") else ""
        return {
            "catalyst": f"{s.get('industry','US 주도 섹터')} 내 주봉 정배열 {s.get('alignWeeks',1)}주차 추세로 RS {s.get('rsPercentile','—')} 상위권 모멘텀을 기록 중입니다.",
            "earnings": f"최근 분기({ed.get('periodLabel','—')}) 매출 {ed.get('revValue','—')}({ed.get('revYoY','—')}), 영업이익 {ed.get('opValue','—')}({ed.get('opYoY','—')})입니다.{tp_s}",
            "risk": f"주봉 ATR 방어선 {s.get('trailingStopPrice','—')} 이탈 또는 다음 실적 발표({s.get('nextEarningsDate','예정')}) 가이던스 둔화 시 리스크 점검이 필요합니다.",
            "strategy": "4주선 부근 눌림목 분할 접근이 유리하며, 보유 중에는 실적 추이와 S&P 500 대비 상대강도(RS) 유지 여부를 점검하세요.",
            "refClose": f"{s.get('lastClose','')}|{s.get('changeText','')}",
            "updatedAt": f"{TODAY_STR} (자동요약)",
        }

    if not api_key:
        for s in targets:
            s["aiBriefing"] = _rule_fb(s)
        print(f"[US AI] GEMINI_API_KEY 미설정 -> {len(targets)}종목 한국어 자동요약 적용")
        return

    print(f"[US AI] 미국 초입 {len(onsets)} + 진행 {len(progs)} = 총 {len(targets)}종목 한국어 심층 브리핑 생성 중...")
    ai_ok, fb_ok = 0, 0
    for s in targets:
        tk = s.get("ticker", "")
        cur_sig = f"{s.get('lastClose','')}|{s.get('changeText','')}"
        old_b = prev_cache.get(tk)
        if old_b and old_b.get("updatedAt") == TODAY_STR and old_b.get("refClose") == cur_sig and old_b.get("strategy"):
            s["aiBriefing"] = old_b
            ai_ok += 1
            continue

        ed = s.get("earningsDetail") or {}
        cd = s.get("consensusData") or {}
        prompt = (
            f"너는 미국 주식(S&P 500·나스닥 100)을 분석하는 실전 애널리스트야. 아래 데이터를 바탕으로 "
            f"'{s.get('name')}({tk})'의 한국어 심층 종목 브리핑을 JSON으로만 작성해줘.\n"
            f"- 섹터/추세: {s.get('industry')} | 단계 {s.get('stage')} | 주봉 정배열 {s.get('alignWeeks',0)}주 | 준비기간 {s.get('prepWeeks',0)}주 | RS {s.get('rsPercentile','—')} | 52주 고점대비 {s.get('dist52wHighPct','—')}%\n"
            f"- 가격/방어선: 현재가 {s.get('lastClose')}({s.get('changeText')}) | 주봉 ATR 방어선 {s.get('trailingStopPrice','—')}\n"
            f"- 실적/월가컨센서스: 최근분기({ed.get('periodLabel','—')}) 매출 {ed.get('revValue','—')}({ed.get('revYoY','—')}), 영익 {ed.get('opValue','—')}({ed.get('opYoY','—')}) | 목표가 {cd.get('targetPrice','없음')}({cd.get('upsideText','')}, PER {cd.get('fwdPer','—')})\n"
            f"- 다음 실적 발표일: {s.get('nextEarningsDate','미정')}\n\n"
            f"규칙: 주어진 데이터와 알려진 기업 본업에 근거해 각 항목 2~3문장(한국어 100~180자)으로 명확히 작성하고, 반드시 아래 4개 키의 순수 JSON만 출력:\n"
            f'{{"catalyst":"핵심 사업 경쟁력과 최근 주가 모멘텀(2~3문장)","earnings":"실적 추세·마진·월가 목표주가 밸류 평가(2~3문장)","risk":"밸류 부담·이격 과열·실적 이벤트·방어선 이탈 등 핵심 리스크(2~3문장)","strategy":"눌림목 분할 접근 관점과 보유 중 추적할 핵심 지표(2문장)"}}'
        )
        body = json.dumps({
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.25, "responseMimeType": "application/json"}
        }).encode("utf-8")

        done = False
        for m_name in models:
            try:
                api_url = f"https://generativelanguage.googleapis.com/v1beta/models/{m_name}:generateContent?key={api_key}"
                req = urllib.request.Request(api_url, data=body, headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=20) as resp:
                    rj = json.loads(resp.read().decode("utf-8", errors="ignore"))
                txt = rj["candidates"][0]["content"]["parts"][0]["text"].strip()
                txt = re.sub(r"^```json\s*|\s*```$", "", txt)
                parsed = json.loads(txt)
                s["aiBriefing"] = {
                    "catalyst": str(parsed.get("catalyst", "")).strip()[:320],
                    "earnings": str(parsed.get("earnings", "")).strip()[:320],
                    "risk": str(parsed.get("risk", "")).strip()[:320],
                    "strategy": str(parsed.get("strategy", "")).strip()[:320],
                    "refClose": cur_sig,
                    "updatedAt": TODAY_STR,
                }
                ai_ok += 1
                done = True
                time.sleep(1.1)
                break
            except Exception as e:
                print(f"[US AI Warn - {tk}/{m_name}] {e}")
                time.sleep(0.8)
        if not done:
            s["aiBriefing"] = _rule_fb(s)
            fb_ok += 1

    print(f"[US AI 완료] Gemini {ai_ok}종목 + 자동요약 {fb_ok}종목 완료")


def compute_us_distribution_day_signal() -> dict:
    """[v71.8] 미국 S&P 500(^GSPC) · Nasdaq(^IXIC) 최근 25거래일 분배일(Distribution Day) & FTD 자동 판정"""
    def _analyze_us_index(sym: str, label: str):
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?interval=1d&range=3mo"
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=8) as resp:
                j = json.loads(resp.read().decode("utf-8", errors="ignore"))
            r0 = ((j.get("chart") or {}).get("result") or [None])[0]
            if not r0:
                return None
            ts = r0.get("timestamp") or []
            q0 = ((r0.get("indicators") or {}).get("quote") or [{}])[0]
            closes = q0.get("close") or []
            vols = q0.get("volume") or []
            rows = []
            for t, c_v, v_v in zip(ts, closes, vols):
                if c_v is None or c_v <= 0:
                    continue
                dt = datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m-%d")
                rows.append((dt, float(c_v), float(v_v or 0)))
            if len(rows) < 26:
                return None
            recent = rows[-26:]
            dist_dates = []
            ftd_date = None
            for i in range(1, len(recent)):
                dt, c_v, v_v = recent[i]
                _, pc, pv = recent[i - 1]
                if pc <= 0:
                    continue
                ret = (c_v / pc - 1.0) * 100.0
                vol_up = (v_v > pv) if (v_v > 0 and pv > 0) else False
                if ret <= -0.2 and vol_up:
                    max_after = max(x[1] for x in recent[i:])
                    if max_after < c_v * 1.05:
                        dist_dates.append(f"{dt[5:]} ({ret:.1f}%)")
                if ret >= 1.5 and vol_up:
                    ftd_date = f"{dt[5:]} (+{ret:.1f}%)"
            cnt = len(dist_dates)
            light = "GREEN" if cnt <= 2 else ("YELLOW" if cnt <= 4 else "RED")
            return {
                "name": label,
                "distDays": cnt,
                "dates": dist_dates[-5:],
                "ftdDate": ftd_date or "최근 25일 없음",
                "light": light,
                "lastDate": recent[-1][0],
            }
        except Exception:
            return None

    sp = _analyze_us_index("^GSPC", "S&P 500")
    nq = _analyze_us_index("^IXIC", "Nasdaq")
    valid = [x for x in (sp, nq) if x]
    if not valid:
        return None
    max_d = max(x["distDays"] for x in valid)
    if max_d <= 2:
        overall = {
            "light": "GREEN",
            "label": "🟢 강세 · 돌파 우호",
            "equityGuide": "권장 주식 비중 70~90%",
            "comment": "미국 주요 지수의 최근 25거래일 기관 분배일 압력이 낮습니다. 주도주 돌파 매수와 추세 보유에 우호적인 구간입니다.",
        }
    elif max_d <= 4:
        overall = {
            "light": "YELLOW",
            "label": "🟡 경계 · 선별 대응",
            "equityGuide": "권장 주식 비중 40~60%",
            "comment": "미국 지수에 기관 분배일이 누적되고 있습니다. 추격 매수를 줄이고 실적·RS 상위 주도주 위주로 선별 대응하세요.",
        }
    else:
        overall = {
            "light": "RED",
            "label": "🔴 약세 · 방어 우선",
            "equityGuide": "권장 주식 비중 10~30%",
            "comment": "최근 25거래일 분배일이 5회 이상 누적된 고위험 구간입니다. 신규 진입을 자제하고 방어선 이탈 종목은 현금화를 우선하세요.",
        }
    return {
        "updatedAt": NOW_KST.strftime("%Y-%m-%d %H:%M KST"),
        "sp500": sp,
        "nasdaq": nq,
        "overall": overall,
    }


def main():
    t0 = time.time()
    universe = fetch_us_universe()
    results = []

    def _worker(item):
        df = fetch_us_weekly_ohlcv(item["ticker"])
        if df.empty:
            time.sleep(0.6)
            df = fetch_us_weekly_ohlcv(item["ticker"])
        if df.empty:
            return None
        r = evaluate_us_weekly_df(item, df)
        if not r:
            return None
        # [v70.20] 등락률은 주봉이 아닌 '직전 거래일 일봉' 기준으로 계산
        day = fetch_us_daily_change(item["ticker"])
        if day:
            r["weekChgPct"] = r.get("chg_pct", 0.0)
            r["chg_pct"] = day["dayChangePct"]
            r["priceDate"] = day["dayDate"]
            r["last_c"] = day["dayClose"]
            if r.get("stop_p") and r["last_c"] > 0:
                r["stop_pct"] = round((float(r["stop_p"]) / float(r["last_c"]) - 1.0) * 100.0, 1)
        r["changeBasis"] = "1일" if day else "1주"
        apply_us_atr_stop_rule(
            r,
            recent_closes=(day.get("recentCloses") if day else None),
            is_intraday=bool(day.get("isIntradayBar")) if day else False,
            live_price=(day.get("dayClose") if day else None),
        )
        return r

    with ThreadPoolExecutor(max_workers=16) as ex:
        futs = {ex.submit(_worker, it): it for it in universe}
        got = set()
        for fut in as_completed(futs):
            it = futs[fut]
            try:
                r = fut.result()
                if r and r.get("valid"):
                    results.append(r)
                    got.add(it["ticker"])
            except Exception:
                pass

    # [v70.20] 1차 수집에서 빠진 종목은 한 번 더 재시도(야후 순간 거절 대비), 그래도 안 되면 경고만
    missing = [it for it in universe if it["ticker"] not in got]
    if missing:
        print(f"[US 재시도] 1차 미수집 {len(missing)}종목 재요청...")
        with ThreadPoolExecutor(max_workers=8) as ex2:
            futs2 = {ex2.submit(_worker, it): it for it in missing}
            for fut in as_completed(futs2):
                try:
                    r = fut.result()
                    if r and r.get("valid"):
                        results.append(r)
                        got.add(futs2[fut]["ticker"])
                except Exception:
                    pass
    fail_n = len(universe) - len(got)
    if fail_n:
        print(f"[US Warn] 수집 실패 {fail_n}종목 (유니버스 {len(universe)}) — 기존 us_data.json 유지 대상 판단은 아래 완료 로그 참조")
    min_ok = int(os.environ.get("US_MIN_RESULTS", "50"))
    if len(results) < min_ok:
        print(f"[US 중단] 수집 성공 {len(results)}종목으로 기준({min_ok}) 미달 — us_data.json 을 덮어쓰지 않고 종료(기존 데이터 유지)")
        return

    # 전 종목 백분위 RS 계산
    rs_vals = sorted([r["rs_raw"] for r in results if r.get("rs_raw") is not None])
    n_rs = max(1, len(rs_vals) - 1)
    rs_map = {}
    for r in results:
        idx = int(np.searchsorted(rs_vals, r["rs_raw"]))
        rs_map[r["ticker"]] = int(max(1, min(99, round((idx / n_rs) * 98 + 1))))

    # [v71.8] 미국장 기간별 RS (1M · 3M · 6M · 12M, 0~100 정수 백분위) + MTT (0~8)
    def _build_us_pct_map(key):
        vals = sorted([float(r[key]) for r in results if r.get(key) is not None])
        denom = max(1, len(vals) - 1)
        out = {}
        if len(vals) < 2:
            return out
        for r in results:
            v = r.get(key)
            if v is None:
                continue
            pos = int(np.searchsorted(vals, float(v)))
            out[r["ticker"]] = int(max(0, min(100, round((pos / denom) * 100))))
        return out

    rs1m_map = _build_us_pct_map("r1m_raw")
    rs3m_map = _build_us_pct_map("r3m_raw")
    rs6m_map = _build_us_pct_map("r6m_raw")
    rs12m_map = _build_us_pct_map("r12m_raw")
    mtt_score_map = {}
    mtt_pass_map = {}
    for r in results:
        tk_u = r["ticker"]
        base_m = int(r.get("mtt_base_score") or 0)
        r12_u = rs12m_map.get(tk_u, rs_map.get(tk_u, 0))
        sc_m = base_m + (1 if r12_u >= 70 else 0)
        mtt_score_map[tk_u] = int(max(0, min(8, sc_m)))
        mtt_pass_map[tk_u] = bool(sc_m >= 8)

    latest_date = max([r["priceDate"] for r in results if r.get("priceDate")], default=TODAY_STR)
    print(f"[US Step 1.5] 유니버스 {len(universe)}종목 중 {len(results)}종목 주봉+일봉 수집 완료 (기준일 {latest_date})")

    # [v71.10] 미국 시가총액(USD) 수집 → 카드 mc·INDUSTRY_BOARD members.mc·트리맵 면적 기준
    us_mcap_map = fetch_us_market_caps([r.get("ticker") for r in results])
    for _r in results:
        _r["mcap_usd"] = us_mcap_map.get(_r.get("ticker"), 0.0)

    def _to_card(r):
        tk = r["ticker"]
        rs_v = rs_map.get(tk, 50)
        s1 = 3.0 if 0 <= r["align_w"] <= 6 else (1.8 if r["align_w"] <= 10 else 1.0)
        s2 = 3.0 if r["prep_w"] >= 25 else (2.5 if r["prep_w"] >= 20 else 1.5)
        s3 = 2.0 if rs_v >= 75 else (1.5 if rs_v >= 55 else 1.0)
        s4 = 1.0 if r["cv_contracted"] else 0.0
        s5 = 1.0 if r["vol_recovered"] else 0.0
        s6 = 1.0 if r["not_overheated"] else 0.0
        s7 = 1.0 if (r["close_strength"] >= 0.45 and r["ma52_rising"]) else 0.3
        sc12 = round(min(12.0, s1 + s2 + s3 + s4 + s5 + s6 + s7), 1)
        if r.get("stopBadgeOverride"):
            grade = r["stopBadgeOverride"]
            badge_type = r.get("stopBadgeTypeOverride") or ("EXIT" if r["stage"] == "exit" else "WARN")
        elif r["stage"] == "exit":
            grade, badge_type = "EXIT", "EXIT"
        elif r["stage"] == "warning":
            grade, badge_type = "경계", "WARN"
        elif r["stage"] == "longterm":
            grade, badge_type = "장기주도", "DIFF"
        elif r["stage"] == "onset" and sc12 >= 9.0:
            grade, badge_type = "B", "BUY"
        elif r["stage"] == "progress":
            grade, badge_type = "확산", "DIFF"
        else:
            grade, badge_type = "W", "WATCH"
        sign = "▲" if r["chg_pct"] > 0 else ("▼" if r["chg_pct"] < 0 else "")
        near_52w = r["dist_52w"] >= -6.0
        _mc_usd = float(r.get("mcap_usd") or 0)
        _mc_musd = round(_mc_usd / 1e6, 1) if _mc_usd > 0 else 0
        _mc_txt = _format_us_mcap_usd(_mc_usd)
        _sub_en = r.get("subIndustry") or r["sectorEn"]
        return {
            "id": f"US-{tk}",
            "country": "US",
            "currency": "USD",
            "stage": r["stage"],
            "name": r["name"],
            "ticker": tk,
            "exchange": "US",
            "price": r["last_c"],
            "priceText": f"${r['last_c']:,.2f}",
            "lastClose": f"${r['last_c']:,.2f}",
            "changePct": r["chg_pct"],
            "changeText": f"{sign}{abs(r['chg_pct']):.1f}%",
            "changeBasis": r.get("changeBasis", "1일"),
            "weekChangePct": r.get("weekChgPct"),
            "priceStandard": f"US 정규장 종가 · {r.get('changeBasis', '1일')} 등락",
            "priceDate": r["priceDate"],
            "industry": r["sectorKo"],
            "subIndustry": f"{r['sectorEn']} · {_sub_en} · US" if _sub_en and _sub_en != r["sectorEn"] else f"{r['sectorEn']} · US",
            "gicsSector": r["sectorEn"],
            "gicsSectorKo": r["sectorKo"],
            "gicsSubIndustry": _sub_en,
            "rightBadge": grade,
            "rightBadgeType": badge_type,
            "alignWeeks": int(r["align_w"]),
            "midAlignWeeks": int(r.get("mid_align_w", r["align_w"])),
            "prepWeeks": int(r["prep_w"]),
            "score": f"{sc12:.1f}/12",
            "statusLabel": "52주 신고가 근접" if near_52w else f"고점 {r['dist_52w']:.0f}%",
            "sectorRank": r["sectorEn"],
            "marketCap": _mc_txt,
            "mcapText": _mc_txt,
            "mc": _mc_musd,
            "mcBasis": "USD 백만 달러",
            "onsetDate": (_prev_us_onset_dates.get(tk, r["priceDate"]) if _prev_us_has_tracking else ""),
            "opBadge": f"RS {rs_v}",
            "opPositive": True,
            "opmBadge": "",
            "tags": [r["sectorKo"]],
            "verdict": (f"{r['stopVerdictNote']} · " if r.get("stopVerdictNote") else "") + f"US 주봉 정배열 {r['align_w']}주 · 준비 {r['prep_w']}주 · RS {rs_v} · 방어선 ${r['stop_p']:,.2f}",
            "atrStopFormula": "B",
            "stopBreachDays": int(r.get("stopBreachDays") or 0),
            "stopBreachStatus": str(r.get("stopBreachStatus") or "OK"),
            "earningsTitle": f"미국장 주봉 추세 · {r['sectorEn']}",
            "earningsSummary": f"현재가 ${r['last_c']:,.2f} · 52주고점 대비 {r['dist_52w']:.1f}%",
            "oscCurrent": "",
            "oscStatus": "중립 상태",
            "supplyLine": f"52주 고점 대비 {r['dist_52w']:.1f}%",
            "trailingStopPrice": f"${r['stop_p']:,.2f}",
            **({"trailingStopHardPrice": f"${r['stop_hard_p']:,.2f}"} if r.get("stop_hard_p") else {}),
            "trailingStopBadge": f"🛡️ 주봉 ATR방어선 ${r['stop_p']:,.2f} ({r['stop_pct']:+.1f}%)",
            "rsPercentile": rs_v,
            "rs1m": rs1m_map.get(tk, rs_v),
            "rs3m": rs3m_map.get(tk, rs_v),
            "rs6m": rs6m_map.get(tk, rs_v),
            "rs12m": rs12m_map.get(tk, rs_v),
            "mttScore": mtt_score_map.get(tk, 0),
            "mttPass": mtt_pass_map.get(tk, False),
            "fullAligned52": True,
            "dist52wHighPct": r["dist_52w"],
            "breakoutImminent": near_52w,
            "weeklyCandles": r["candles"],
            "dailyOsc": [],
            "aiBriefing": {
                "catalyst": f"{r['sectorEn']} 섹터 주봉 정배열 {r['align_w']}주차 (" + ("신고가 근접" if near_52w else f"고점 {r['dist_52w']:.1f}%") + ")",
                "earnings": f"상대강도 RS {rs_v} · 준비기간 {r['prep_w']}주 · {'거래대금 회복' if r['vol_recovered'] else '추세 진행 중'}",
                "risk": f"주봉 ATR 방어선 ${r['stop_p']:,.2f} ({r['stop_pct']:+.1f}%) 이탈 시 리스크 관리 필요",
                "updatedAt": r["priceDate"],
            },
        }

    # [v81.86] 이전 us_data.json의 초입(onset) 이력을 불러와 실제 신규 편입 종목만 onsetDate=priceDate로 기록
    _prev_us_onset_dates = {}
    _prev_us_has_tracking = False
    try:
        if os.path.exists("us_data.json"):
            with open("us_data.json", "r", encoding="utf-8") as _pf:
                _prev_us = json.load(_pf)
            _prev_meta = _prev_us.get("DATA_META") or {}
            _prev_stocks = _prev_us.get("STOCKS_DATA") or []
            _prev_onsets = [s for s in _prev_stocks if isinstance(s, dict) and s.get("stage") == "onset" and s.get("ticker")]
            if _prev_onsets:
                _prev_us_has_tracking = True
                _prev_has_new_meta = ("newlyAddedOnsets" in _prev_meta) or ("newlyAddedOnsetTickers" in _prev_meta)
                _prev_dates_set = {str(s.get("onsetDate") or "") for s in _prev_onsets if s.get("onsetDate")}
                # 레거시 스냅샷(신규 메타 없이 전 종목 동일 priceDate 스탬프)이면 기존 종목의 onsetDate를 비워 전 종목 NEW 방지
                _is_legacy_all_stamped = (not _prev_has_new_meta) and len(_prev_onsets) >= 3 and len(_prev_dates_set) <= 1
                for _ps_u in _prev_onsets:
                    _ptk = str(_ps_u.get("ticker"))
                    _prev_us_onset_dates[_ptk] = "" if _is_legacy_all_stamped else str(_ps_u.get("onsetDate") or "")
    except Exception as _pe_us:
        print(f"[US 경고] 이전 us_data.json 신규 초입 비교 로드 실패: {_pe_us}")

    buckets = {"onset": [], "progress": [], "warning": [], "longterm": [], "exit": []}
    for r in results:
        st = r.get("stage")
        if st in buckets:
            buckets[st].append(_to_card(r))

    for k in buckets:
        buckets[k].sort(key=lambda x: (float(str(x["score"]).split("/")[0]), x["rsPercentile"]), reverse=True)

    stage_counts = {k: len(buckets[k]) for k in buckets}
    stocks_out = (
        buckets["onset"][:25]
        + buckets["progress"][:25]
        + buckets["warning"][:15]
        + buckets["longterm"][:15]
        + buckets["exit"][:30]
    )
    # [v81.59] 절단 후 실제 카드 수(stocks_out)와 STAGE_COUNTS 배지 일치
    stage_counts_out = {k: sum(1 for s in stocks_out if s.get("stage") == k) for k in buckets}

    # 최종 선별된 미국 주도주(초입·진행·경계·장기 최대 80종목)의 실제 분기 실적 및 월가 컨센서스 병렬 수집
    active_us = [s for s in stocks_out if s.get("stage") in ("onset", "progress", "warning", "longterm")]
    print(f"[US Step 2] 선별 {len(active_us)}종목 분기 실적·컨센서스 10-Thread 병렬 수집 중...")
    with ThreadPoolExecutor(max_workers=10) as ex_f:
        list(ex_f.map(enrich_us_fundamentals_card, active_us))
    generate_us_gemini_deep_briefings(stocks_out)

    # [v60] 미국 시장 참여도·신고가 (PARTICIPATION: S&P500 vs NDX100 비교 + 100주 실측 breadthSeries)
    n_tot = max(1, len(results))
    up_cnt = sum(1 for r in results if r.get("chg_pct", 0) > 0)
    dn_cnt = sum(1 for r in results if r.get("chg_pct", 0) < 0)
    up_r = round(up_cnt / n_tot * 100.0, 2)
    dn_r = round(dn_cnt / n_tot * 100.0, 2)
    fl_r = round(max(0.0, 100.0 - up_r - dn_r), 2)
    ma20_r = round(sum(1 for r in results if r.get("above_ma4")) / n_tot * 100.0, 1)
    ma60_r = round(sum(1 for r in results if r.get("above_ma13")) / n_tot * 100.0, 1)
    al_r = round(sum(1 for r in results if r.get("cur_aligned")) / n_tot * 100.0, 1)
    nh_r = round(sum(1 for r in results if r.get("near_high52")) / n_tot * 100.0, 2)
    nl_r = round(sum(1 for r in results if r.get("near_low52")) / n_tot * 100.0, 2)
    net_hl = round(nh_r - nl_r, 2)

    def _calc_us_breakdown(subset: list) -> dict:
        m_n = max(1, len(subset))
        return {
            "total": len(subset),
            "upRatio": round(sum(1 for r in subset if r.get("chg_pct", 0) > 0) / m_n * 100.0, 1),
            "downRatio": round(sum(1 for r in subset if r.get("chg_pct", 0) < 0) / m_n * 100.0, 1),
            "aboveMa20": round(sum(1 for r in subset if r.get("above_ma4")) / m_n * 100.0, 1),
            "alignedRatio": round(sum(1 for r in subset if r.get("cur_aligned")) / m_n * 100.0, 1),
            "high52w": round(sum(1 for r in subset if r.get("near_high52")) / m_n * 100.0, 1),
            "low52w": round(sum(1 for r in subset if r.get("near_low52")) / m_n * 100.0, 1),
        }

    sp500_all = [r for r in results if "SP500" in (r.get("indices") or ["SP500"])]
    ndx100_all = [r for r in results if "NDX100" in (r.get("indices") or [])]

    # 최근 100주 주간 브레드스 시계열 집계 (S&P 500 + Nasdaq 100 전체 실측)
    wb_agg = {}
    for r in results:
        for dt_s, a_m4, a_al, a_hi, a_lo in (r.get("weekly_breadth") or []):
            rec = wb_agg.get(dt_s)
            if rec is None:
                wb_agg[dt_s] = [1, a_m4, a_al, a_hi, a_lo]
            else:
                rec[0] += 1
                rec[1] += a_m4
                rec[2] += a_al
                rec[3] += a_hi
                rec[4] += a_lo

    min_sample = max(30, int(len(results) * 0.5))
    us_breadth_series = []
    for dt_s in sorted(wb_agg.keys()):
        cnt_w, s_m4, s_al, s_hi, s_lo = wb_agg[dt_s]
        if cnt_w < min_sample:
            continue
        us_breadth_series.append({
            "time": dt_s,
            "ma20Pct": round(s_m4 / cnt_w * 100.0, 1),
            "alignedPct": round(s_al / cnt_w * 100.0, 1),
            "netHighLow": round((s_hi - s_lo) / cnt_w * 100.0, 1),
        })
    us_breadth_series = us_breadth_series[-100:]

    us_leaders = sorted(
        [s for s in stocks_out if s.get("stage") in ("onset", "progress", "longterm")],
        key=lambda x: (1 if x.get("breakoutImminent") else 0, x.get("rsPercentile", 0)),
        reverse=True,
    )[:10]

    us_participation = {
        "marketName": "S&P 500 · 나스닥 100 통합",
        "date": latest_date,
        "totalScanned": len(results),
        "upCount": up_cnt,
        "downCount": dn_cnt,
        "upRatio": up_r,
        "downRatio": dn_r,
        "flatRatio": fl_r,
        "netBreadth": round(up_r - dn_r, 2),
        "aboveMa20Ratio": ma20_r,
        "aboveMa60Ratio": ma60_r,
        "weeklyAlignedRatio": al_r,
        "high52wRatio": nh_r,
        "low52wRatio": nl_r,
        "netHighLow": net_hl,
        "adr20d": round((up_cnt / max(1, dn_cnt)) * 100.0, 1),
        "regimeBadge": "🟢 미국 전면 확산 강세장" if ma20_r >= 55 else ("⚠️ 미국 종목 선별 장세" if ma20_r >= 35 else "🔵 미국 과매도 조정 구간"),
        "regimeSummary": f"S&P 500·나스닥 100 {len(results)}종목 중 단기 추세(20일선) 상회 {ma20_r}%, 주봉 정배열 {al_r}%, 52주 순신고가 {net_hl:+.1f}%p입니다.",
        "sp500Breakdown": _calc_us_breakdown(sp500_all or results),
        "ndx100Breakdown": _calc_us_breakdown(ndx100_all or results),
        "high52wLeaders": [
            {
                "ticker": s["ticker"],
                "name": s["name"],
                "market": "US",
                "sector": s.get("industry", ""),
                "stage": "초입" if s["stage"] == "onset" else ("진행" if s["stage"] == "progress" else "장기"),
                "close": s["lastClose"] if str(s.get("lastClose", "")).startswith("$") else f"${s.get('lastClose', '')}",
                "gap52w": f"{s.get('dist52wHighPct', 0):+.1f}%",
            }
            for s in us_leaders
        ],
        "breadthSeries": us_breadth_series,
    }

    # [v59] 미국 공식 신용잔고 (FINRA Margin Debt) 수집
    us_credit_data = fetch_us_finra_margin_debt()

    # [v59] 미국 11대 GICS 섹터 & 세부 업종 강도판 (index.html INDUSTRY_BOARD 정확 호환 스키마)
    def _gics_group_label(sec_en: str) -> str:
        ko = GICS_SECTOR_KO.get(sec_en)
        return f"{ko} ({sec_en})" if ko else sec_en

    def _build_us_market_board(subset: list) -> dict:
        per_specs = [
            ("5d", "ret1w", "ret4w"),
            ("20d", "ret4w", "ret12w"),
            ("60d", "ret12w", "ret40w"),
            ("200d", "ret40w", "ret12w"),
        ]
        groups_by_per = {}
        subs_by_per = {}

        sec_groups = {}
        sub_groups = {}
        for r in subset:
            s_en = r.get("sectorEn") or "Information Technology"
            g_lbl = _gics_group_label(s_en)
            sub_nm = r.get("subIndustry") or s_en
            sec_groups.setdefault(g_lbl, []).append(r)
            sub_groups.setdefault((sub_nm, g_lbl), []).append(r)

        for per_key, ret_key, prev_key in per_specs:
            raw_g = []
            for g_lbl, arr in sec_groups.items():
                if not arr:
                    continue
                avg_r = float(np.mean([x.get(ret_key, 0.0) for x in arr]))
                avg_p = float(np.mean([x.get(prev_key, 0.0) for x in arr]))
                raw_g.append((g_lbl, avg_r, avg_p, arr))
            raw_g.sort(key=lambda x: x[1])
            n_g = max(1, len(raw_g) - 1)
            prev_sorted = sorted([x[2] for x in raw_g])

            g_list = []
            for idx_g, (g_lbl, avg_r, avg_p, arr) in enumerate(raw_g):
                sc = round((idx_g / n_g) * 90.0 + 5.0, 1) if len(raw_g) > 1 else 50.0
                p_idx = int(np.searchsorted(prev_sorted, avg_p))
                p_sc = round((min(p_idx, n_g) / n_g) * 90.0 + 5.0, 1) if len(raw_g) > 1 else 50.0
                delta = round(sc - p_sc, 1)
                up_cnt_g = sum(1 for x in arr if x.get(ret_key, 0.0) > 0)
                hi_cnt_g = sum(1 for x in arr if x.get("near_high52"))
                mid1 = round(p_sc + (sc - p_sc) * 0.35, 1)
                mid2 = round(p_sc + (sc - p_sc) * 0.70, 1)
                g_list.append({
                    "name": g_lbl,
                    "score": sc,
                    "prevScore": p_sc,
                    "delta": delta,
                    "ret": round(avg_r, 1),
                    "total": len(arr),
                    "valid": len(arr),
                    "up": up_cnt_g,
                    "high5d": hi_cnt_g,
                    "spark": [p_sc, mid1, mid2, sc],
                })
            g_list.sort(key=lambda x: x["score"], reverse=True)
            groups_by_per[per_key] = g_list

            raw_s = []
            for (sub_nm, g_lbl), arr in sub_groups.items():
                if len(arr) < 2:
                    continue
                avg_r = float(np.mean([x.get(ret_key, 0.0) for x in arr]))
                avg_p = float(np.mean([x.get(prev_key, 0.0) for x in arr]))
                raw_s.append((sub_nm, g_lbl, avg_r, avg_p, arr))
            raw_s.sort(key=lambda x: x[2])
            n_s = max(1, len(raw_s) - 1)
            prev_s_sorted = sorted([x[3] for x in raw_s])

            s_list = []
            for idx_s, (sub_nm, g_lbl, avg_r, avg_p, arr) in enumerate(raw_s):
                sc = round((idx_s / n_s) * 90.0 + 5.0, 1) if len(raw_s) > 1 else 50.0
                p_idx = int(np.searchsorted(prev_s_sorted, avg_p))
                p_sc = round((min(p_idx, n_s) / n_s) * 90.0 + 5.0, 1) if len(raw_s) > 1 else 50.0
                delta = round(sc - p_sc, 1)
                up_cnt_s = sum(1 for x in arr if x.get(ret_key, 0.0) > 0)
                hi_cnt_s = sum(1 for x in arr if x.get("near_high52"))
                s_list.append({
                    "name": sub_nm,
                    "group": g_lbl,
                    "score": sc,
                    "delta": delta,
                    "ret": round(avg_r, 1),
                    "total": len(arr),
                    "valid": len(arr),
                    "up": up_cnt_s,
                    "high5d": hi_cnt_s,
                })
            s_list.sort(key=lambda x: x["score"], reverse=True)
            subs_by_per[per_key] = s_list

        return {"groups": groups_by_per, "subs": subs_by_per}

    sp500_res = [r for r in results if "SP500" in (r.get("indices") or ["SP500"])]
    ndx100_res = [r for r in results if "NDX100" in (r.get("indices") or [])]

    us_members = []
    for r in sorted(results, key=lambda x: x.get("ret4w", 0), reverse=True)[:550]:
        tags = r.get("indices") or ["SP500"]
        primary_m = "NDX100" if ("NDX100" in tags and "SP500" not in tags) else "SP500"
        near_hi = bool(r.get("near_high52"))
        us_members.append({
            "t": r["ticker"],
            "n": r["name"],
            "m": primary_m,
            "tags": tags,
            "g": _gics_group_label(r.get("sectorEn") or "Information Technology"),
            "s": r.get("subIndustry") or r.get("sectorEn") or "Information Technology",
            "c": r["last_c"],
            "r1": r["chg_pct"],
            "r5": r["ret1w"],
            "tv": r.get("avg_turn_m", 0.0),
            # [v71.10] 숫자 시총 (USD 백만 달러 · tv와 동일 단위라 트리맵 면적 기준 전환 시 일관됨)
            "mc": round(float(r.get("mcap_usd") or 0.0) / 1e6, 1),
            "r20": r["ret4w"],
            "r60": r["ret12w"],
            "r200": r["ret40w"],
            "h5": 1 if near_hi else 0,
            "th": 1 if near_hi else 0,
        })

    us_industry_board = {
        "date": latest_date,
        "totalScanned": len(results),
        "markets": {
            "ALL": _build_us_market_board(results),
            "SP500": _build_us_market_board(sp500_res or results),
            "NDX100": _build_us_market_board(ndx100_res or results),
        },
        "members": us_members,
    }

    us_market_signal_light = None
    try:
        us_market_signal_light = compute_us_distribution_day_signal()
        if us_market_signal_light:
            print(f"[US 시장 신호등] {us_market_signal_light['overall']['label']} (S&P500 {(us_market_signal_light.get('sp500') or {}).get('distDays', '-')}일 · Nasdaq {(us_market_signal_light.get('nasdaq') or {}).get('distDays', '-')}일)")
    except Exception as _us_msl_e:
        print("[US 시장 신호등 경고]", _us_msl_e)

    # [v74.4] 간밤 미장→오늘 국장 섹터 연결 미국 대표주 19종 등락률 (이미 스캔된 results 우선, 미포함 종목만 일봉 조회)
    _BRIDGE_US_TICKERS = [
        "PANW", "CRWD", "FTNT", "MSFT", "PLTR", "ORCL",
        "NVDA", "AMD", "AVGO", "MU", "TSLA", "GM", "F",
        "ALB", "EL", "ULTA", "ETN", "VRT", "PWR",
    ]
    _res_by_tk = {str(r.get("ticker") or "").upper(): r for r in (results or [])}
    us_bridge_quotes = {}
    for _btk in _BRIDGE_US_TICKERS:
        _r = _res_by_tk.get(_btk)
        if _r and _r.get("changePct") is not None:
            us_bridge_quotes[_btk] = {
                "ticker": _btk,
                "price": _r.get("price"),
                "changePct": _r.get("changePct"),
            }
        else:
            try:
                _dq = fetch_us_daily_change(_btk)
                if _dq and _dq.get("dayChangePct") is not None:
                    us_bridge_quotes[_btk] = {
                        "ticker": _btk,
                        "price": _dq.get("dayClose"),
                        "changePct": _dq.get("dayChangePct"),
                    }
            except Exception:
                pass

    # [v81.78] CNN 공포·탐욕 지수 실측 조회 (실패 시에만 중립 50 폴백)
    us_fg_score = None
    try:
        _d14 = (NOW_KST - timedelta(days=14)).strftime("%Y-%m-%d")
        for _fg_url in (
            f"https://production.dataviz.cnn.io/index/fearandgreed/graphdata/{_d14}",
            "https://momofort.com/api/cnn-fg",
        ):
            try:
                _fg_req = urllib.request.Request(_fg_url, headers={**HEADERS, "Referer": "https://edition.cnn.com/"})
                with urllib.request.urlopen(_fg_req, timeout=8) as _fg_resp:
                    _fg_j = json.loads(_fg_resp.read().decode("utf-8", errors="ignore"))
                _sc = (_fg_j.get("fear_and_greed") or {}).get("score")
                if _sc is not None and 0.0 <= float(_sc) <= 100.0:
                    us_fg_score = round(float(_sc), 1)
                    break
            except Exception:
                continue
    except Exception:
        us_fg_score = None
    _fg_used = us_fg_score if us_fg_score is not None else 50.0

    payload = {
        "DATA_META": {
            "market": "US",
            "priceDate": latest_date,
            "updatedAt": NOW_KST.strftime("%Y-%m-%d %H:%M KST"),
            "newlyAddedOnsetTickers": [
                str(s["ticker"]) for s in stocks_out
                if s.get("stage") == "onset" and s.get("onsetDate") and str(s.get("onsetDate")) == str(latest_date)
            ],
            "newlyAddedOnsets": sum(
                1 for s in stocks_out
                if s.get("stage") == "onset" and s.get("onsetDate") and str(s.get("onsetDate")) == str(latest_date)
            ),
            "totalScanned": len(results),
            "usFearGreedScore": us_fg_score,
            "thermometerScore": round(ma20_r * 0.40 + min(100.0, al_r * 3) * 0.35 + _fg_used * 0.25, 1),
            "thermometerBasis": (
                f"3축(20일선 40%·주봉정배열 35%·공탐 25%) · CNN 공탐 실측 {us_fg_score:.1f}"
                if us_fg_score is not None
                else "3축(20일선 40%·주봉정배열 35%·공탐 25%) · 공탐 중립 50 폴백"
            ),
        },
        "STAGE_COUNTS": stage_counts_out,
        "BRIDGE_QUOTES": us_bridge_quotes,
        "CREDIT_DATA": us_credit_data,
        "PARTICIPATION": us_participation,
        "MARKET_SIGNAL_LIGHT": us_market_signal_light,
        "INDUSTRY_BOARD": us_industry_board,
        "EARNINGS_CALENDAR": sorted(
            [
                {
                    "date": s["nextEarningsDate"],
                    "ticker": s["ticker"],
                    "name": s["name"],
                    "stage": s["stage"],
                    "sector": s.get("industry", ""),
                }
                for s in stocks_out if s.get("nextEarningsDate")
            ],
            key=lambda x: x["date"]
        ),
        "STOCKS_DATA": stocks_out,
    }

    with open("us_data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))

    mb = os.path.getsize("us_data.json") / (1024 * 1024)
    print(f"[US 완료] {len(results)}종목 스캔 | 단계별: {stage_counts} | us_data.json: {mb:.2f} MiB ({time.time() - t0:.1f}초)")


if __name__ == "__main__":
    main()
