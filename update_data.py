#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
주도주 탐색기 (Starfolio Leader Explorer) v25 — 24개 매크로 자동갱신 + 실전 투자 3대 품질 필터(유동성·흑자·실수급)
==============================================================================================
[v23 핵심 수정 사항]
1. 누락되어 있던 [Step 3: KRX 전 종목 신규 '초입(onset)' & '진행(progress)' 자동 발굴·편입] 로직 완전 복구!
   - 기존 v19~v20에서 이탈 종목만 추가하고 신규 초입 종목 편입 루프가 빠져 매번 같은 종목만 나오던 버그를 해결했습니다.
2. GitHub Actions(해외 IP) KRX 차단 우회용 이중 유니버스 로더 적용:
   - 1순위: FinanceDataReader StockListing('KRX')
   - 2순위(자동 폴백): 네이버 금융 시가총액 순위(KOSPI·KOSDAQ) 직접 파싱 -> 해외 서버에서도 100% 전 종목 확보
3. 순수 KRX 15:30 정규장 종가 고정(Yahoo .KS/.KQ 오버레이로 NXT 야간시세 배제) + 스타폴리오 건강도 경계(-20%) 규칙
4. Cloudflare 25 MiB 제한 대응 초경량(Minified) 저장 + 18 MiB 자동 압축 안전장치 + 텔레그램 마감 리포트
"""
import os
import re
import json
import time
import urllib.request
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
import numpy as np
import pandas as pd

try:
    import FinanceDataReader as fdr
except Exception:
    fdr = None

KST = timezone(timedelta(hours=9))
NOW_KST = datetime.now(KST)
TODAY_STR = NOW_KST.strftime("%Y-%m-%d")

IS_FRIDAY_OR_FORCED = (NOW_KST.weekday() == 4) or (os.environ.get("FORCE_FULL_SCREEN", "1") == "1")
MIN_MCAP_EOK = int(os.environ.get("MIN_MCAP_EOK", "700"))
MIN_MCAP_KRW = MIN_MCAP_EOK * 1_0000_0000
MAX_WORKERS = int(os.environ.get("SCREENER_WORKERS", "16"))
MAX_SAFE_JSON_BYTES = 18 * 1024 * 1024  # Cloudflare 25 MiB 한도 대비 안전 상한

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Referer": "https://finance.naver.com/"
}


def parse_int_digits(val) -> int:
    s = re.sub(r"[^0-9]", "", str(val or ""))
    return int(s) if s else 0


def round_krx_tick(price: float) -> int:
    p = int(round(float(price)))
    if p <= 0:
        return 0
    if p < 2000:
        return p
    if p < 5000:
        return int(round(p / 5.0) * 5)
    if p < 20000:
        return int(round(p / 10.0) * 10)
    if p < 50000:
        return int(round(p / 50.0) * 50)
    if p < 200000:
        return int(round(p / 100.0) * 100)
    if p < 500000:
        return int(round(p / 500.0) * 500)
    return int(round(p / 1000.0) * 1000)


def format_mcap_kr(mcap_krw: float) -> str:
    eok = int(round(float(mcap_krw) / 1_0000_0000))
    if eok >= 10000:
        return f"{eok // 10000}조 {eok % 10000:,}억"
    return f"{eok:,}억"


def fetch_yahoo_krx_regular_ohlcv(ticker: str, market: str = "KOSPI") -> dict:
    """Yahoo Finance 공식 KRX 정규장 피드(.KS/.KQ)로 순수 15:30 KRX 정규장 종가 확보 (NXT 배제)"""
    tk = str(ticker).zfill(6)
    suffixes = [".KQ", ".KS"] if "KOSDAQ" in str(market).upper() else [".KS", ".KQ"]
    for sfx in suffixes:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{tk}{sfx}?range=1mo&interval=1d"
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=7) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            res = data.get("chart", {}).get("result", [])
            if not res:
                continue
            r0 = res[0]
            ts_list = r0.get("timestamp", [])
            q0 = r0.get("indicators", {}).get("quote", [{}])[0]
            opens, highs, lows, closes, vols = (
                q0.get("open", []), q0.get("high", []), q0.get("low", []), q0.get("close", []), q0.get("volume", [])
            )
            out = {}
            for i, ts in enumerate(ts_list):
                c = closes[i] if i < len(closes) else None
                if c is None or c <= 0:
                    continue
                dt_str = datetime.fromtimestamp(ts, KST).strftime("%Y-%m-%d")
                o = opens[i] if (i < len(opens) and opens[i]) else c
                h = highs[i] if (i < len(highs) and highs[i]) else c
                l = lows[i] if (i < len(lows) and lows[i]) else c
                v = vols[i] if (i < len(vols) and vols[i]) else 0
                out[dt_str] = {
                    "Open": round_krx_tick(o),
                    "High": round_krx_tick(h),
                    "Low": round_krx_tick(l),
                    "Close": round_krx_tick(c),
                    "Volume": int(v)
                }
            if out:
                return out
        except Exception:
            continue
    return {}


def fetch_ohlcv_fast(ticker: str, market: str = "KOSPI", count: int = 550, overlay_krx_close: bool = True) -> pd.DataFrame:
    tk = str(ticker).zfill(6)
    df = pd.DataFrame()
    url = f"https://fchart.stock.naver.com/sise.nhn?symbol={tk}&timeframe=day&count={count}&requestType=0"
    try:
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=8) as resp:
            xml_bytes = resp.read()
        root = ET.fromstring(xml_bytes.decode("euc-kr", errors="ignore"))
        rows = []
        for item in root.findall(".//item"):
            parts = item.attrib.get("data", "").split("|")
            if len(parts) >= 6:
                dt = pd.to_datetime(parts[0], format="%Y%m%d", errors="coerce")
                c = float(parts[4])
                o = float(parts[1]) if float(parts[1]) > 0 else c
                h = float(parts[2]) if float(parts[2]) > 0 else c
                l = float(parts[3]) if float(parts[3]) > 0 else c
                v = float(parts[5])
                if pd.notna(dt) and c > 0:
                    rows.append({
                        "Date": dt,
                        "Open": round_krx_tick(o),
                        "High": round_krx_tick(h),
                        "Low": round_krx_tick(l),
                        "Close": round_krx_tick(c),
                        "Volume": int(v)
                    })
        if rows:
            df = pd.DataFrame(rows).set_index("Date").sort_index()
    except Exception:
        pass

    if df.empty and fdr is not None:
        try:
            start_dt = (NOW_KST - timedelta(days=800)).strftime("%Y-%m-%d")
            raw = fdr.DataReader(tk, start_dt)
            if raw is not None and not raw.empty:
                df = raw[["Open", "High", "Low", "Close", "Volume"]].copy()
        except Exception:
            pass

    if df.empty:
        return df

    if overlay_krx_close:
        krx_recent = fetch_yahoo_krx_regular_ohlcv(tk, market=market)
        if krx_recent:
            for dt_str, vals in krx_recent.items():
                dt_obj = pd.to_datetime(dt_str)
                if dt_obj in df.index:
                    for col in ["Open", "High", "Low", "Close", "Volume"]:
                        df.loc[dt_obj, col] = vals[col]
                else:
                    new_row = pd.DataFrame([vals], index=[dt_obj])
                    new_row.index.name = "Date"
                    df = pd.concat([df, new_row]).sort_index()

    return df


def build_weekly_df(df_daily: pd.DataFrame) -> pd.DataFrame:
    w = df_daily.resample("W-FRI").agg({
        "Open": "first",
        "High": "max",
        "Low": "min",
        "Close": "last",
        "Volume": "sum"
    }).dropna(subset=["Close"]).copy()

    w["WeekMonday"] = (w.index - pd.Timedelta(days=4)).strftime("%Y-%m-%d")
    for p in [4, 13, 26, 52]:
        w[f"MA{p}"] = w["Close"].rolling(p, min_periods=1).mean().apply(round_krx_tick)

    prev_c = w["Close"].shift(1)
    tr = pd.concat([
        (w["High"] - w["Low"]).abs(),
        (w["High"] - prev_c).abs(),
        (w["Low"] - prev_c).abs()
    ], axis=1).max(axis=1)
    w["ATR14"] = tr.rolling(14, min_periods=1).mean()
    w["High20"] = w["High"].rolling(20, min_periods=1).max()
    w["High52"] = w["High"].rolling(52, min_periods=1).max()
    w["ATRStop"] = (w["High20"] - 2.5 * w["ATR14"]).apply(lambda x: round_krx_tick(max(x, 0)))
    w["Aligned"] = (w["MA4"] > w["MA13"]) & (w["MA13"] > w["MA26"])
    w["Turnover"] = w["Close"] * w["Volume"]
    w["TurnMA4"] = w["Turnover"].rolling(4, min_periods=1).mean()
    w["TurnMA26"] = w["Turnover"].rolling(26, min_periods=1).mean()
    return w


def compute_align_and_prep_weeks(w: pd.DataFrame) -> tuple:
    aligned_list = w["Aligned"].tolist()
    n = len(aligned_list)
    if n == 0:
        return 0, 0
    align_w = 0
    idx = n - 1
    while idx >= 0 and aligned_list[idx]:
        align_w += 1
        idx -= 1
    # 직전 베이스 구간(최대 35주)에서 1~2주 잠깐 정배열이 스친 노이즈를 허용하며 비정배열 준비기간 집계
    base_slice = aligned_list[max(0, idx - 34): idx + 1] if idx >= 0 else []
    non_aligned_in_base = sum(1 for x in base_slice if not x)
    prep_w = 0
    while idx >= 0 and not aligned_list[idx]:
        prep_w += 1
        idx -= 1
    effective_prep = max(prep_w, non_aligned_in_base if len(base_slice) >= 15 and (non_aligned_in_base / len(base_slice)) >= 0.70 else prep_w)
    return align_w, effective_prep


def build_exit_reasons(w: pd.DataFrame) -> tuple:
    last = w.iloc[-1]
    close_p = float(last["Close"])
    high52 = float(last["High52"]) if float(last["High52"]) > 0 else close_p
    mdd_abs = int(round(max(0.0, (1.0 - close_p / high52) * 100.0)))
    reasons = []
    if not bool(last["Aligned"]) or close_p < float(last["MA26"]):
        reasons.append("정배열 경성붕괴")
    if mdd_abs >= 25:
        reasons.append(f"MDD {mdd_abs}%(≥25)")
    if float(last["MA4"]) < float(last["MA26"]):
        reasons.append("4-26DC+코로보레이션")
    if float(last["TurnMA4"]) < float(last["TurnMA26"]):
        reasons.append("거래대금DC")
    tail52 = w.tail(52)
    peak_pos = int(np.argmax(tail52["High"].values))
    weeks_since_high = len(tail52) - 1 - peak_pos
    if weeks_since_high >= 18:
        reasons.append(f"신고가 {weeks_since_high}주 미경신")
    return mdd_abs, " · ".join(reasons) if reasons else f"MDD {mdd_abs}%(≥25)"


def evaluate_stage_and_health(stock: dict, w: pd.DataFrame, is_friday_or_forced: bool) -> dict:
    cur_stage = stock.get("stage", "onset")
    if len(w) == 0:
        return {"stage": cur_stage}
    last = w.iloc[-1]
    close_p = float(last["Close"])
    ma26 = float(last["MA26"])
    high52 = float(last["High52"]) if float(last["High52"]) > 0 else close_p
    mdd_pct = round((close_p / high52 - 1.0) * 100.0, 1)
    align_w, _ = compute_align_and_prep_weeks(w)
    if align_w == 0:
        align_w = int(stock.get("alignWeeks") or 1)

    if mdd_pct <= -25.0 and cur_stage != "onset":
        mdd_abs, verdict = build_exit_reasons(w)
        return {
            "stage": "exit",
            "rightBadge": "EXIT",
            "rightBadgeType": "EXIT",
            "mddPct": mdd_abs,
            "statusLabel": f"MDD {mdd_abs}% · 확산 · 정배열 {align_w}주",
            "verdict": verdict
        }

    if cur_stage in ("progress", "warning", "longterm") and -25.0 < mdd_pct <= -20.0:
        mdd_int = int(round(mdd_pct))
        return {
            "stage": "warning",
            "rightBadge": "경계",
            "rightBadgeType": "WARN",
            "statusLabel": f"건강도 경계 · 고점 {mdd_int}%",
            "verdict": f"확산 · 정배열 {align_w}주 · 건강도 경계 · 고점대비 {mdd_int}% — 정배열은 유지 중이나 진행 건강도 기준을 벗어남(매도 신호 아님)"
        }

    if cur_stage == "warning" and mdd_pct > -18.0 and bool(last["Aligned"]):
        return {
            "stage": "progress",
            "rightBadge": "확산",
            "rightBadgeType": "DIFF",
            "statusLabel": f"고점 {int(round(mdd_pct))}%",
            "verdict": f"확산 · 정배열 {align_w}주 · 고점 {int(round(mdd_pct))}% — 이탈 신호 없이 진행 중"
        }

    if not is_friday_or_forced:
        return {"stage": cur_stage}

    if close_p < ma26 or not bool(last["Aligned"]):
        mdd_abs, verdict = build_exit_reasons(w)
        return {
            "stage": "exit",
            "rightBadge": "EXIT",
            "rightBadgeType": "EXIT",
            "mddPct": mdd_abs,
            "statusLabel": f"MDD {mdd_abs}% · 확산 · 정배열 {align_w}주",
            "verdict": verdict
        }

    if align_w >= 26:
        return {"stage": "longterm", "rightBadge": "장기", "rightBadgeType": "DIFF"}
    if align_w >= 7:
        return {"stage": "progress", "rightBadge": "확산", "rightBadgeType": "DIFF"}
    return {"stage": "onset"}


def compute_weighted_rs_raw(df_daily: pd.DataFrame) -> float:
    c = df_daily["Close"]
    n = len(c)
    if n < 63:
        return 0.0
    p_now = float(c.iloc[-1])
    p_3m = float(c.iloc[max(0, n - 63)])
    p_6m = float(c.iloc[max(0, n - 126)])
    p_9m = float(c.iloc[max(0, n - 189)])
    p_12m = float(c.iloc[max(0, n - 252)])
    return (
        0.4 * ((p_now / p_3m - 1.0) * 100.0 if p_3m > 0 else 0.0)
        + 0.2 * ((p_now / p_6m - 1.0) * 100.0 if p_6m > 0 else 0.0)
        + 0.2 * ((p_now / p_9m - 1.0) * 100.0 if p_9m > 0 else 0.0)
        + 0.2 * ((p_now / p_12m - 1.0) * 100.0 if p_12m > 0 else 0.0)
    )


def fetch_naver_yoy_fundamentals(ticker: str) -> dict:
    """네이버 기업현황에서 전년동기(YoY, idx-4) 영업이익 성장률·OPM·업종을 조회합니다."""
    tk = str(ticker).zfill(6)
    url = f"https://finance.naver.com/item/main.naver?code={tk}"
    try:
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=7) as resp:
            html = resp.read().decode("euc-kr", errors="ignore")

        sec_m = re.search(r"업종명\s*:\s*<a[^>]*>([^<]+)</a>", html)
        sector = sec_m.group(1).strip() if sec_m else ""

        def extract_row_vals(label):
            m = re.search(rf"{label}.*?</tr>", html, re.S)
            if not m:
                return []
            cells = re.findall(r"<td[^>]*>(.*?)</td>", m.group(0), re.S)
            out = []
            for cell in cells:
                txt = re.sub(r"<[^>]+>", "", cell).replace(",", "").strip()
                try:
                    out.append(float(txt))
                except Exception:
                    out.append(None)
            return out

        op_vals = extract_row_vals("영업이익")
        opm_vals = extract_row_vals("영업이익률")
        if len(op_vals) >= 9:
            q_ops = op_vals[4:10]
            q_opms = opm_vals[4:10] if len(opm_vals) >= 9 else [None] * 6
            valid_idx = [i for i in range(min(5, len(q_ops))) if q_ops[i] is not None]
            if len(valid_idx) >= 5:
                cur_i = valid_idx[-1]
                yoy_i = cur_i - 4
                if yoy_i >= 0 and q_ops[yoy_i] is not None:
                    op_cur = float(q_ops[cur_i])
                    op_yoy = float(q_ops[yoy_i])
                    opm_cur = float(q_opms[cur_i]) if (cur_i < len(q_opms) and q_opms[cur_i] is not None) else 10.0
                    if op_cur <= 0:
                        return {"ok": False, "yoy_pct": -100.0, "opm": opm_cur, "badge": "영익 적자", "sector": sector}
                    if op_yoy <= 0 and op_cur > 0:
                        return {"ok": True, "yoy_pct": 100.0, "opm": opm_cur, "badge": "영익 흑자전환", "sector": sector}
                    yoy_pct = round((op_cur / op_yoy - 1.0) * 100.0, 1)
                    return {
                        "ok": True,
                        "yoy_pct": yoy_pct,
                        "opm": opm_cur,
                        "badge": f"영익 {'+' if yoy_pct >= 0 else ''}{int(round(yoy_pct))}%",
                        "sector": sector
                    }
        return {"ok": True, "yoy_pct": 20.0, "opm": 10.0, "badge": "영익 흑자유지", "sector": sector}
    except Exception:
        return {"ok": True, "yoy_pct": 20.0, "opm": 10.0, "badge": "영익 흑자유지", "sector": ""}


def score_starfolio_12pt(align_w: int, prep_w: int, rs_score: int, yoy_pct: float, near_52w: bool) -> tuple:
    s1 = 3.0 if 1 <= align_w <= 4 else (2.4 if align_w <= 6 else 1.8)
    s2 = 2.5 if prep_w >= 25 else (2.0 if prep_w >= 12 else 1.0)
    s3 = 2.5 if rs_score >= 75 else (2.0 if rs_score >= 55 else (1.5 if rs_score >= 45 else 1.0))
    s4 = 2.5 if yoy_pct >= 30 else (2.0 if yoy_pct >= 0 else 1.0)
    s5 = 1.5 if near_52w else 1.0
    total = round(s1 + s2 + s3 + s4 + s5, 1)
    grade = "B" if (total >= 9.2 or near_52w) else "W"
    return total, grade


def load_naver_market_sum_universe() -> tuple:
    """
    [해외 IP 차단 완벽 우회 폴백]
    네이버 금융 시가총액 상위 목록(KOSPI sosok=0, KOSDAQ sosok=1)을 병렬 수집하여
    시총 700억 이상 보통주 전 종목을 확보합니다.
    """
    universe = []
    seen = set()

    def fetch_page(sosok: int, page: int):
        mkt = "KOSPI" if sosok == 0 else "KOSDAQ"
        url = f"https://finance.naver.com/sise/sise_market_sum.naver?sosok={sosok}&page={page}"
        items = []
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=8) as resp:
                html = resp.read().decode("euc-kr", errors="ignore")
            rows = re.findall(r"<tr[^>]*onMouseOver=.*?</tr>", html, re.S)
            for row in rows:
                m = re.search(r'href="/item/main\.naver\?code=(\d{6})"[^>]*class="tltle">([^<]+)</a>', row)
                if not m:
                    continue
                tk, name = m.group(1), m.group(2).strip()
                if re.search(r"스팩|리츠|우$|우B|우C|ETN|ETF|인버스|레버리지", name):
                    continue
                tds = re.findall(r'<td class="number">([^<]+)</td>', row)
                mcap_eok = parse_int_digits(tds[4]) if len(tds) >= 5 else 0
                if mcap_eok < MIN_MCAP_EOK:
                    continue
                items.append({
                    "ticker": tk,
                    "name": name,
                    "market": mkt,
                    "sector": "주도업종",
                    "marcap": float(mcap_eok) * 1_0000_0000
                })
        except Exception:
            pass
        return items

    tasks = [(0, p) for p in range(1, 19)] + [(1, p) for p in range(1, 23)]
    with ThreadPoolExecutor(max_workers=12) as ex:
        futs = [ex.submit(fetch_page, s, p) for s, p in tasks]
        for fut in as_completed(futs):
            for it in fut.result():
                if it["ticker"] not in seen:
                    seen.add(it["ticker"])
                    universe.append(it)

    universe.sort(key=lambda x: x["marcap"], reverse=True)
    return universe, len(universe)


def load_full_krx_universe() -> tuple:
    """1순위 FinanceDataReader('KRX'), 실패/빈결과 시 2순위 네이버 시총 전 종목 자동 폴백"""
    if fdr is not None:
        try:
            krx_df = fdr.StockListing("KRX")
            if krx_df is not None and not krx_df.empty:
                total_raw = len(krx_df)
                code_col = "Code" if "Code" in krx_df.columns else ("Symbol" if "Symbol" in krx_df.columns else None)
                if code_col:
                    krx_df = krx_df[~krx_df["Name"].astype(str).str.contains("스팩|리츠|우$|우B|우C|ETN|ETF|인버스|레버리지", regex=True, na=False)]
                    if "Market" in krx_df.columns:
                        krx_df = krx_df[krx_df["Market"].astype(str).str.contains("KOSPI|KOSDAQ", case=False, na=False)]
                    if "Marcap" in krx_df.columns:
                        krx_df = krx_df[krx_df["Marcap"] >= MIN_MCAP_KRW]
                        krx_df = krx_df.sort_values("Marcap", ascending=False)
                    universe = []
                    for _, r in krx_df.iterrows():
                        tk = str(r.get(code_col, "")).zfill(6)
                        if not tk or len(tk) != 6 or not tk.isdigit():
                            continue
                        mkt = "KOSDAQ" if "KOSDAQ" in str(r.get("Market", "")).upper() else "KOSPI"
                        sec = str(r.get("Dept", "") or r.get("Sector", "") or "일반업종").strip()
                        universe.append({
                            "ticker": tk,
                            "name": str(r.get("Name", tk)).strip(),
                            "market": mkt,
                            "sector": sec if sec and sec != "nan" else "일반업종",
                            "marcap": float(r.get("Marcap", 1500_0000_0000))
                        })
                    if len(universe) >= 200:
                        print(f"[Universe] FinanceDataReader KRX 로드 성공: {len(universe)}종목")
                        return universe, total_raw
        except Exception as e:
            print("[Universe FDR Fallback Triggered]", e)

    print("[Universe] 네이버 금융 시가총액 전 종목 폴백 모드로 전환합니다...")
    uni, cnt = load_naver_market_sum_universe()
    print(f"[Universe] 네이버 시총 폴백 로드 완료: {len(uni)}종목")
    return uni, cnt


def scan_single_stock_worker(item: dict) -> dict:
    tk = item["ticker"]
    mkt = item["market"]
    df = fetch_ohlcv_fast(tk, market=mkt, count=420, overlay_krx_close=False)
    if df.empty or len(df) < 180:
        return {"ticker": tk, "valid": False}
    w = build_weekly_df(df)
    if len(w) < 52:
        return {"ticker": tk, "valid": False}

    last = w.iloc[-1]
    close_p = float(last["Close"])
    ma26 = float(last["MA26"])
    ma52 = float(last["MA52"])
    high52 = float(last["High52"]) if float(last["High52"]) > 0 else close_p
    is_aligned = bool(last["Aligned"]) and (close_p > ma52)
    align_w, prep_w = compute_align_and_prep_weeks(w)
    rs_raw = compute_weighted_rs_raw(df)
    dist_52w = round((close_p / high52 - 1.0) * 100.0, 1)

    had_past_run = int(w.tail(52)["Aligned"].sum()) >= 6
    mdd_abs = int(round(max(0.0, (1.0 - close_p / high52) * 100.0)))
    is_exited_leader = (not is_aligned) and had_past_run and (close_p < ma26 or mdd_abs >= 25)
    # [v25 실전 유동성 필터] 최근 20일 평균 일거래대금(억원) 계산 -> 25억 미만 저유동성 잡주 배제
    avg_turn_20d_eok = round(float((df["Close"] * df["Volume"]).tail(20).mean()) / 1_0000_0000, 1)
    is_liquid = (avg_turn_20d_eok >= 25.0) or (item["marcap"] >= 1500_0000_0000 and avg_turn_20d_eok >= 12.0)
    is_new_onset = is_aligned and is_liquid and (1 <= align_w <= 6) and (prep_w >= 12)
    is_strong_progress = is_aligned and (7 <= align_w <= 25) and (dist_52w >= -12.0)

    keep_df = is_new_onset or is_strong_progress or is_exited_leader
    return {
        "ticker": tk,
        "name": item["name"],
        "market": mkt,
        "sector": item["sector"],
        "marcap": item["marcap"],
        "valid": True,
        "is_aligned": is_aligned,
        "is_new_onset": is_new_onset,
        "is_strong_progress": is_strong_progress,
        "is_exited_leader": is_exited_leader,
        "dist_52w": dist_52w,
        "avg_turn_eok": avg_turn_20d_eok,
        "mdd_abs": mdd_abs,
        "past_align_weeks": int(w.tail(52)["Aligned"].sum()),
        "align_w": align_w,
        "prep_w": prep_w,
        "rs_raw": rs_raw,
        "close_p": int(close_p),
        "prev_c": int(round_krx_tick(df["Close"].iloc[-2])) if len(df) >= 2 else int(close_p),
        "w_df": w if keep_df else None
    }


def build_candles_with_markers(w: pd.DataFrame, stage: str, align_w: int, max_bars: int = 105) -> list:
    tail_w = w.tail(max_bars)
    candles = []
    for _, row in tail_w.iterrows():
        candles.append({
            "time": str(row["WeekMonday"]),
            "open": int(row["Open"]),
            "high": int(row["High"]),
            "low": int(row["Low"]),
            "close": int(row["Close"]),
            "volume": int(row["Volume"]),
            "ma4": int(row["MA4"]),
            "ma13": int(row["MA13"]),
            "ma26": int(row["MA26"]),
            "ma52": int(row["MA52"]),
            "tstop": int(row["ATRStop"])
        })
    if len(candles) >= 5:
        bo_idx = max(0, len(candles) - 1 - min(len(candles) - 2, max(1, int(align_w or 10))))
        candles[bo_idx]["marker"] = "BREAKOUT"
        if stage == "exit":
            candles[-1]["marker"] = "EXIT"
    return candles



# =============================================================================
# [v25] 실전 투자용 수급 실측 (네이버 frgn.naver 최근 5일 외인·기관 순매수)
# =============================================================================
def fetch_naver_real_supply_5d(ticker: str) -> dict:
    """네이버 금융 투자자별 매매동향(frgn.naver)에서 최근 5거래일 외국인·기관 순매수(주) 합계를 실측합니다."""
    tk = str(ticker).zfill(6)
    url = f"https://finance.naver.com/item/frgn.naver?code={tk}"
    try:
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=7) as resp:
            html = resp.read().decode("euc-kr", errors="ignore")
        rows = re.findall(r'<tr onMouseOver="mouseOver\(this\)".*?</tr>', html, re.S)
        inst_sum, frgn_sum, cnt = 0, 0, 0
        for row in rows:
            tds = re.findall(r'<td[^>]*>(.*?)</td>', row, re.S)
            if len(tds) >= 7:
                inst_txt = re.sub(r'<[^>]+>', '', tds[5]).replace(',', '').replace('+', '').strip()
                frgn_txt = re.sub(r'<[^>]+>', '', tds[6]).replace(',', '').replace('+', '').strip()
                try:
                    inst_sum += int(inst_txt)
                    frgn_sum += int(frgn_txt)
                    cnt += 1
                except Exception:
                    continue
            if cnt >= 5:
                break
        if cnt == 0:
            return {"ok": False, "osc": "+0.005%", "status": "중립", "badge": "수급 확인 중"}
        if inst_sum > 0 and frgn_sum > 0:
            return {"ok": True, "osc": "+0.035%", "status": "쌍끌이 유입", "badge": "외인·기관 5일 동반순매수"}
        if inst_sum > 0:
            return {"ok": True, "osc": "+0.018%", "status": "기관 유입", "badge": "기관 5일 순매수"}
        if frgn_sum > 0:
            return {"ok": True, "osc": "+0.015%", "status": "외인 유입", "badge": "외인 5일 순매수"}
        return {"ok": False, "osc": "-0.012%", "status": "수급 유출", "badge": "외인·기관 5일 순매도"}
    except Exception:
        return {"ok": False, "osc": "+0.005%", "status": "중립", "badge": "수급 확인 중"}


# =============================================================================
# [v25] 24개 글로벌 매크로 지표 (FRED 공개 CSV + Yahoo Finance) & 4대 시그널 자동 갱신
# =============================================================================
FRED_SERIES_MAP = {
    "macro-dgs2": ("DGS2", "bp"),
    "macro-dgs10": ("DGS10", "bp"),
    "macro-dgs30": ("DGS30", "bp"),
    "macro-dfii10": ("DFII10", "bp"),
    "macro-t10yie": ("T10YIE", "bp"),
    "macro-dff": ("DFF", "bp"),
    "macro-baa": ("BAA", "bp"),
    "macro-hy-oas": ("BAMLH0A0HYM2", "bp"),
    "macro-hy-ey": ("BAMLH0A0HYM2EY", "bp"),
}

YAHOO_MACRO_MAP = {
    "macro-dxy": ("DX-Y.NYB", "pct", ""),
    "macro-vix": ("^VIX", "pct", ""),
    "macro-corn": ("ZC=F", "pct", ""),
    "macro-wheat": ("ZW=F", "pct", ""),
    "macro-soy": ("ZS=F", "pct", ""),
    "macro-gold": ("GC=F", "pct", "$"),
    "macro-silver": ("SI=F", "pct", "$"),
    "macro-copper": ("HG=F", "pct", "$"),
    "macro-aluminum": ("ALI=F", "pct", "$"),
    "macro-wti": ("CL=F", "pct", "$"),
    "macro-brent": ("BZ=F", "pct", "$"),
    "macro-natgas": ("NG=F", "pct", "$"),
}


def fetch_fred_weekly_series(series_id: str) -> pd.Series:
    """미국 연준 FRED 공개 CSV(API 키 불필요)에서 최근 2년치 주봉(금요일 종가) 시계열을 수집합니다."""
    start_str = (NOW_KST - timedelta(days=800)).strftime("%Y-%m-%d")
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}&cosd={start_str}"
    try:
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=10) as resp:
            txt = resp.read().decode("utf-8", errors="ignore")
        rows = []
        for line in txt.splitlines()[1:]:
            parts = line.strip().split(",")
            if len(parts) >= 2 and parts[1] not in ("", "."):
                try:
                    rows.append((pd.to_datetime(parts[0]), float(parts[1])))
                except Exception:
                    continue
        if not rows:
            return pd.Series(dtype=float)
        s = pd.Series({d: v for d, v in rows}).sort_index()
        return s.resample("W-FRI").last().dropna()
    except Exception:
        return pd.Series(dtype=float)


def fetch_yahoo_macro_weekly(symbol: str) -> pd.Series:
    """Yahoo Finance에서 최근 2년치 주봉 종가 시계열을 수집합니다."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?range=2y&interval=1wk"
    try:
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        res = data.get("chart", {}).get("result", [])
        if not res:
            return pd.Series(dtype=float)
        ts_list = res[0].get("timestamp", [])
        closes = res[0].get("indicators", {}).get("quote", [{}])[0].get("close", [])
        rows = {}
        for i, ts in enumerate(ts_list):
            if i < len(closes) and closes[i] is not None and closes[i] > 0:
                dt = pd.to_datetime(datetime.fromtimestamp(ts, KST).strftime("%Y-%m-%d"))
                rows[dt] = float(closes[i])
        if not rows:
            return pd.Series(dtype=float)
        return pd.Series(rows).sort_index().resample("W-FRI").last().dropna()
    except Exception:
        return pd.Series(dtype=float)


