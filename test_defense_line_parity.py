#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MOMOFORT 방어선 단일 규칙 3자 일치 테스트 (update_data.py · update_us_data.py · worker.js · momofort_rules.py)
- 같은 KR/US 70주 OHLCV 입력으로 4개 구현의 본선(ATRStop)과 급락 백스톱(ATRStopHard)이
  KR 호가단위 / US $0.01 단위까지 100% 일치하는지 검증합니다.
- 보유 종목 전용 상향 고정 방어선(compute_holding_ratchet_stop)과 초입 B/W 등급 판정도 함께 검증합니다.
"""

import json
import os
import pathlib
import re
import subprocess
import unittest

import numpy as np
import pandas as pd

import momofort_rules as mr


def _make_fixture_bars(base_price: float, is_us: bool) -> list:
    """70주 합성 주봉: 0~25주 횡보, 26~58주 상승 정배열, 59~64주 눌림/이탈, 65~69주 급락."""
    bars = []
    start = pd.Timestamp("2025-07-04")
    p = base_price
    for i in range(70):
        dt = (start + pd.Timedelta(weeks=i)).strftime("%Y-%m-%d")
        if i < 25:
            chg = 0.004 if (i % 2 == 0) else -0.003
        elif i < 58:
            chg = 0.018 if (i % 4 != 0) else -0.006
        elif i < 65:
            chg = -0.014
        else:
            chg = -0.032
        o = p
        c = p * (1.0 + chg)
        h = max(o, c) * 1.022
        l = min(o, c) * 0.978
        if is_us:
            o, h, l, c = round(o, 2), round(h, 2), round(l, 2), round(c, 2)
        else:
            o, h, l, c = int(round(o)), int(round(h)), int(round(l)), int(round(c))
        bars.append({"time": dt, "open": o, "high": h, "low": l, "close": c, "volume": 100000 + i * 1000})
        p = c
    return bars


def _run_worker_js_stops(bars: list, is_us: bool) -> tuple:
    """worker.js에서 실제 방어선 계산 로직을 Node로 실행해 결과 추출."""
    root = pathlib.Path(__file__).resolve().parent
    wrk_src = (root / "worker.js").read_text(encoding="utf-8")
    # Extract roundKrxTick + weeklyCandles block from worker.js verbatim
    m = re.search(
        r"(const roundKrxTick = .*?const weeklyCandles = bars\.map\(\(b, i\) => \{.*?\n        \}\);)",
        wrk_src,
        re.S,
    )
    if not m:
        raise AssertionError("worker.js에서 방어선 계산 블록을 찾지 못했습니다.")
    block = m.group(1)

    js_harness = f"""
