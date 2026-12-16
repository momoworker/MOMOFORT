#!/usr/bin/env python3
"""momofort_daily.py 단위·회귀 테스트 (규칙 일지 v5: 5장/금요일 6장·어제 계획 대조·초입 주차·범용 지표 제거·보유 비공개·15:30 환율 외부 대조)."""
import os
import tempfile
import unittest
from datetime import date

import momofort_daily as md


class TestMomofortDailyV5(unittest.TestCase):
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

    def test_exit_one_word_and_breadth_cycle(self):
        self.assertEqual(md.classify_exit_one_word({"reason": "주봉 방어선 이탈"}), "방어선")
        self.assertEqual(md.classify_exit_one_word({"reason": "MDD 38%(≥25) · 신고가 29주 정체"}), "정체")
        self.assertEqual(md.classify_exit_one_word({"reason": "주봉 정배열 이탈"}), "정배열")
        self.assertEqual(md.classify_breadth_cycle(8.0, [])[0], "좁은 장")
        self.assertEqual(md.classify_breadth_cycle(22.0, [])[0], "확산")
        self.assertEqual(md.classify_breadth_cycle(55.0, [])[0], "과열")

    def _sample_momo_20261216(self, portfolio=None):
        return {
            "meta": {"priceSession": "CLOSED", "priceDate": "2026-12-16", "thermometerScore": 46.2},
            "STAGE_COUNTS": {"onset": 6, "progress": 1, "warning": 0, "exit": 1},
            "PARTICIPATION": {
                "weeklyAlignedRatio": 8.0,
                "kospiBreakdown": {"alignedRatio": 8.1},
                "kosdaqBreakdown": {"alignedRatio": 8.0},
                "breadthSeries": [{"time": "2026-12-15", "alignedPct": 8.2}, {"time": "2026-12-16", "alignedPct": 8.0}],
            },
            "THERMOMETER_AXES": [{"name": "밸류에이션", "score": 77.8, "status": "부담", "desc": "미국채 10년물"}],
            "INDUSTRY_DATA": [{"name": "반도체", "score": 88}, {"name": "조선", "score": 81}, {"name": "유틸리티", "score": 30}, {"name": "통신", "score": 25}],
            "MY_PORTFOLIO_STATUS": portfolio if portfolio is not None else [],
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

    def test_20261216_regression_rule_journal_5_charts(self):
        momo = self._sample_momo_20261216()
        kp_rows = [{"date": "2026-12-15", "c": 5010.04}, {"date": "2026-12-16", "c": 5039.69}]
        kq_rows = [{"date": "2026-12-15", "c": 740.52}, {"date": "2026-12-16", "c": 732.52}]
        fx_ok = {
            "available": True, "date": "2026-12-16", "prev_date": "2026-12-15",
            "last": 1350.0, "prev": 1344.4, "diff_won": 5.6, "chg_pct": 0.42,
            "ext_yahoo_1530": 1349.68, "ext_diff_pct": 0.024, "basis": "15:30 종가",
        }

        ctx = md.build_context("2026-12-16", momo, kp_rows, kq_rows, fx_ok, history=[])
        self.assertFalse(ctx["is_friday"])
        self.assertNotIn("holdings", ctx)
        self.assertTrue(ctx["plan"]["verdict"])
        self.assertGreaterEqual(len(ctx["plan"]["do_list"]), 2)
        self.assertGreaterEqual(len(ctx["plan"]["dont_list"]), 2)

        with tempfile.TemporaryDirectory() as td:
            specs = [
                ("01_today_verdict.png", md.render_chart_01_verdict),
                ("02_plan_vs_result.png", md.render_chart_02_plan_vs_result),
                ("03_lifecycle.png", md.render_chart_03_lifecycle),
                ("04_waiting_map.png", md.render_chart_04_waiting_map),
                ("05_defense_and_breadth.png", md.render_chart_05_defense_and_breadth),
            ]
            for fn, r in specs:
                r(ctx, os.path.join(td, fn))
                ctx["chart_files"].append(fn)

        post_md, _ = md.build_post_markdown(ctx)
        rep = md.run_verification_gate(ctx, post_md, momo)
        self.assertEqual(rep["status"], "PASSED", rep["failed_checks"])
        self.assertIn("1,350.0원(+5.6원, +0.42%, 15:30 종가)", post_md)
        self.assertIn("주차", post_md)
        for fw in md.PRIVACY_FORBIDDEN_WORDS:
            self.assertNotIn(fw, post_md)
        for gw in md.GENERIC_METRIC_FORBIDDEN:
            self.assertNotIn(gw, post_md)

    def test_yesterday_plan_comparison_exact_carryover_and_miss_kept(self):
        momo = self._sample_momo_20261216()
        kp_rows = [{"date": "2026-12-15", "c": 5010.04}, {"date": "2026-12-16", "c": 5039.69}]
        kq_rows = [{"date": "2026-12-15", "c": 740.52}, {"date": "2026-12-16", "c": 732.52}]
        fx_unavail = {"available": False, "reason": "test"}

        # 어제 기록에서 정배열 18.0%(넓어지는 중)였으나 오늘 8.0%(좁은 장)로 꺾인 상황 -> 빗나감/전환 기록 유지
        prev_history = [{
            "date": "2026-12-15",
            "verdict": "초입이 늘어난다. 매수밴드 안에서만 분할한다.",
            "stamp": "확산 · 밴드만",
            "do_list": ["매수밴드 안 4종목만 분할 접근 검토", "방어선 이탈·5% 이내 1종목 근거 재점검"],
            "dont_list": ["밴드 밖(눌림 대기 5종목) 추격 매수 금지", "정배열 확산 구간이라도 레버리지 확대 금지"],
            "plan_summary": "밴드 안 4종목 분할 검토 · 눌림 대기 5종목 추격 금지",
            "onset_count": 5,
            "in_band_count": 4,
            "wait_count": 5,
            "entered_count": 2,
            "exited_count": 0,
            "breadth_total": 18.0,
        }]
        ctx = md.build_context("2026-12-16", momo, kp_rows, kq_rows, fx_unavail, history=prev_history)
        cmp_res = ctx["plan_compare"]
        self.assertTrue(cmp_res["has_prev"])
        self.assertEqual(cmp_res["prev_date"], "2026-12-15")
        self.assertEqual(cmp_res["rows"][0]["plan"], prev_history[0]["do_list"][0])
        self.assertEqual(cmp_res["rows"][1]["plan"], prev_history[0]["dont_list"][0])
        # 시장 폭 방향 빗나감(전환) 항목이 지워지지 않고 기록됨
        self.assertEqual(cmp_res["rows"][1]["status"], "빗나감")

        with tempfile.TemporaryDirectory() as td:
            md.render_chart_02_plan_vs_result(ctx, os.path.join(td, "02_plan_vs_result.png"))
        post_md, _ = md.build_post_markdown(ctx)
        self.assertIn("어제(2026-12-15) 계획 대조", post_md)
        self.assertIn(prev_history[0]["do_list"][0], post_md)

    def test_holdings_state_does_not_change_output(self):
        kp_rows = [{"date": "2026-12-15", "c": 5010.04}, {"date": "2026-12-16", "c": 5039.69}]
        kq_rows = [{"date": "2026-12-15", "c": 740.52}, {"date": "2026-12-16", "c": 732.52}]
        fx_unavail = {"available": False, "reason": "test"}

        momo_empty = self._sample_momo_20261216(portfolio=[])
        momo_filled = self._sample_momo_20261216(portfolio=[
            {"ticker": "064400", "name": "LG씨엔에스", "weightPct": 25.0, "avgPrice": 90000, "currentPrice": 92300}
        ])

        ctx1 = md.build_context("2026-12-16", momo_empty, kp_rows, kq_rows, fx_unavail)
        ctx2 = md.build_context("2026-12-16", momo_filled, kp_rows, kq_rows, fx_unavail)
        self.assertEqual(ctx1["candidate_stops"], ctx2["candidate_stops"])
        md1, html1 = md.build_post_markdown(ctx1)
        md2, html2 = md.build_post_markdown(ctx2)
        self.assertEqual(md1, md2)
        self.assertEqual(html1, html2)

    def test_privacy_and_generic_metric_gates_block_violations(self):
        momo = self._sample_momo_20261216()
        kp_rows = [{"date": "2026-12-15", "c": 5010.04}, {"date": "2026-12-16", "c": 5039.69}]
        kq_rows = [{"date": "2026-12-15", "c": 740.52}, {"date": "2026-12-16", "c": 732.52}]
        ctx = md.build_context("2026-12-16", momo, kp_rows, kq_rows, {"available": False, "reason": "test"})
        ctx["chart_files"] = ["01_verdict.png", "02_plan.png", "03_life.png", "04_my_positions.png", "05_def.png"]
        ctx["chart_texts"] = ["지금 보유 종목이 없다", "시장 체온 46.2pt", "1 / 5"]
        bad_md = "지금 현금으로 기다리는 중이다. 밸류에이션 점수는 77.8pt다."
        rep = md.run_verification_gate(ctx, bad_md, momo)
        self.assertEqual(rep["status"], "FAILED")
        failed = {f["check"] for f in rep["failed_checks"]}
        self.assertIn("privacy_no_forbidden_in_post", failed)
        self.assertIn("privacy_no_forbidden_in_charts", failed)
        self.assertIn("privacy_no_forbidden_in_filenames", failed)
        self.assertIn("journal_no_generic_metrics", failed)
        self.assertIn("journal_paper_theme_and_no_badge", failed)

    def test_friday_6_charts_and_fx_crosscheck_drift(self):
        momo = {
            "meta": {"priceSession": "CLOSED", "priceDate": "2026-12-18", "thermometerScore": 48.0},
            "STAGE_COUNTS": {"onset": 2, "progress": 0},
            "PARTICIPATION": {
                "weeklyAlignedRatio": 16.2,
                "kospiBreakdown": {"alignedRatio": 16.5},
                "kosdaqBreakdown": {"alignedRatio": 15.8},
                "breadthSeries": [{"time": "2026-12-17", "alignedPct": 15.5}, {"time": "2026-12-18", "alignedPct": 16.2}],
            },
            "THERMOMETER_AXES": [{"name": "심리", "score": 48.0, "status": "중립", "desc": "중립"}],
            "INDUSTRY_DATA": [{"name": "반도체", "score": 90}, {"name": "방산", "score": 82}],
            "STOCKS_DATA": [
                {"ticker": "064400", "name": "LG씨엔에스", "stage": "onset", "price": 92300, "trailingStopPrice": "74,600원", "rsPercentile": 88, "alignWeeks": 2},
                {"ticker": "053610", "name": "프로텍", "stage": "onset", "price": 72000, "trailingStopPrice": "55,600원", "rsPercentile": 89, "alignWeeks": 3},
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

        ctx = md.build_context("2026-12-18", momo, kp_rows, kq_rows, fx_unavail)
        self.assertTrue(ctx["is_friday"])
        ctx["chart_files"] = [f"0{i}_chart.png" for i in range(1, 7)]
        post_md, _ = md.build_post_markdown(ctx)
        rep = md.run_verification_gate(ctx, post_md, momo)
        self.assertEqual(rep["status"], "PASSED", rep["failed_checks"])
        self.assertNotIn("원/달러", post_md)
        self.assertIn("실측 1건, 소급 참고 1건", post_md)

        # 외부 대조 0.5% 초과 시 실패 검증
        bad_fx = {"available": True, "last": 1358.9, "diff_won": 17.9, "chg_pct": 1.33, "ext_yahoo_1530": 1349.68, "ext_diff_pct": 0.683}
        ctx_bad = md.build_context("2026-12-18", momo, kp_rows, kq_rows, bad_fx)
        ctx_bad["chart_files"] = [f"0{i}_chart.png" for i in range(1, 7)]
        bad_md, _ = md.build_post_markdown(ctx_bad)
        rep_bad = md.run_verification_gate(ctx_bad, bad_md, momo)
        self.assertEqual(rep_bad["status"], "FAILED")
        self.assertIn("fx_1530_external_crosscheck", {f["check"] for f in rep_bad["failed_checks"]})


if __name__ == "__main__":
    unittest.main(verbosity=2)