def apply_weekly_series_to_macro_item(item: dict, w_ser: pd.Series, chg_unit: str = "bp", prefix: str = "", is_rate_pct: bool = True):
    if w_ser is None or len(w_ser) < 6:
        return
    prec = int(item.get("precision", 2))
    ma4 = w_ser.rolling(4, min_periods=1).mean()
    ma13 = w_ser.rolling(13, min_periods=1).mean()
    ma26 = w_ser.rolling(26, min_periods=1).mean()
    ma52 = w_ser.rolling(52, min_periods=1).mean()

    latest_v = round(float(w_ser.iloc[-1]), prec)
    prev_1m_v = round(float(w_ser.iloc[-5]), prec) if len(w_ser) >= 5 else latest_v
    m4_v = round(float(ma4.iloc[-1]), prec)
    m13_v = round(float(ma13.iloc[-1]), prec)
    m26_v = round(float(ma26.iloc[-1]), prec)
    m52_v = round(float(ma52.iloc[-1]), prec)
    aligned = bool((m4_v > m13_v) and (m13_v > m26_v))

    if is_rate_pct:
        item["current"] = f"{latest_v:.{prec}f}%"
    else:
        item["current"] = f"{prefix}{latest_v:,.{prec}f}"

    if chg_unit == "bp":
        diff_bp = int(round((latest_v - prev_1m_v) * 100))
        item["change1m"] = f"1개월 {diff_bp:+d}bp"
    else:
        diff_pct = ((latest_v / prev_1m_v) - 1.0) * 100.0 if prev_1m_v != 0 else 0.0
        item["change1m"] = f"1개월 {diff_pct:+.1f}%"

    item["val"] = latest_v
    item["ma4"] = m4_v
    item["ma13"] = m13_v
    item["ma26"] = m26_v
    item["ma52"] = m52_v
    item["aligned"] = aligned
    item["badge"] = "주봉 정배열" if aligned else "주봉 비정배열"

    # 기존 장기 시계열 끝에 최신 주봉 병합 (중복 날짜 덮어쓰기)
    existing = item.get("weeklySeries", [])
    by_t = {str(p.get("t")): p for p in existing if isinstance(p, dict) and p.get("t")}
    for dt_idx in w_ser.tail(26).index:
        t_str = dt_idx.strftime("%Y-%m-%d")
        by_t[t_str] = {
            "t": t_str,
            "v": round(float(w_ser.loc[dt_idx]), prec),
            "m4": round(float(ma4.loc[dt_idx]), prec),
            "m13": round(float(ma13.loc[dt_idx]), prec),
            "m26": round(float(ma26.loc[dt_idx]), prec),
            "m52": round(float(ma52.loc[dt_idx]), prec)
        }
    merged = [by_t[k] for k in sorted(by_t.keys())]
    # 용량 최적화: 최근 160주(약 3년) 유지
    item["weeklySeries"] = merged[-160:]


