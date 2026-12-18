#!/usr/bin/env python3
"""
MOMOFORT 전략 정식 검증 백테스트 (Walk-Forward · 비용/슬리피지 · ATR 민감도 · A안 vs B안)
- --local: 로컬 data.json의 weeklyCandles만으로 오프라인 즉시 실행 (네트워크 호출 없음)
- --fetch: 네이버 주봉 260주(5년) 수집 후 4년(2023~2026) Walk-Forward 실행 (로컬 PC / GitHub Actions용)
- 룩어헤드 방지: 주봉 종가 확정 후 '다음 주 시가(Next Open)' 체결
- [v81.67] 52주 미만(HistoryShort) 구간 정배열 제외 반영
"""

import argparse
import json
import os
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed

import numpy as np
import pandas as pd

UA = "Mozilla/5.0 (compatible; Google-Agent; +https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)"
CACHE_FILE = "/tmp/momofort_bt_weekly_260w.json"


def fetch_weekly_260(ticker: str) -> list:
    tk = str(ticker).zfill(6)
    url = f"https://fchart.stock.naver.com/sise.nhn?symbol={tk}&timeframe=week&count=260&requestType=0"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=10) as r:
            raw = r.read().decode("euc-kr", errors="ignore")
        root = ET.fromstring(raw)
        rows = []
        for it in root.findall(".//item"):
            p = it.attrib.get("data", "").split("|")
            if len(p) >= 6 and len(p[0]) == 8:
                c = float(p[4])
                if c <= 0:
                    continue
                o = float(p[1]) if float(p[1]) > 0 else c
                h = float(p[2]) if float(p[2]) > 0 else c
                l = float(p[3]) if float(p[3]) > 0 else c
                v = float(p[5])
                dt = p[0]
                rows.append([f"{dt[:4]}-{dt[4:6]}-{dt[6:8]}", o, h, l, c, v])
        return rows
    except Exception:
        return []


def load_from_data_json(data_json_path: str) -> dict:
    """data.json에 내장된 weeklyCandles를 그대로 로드 (ma4/13/26/52 이미 포함, 0 네트워크 호출)"""
    with open(data_json_path, "r", encoding="utf-8") as f:
        dj = json.load(f)
    stocks = dj.get("STOCKS_DATA") or []
    prepared = {}
    for s in stocks:
        tk = str(s.get("ticker") or "").zfill(6)
        wc = s.get("weeklyCandles") or []
        if not tk or len(wc) < 52:
            continue
        dates = [str(c.get("time") or "") for c in wc]
        o = np.array([float(c.get("open") or c.get("close") or 0) for c in wc], dtype=float)
        h = np.array([float(c.get("high") or c.get("close") or 0) for c in wc], dtype=float)
        l = np.array([float(c.get("low") or c.get("close") or 0) for c in wc], dtype=float)
        c = np.array([float(c.get("close") or 0) for c in wc], dtype=float)
        v = np.array([float(c.get("volume") or 0) for c in wc], dtype=float)
        ma4 = np.array([float(c.get("ma4") or 0) for c in wc], dtype=float)
        ma13 = np.array([float(c.get("ma13") or 0) for c in wc], dtype=float)
        ma26 = np.array([float(c.get("ma26") or 0) for c in wc], dtype=float)
        ma52 = np.array([float(c.get("ma52") or 0) for c in wc], dtype=float)

        s_c, s_h, s_l = pd.Series(c), pd.Series(h), pd.Series(l)
        prev_c = s_c.shift(1)
        tr = pd.concat([(s_h - s_l).abs(), (s_h - prev_c).abs(), (s_l - prev_c).abs()], axis=1).max(axis=1)
        atr14 = tr.rolling(14, min_periods=1).mean().values
        close20 = s_c.rolling(20, min_periods=1).max().values
        high20 = s_h.rolling(20, min_periods=1).max().values
        turn4 = pd.Series(c * v).rolling(4, min_periods=1).mean().values
        aligned = (ma4 > 0) & (ma52 > 0) & (ma4 >= ma13) & (ma13 >= ma26) & (ma26 >= ma52)

        prepared[tk] = {
            "name": s.get("name", tk),
            "dates": dates,
            "o": o, "h": h, "l": l, "c": c, "v": v,
            "ma4": ma4, "ma13": ma13, "ma26": ma26, "ma52": ma52,
            "turn4": turn4, "atr14": atr14, "close20": close20, "high20": high20,
            "aligned": aligned,
            "start_idx": 14,  # data.json ma52는 이미 52주 풀히스토리로 사전 계산됨
        }
    return prepared