const bars = {json.dumps(bars)};
const isUs = {"true" if is_us else "false"};
const closes = bars.map(b => b.close);
const sma = (arr, idx, win) => {{
  if (idx + 1 < win) return null;
  let s = 0;
  for (let k = idx - win + 1; k <= idx; k++) s += arr[k];
  return s / win;
}};
const trs = bars.map((b, i) => {{
  if (i === 0) return b.high - b.low;
  const pc = closes[i - 1];
  return Math.max(b.high - b.low, Math.abs(b.high - pc), Math.abs(b.low - pc));
}});
{block}
console.log(JSON.stringify({{
  stops: weeklyCandles.map(w => w.trailingStop),
  hards: weeklyCandles.map(w => w.tstopHard),
  aligned: weeklyCandles.map(w => (w.ma4 != null && w.ma13 != null && w.ma26 != null && w.ma52 != null && w.ma4 >= w.ma13 && w.ma13 >= w.ma26 && w.ma26 >= w.ma52)),
}}));
"""
    res = subprocess.run(["node", "-e", js_harness], capture_output=True, text=True, check=True)
    out = json.loads(res.stdout)
    return out["stops"], out["hards"], out["aligned"]


class TestDefenseLineParity(unittest.TestCase):
    def test_kr_parity_worker_vs_rules(self):
        bars = _make_fixture_bars(50000.0, is_us=False)
        w_stops, w_hards, w_aligned = _run_worker_js_stops(bars, is_us=False)
        r_stops, r_hards = mr.compute_weekly_atr_stops(
            [b["close"] for b in bars],
            [b["high"] for b in bars],
            [b["low"] for b in bars],
            w_aligned,
            is_us=False,
        )
        self.assertEqual(w_stops, r_stops)
        self.assertEqual(w_hards, r_hards)
        # Hard stop must never exceed main stop
        for s, h in zip(r_stops, r_hards):
            self.assertLessEqual(h, s)

    def test_us_parity_worker_vs_rules_and_us_screener(self):
        bars = _make_fixture_bars(120.0, is_us=True)
        w_stops, w_hards, w_aligned = _run_worker_js_stops(bars, is_us=True)
        r_stops, r_hards = mr.compute_weekly_atr_stops(
            [b["close"] for b in bars],
            [b["high"] for b in bars],
            [b["low"] for b in bars],
            w_aligned,
            is_us=True,
        )
        self.assertEqual(w_stops, r_stops)
        self.assertEqual(w_hards, r_hards)

        # Cross-check update_us_data.evaluate_us_weekly_df on aligned uptrend matches worker.js & momofort_rules
        import update_us_data as uud
        up_bars = []
        dt = pd.Timestamp("2025-01-03")
        px = 100.0
        for i in range(80):
            px *= 1.002 if i < 55 else 1.012
            up_bars.append({
                "time": dt.strftime("%Y-%m-%d"),
                "open": round(px * 0.99, 2),
                "high": round(px * 1.02, 2),
                "low": round(px * 0.98, 2),
                "close": round(px, 2),
                "volume": 5_000_000,
            })
            dt += pd.Timedelta(days=7)
        up_w_stops, up_w_hards, _ = _run_worker_js_stops(up_bars, is_us=True)
        df = pd.DataFrame(up_bars)
        df.index = pd.to_datetime(df["time"])
        df["date"] = df["time"]
        df = df.rename(columns={"open": "Open", "high": "High", "low": "Low", "close": "Close", "volume": "Volume"})
        ev = uud.evaluate_us_weekly_df({"ticker": "TEST", "name": "Test Corp", "sectorEn": "Information Technology"}, df)
        self.assertTrue(ev and ev.get("stage"), "evaluate_us_weekly_df did not produce a stage")
        self.assertAlmostEqual(float(ev["stop_p"]), up_w_stops[-1], places=2)
        self.assertAlmostEqual(float(ev["stop_hard_p"]), up_w_hards[-1], places=2)

    def test_kr_update_data_build_weekly_df_parity(self):
        import update_data as ud
        bars = _make_fixture_bars(50000.0, is_us=False)
        df = pd.DataFrame(bars)
        df.index = pd.to_datetime(df["time"])
        df = df.rename(columns={"open": "Open", "high": "High", "low": "Low", "close": "Close", "volume": "Volume"})
        w = ud.build_weekly_df(df)
        r_stops, r_hards = mr.compute_weekly_atr_stops(
            w["Close"].tolist(), w["High"].tolist(), w["Low"].tolist(), w["Aligned"].tolist(), is_us=False
        )
        self.assertEqual(w["ATRStop"].tolist(), r_stops)
        self.assertEqual(w["ATRStopHard"].tolist(), r_hards)

    def test_holding_ratchet_stop_never_decreases_after_entry(self):
        bars = _make_fixture_bars(50000.0, is_us=False)
        entry_idx = 45
        h_stops, h_hards = mr.compute_holding_ratchet_stop(
            [b["close"] for b in bars],
            [b["high"] for b in bars],
            [b["low"] for b in bars],
            entry_idx=entry_idx,
            is_us=False,
        )
        # Before entry must be 0
        self.assertTrue(all(x == 0 for x in h_stops[:entry_idx]))
        # From entry onward, monotonic non-decreasing even during late crash
        for i in range(entry_idx + 1, len(h_stops)):
            self.assertGreaterEqual(h_stops[i], h_stops[i - 1])
            self.assertGreaterEqual(h_hards[i], h_hards[i - 1])
            self.assertLessEqual(h_hards[i], h_stops[i])

    def test_onset_grade_b_and_w(self):
        self.assertEqual(mr.evaluate_onset_grade(3, 24, 110, 100, 90, 80, 79), ("B", "BUY"))
        self.assertEqual(mr.evaluate_onset_grade(3, 10, 110, 100, 90, 80, 79), ("W", "WATCH"))  # prep < 20
        self.assertEqual(mr.evaluate_onset_grade(3, 24, 150, 100, 90, 80, 79), ("W", "WATCH"))  # overheated > 1.35x MA13


if __name__ == "__main__":
    unittest.main(verbosity=2)