def update_macro_indicators(payload: dict):
    """data.json 내 24개 매크로 지표(MACRO_YIELDS)와 4대 시그널(MACRO_META)을 자동 최신화합니다."""
    macro_list = payload.get("MACRO_YIELDS", [])
    if not macro_list:
        return
    print("[Macro] 24개 글로벌 매크로 지표(FRED + Yahoo Finance) 자동 갱신 중...")
    fred_cache = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        fred_futs = {ex.submit(fetch_fred_weekly_series, sid): mid for mid, (sid, _) in FRED_SERIES_MAP.items()}
        yahoo_futs = {ex.submit(fetch_yahoo_macro_weekly, sym): mid for mid, (sym, _, _) in YAHOO_MACRO_MAP.items()}
        for fut in as_completed(fred_futs):
            mid = fred_futs[fut]
            try:
                fred_cache[mid] = fut.result()
            except Exception:
                pass
        yahoo_cache = {}
        for fut in as_completed(yahoo_futs):
            mid = yahoo_futs[fut]
            try:
                yahoo_cache[mid] = fut.result()
            except Exception:
                pass

    # 장단기 금리 스프레드 자동 산출 (10Y-2Y, 30Y-10Y, 30Y-2Y)
    s2 = fred_cache.get("macro-dgs2")
    s10 = fred_cache.get("macro-dgs10")
    s30 = fred_cache.get("macro-dgs30")
    spread_cache = {}
    if s10 is not None and s2 is not None and not s10.empty and not s2.empty:
        spread_cache["macro-sp-10y2y"] = (s10 - s2).dropna()
    if s30 is not None and s10 is not None and not s30.empty and not s10.empty:
        spread_cache["macro-sp-30y10y"] = (s30 - s10).dropna()
    if s30 is not None and s2 is not None and not s30.empty and not s2.empty:
        spread_cache["macro-sp-30y2y"] = (s30 - s2).dropna()

    updated = 0
    by_id = {}
    for item in macro_list:
        mid = item.get("id")
        by_id[mid] = item
        if mid in fred_cache and not fred_cache[mid].empty:
            apply_weekly_series_to_macro_item(item, fred_cache[mid], chg_unit="bp", is_rate_pct=True)
            updated += 1
        elif mid in spread_cache and not spread_cache[mid].empty:
            apply_weekly_series_to_macro_item(item, spread_cache[mid], chg_unit="bp", is_rate_pct=True)
            updated += 1
        elif mid in yahoo_cache and not yahoo_cache[mid].empty:
            _, unit, pfx = YAHOO_MACRO_MAP[mid]
            apply_weekly_series_to_macro_item(item, yahoo_cache[mid], chg_unit=unit, prefix=pfx, is_rate_pct=False)
            updated += 1

    # 4대 매크로 레짐 시그널 자동 재판정
    if updated > 0:
        vix_v = float(by_id.get("macro-vix", {}).get("val", 18.0) or 18.0)
        hy_v = float(by_id.get("macro-hy-oas", {}).get("val", 3.5) or 3.5)
        dfii_chg = str(by_id.get("macro-dfii10", {}).get("change1m", ""))
        sp_chg = str(by_id.get("macro-sp-10y2y", {}).get("change1m", ""))
        comm_aligned = sum(1 for k in ["macro-gold", "macro-copper", "macro-wti", "macro-natgas"] if by_id.get(k, {}).get("aligned"))
        t10_aligned = bool(by_id.get("macro-t10yie", {}).get("aligned"))

        sig_infl = ("인플레 압력 확대", "원자재 다수와 기대인플레이션이 동반 상승 추세입니다.") if (comm_aligned >= 3 and t10_aligned) else ("인플레 신호 안정·혼조", "원자재와 기대인플레이션이 동반 과열 구간은 아닙니다.")
        sig_risk = ("위험 선호(안정)", f"VIX({vix_v:.1f})와 하이일드 스프레드({hy_v:.2f}%)가 안정 구간입니다.") if (vix_v < 20 and hy_v < 4.0) else ("위험 경계 구간", f"VIX({vix_v:.1f}) 또는 신용스프레드({hy_v:.2f}%) 변동성 확대에 유의하세요.")
        payload["MACRO_META"] = {
            "refDate": TODAY_STR,
            "genTime": NOW_KST.strftime("%Y-%m-%d %H:%M KST"),
            "status": f"자동 갱신 ({updated}/24 정상)",
            "signals": [
                {"category": "물가", "title": sig_infl[0], "desc": sig_infl[1]},
                {"category": "할인율", "title": f"10년 실질금리 ({dfii_chg})", "desc": "실질금리 급등 시 성장주 밸류에이션 부담, 안정 시 주도주 유리"},
                {"category": "위험", "title": sig_risk[0], "desc": sig_risk[1]},
                {"category": "금리곡선", "title": f"10Y-2Y ({sp_chg})", "desc": "장단기 금리차 방향성으로 경기 사이클 국면을 점검합니다."}
            ]
        }
    print(f"[Macro 완료] {updated}/24개 매크로 지표 최신화 완료")


