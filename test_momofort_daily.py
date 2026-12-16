#!/usr/bin/env python3
"""momofort_daily.py 단위·회귀 테스트 (규칙 일지 v6: 2026-12-16 5대 오류 영구 회귀 테스트 포함)."""
import os
import tempfile
import unittest
from datetime import date

import momofort_daily as md


class TestMomofortDailyV6(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        md.setup_fonts()

    def test_pct_change_basic_and_zero_guard(self):
        self.assertAlmostEqual(md.calc_pct_change(5039.69, 5010.04), 0.5918, places=3)
        self.assertAlmostEqual(md.calc_pct_change(732.52, 740.52), -1.0803, places=3)
        with self.assertRaises(ValueError):
            md.calc_pct_change(100.0, 0.0)

    def test_prev_trading_day_skips_weekend_and_holiday(self):
        self.assertEqual(md.expected_prev_krx_trading_day(date(2026, 12, 16)), date(2026, 12, 15))
        self.assertEqual(md.expected_prev_krx_trading_day(date(2026, 12, 14)), date(2026, 12, 11))
        self.assertEqual(md.expected_prev_krx_trading_day(date(2026, 5, 6)), date(2026, 5, 4))

    def test_series_stats_rejects_missing_prev_day(self):
        rows = [
            {"date": "2026-12-14", "c": 5000.0, "source": "test"},
            {"date": "2026-12-16", "c": 5039.69, "source": "test"},
        ]
        with self.assertRaises(ValueError):
            md.series_stats(rows, target_date="2026-12-16", check_krx_prev_day=True, name="코스피")

    def _sample_momo_20261216(self, portfolio=None):
        """2026-12-16 실데이터 구조를 반영한 회귀 픽스처 (초입 B 1~6주 + 7주+ W + 확산 + NHN 0.0% + 한진칼 신규·이탈)."""
        return {
            "meta": {"priceSession": "CLOSED", "priceDate": "2026-12-16", "thermometerScore": 46.2},
            "STAGE_COUNTS": {"onset": 8, "progress": 1, "warning": 0, "exit": 1},
            "PARTICIPATION": {
                "weeklyAlignedRatio": 8.0,
                "kospiBreakdown": {"alignedRatio": 8.1},
                "kosdaqBreakdown": {"alignedRatio": 8.0},
                "breadthSeries": [{"time": "2026-12-15", "alignedPct": 8.2}, {"time": "2026-12-16", "alignedPct": 8.0}],
            },
            "MY_PORTFOLIO_STATUS": portfolio if portfolio is not None else [],
            "STOCKS_DATA": [
                {"ticker": "181710", "name": "NHN", "stage": "onset", "rightBadge": "B", "price": 61800, "trailingStopPrice": "61,800원", "rsPercentile": 93, "alignWeeks": 3, "weeklyCandles": [{"ma4": 62300}]},
                {"ticker": "064400", "name": "LG씨엔에스", "stage": "onset", "rightBadge": "B", "price": 92300, "trailingStopPrice": "74,600원", "rsPercentile": 88, "alignWeeks": 1, "weeklyCandles": [{"ma4": 85100}]},
                {"ticker": "018260", "name": "삼성에스디에스", "stage": "onset", "rightBadge": "B", "price": 272500, "trailingStopPrice": "223,000원", "rsPercentile": 90, "alignWeeks": 1, "weeklyCandles": [{"ma4": 247000}]},
                {"ticker": "180640", "name": "한진칼", "stage": "onset", "rightBadge": "B", "price": 170700, "trailingStopPrice": "208,000원", "rsPercentile": 90, "alignWeeks": 6, "weeklyCandles": [{"ma4": 207500}]},
                {"ticker": "241710", "name": "코스메카코리아", "stage": "onset", "rightBadge": "B", "price": 117000, "trailingStopPrice": "115,200원", "rsPercentile": 91, "alignWeeks": 1, "weeklyCandles": [{"ma4": 118500}]},
                {"ticker": "053610", "name": "프로텍", "stage": "onset", "rightBadge": "B", "price": 72000, "trailingStopPrice": "55,600원", "rsPercentile": 89, "alignWeeks": 1, "weeklyCandles": [{"ma4": 70000}]},
                # 7주차 W 등급 -> 반드시 '진행'으로 분류되어야 함 ('초입 7주차' 금지)
                {"ticker": "028050", "name": "삼성E&A", "stage": "onset", "rightBadge": "W", "price": 65000, "trailingStopPrice": "52,000원", "rsPercentile": 95, "alignWeeks": 7, "weeklyCandles": [{"ma4": 63700}]},
                # 확산 등급 -> 반드시 '진행'으로 분류
                {"ticker": "251970", "name": "펌텍코리아", "stage": "onset", "rightBadge": "확산", "price": 75000, "trailingStopPrice": "61,600원", "rsPercentile": 92, "alignWeeks": 5, "weeklyCandles": [{"ma4": 77500}]},
                {"ticker": "089860", "name": "롯데렌탈", "stage": "progress", "rightBadge": "확산", "price": 58200, "trailingStopPrice": "53,100원", "rsPercentile": 94, "alignWeeks": 20, "weeklyCandles": [{"ma4": 58400}]},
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

    def _render_all(self, ctx, td):
        specs = [
            ("01_today_verdict.png", md.render_chart_01_verdict),
            ("02_plan_vs_result.png", md.render_chart_02_plan_vs_result),
            ("03_lifecycle.png", md.render_chart_03_lifecycle),
            ("04_waiting_map.png", md.render_chart_04_waiting_map),
            ("05_defense_and_breadth.png", md.render_chart_05_defense_and_breadth),
        ]
        if ctx["is_friday"]:
            specs.append(("06_weekly_review.png", md.render_chart_06_weekly_review))
        for fn, r in specs:
            r(ctx, os.path.join(td, fn))
            ctx["chart_files"].append(fn)

    def test_20261216_full_pipeline_passes_all_gates(self):
        momo = self._sample_momo_20261216()
        kp_rows = [{"date": "2026-12-15", "c": 5010.04}, {"date": "2026-12-16", "c": 5039.69}]
        kq_rows = [{"date": "2026-12-15", "c": 740.52}, {"date": "2026-12-16", "c": 732.52}]
        fx_ok = {
            "available": True, "date": "2026-12-16", "prev_date": "2026-12-15",
            "last": 1350.0, "prev": 1344.4, "diff_won": 5.6, "chg_pct": 0.42,
            "ext_yahoo_1530": 1349.68, "ext_diff_pct": 0.024, "basis": "15:30 종가",
        }
        ctx = md.build_context("2026-12-16", momo, kp_rows, kq_rows, fx_ok, history=[])

        # 회귀 1: 모집단 분류 (초입 6 + 진행 3 = 9, 7주차 W 삼성E&A는 진행)
        self.assertEqual(ctx["onset_count"], 6)
        self.assertEqual(ctx["progress_count"], 3)
        self.assertEqual(ctx["total_candidates"], 9)
        ea = next(s for s in ctx["all_states"] if s["name"] == "삼성E&A")
        self.assertEqual(ea["population"], "진행")

        # 회귀 2: NHN cur==stop -> 0.0% 경계 (이탈 아님)
        nhn = next(s for s in ctx["all_states"] if s["name"] == "NHN")
        self.assertEqual(nhn["stop_status"], "border")
        self.assertEqual(nhn["stop_status_label"], "경계")
        self.assertEqual(nhn["stop_dist_display"], "0.0%")

        # 회귀 3: 한진칼 신규+이탈 -> 사실 사유 부착 + below 분류 (눌림 대기 오분류 금지)
        hjk = next(s for s in ctx["all_states"] if s["name"] == "한진칼")
        self.assertEqual(hjk["stop_status"], "breach")
        self.assertEqual(hjk["position"], "below")
        self.assertTrue(hjk["entry_breach_reason"])

        with tempfile.TemporaryDirectory() as td:
            self._render_all(ctx, td)

        post_md, _ = md.build_post_markdown(ctx)
        rep = md.run_verification_gate(ctx, post_md, momo)
        self.assertEqual(rep["status"], "PASSED", rep["failed_checks"])
        self.assertEqual(rep["plan_persistence"]["item_count"], 6)
        self.assertEqual(len(rep["plan_persistence"]["plan_sha256"]), 64)

    def test_regression_nhn_zero_breach_and_entry_breach_gate_blocks(self):
        """회귀 차단 테스트: '+0.0% 이탈', '-0.0%', 사유 없는 신규+이탈은 반드시 게이트 실패."""
        momo = self._sample_momo_20261216()
        kp_rows = [{"date": "2026-12-15", "c": 5010.04}, {"date": "2026-12-16", "c": 5039.69}]
        kq_rows = [{"date": "2026-12-15", "c": 740.52}, {"date": "2026-12-16", "c": 732.52}]
        ctx = md.build_context("2026-12-16", momo, kp_rows, kq_rows, {"available": False, "reason": "test"})
        with tempfile.TemporaryDirectory() as td:
            self._render_all(ctx, td)

        # 인위적으로 +0.0% 이탈과 초입 7주차 주입 + 한진칼 사유 제거
        ctx["chart_texts"].append("NHN +0.0% 이탈")
        ctx["chart_texts"].append("삼성E&A 초입 7주차")
        for s in ctx["all_states"]:
            if s["name"] == "한진칼":
                s["entry_breach_reason"] = ""
        post_md, _ = md.build_post_markdown(ctx)
        rep = md.run_verification_gate(ctx, post_md, momo)
        failed = {f["check"] for f in rep["failed_checks"]}
        self.assertIn("stop_distance_zero_and_sign_guard", failed)
        self.assertIn("no_onset_7plus_mislabel", failed)
        self.assertIn("no_unexplained_entry_breach", failed)

    def test_regression_pullback_4plus_repeat_gate_blocks(self):
        """회귀 차단 테스트: 눌림 거리 1자리 소수 동일값(-5.2% 등) 4개 이상 반복 시 반드시 실패."""
        momo = self._sample_momo_20261216()
        kp_rows = [{"date": "2026-12-15", "c": 5010.04}, {"date": "2026-12-16", "c": 5039.69}]
        kq_rows = [{"date": "2026-12-15", "c": 740.52}, {"date": "2026-12-16", "c": 732.52}]
        ctx = md.build_context("2026-12-16", momo, kp_rows, kq_rows, {"available": False, "reason": "test"})
        with tempfile.TemporaryDirectory() as td:
            self._render_all(ctx, td)

        # 4개 종목을 인위적으로 -5.2% 동일 눌림으로 조작
        ctx["buy_plans"] = [
            {"ticker": f"00000{i}", "name": f"종목{i}", "population": "초입", "cur": 100000.0,
             "band_low": 92000, "band_high": 94800, "position": "above", "pull_pct": -5.2,
             "stop": 80000.0, "stop_dist_exact": 20.0, "stop_status": "safe"}
            for i in range(4)
        ]
        post_md, _ = md.build_post_markdown(ctx)
        rep = md.run_verification_gate(ctx, post_md, momo)
        failed = {f["check"] for f in rep["failed_checks"]}
        self.assertIn("pullback_no_4plus_repeat", failed)

    def test_regression_plan_full_verbatim_comparison_and_truncation_block(self):
        """회귀 테스트: 어제 저장된 6건 원문을 전수 대조해야 통과, 3건만 복사하면 실패."""
        momo = self._sample_momo_20261216()
        kp_rows = [{"date": "2026-12-15", "c": 5010.04}, {"date": "2026-12-16", "c": 5039.69}]
        kq_rows = [{"date": "2026-12-15", "c": 740.52}, {"date": "2026-12-16", "c": 732.52}]
        prev_do = ["밴드 안 4종목만 분할 접근", "신규 초입 2종목 정배열·방어선 확인", "방어선 이탈 0·근접 1종목 재점검"]
        prev_dont = ["밴드 밖(눌림 대기 5종목) 추격 매수 금지", "레버리지·공격적 확대 금지", "방어선 이탈 시 자동 매도 금지"]
        prev_history = [{
            "date": "2026-12-15",
            "do_list": prev_do,
            "dont_list": prev_dont,
            "item_count": 6,
            "plan_sha256": md.compute_plan_sha256("2026-12-15", prev_do, prev_dont),
            "onset_count": 9,
            "in_band_count": 4,
            "breadth_total": 18.0,
        }]
        ctx = md.build_context("2026-12-16", momo, kp_rows, kq_rows, {"available": False, "reason": "test"}, history=prev_history)
        self.assertEqual(len(ctx["plan_compare"]["rows"]), 6)
        self.assertEqual([r["plan"] for r in ctx["plan_compare"]["rows"]], prev_do + prev_dont)

        with tempfile.TemporaryDirectory() as td:
            self._render_all(ctx, td)
        post_md, _ = md.build_post_markdown(ctx)
        rep = md.run_verification_gate(ctx, post_md, momo)
        self.assertEqual(rep["status"], "PASSED", rep["failed_checks"])

        # 6건 중 3건만 남기면 반드시 게이트 실패
        ctx["plan_compare"]["rows"] = ctx["plan_compare"]["rows"][:3]
        rep_trunc = md.run_verification_gate(ctx, post_md, momo)
        self.assertIn("plan_verbatim_full_compare", {f["check"] for f in rep_trunc["failed_checks"]})

    def test_holdings_state_does_not_change_output(self):
        kp_rows = [{"date": "2026-12-15", "c": 5010.04}, {"date": "2026-12-16", "c": 5039.69}]
        kq_rows = [{"date": "2026-12-15", "c": 740.52}, {"date": "2026-12-16", "c": 732.52}]
        fx_unavail = {"available": False, "reason": "test"}
        ctx1 = md.build_context("2026-12-16", self._sample_momo_20261216([]), kp_rows, kq_rows, fx_unavail)
        ctx2 = md.build_context("2026-12-16", self._sample_momo_20261216([{"ticker": "064400", "weightPct": 25.0}]), kp_rows, kq_rows, fx_unavail)
        self.assertEqual(md.build_post_markdown(ctx1), md.build_post_markdown(ctx2))

    def test_privacy_stamps_and_repetition_gates_block(self):
        momo = self._sample_momo_20261216()
        kp_rows = [{"date": "2026-12-15", "c": 5010.04}, {"date": "2026-12-16", "c": 5039.69}]
        kq_rows = [{"date": "2026-12-15", "c": 740.52}, {"date": "2026-12-16", "c": 732.52}]
        ctx = md.build_context("2026-12-16", momo, kp_rows, kq_rows, {"available": False, "reason": "test"})
        ctx["chart_files"] = ["01_a.png", "02_b.png", "03_c.png", "04_my_positions.png", "05_e.png"]
        ctx["chart_texts"] = ["보유 종목", "좁은 장 · 분할만", "좁은 장", "좁은 장", "1 / 5"]
        ctx["chart_texts_by_key"] = {"01": ["8.0%"], "05": ["8.0%"]}
        bad_md = "현금으로 대기. 좁은 장이다. 좁은 장에서는 조심."
        rep = md.run_verification_gate(ctx, bad_md, momo)
        failed = {f["check"] for f in rep["failed_checks"]}
        self.assertIn("privacy_no_forbidden_in_post", failed)
        self.assertIn("privacy_no_forbidden_in_charts", failed)
        self.assertIn("privacy_no_forbidden_in_filenames", failed)
        self.assertIn("no_top_right_stamps", failed)
        self.assertIn("breadth_only_in_one_chart", failed)
        self.assertIn("verdict_phrase_max_once", failed)

    def test_friday_6_charts_and_fx_crosscheck_drift(self):
        momo = {
            "meta": {"priceSession": "CLOSED", "priceDate": "2026-12-18"},
            "STAGE_COUNTS": {"onset": 2, "progress": 0},
            "PARTICIPATION": {
                "weeklyAlignedRatio": 16.2,
                "kospiBreakdown": {"alignedRatio": 16.5},
                "kosdaqBreakdown": {"alignedRatio": 15.8},
                "breadthSeries": [{"time": "2026-12-17", "alignedPct": 15.5}, {"time": "2026-12-18", "alignedPct": 16.2}],
            },
            "STOCKS_DATA": [
                {"ticker": "064400", "name": "LG씨엔에스", "stage": "onset", "rightBadge": "B", "price": 92300, "trailingStopPrice": "74,600원", "rsPercentile": 88, "alignWeeks": 2},
                {"ticker": "053610", "name": "프로텍", "stage": "onset", "rightBadge": "B", "price": 72000, "trailingStopPrice": "55,600원", "rsPercentile": 89, "alignWeeks": 3},
            ],
            "ONSET_TRANSITIONS": {"date": "2026-12-18", "entered": [], "exited": []},
            "SIGNAL_VERIFY": {
                "liveEvents": [{"signalDate": "2026-12-14", "name": "프로텍", "elapsedDays": 4, "retCurrent": 1.5}],
                "retroEvents": [{"signalDate": "2026-10-01", "name": "테스트", "retD20": -10.5}],
            },
        }
        kp_rows = [{"date": "2026-12-17", "c": 5050.0}, {"date": "2026-12-18", "c": 5080.0}]
        kq_rows = [{"date": "2026-12-17", "c": 735.0}, {"date": "2026-12-18", "c": 740.0}]
        ctx = md.build_context("2026-12-18", momo, kp_rows, kq_rows, {"available": False, "reason": "test"})
        self.assertTrue(ctx["is_friday"])
        with tempfile.TemporaryDirectory() as td:
            self._render_all(ctx, td)
        post_md, _ = md.build_post_markdown(ctx)
        rep = md.run_verification_gate(ctx, post_md, momo)
        self.assertEqual(rep["status"], "PASSED", rep["failed_checks"])

        bad_fx = {"available": True, "last": 1358.9, "diff_won": 17.9, "chg_pct": 1.33, "ext_yahoo_1530": 1349.68, "ext_diff_pct": 0.683}
        ctx_bad = md.build_context("2026-12-18", momo, kp_rows, kq_rows, bad_fx)
        with tempfile.TemporaryDirectory() as td:
            self._render_all(ctx_bad, td)
        bad_md, _ = md.build_post_markdown(ctx_bad)
        rep_bad = md.run_verification_gate(ctx_bad, bad_md, momo)
        self.assertIn("fx_1530_external_crosscheck", {f["check"] for f in rep_bad["failed_checks"]})


if __name__ == "__main__":
    unittest.main(verbosity=2)