def load_from_naver_5y(data_json_path: str) -> dict:
    if os.path.exists(CACHE_FILE):
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
    else:
        with open(data_json_path, "r", encoding="utf-8") as f:
            dj = json.load(f)
        tickers = sorted({str(s.get("ticker") or "").zfill(6) for s in (dj.get("STOCKS_DATA") or []) if s.get("ticker")})
        raw = {}
        with ThreadPoolExecutor(max_workers=8) as ex:
            futs = {ex.submit(fetch_weekly_260, tk): tk for tk in tickers}
            for fut in as_completed(futs):
                tk = futs[fut]
                rows = fut.result()
                if len(rows) >= 60:
                    raw[tk] = rows
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(raw, f)

    prepared = {}
    for tk, rows in raw.items():
        dates = [r[0] for r in rows]
        o = np.array([r[1] for r in rows], dtype=float)
        h = np.array([r[2] for r in rows], dtype=float)
        l = np.array([r[3] for r in rows], dtype=float)
        c = np.array([r[4] for r in rows], dtype=float)
        v = np.array([r[5] for r in rows], dtype=float)
        s_c, s_h, s_l = pd.Series(c), pd.Series(h), pd.Series(l)
        ma4 = s_c.rolling(4, min_periods=1).mean().values
        ma13 = s_c.rolling(13, min_periods=1).mean().values
        ma26 = s_c.rolling(26, min_periods=1).mean().values
        ma52 = s_c.rolling(52, min_periods=1).mean().values
        prev_c = s_c.shift(1)
        tr = pd.concat([(s_h - s_l).abs(), (s_h - prev_c).abs(), (s_l - prev_c).abs()], axis=1).max(axis=1)
        atr14 = tr.rolling(14, min_periods=1).mean().values
        close20 = s_c.rolling(20, min_periods=1).max().values
        high20 = s_h.rolling(20, min_periods=1).max().values
        turn4 = pd.Series(c * v).rolling(4, min_periods=1).mean().values
        aligned = (ma4 >= ma13) & (ma13 >= ma26) & (ma26 >= ma52)
        aligned[:51] = False  # [v81.67] 52주 미만 제외
        prepared[tk] = {
            "name": tk,
            "dates": dates,
            "o": o, "h": h, "l": l, "c": c, "v": v,
            "ma4": ma4, "ma13": ma13, "ma26": ma26, "ma52": ma52,
            "turn4": turn4, "atr14": atr14, "close20": close20, "high20": high20,
            "aligned": aligned,
            "start_idx": 52,
        }
    return prepared