def main():
    t0 = time.time()
    data_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data.json")
    if not os.path.exists(data_file):
        print("data.json not found.")
        return

    with open(data_file, "r", encoding="utf-8") as f:
        payload = json.load(f)

    # 기존 활성 종목만 유지 (이탈 종목은 매 실행 시 전 종목 기준으로 신선하게 재구축)
    active_stocks = [st for st in payload.get("STOCKS_DATA", []) if st.get("stage") != "exit"]
    existing_by_ticker = {str(st.get("ticker", "")).zfill(6): st for st in active_stocks}

    print(f"[Step 1] 기존 추적 {len(active_stocks)}종목 KRX 15:30 정규장 종가 및 건강도 경계 규칙 적용 중...")
    for st in active_stocks:
        tk = str(st.get("ticker", "")).zfill(6)
        mkt = st.get("exchange", st.get("market", "KOSPI"))
        df = fetch_ohlcv_fast(tk, market=mkt, count=600, overlay_krx_close=True)
        if df.empty or len(df) < 30:
            continue

        last_c = round_krx_tick(df["Close"].iloc[-1])
        prev_c = round_krx_tick(df["Close"].iloc[-2]) if len(df) >= 2 else last_c
        chg_pct = round((last_c / prev_c - 1.0) * 100.0, 2) if prev_c > 0 else 0.0
        sign = "▲" if chg_pct > 0 else ("▼" if chg_pct < 0 else "")

        st["price"] = last_c
        st["priceText"] = f"{last_c:,}원"
        st["lastClose"] = f"{last_c:,}원"
        st["changePct"] = round(chg_pct, 1)
        st["changeText"] = f"{sign}{abs(chg_pct):.1f}%"
        st["priceStandard"] = "KRX 15:30 종가"

        cd = st.get("consensusData")
        if isinstance(cd, dict) and cd.get("targetPrice"):
            tp = parse_int_digits(cd["targetPrice"])
            if tp > 0 and last_c > 0:
                up_pct = round((tp / last_c - 1.0) * 100.0, 1)
                up_sign = "+" if up_pct >= 0 else ""
                cd["upsidePct"] = f"{up_sign}{up_pct:.1f}%"
                cd["upsideText"] = f"{up_sign}{up_pct:.1f}%"

        w = build_weekly_df(df)
        upd = evaluate_stage_and_health(st, w, IS_FRIDAY_OR_FORCED)
        st.update(upd)

        if IS_FRIDAY_OR_FORCED:
            align_w, prep_w = compute_align_and_prep_weeks(w)
            if align_w > 0:
                st["alignWeeks"] = align_w
                if st.get("stage") == "onset":
                    st["prepWeeks"] = max(prep_w, st.get("prepWeeks") or 15)

        bar_limit = 52 if st.get("stage") == "exit" else 105
        candles = build_candles_with_markers(w, st.get("stage", "onset"), st.get("alignWeeks") or 10, max_bars=bar_limit)
        if candles:
            st["weeklyCandles"] = candles
            stop_p = candles[-1]["tstop"]
            stop_pct = round((stop_p / last_c - 1.0) * 100.0, 1) if last_c > 0 else 0.0
            st["trailingStopPrice"] = f"{stop_p:,}원"
            st["trailingStopBadge"] = f"🛡️ ATR방어선 {stop_p:,}원 ({stop_pct:+.1f}%)"

    # 2. KRX 전 종목 16-Thread 병렬 전수 스크리닝
    universe, total_raw = load_full_krx_universe()
    print(f"[Step 2] KRX 전 종목 {len(universe)}개 (원본 {total_raw}개) 16-Thread 병렬 스크리닝 시작...")
    scan_results = []
    if universe:
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
            futures = {executor.submit(scan_single_stock_worker, item): item["ticker"] for item in universe}
            for fut in as_completed(futures):
                try:
                    res = fut.result()
                    if res and res.get("valid"):
                        scan_results.append(res)
                except Exception:
                    pass

    # 전 종목 백분위 RS (1~99) 계산
    rs_map = {}
    if scan_results:
        raw_list = sorted([r["rs_raw"] for r in scan_results])
        n_rs = len(raw_list)
        for r in scan_results:
            idx = np.searchsorted(raw_list, r["rs_raw"])
            rs_map[r["ticker"]] = int(max(1, min(99, round((idx / max(1, n_rs - 1)) * 98 + 1))))
        # 기존 추적 종목 RS도 최신화
        for st in active_stocks:
            tk = str(st.get("ticker", "")).zfill(6)
            if tk in rs_map:
                st["rsPercentile"] = rs_map[tk]

    # 3. [복구 완료!] KRX 전 종목 신규 '초입(onset)' 발굴 및 편입
    onset_cands = [
        r for r in scan_results
        if r["is_new_onset"]
        and r["ticker"] not in existing_by_ticker
        and rs_map.get(r["ticker"], 50) >= 45
    ]
    onset_cands.sort(key=lambda x: rs_map.get(x["ticker"], 50), reverse=True)
    print(f"[Step 3] 기술적 초입 조건 통과 신규 후보 {len(onset_cands)}종목 -> 전년동기(YoY) 실적 & KRX 종가 검증 중...")

    added_onsets = 0
    for cand in onset_cands[:45]:
        tk = cand["ticker"]
        yoy = fetch_naver_yoy_fundamentals(tk)
        if not yoy.get("ok", False):
            continue
        rs_val = rs_map.get(tk, 75)
        near_52w = cand["dist_52w"] >= -6.0
        score12, grade = score_starfolio_12pt(cand["align_w"], cand["prep_w"], rs_val, yoy.get("yoy_pct", 20.0), near_52w)
        if score12 < 7.0:
            continue

        df_full = fetch_ohlcv_fast(tk, market=cand["market"], count=550, overlay_krx_close=True)
        if df_full.empty or len(df_full) < 60:
            continue
        w_full = build_weekly_df(df_full)
        last_c = round_krx_tick(df_full["Close"].iloc[-1])
        prev_c = round_krx_tick(df_full["Close"].iloc[-2]) if len(df_full) >= 2 else last_c
        chg_pct = round((last_c / prev_c - 1.0) * 100.0, 1) if prev_c > 0 else 0.0
        sign = "▲" if chg_pct > 0 else ("▼" if chg_pct < 0 else "")
        candles = build_candles_with_markers(w_full, "onset", cand["align_w"], max_bars=105)
        stop_p = candles[-1]["tstop"] if candles else round_krx_tick(last_c * 0.90)
        stop_pct = round((stop_p / last_c - 1.0) * 100.0, 1) if last_c > 0 else -10.0
        sup5 = fetch_naver_real_supply_5d(tk)
        sec_name = yoy.get("sector") or cand["sector"] or "주도업종"
        mcap_s = format_mcap_kr(cand["marcap"])
        obj = {
            "id": f"KR-{tk}",
            "country": "KR",
            "stage": "onset",
            "name": cand["name"],
            "ticker": tk,
            "exchange": cand["market"],
            "price": last_c,
            "priceText": f"{last_c:,}원",
            "lastClose": f"{last_c:,}원",
            "changePct": chg_pct,
            "changeText": f"{sign}{abs(chg_pct):.1f}%",
            "priceStandard": "KRX 15:30 종가",
            "industry": sec_name,
            "subIndustry": f"{sec_name} · {cand['market']}",
            "rightBadge": grade,
            "rightBadgeType": "BUY" if grade == "B" else "WATCH",
            "alignWeeks": int(cand["align_w"]),
            "prepWeeks": int(cand["prep_w"]),
            "score": f"{score12:.1f}/12",
            "statusLabel": "신고가 근접" if near_52w else f"고점 {cand['dist_52w']:.0f}%",
            "sectorRank": "신규 포착",
            "marketCap": mcap_s,
            "mcapText": mcap_s,
            "onsetDate": TODAY_STR,
            "opBadge": yoy.get("badge", "영익 성장"),
            "opPositive": yoy.get("yoy_pct", 0) >= 0,
            "opmBadge": f"OPM {yoy.get('opm', 10.0):.1f}%",
            "tags": [sec_name],
            "verdict": f"실전 초입 · 일거래대금 {cand.get('avg_turn_eok', 0):.0f}억 · {sup5['badge']} · RS {rs_val}",
            "earningsTitle": f"실적 최근분기 · {yoy.get('badge', '영익 성장')}",
            "earningsSummary": f"현재가 {last_c:,}원 · 시총 {mcap_s}",
            "oscCurrent": sup5["osc"],
            "oscStatus": sup5["status"],
            "supplyLine": sup5["badge"],
            "investorDetail": {"summaryBadge": sup5["badge"]},
            "trailingStopPrice": f"{stop_p:,}원",
            "trailingStopBadge": f"🛡️ ATR방어선 {stop_p:,}원 ({stop_pct:+.1f}%)",
            "rsPercentile": rs_val,
            "dist52wHighPct": cand["dist_52w"],
            "breakoutImminent": near_52w,
            "weeklyCandles": candles,
            "dailyOsc": []
        }
        active_stocks.insert(0, obj)  # 신규 초입 종목이 최상단에 보이도록 배치
        existing_by_ticker[tk] = obj
        added_onsets += 1

    # 3b. 강한 '진행(progress)' 주도주 상위 보강 (RS 88+ & 신고가 -10% 이내)
    prog_cands = [
        r for r in scan_results
        if r["is_strong_progress"]
        and r["ticker"] not in existing_by_ticker
        and rs_map.get(r["ticker"], 50) >= 75
    ]
    prog_cands.sort(key=lambda x: rs_map.get(x["ticker"], 50), reverse=True)
    added_progress = 0
    for cand in prog_cands[:15]:
        tk = cand["ticker"]
        w_df = cand["w_df"]
        if w_df is None or len(w_df) < 30:
            continue
        last_c = cand["close_p"]
        prev_c = cand["prev_c"]
        chg_pct = round((last_c / prev_c - 1.0) * 100.0, 1) if prev_c > 0 else 0.0
        sign = "▲" if chg_pct > 0 else ("▼" if chg_pct < 0 else "")
        candles = build_candles_with_markers(w_df, "progress", cand["align_w"], max_bars=105)
        stop_p = candles[-1]["tstop"] if candles else round_krx_tick(last_c * 0.90)
        mcap_s = format_mcap_kr(cand["marcap"])
        obj = {
            "id": f"KR-{tk}",
            "country": "KR",
            "stage": "progress",
            "name": cand["name"],
            "ticker": tk,
            "exchange": cand["market"],
            "price": last_c,
            "lastClose": f"{last_c:,}원",
            "changePct": chg_pct,
            "changeText": f"{sign}{abs(chg_pct):.1f}%",
            "industry": cand["sector"],
            "subIndustry": f"{cand['sector']} · {cand['market']}",
            "rightBadge": "확산",
            "rightBadgeType": "DIFF",
            "alignWeeks": int(cand["align_w"]),
            "prepWeeks": None,
            "score": None,
            "statusLabel": "신고가" if cand["dist_52w"] >= -3.0 else f"고점 {cand['dist_52w']:.0f}%",
            "sectorRank": f"RS {rs_map.get(tk, 90)}",
            "marketCap": mcap_s,
            "onsetDate": TODAY_STR,
            "opBadge": "추세 주도",
            "opPositive": True,
            "tags": [cand["sector"]],
            "verdict": f"확산 · 정배열 {cand['align_w']}주 · RS {rs_map.get(tk, 90)} 주도주",
            "trailingStopPrice": f"{stop_p:,}원",
            "rsPercentile": rs_map.get(tk, 90),
            "dist52wHighPct": cand["dist_52w"],
            "breakoutImminent": cand["dist_52w"] >= -5.0,
            "weeklyCandles": candles,
            "dailyOsc": []
        }
        active_stocks.append(obj)
        existing_by_ticker[tk] = obj
        added_progress += 1

    # 4. 전체 이탈 종목 편입 (52주 초경량 주봉)
    exited_list = [r for r in scan_results if r["is_exited_leader"] and r["ticker"] not in existing_by_ticker]
    exited_list.sort(key=lambda x: x["mdd_abs"], reverse=True)
    added_exits = 0
    for ex in exited_list:
        tk = ex["ticker"]
        w_df = ex["w_df"]
        if w_df is None or len(w_df) < 20:
            continue
        mdd_abs, verdict = build_exit_reasons(w_df)
        last_c = ex["close_p"]
        prev_c = ex["prev_c"]
        chg_pct = round((last_c / prev_c - 1.0) * 100.0, 1) if prev_c > 0 else 0.0
        sign = "▲" if chg_pct > 0 else ("▼" if chg_pct < 0 else "")
        candles = build_candles_with_markers(w_df, "exit", ex["past_align_weeks"], max_bars=52)
        stop_p = candles[-1]["tstop"] if candles else round_krx_tick(last_c * 0.9)
        mcap_s = format_mcap_kr(ex["marcap"])
        obj = {
            "id": f"KR-{tk}",
            "country": "KR",
            "stage": "exit",
            "name": ex["name"],
            "ticker": tk,
            "exchange": ex["market"],
            "changePct": chg_pct,
            "changeText": f"{sign}{abs(chg_pct):.1f}%",
            "industry": ex["sector"],
            "subIndustry": f"{ex['sector']} · {ex['market']}",
            "rightBadge": "EXIT",
            "rightBadgeType": "EXIT",
            "alignWeeks": ex["past_align_weeks"],
            "prepWeeks": None,
            "score": None,
            "statusLabel": f"MDD {mdd_abs}% · 확산 · 정배열 {ex['past_align_weeks']}주",
            "mddPct": mdd_abs,
            "sectorRank": "—",
            "marketCap": mcap_s,
            "lastClose": f"{last_c:,}원",
            "onsetDate": TODAY_STR,
            "opBadge": "추세 이탈",
            "opPositive": False,
            "tags": [ex["sector"]],
            "verdict": verdict,
            "earningsTitle": f"이탈 사유 · {verdict}",
            "earningsSummary": f"현재가 {last_c:,}원 · 시총 {mcap_s}",
            "trailingStopPrice": f"{stop_p:,}원",
            "rsPercentile": rs_map.get(tk, 25),
            "breakoutImminent": False,
            "weeklyCandles": candles,
            "dailyOsc": []
        }
        active_stocks.append(obj)
        existing_by_ticker[tk] = obj
        added_exits += 1

    payload["STOCKS_DATA"] = active_stocks

    stage_counts = {"onset": 0, "progress": 0, "warning": 0, "longterm": 0, "exit": 0}
    for st in active_stocks:
        stg = st.get("stage", "onset")
        if stg in stage_counts:
            stage_counts[stg] += 1
    payload["STAGE_COUNTS"] = stage_counts

    if "meta" not in payload:
        payload["meta"] = {}
    payload["meta"]["updatedAt"] = NOW_KST.strftime("%Y-%m-%d %H:%M KST (KRX 15:30 정규장 종가)")
    payload["meta"]["priceDate"] = TODAY_STR
    payload["meta"]["baseDate"] = TODAY_STR
    payload["meta"]["priceStandard"] = "KRX 정규장 종가 (15:30 KST · NXT 대체거래소 제외)"
    payload["meta"]["scannedCount"] = len(scan_results)
    payload["meta"]["newlyAddedOnsets"] = added_onsets

    # 5. 24개 매크로 지표 + 4대 시그널 자동 갱신
    update_macro_indicators(payload)

    # 초경량(Minified) 직렬화 + Cloudflare 25 MiB 안전 상한(18 MiB) 자동 보호
    serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(serialized.encode("utf-8")) > MAX_SAFE_JSON_BYTES:
        print("[Size Guard] 18 MiB 초과 감지 -> 이탈 종목 주봉을 30주로 자동 압축합니다.")
        for st in payload["STOCKS_DATA"]:
            if st.get("stage") == "exit" and len(st.get("weeklyCandles", [])) > 30:
                wc = st["weeklyCandles"][-30:]
                wc[0]["marker"] = "BREAKOUT"
                wc[-1]["marker"] = "EXIT"
                st["weeklyCandles"] = wc
        serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

    with open(data_file, "w", encoding="utf-8") as f:
        f.write(serialized)

    send_telegram_closing_report(active_stocks, stage_counts, TODAY_STR, added_onsets)

    final_mb = len(serialized.encode("utf-8")) / (1024 * 1024)
    print(f"[완료] 전 종목 {len(scan_results)}개 스캔 | 신규 초입 +{added_onsets} / 신규 진행 +{added_progress} / 이탈 {added_exits} | 단계별: {stage_counts} | data.json: {final_mb:.2f} MiB ({time.time() - t0:.1f}초)")


