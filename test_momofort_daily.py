#!/usr/bin/env python3
"""momofort_daily.py 단위·회귀 테스트 (평일 6장·금요일 7장, 15:30 환율 외부 대조, 2026-12-16 회귀)."""
import unittest
from datetime import date

import momofort_daily as md


class TestMomofortDailyV2(unittest.TestCase):
    def test_pct_change_basic_and_zero_guard(self):
        self.assertAlmostEqual(md.calc_pct_change(5039.69, 5010.04), 0.5918, places=3)
        self.assertAlmostEqual(md.calc_pct_change(732.52, 740.52), -1.0803, places=3)
        with self.assertRaises(ValueError):
            md.calc_pct_change(100.0, 0.0)

    def test_prev_trading_day_skips_weekend_and_holiday(self):
        # 2026-12-16(수) -> 2026-12-15(화)
        self.assertEqual(md.expected_prev_krx_trading_day(date(2026, 12, 16)), date(2026, 12, 15))
        # 2026-12-14(월) -> 2026-12-11(금)
        self.assertEqual(md.expected_prev_krx_trading_day(date(2026, 12, 14)), date(2026, 12, 11))
        # 2026-05-06(수, 5/5 어린이날 직후) -> 2026-05-04(월)
        self.assertEqual(md.expected_prev_krx_trading_day(date(2026, 5, 6)), date(2026, 5, 4))

    def test_series_stats_rejects_missing_prev_day(self):
        rows = [
            {"date": "2026-12-14", "c": 5000.0, "source": "test"},
            {"date": "2026-12-16", "c": 5039.69, "source": "test"},
        ]
        with self.assertRaises(ValueError):
            md.series_stats(rows, target_date="2026-12-16", check_krx_prev_day=True, name="코스피")

    def test_20261216_regression_entered_exited_and_weekday_6_charts(self):
        momo = {
            "meta": {"priceSession": "CLOSED", "priceDate": "2026-12-16", "marketTemp": 46.2},
            "STAGE_COUNTS": {"onset": 6, "progress": 1, "warning": 0, "exit": 1},
            "PARTICIPATION": {
                "weeklyAlignedRatio": 8.0,
                "kospiBreakdown": {"alignedRatio": 8.1},
                "kosdaqBreakdown": {"alignedRatio": 8.0},
                "breadthSeries": [{"time": "2026-12-15", "alignedPct": 8.2}, {"time": "2026-12-16", "alignedPct": 8.0}],
            },
            "THERMOMETER_AXES": [{"name": "밸류에이션", "score": 77.8, "status": "부담", "desc": "미국채 10년물"}],
            "INDUSTRY_DATA": [{"name": "반도체", "rs": 88}, {"name": "조선", "rs": 81}, {"name": "유틸리티", "rs": 30}, {"name": "통신", "rs": 25}],
            "MY_PORTFOLIO_STATUS": [],
            "STOCKS_DATA": [
                {"ticker": "181710", "name": "NHN", "stage": "onset", "price": 61800, "trailingStopPrice": "61,800원", "rsPercentile": 93, "totalScore27": "13.1/27", "alignWeeks": 3},
                {"ticker": "064400", "name": "LG씨엔에스", "stage": "onset", "price": 92300, "trailingStopPrice": "74,600원", "rsPercentile": 88, "totalScore27": "22.4/27", "alignWeeks": 1},
                {"ticker": "018260", "name": "삼성에스디에스", "stage": "onset", "price": 272500, "trailingStopPrice": "223,000원", "rsPercentile": 90, "totalScore27": "18.1/27", "alignWeeks": 1},
                {"ticker": "180640", "name": "한진칼", "stage": "onset", "price": 170700, "trailingStopPrice": "208,000원", "rsPercentile": 90, "totalScore27": "15.2/27", "alignWeeks": 6},
                {"ticker": "241710", "name": "코스메카코리아", "stage": "onset", "price": 117000, "trailingStopPrice": "115,200원", "rsPercentile": 91, "totalScore27": "17.7/27", "alignWeeks": 1},
                {"ticker": "053610", "name": "프로텍", "stage": "onset", "price": 72000, "trailingStopPrice": "55,600원", "rsPercentile": 89, "totalScore27": "10.7/27", "alignWeeks": 1},
                {"ticker": "203650", "name": "드림시큐리티", "stage": "exit", "price": 2980, "trailingStopPrice": "2,800원", "rsPercentile": 60},
            ],
            "ONSET_TRANSITIONS": {
                "date": "2026-12-16",
                "entered": [
                    {"ticker": "181710", "name": "NHN", "rsPercentile": 93},
                    {"ticker": "064400", "name": "LG씨엔에스", "rsPercentile": 88},
                    {"ticker": "018260", "name": "삼성에스디에스", "rsPercentile": 90},
                    {"ticker": "180640", "name": "한진칼", "rsPercentile": 90},
                    {"ticker": "241710", "name": "코스메카코리아", "rsPercentile": 91},
                    {"ticker": "053610", "name": "프로텍", "rsPercentile": 89},
                ],
                "exited": [
                    {"ticker": "203650", "name": "드림시큐리티", "changeText": "▼10.4%", "reason": "MDD 38%(≥25) · 신고가 29주 정체"},
                ],
            },
            "SIGNAL_VERIFY": {"liveEvents": [], "retroEvents": []},
        }
        kp_rows = [{"date": "2026-12-15", "c": 5010.04}, {"date": "2026-12-16", "c": 5039.69}]
        kq_rows = [{"date": "2026-12-15", "c": 740.52}, {"date": "2026-12-16", "c": 732.52}]
        fx_ok = {
            "available": True, "date": "2026-12-16", "prev_date": "2026-12-15",
            "last": 1350.0, "prev": 1344.4, "diff_won": 5.6, "chg_pct": 0.42,
            "ext_yahoo_1530": 1349.68, "ext_diff_pct": 0.024, "basis": "15:30 종가",
        }

        ctx = md.build_context("2026-12-16", momo, kp_rows, kq_rows, fx_ok)
        self.assertFalse(ctx["is_friday"])
        ctx["chart_files"] = [f"0{i}.png" for i in range(1, 7)]
        post_md, _ = md.build_post_markdown(ctx)
        rep = md.run_verification_gate(ctx, post_md, momo)
        self.assertEqual(rep["status"], "PASSED", rep["failed_checks"])
        self.assertIn("1,350.0원(+5.6원, +0.42%, 15:30 종가)", post_md)
        self.assertIn("현금으로 기다리는", post_md)

    def test_holdings_dedup_and_no_amount_and_friday_7_charts(self):
        momo = {
            "meta": {"priceSession": "CLOSED", "priceDate": "2026-12-18", "marketTemp": 48.0},
            "STAGE_COUNTS": {"onset": 2, "progress": 0},
            "PARTICIPATION": {
                "weeklyAlignedRatio": 16.2,
                "kospiBreakdown": {"alignedRatio": 16.5},
                "kosdaqBreakdown": {"alignedRatio": 15.8},
                "breadthSeries": [{"time": "2026-12-17", "alignedPct": 15.5}, {"time": "2026-12-18", "alignedPct": 16.2}],
            },
            "THERMOMETER_AXES": [{"name": "심리", "score": 48.0, "status": "중립", "desc": "중립"}],
            "INDUSTRY_DATA": [{"name": "반도체", "rs": 90}, {"name": "방산", "rs": 82}],
            "MY_PORTFOLIO_STATUS": [
                {"ticker": "064400", "name": "LG씨엔에스", "weightPct": 18.5, "avgPrice": 90000, "currentPrice": 92300, "stopPrice": 74600}
            ],
            "STOCKS_DATA": [
                {"ticker": "064400", "name": "LG씨엔에스", "stage": "onset", "price": 92300, "trailingStopPrice": "74,600원", "rsPercentile": 88},
                {"ticker": "053610", "name": "프로텍", "stage": "onset", "price": 72000, "trailingStopPrice": "55,600원", "rsPercentile": 89},
            ],
            "ONSET_TRANSITIONS": {"date": "2026-12-18", "entered": [], "exited": []},
            "SIGNAL_VERIFY": {
                "liveEvents": [{"date": "2026-12-14", "name": "프로텍", "outcome": {"elapsedDays": 4, "currentRetA": 1.5}}],
                "retroEvents": [{"date": "2026-10-01", "name": "테스트", "outcome": {"ret1wA": -2.0, "ret4wA": -10.5}}],
            },
        }
        kp_rows = [{"date": "2026-12-17", "c": 5050.0}, {"date": "2026-12-18", "c": 5080.0}]
        kq_rows = [{"date": "2026-12-17", "c": 735.0}, {"date": "2026-12-18", "c": 740.0}]
        fx_unavail = {"available": False, "reason": "외부 대조 괴리"}

        # 2026-12-18은 금요일 -> 7장
        ctx = md.build_context("2026-12-18", momo, kp_rows, kq_rows, fx_unavail)
        self.assertTrue(ctx["is_friday"])
        self.assertEqual([h["ticker"] for h in ctx["holdings"]], ["064400"])
        self.assertNotIn("064400", [s["ticker"] for s in ctx["candidate_stops"]])

        ctx["chart_files"] = [f"0{i}.png" for i in range(1, 8)]
        post_md, _ = md.build_post_markdown(ctx)
        rep = md.run_verification_gate(ctx, post_md, momo)
        self.assertEqual(rep["status"], "PASSED", rep["failed_checks"])
        self.assertNotIn("원/달러", post_md)
        self.assertIn("실측 1건, 소급 참고 1건", post_md)

    def test_fx_external_crosscheck_blocks_evening_drift(self):
        # 15:30 외부 대조 0.5% 초과 시 실패 처리 검증
        momo = {
            "meta": {"priceSession": "CLOSED", "priceDate": "2026-12-16", "marketTemp": 46.2},
            "STAGE_COUNTS": {"onset": 0}, "PARTICIPATION": {"weeklyAlignedRatio": 8.0, "kospiBreakdown": {"alignedRatio": 8.1}, "kosdaqBreakdown": {"alignedRatio": 8.0}},
            "STOCKS_DATA": [], "ONSET_TRANSITIONS": {"entered": [], "exited": []}, "SIGNAL_VERIFY": {"liveEvents": [], "retroEvents": []},
        }
        kp_rows = [{"date": "2026-12-15", "c": 5010.04}, {"date": "2026-12-16", "c": 5039.69}]
        kq_rows = [{"date": "2026-12-15", "c": 740.52}, {"date": "2026-12-16", "c": 732.52}]
        bad_fx = {"available": True, "last": 1358.9, "diff_won": 17.9, "chg_pct": 1.33, "ext_yahoo_1530": 1349.68, "ext_diff_pct": 0.683}
        ctx = md.build_context("2026-12-16", momo, kp_rows, kq_rows, bad_fx)
        ctx["chart_files"] = [f"0{i}.png" for i in range(1, 7)]
        post_md, _ = md.build_post_markdown(ctx)
        rep = md.run_verification_gate(ctx, post_md, momo)
        self.assertEqual(rep["status"], "FAILED")
        failed_names = {f["check"] for f in rep["failed_checks"]}
        self.assertIn("fx_1530_external_crosscheck", failed_names)


if __name__ == "__main__":
    unittest.main(verbosity=2)