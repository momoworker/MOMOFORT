#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MOMOFORT 핵심 판정·방어선 단일 규칙 모듈 (v82.25)
- update_data.py / update_us_data.py / worker.js 가 동일한 B안 방어선·초입 등급 규칙을 공유하기 위한 기준 구현.
- 규칙 명세 (B안 단일 소스):
  * ATR14 = 14주 단순이동평균 True Range (min_periods=1)
  * Close20 = 최근 20주 종가 최고가 (min_periods=1)
  * 본선: raw = max(0, Close20 - 2.5 * ATR14) (US는 하한 0.01)
  * 급락 백스톱: raw_hard = max(0, Close20 - 3.5 * ATR14) (US는 하한 0.01)
  * 스크리너 래칫: 4선 정배열(aligned) & prev_stop > 0 & close >= prev_stop 이면 max(prev_stop, raw), 아니면 raw
  * 보유 전용 래칫(compute_holding_ratchet_stop): 매수일(entry_idx) 이후 절대 하향하지 않는 상향 고정 추적
  * 반올림: KR은 KRX 호가단위(round_krx_tick), US는 소수점 2자리
"""

from typing import List, Sequence, Tuple

ATR_STOP_MULT = 2.5
ATR_HARD_STOP_MULT = 3.5
ATR_STOP_BUFFER_PCT = 0.005
ATR_STOP_CONFIRM_DAYS = 2
ATR_CLOSE_LOOKBACK = 20
ATR_PERIOD = 14


def round_krx_tick(price: float) -> int:
    """KRX 호가단위 반올림 (update_data.py / worker.js 동일)."""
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


def _calc_atr14_and_close20(
    closes: Sequence[float],
    highs: Sequence[float],
    lows: Sequence[float],
) -> Tuple[List[float], List[float]]:
    n = len(closes)
    trs: List[float] = []
    for i in range(n):
        h, l, c = float(highs[i]), float(lows[i]), float(closes[i])
        if i == 0:
            trs.append(abs(h - l))
        else:
            pc = float(closes[i - 1])
            trs.append(max(abs(h - l), abs(h - pc), abs(l - pc)))
    atr14: List[float] = []
    close20: List[float] = []
    for i in range(n):
        a_start = max(0, i - ATR_PERIOD + 1)
        atr14.append(sum(trs[a_start:i + 1]) / (i - a_start + 1))
        c_start = max(0, i - ATR_CLOSE_LOOKBACK + 1)
        close20.append(max(float(x) for x in closes[c_start:i + 1]))
    return atr14, close20


def compute_weekly_atr_stops(
    closes: Sequence[float],
    highs: Sequence[float],
    lows: Sequence[float],
    aligned: Sequence[bool],
    is_us: bool = False,
) -> Tuple[List[float], List[float]]:
    """한·미 공통 B안 주봉 방어선(본선, 3.5x 백스톱) 계산."""
    n = len(closes)
    if n == 0:
        return [], []
    atr14, close20 = _calc_atr14_and_close20(closes, highs, lows)
    floor_v = 0.01 if is_us else 0.0

    stops: List[float] = []
    stops_hard: List[float] = []
    prev_s = 0.0
    prev_h = 0.0
    for i in range(n):
        c_v = float(closes[i])
        is_al = bool(aligned[i])
        rs_v = max(floor_v, close20[i] - ATR_STOP_MULT * atr14[i])
        rh_v = max(floor_v, close20[i] - ATR_HARD_STOP_MULT * atr14[i])

        cur_s = rs_v if (not is_al or prev_s <= 0.0 or c_v < prev_s) else max(prev_s, rs_v)
        cur_h = rh_v if (not is_al or prev_h <= 0.0 or c_v < prev_h) else max(prev_h, rh_v)

        if is_us:
            s_out = round(cur_s, 2)
            h_out = round(min(cur_s, cur_h), 2)
        else:
            s_out = round_krx_tick(cur_s)
            h_out = min(s_out, round_krx_tick(cur_h))

        stops.append(s_out)
        stops_hard.append(h_out)
        prev_s = cur_s
        prev_h = cur_h
    return stops, stops_hard


def compute_holding_ratchet_stop(
    closes: Sequence[float],
    highs: Sequence[float],
    lows: Sequence[float],
    entry_idx: int,
    is_us: bool = False,
) -> Tuple[List[float], List[float]]:
    """
    [보유 종목 전용 상향 고정(ratchet-only) 방어선]
    - 매수 주(entry_idx)부터 정배열 여부나 일시 하락과 무관하게 방어선이 절대 내려가지 않음.
    - 매수 주 이전 구간은 0 반환.
    """
    n = len(closes)
    if n == 0:
        return [], []
    entry_i = max(0, min(int(entry_idx), n - 1))
    atr14, close20 = _calc_atr14_and_close20(closes, highs, lows)
    floor_v = 0.01 if is_us else 0.0

    stops: List[float] = []
    stops_hard: List[float] = []
    best_s = 0.0
    best_h = 0.0
    for i in range(n):
        if i < entry_i:
            stops.append(0.0 if is_us else 0)
            stops_hard.append(0.0 if is_us else 0)
            continue
        rs_v = max(floor_v, close20[i] - ATR_STOP_MULT * atr14[i])
        rh_v = max(floor_v, close20[i] - ATR_HARD_STOP_MULT * atr14[i])
        best_s = rs_v if best_s <= 0.0 else max(best_s, rs_v)
        best_h = rh_v if best_h <= 0.0 else max(best_h, rh_v)
        if is_us:
            s_out = round(best_s, 2)
            h_out = round(min(best_s, best_h), 2)
        else:
            s_out = round_krx_tick(best_s)
            h_out = min(s_out, round_krx_tick(best_h))
        stops.append(s_out)
        stops_hard.append(h_out)
    return stops, stops_hard


def evaluate_onset_grade(
    align_w: int,
    prep_w: int,
    close_v: float,
    ma13_v: float,
    ma26_v: float,
    ma52_cur: float,
    ma52_5w: float,
    has_5w_history: bool = True,
) -> Tuple[str, str]:
    """초입(0~6주) B/W 등급 단일 판정."""
    not_overheated = (ma13_v > 0 and close_v <= ma13_v * 1.35) and (ma26_v > 0 and close_v <= ma26_v * 1.60)
    ma52_rising = (not has_5w_history) or (ma52_5w <= 0) or (ma52_cur >= ma52_5w * 0.99)
    is_b = (0 <= align_w <= 6) and (prep_w >= 20) and not_overheated and ma52_rising
    return ("B", "BUY") if is_b else ("W", "WATCH")