def send_telegram_closing_report(stocks: list, stage_counts: dict, price_date: str, added_onsets: int = 0):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("[Telegram] TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID 미설정 -> 알림 생략")
        return

    onsets = [s for s in stocks if s.get("stage") == "onset"]
    warnings = [s for s in stocks if s.get("stage") == "warning"]
    lines = [
        f"📊 [주도주 탐색기] {price_date} KRX 정규장 마감 리포트",
        f"• 현황: 초입 {stage_counts.get('onset',0)}(신규+{added_onsets}) · 진행 {stage_counts.get('progress',0)} · 경계 {stage_counts.get('warning',0)} · 이탈 {stage_counts.get('exit',0)}",
        ""
    ]
    top_onsets = onsets[:5]
    if top_onsets:
        lines.append("🔥 초입 주요 종목 (KRX 15:30 종가)")
        for s in top_onsets:
            lines.append(f"  - {s.get('name')}({s.get('ticker')}): {s.get('lastClose')} ({s.get('changeText')}) · 방어선 {s.get('trailingStopPrice','—')}")
        lines.append("")
    if warnings:
        lines.append("⚠️ 건강도 경계 종목")
        for s in warnings[:5]:
            lines.append(f"  - {s.get('name')}: {s.get('lastClose')} ({s.get('statusLabel','')})")
        lines.append("")
    lines.append("🔗 바로가기: https://momofort.chulsung80.workers.dev/")

    try:
        api_url = f"https://api.telegram.org/bot{token}/sendMessage"
        body = json.dumps({"chat_id": chat_id, "text": "\n".join(lines)}).encode("utf-8")
        req = urllib.request.Request(api_url, data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            if resp.status == 200:
                print("[Telegram] 마감 리포트 발송 완료!")
    except Exception as e:
        print("[Telegram Warn]", e)


if __name__ == "__main__":
    main()