def simulate_trades(
    prepared: dict,
    atr_mult: float = 2.5,
    formula: str = "B",
    roundtrip_cost_pct: float = 0.35,
    start_date: str = "2023-01-01",
    end_date: str = "2026-12-31",
    min_prep_weeks: int = 10,
) -> list:
    cost_mult = roundtrip_cost_pct / 100.0
    trades = []

    for tk, d in prepared.items():
        dates = d["dates"]
        n = len(dates)
        o, h, l, c = d["o"], d["h"], d["l"], d["c"]
        ma4, ma13, ma26, ma52 = d["ma4"], d["ma13"], d["ma26"], d["ma52"]
        turn4, atr14 = d["turn4"], d["atr14"]
        base20 = d["close20"] if formula == "B" else d["high20"]
        aligned = d["aligned"]

        raw_stop = np.maximum(0.0, base20 - atr_mult * atr14)
        tstop = np.zeros(n, dtype=float)
        prev_s = 0.0
        for idx in range(n):
            if (not aligned[idx]) or prev_s <= 0.0 or c[idx] < prev_s:
                cur_s = raw_stop[idx]
            else:
                cur_s = max(prev_s, raw_stop[idx])
            tstop[idx] = cur_s
            prev_s = cur_s

        in_pos = False
        entry_px = 0.0
        entry_dt = ""
        entry_idx = -1
        peak_px = 0.0

        i = max(d.get("start_idx", 14), 5)
        while i < n - 1:
            dt = dates[i]
            if not in_pos:
                if start_date <= dt <= end_date:
                    if aligned[i] and (not aligned[i - 1]):
                        win_start = max(0, i - 52)
                        low_rel = int(np.argmin(l[win_start:i])) if i > win_start else 0
                        prep_w = i - (win_start + low_rel)
                        not_overheated = (c[i] <= ma13[i] * 1.35) and (c[i] <= ma26[i] * 1.60)
                        ma52_ok = ma52[i] >= ma52[max(0, i - 4)] * 0.99
                        liq_ok = turn4[i] >= 250_0000_0000
                        if prep_w >= min_prep_weeks and not_overheated and ma52_ok and liq_ok:
                            entry_px = o[i + 1]
                            if entry_px > 0:
                                entry_dt = dates[i + 1]
                                entry_idx = i + 1
                                peak_px = max(entry_px, c[i + 1])
                                in_pos = True
                                i += 1
                                continue
                i += 1
            else:
                if c[i] > peak_px:
                    peak_px = c[i]
                mdd_from_peak = (peak_px - c[i]) / peak_px if peak_px > 0 else 0.0
                exit_reason = ""
                if c[i] < tstop[i]:
                    exit_reason = "ATR_STOP"
                elif ma4[i] < ma26[i]:
                    exit_reason = "DC_4_26"
                elif mdd_from_peak >= 0.25:
                    exit_reason = "MDD_25"

                if exit_reason:
                    exit_px = o[i + 1]
                    exit_dt = dates[i + 1]
                    gross_ret = (exit_px / entry_px - 1.0) if entry_px > 0 else 0.0
                    net_ret = gross_ret - cost_mult
                    trades.append({
                        "ticker": tk,
                        "entry_dt": entry_dt,
                        "exit_dt": exit_dt,
                        "hold_weeks": (i + 1) - entry_idx,
                        "gross_ret": gross_ret,
                        "net_ret": net_ret,
                        "reason": exit_reason,
                    })
                    in_pos = False
                    i += 1
                    continue
                i += 1

        if in_pos:
            exit_px = c[-1]
            gross_ret = (exit_px / entry_px - 1.0) if entry_px > 0 else 0.0
            net_ret = gross_ret - cost_mult
            trades.append({
                "ticker": tk,
                "entry_dt": entry_dt,
                "exit_dt": dates[-1] + "*",
                "hold_weeks": (n - 1) - entry_idx,
                "gross_ret": gross_ret,
                "net_ret": net_ret,
                "reason": "OPEN_MTM",
            })

    return trades


def summarize_trades(trades: list) -> dict:
    if not trades:
        return {"n": 0, "win_rate": 0.0, "pf": 0.0, "avg_ret": 0.0, "med_ret": 0.0, "avg_win": 0.0, "avg_loss": 0.0, "avg_hold": 0.0}
    rets = np.array([t["net_ret"] for t in trades], dtype=float)
    wins = rets[rets > 0]
    losses = rets[rets <= 0]
    sum_w = float(wins.sum()) if len(wins) else 0.0
    sum_l = abs(float(losses.sum())) if len(losses) else 0.0
    pf = (sum_w / sum_l) if sum_l > 0 else 99.9
    return {
        "n": len(trades),
        "win_rate": round(len(wins) / len(rets) * 100.0, 1),
        "pf": round(pf, 2),
        "avg_ret": round(float(rets.mean()) * 100.0, 2),
        "med_ret": round(float(np.median(rets)) * 100.0, 2),
        "avg_win": round(float(wins.mean()) * 100.0, 2) if len(wins) else 0.0,
        "avg_loss": round(float(losses.mean()) * 100.0, 2) if len(losses) else 0.0,
        "avg_hold": round(float(np.mean([t["hold_weeks"] for t in trades])), 1),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="/tmp/dj.json")
    ap.add_argument("--fetch", action="store_true", help="네이버 260주(5년) 실데이터 수집 후 4년 Walk-Forward")
    args = ap.parse_args()

    if args.fetch:
        prepared = load_from_naver_5y(args.data)
        splits = [
            ("IS  (2023~2024)", "2023-01-01", "2024-12-31"),
            ("OOS (2025~2026)", "2025-01-01", "2026-12-31"),
        ]
        min_prep = 20
        title = f"4년 Walk-Forward ({len(prepared)}종목, 2023~2026)"
    else:
        prepared = load_from_data_json(args.data)
        splits = [
            ("IS  (2025-01~2026-06)", "2025-01-01", "2026-06-30"),
            ("OOS (2026-07~2026-12)", "2026-07-01", "2026-12-31"),
        ]
        min_prep = 10
        title = f"data.json 오프라인 검증 ({len(prepared)}종목, 2025~2026)"

    print(f"=== MOMOFORT 정식 검증 백테스트: {title} ===\n")

    print("[1] 비용·슬리피지별 성과 (B안 2.5×ATR, 전체 기간)")
    for cost in (0.0, 0.35, 0.70):
        s = summarize_trades(simulate_trades(prepared, atr_mult=2.5, formula="B", roundtrip_cost_pct=cost, min_prep_weeks=min_prep))
        print(f"  왕복비용 {cost:.2f}% | 거래 {s['n']:3d}건 | 승률 {s['win_rate']:4.1f}% | PF {s['pf']:4.2f} | 평균 {s['avg_ret']:+6.2f}% | 중앙값 {s['med_ret']:+5.2f}% | 보유 {s['avg_hold']:4.1f}주")

    print("\n[2] 기간 분할 (In-Sample vs Out-of-Sample, B안 2.5×ATR, 비용 0.35%)")
    for lbl, s_dt, e_dt in splits:
        s = summarize_trades(simulate_trades(prepared, atr_mult=2.5, formula="B", roundtrip_cost_pct=0.35, start_date=s_dt, end_date=e_dt, min_prep_weeks=min_prep))
        print(f"  {lbl:22s} | 거래 {s['n']:3d}건 | 승률 {s['win_rate']:4.1f}% | PF {s['pf']:4.2f} | 평균 {s['avg_ret']:+6.2f}% | 중앙값 {s['med_ret']:+5.2f}% | 익절 {s['avg_win']:+5.1f}% / 손절 {s['avg_loss']:+5.1f}%")

    print("\n[3] ATR 계수 민감도 검증 (B안, 왕복비용 0.35%)")
    for k in (1.5, 2.0, 2.5, 3.0, 3.5):
        s_all = summarize_trades(simulate_trades(prepared, atr_mult=k, formula="B", roundtrip_cost_pct=0.35, min_prep_weeks=min_prep))
        s_is = summarize_trades(simulate_trades(prepared, atr_mult=k, formula="B", roundtrip_cost_pct=0.35, start_date=splits[0][1], end_date=splits[0][2], min_prep_weeks=min_prep))
        s_oos = summarize_trades(simulate_trades(prepared, atr_mult=k, formula="B", roundtrip_cost_pct=0.35, start_date=splits[1][1], end_date=splits[1][2], min_prep_weeks=min_prep))
        mark = " <- 현재" if k == 2.5 else ""
        print(f"  {k:.1f}×ATR | 전체 PF {s_all['pf']:4.2f} ({s_all['avg_ret']:+5.2f}%) | IS PF {s_is['pf']:4.2f} | OOS PF {s_oos['pf']:4.2f}{mark}")

    print("\n[4] 방어선 공식 A안(High20) vs B안(Close20) 비교 (2.5×ATR, 비용 0.35%)")
    for fm, name in [("A", "A안 (High20)"), ("B", "B안 (Close20)")]:
        s_all = summarize_trades(simulate_trades(prepared, atr_mult=2.5, formula=fm, roundtrip_cost_pct=0.35, min_prep_weeks=min_prep))
        s_is = summarize_trades(simulate_trades(prepared, atr_mult=2.5, formula=fm, roundtrip_cost_pct=0.35, start_date=splits[0][1], end_date=splits[0][2], min_prep_weeks=min_prep))
        s_oos = summarize_trades(simulate_trades(prepared, atr_mult=2.5, formula=fm, roundtrip_cost_pct=0.35, start_date=splits[1][1], end_date=splits[1][2], min_prep_weeks=min_prep))
        print(f"  {name:14s} | 전체 PF {s_all['pf']:4.2f} ({s_all['avg_ret']:+5.2f}%) | IS PF {s_is['pf']:4.2f} | OOS PF {s_oos['pf']:4.2f}")


if __name__ == "__main__":
    main()
