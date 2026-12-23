#!/usr/bin/env python3
"""momofort_daily.py 단위·회귀 테스트 (v8: 홈피 모집단 일치 + 대표 아이콘 + 코멘트 축약 + 2026-12-16 영구 회귀)."""
import os
import tempfile
import copy
import unittest
from datetime import date
from unittest.mock import patch

import momofort_daily as md


class TestMomofortDailyV10(unittest.TestCase):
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
        """2026-12-16 홈피 stage 구조 회귀 픽스처:
        - 초입(onset) 9 = B 7 + W 1(삼성E&A 7주) + 확산 1(펌텍코리아)
        - 진행 1(롯데렌탈) + 경계 2(케이씨텍, 한국화장품제조) + 장기 0
        - 합계 12종목 + 이탈 1(드림시큐리티)
        """
        return {
            "meta": {"priceSession": "CLOSED", "priceDate": "2026-12-16", "thermometerScore": 46.2},
            "STAGE_COUNTS": {"onset": 9, "progress": 1, "warning": 2, "longterm": 0, "exit": 1},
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
                {"ticker": "294870", "name": "IPARK현대산업개발", "stage": "onset", "rightBadge": "B", "price": 24850, "trailingStopPrice": "20,900원", "rsPercentile": 81, "alignWeeks": 1, "weeklyCandles": [{"ma4": 23600}]},
                # 홈피 stage=onset 그대로 유지 (임의 재분류 금지)
                {"ticker": "028050", "name": "삼성E&A", "stage": "onset", "rightBadge": "W", "price": 65000, "trailingStopPrice": "52,000원", "rsPercentile": 95, "alignWeeks": 7, "weeklyCandles": [{"ma4": 63700}]},
                {"ticker": "251970", "name": "펌텍코리아", "stage": "onset", "rightBadge": "확산", "price": 75000, "trailingStopPrice": "61,600원", "rsPercentile": 94, "alignWeeks": 5, "weeklyCandles": [{"ma4": 77500}]},
                # 진행 · 경계 · 장기 개별 집계 (v82.22 P1-2 이후 4단계 기준)
                {"ticker": "089860", "name": "롯데렌탈", "stage": "progress", "rightBadge": "확산", "price": 58200, "trailingStopPrice": "53,100원", "rsPercentile": 94, "alignWeeks": 20, "weeklyCandles": [{"ma4": 58400}]},
                {"ticker": "281820", "name": "케이씨텍", "stage": "warning", "rightBadge": "경계", "price": 108900, "trailingStopPrice": "81,700원", "rsPercentile": 97, "alignWeeks": 1, "weeklyCandles": [{"ma4": 100000}]},
                {"ticker": "003350", "name": "한국화장품제조", "stage": "warning", "rightBadge": "경계", "price": 13550, "trailingStopPrice": "11,620원", "rsPercentile": 87, "alignWeeks": 0, "weeklyCandles": [{"ma4": 13000}]},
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

    def test_20261216_homepage_parity_icon_and_comments_pass_all_gates(self):
        """홈피 stage 4단계 일치(초입 9 + 진행 1 + 경계 2 + 장기 0 = 12), B등급 초입 명시, 대표 아이콘 전 장표 동일 반영, 축약 원고 통과."""
        momo = self._sample_momo_20261216()
        kp_rows = [{"date": "2026-12-15", "c": 5010.04}, {"date": "2026-12-16", "c": 5039.69}]
        kq_rows = [{"date": "2026-12-15", "c": 740.52}, {"date": "2026-12-16", "c": 732.52}]
        fx_ok = {
            "available": True, "date": "2026-12-16", "prev_date": "2026-12-15",
            "last": 1350.0, "prev": 1344.4, "diff_won": 5.6, "chg_pct": 0.42,
            "ext_yahoo_1530": 1349.68, "ext_diff_pct": 0.024, "basis": "15:30 종가",
        }
        ctx = md.build_context("2026-12-16", momo, kp_rows, kq_rows, fx_ok, history=[])

        # 홈피 stage 4단계 일치: 초입 9(B 7 + W 1 + 확산 1), 진행 1, 경계 2, 장기 0, 총 12
        self.assertEqual(ctx["onset_count"], 9)
        self.assertEqual(ctx["onset_b_count"], 7)
        self.assertEqual(ctx["onset_w_count"], 1)
        self.assertEqual(ctx["onset_spread_count"], 1)
        self.assertEqual(ctx["progress_count"], 1)
        self.assertEqual(ctx["progress_warning_count"], 2)
        self.assertEqual(ctx["progress_longterm_count"], 0)
        self.assertEqual(ctx["total_candidates"], 12)

        # NHN 0.0% 경계 & 한진칼 신규+이탈 사유
        nhn = next(s for s in ctx["all_states"] if s["name"] == "NHN")
        self.assertEqual(nhn["stop_status"], "border")
        self.assertEqual(nhn["stop_dist_display"], "0.0%")
        hjk = next(s for s in ctx["all_states"] if s["name"] == "한진칼")
        self.assertEqual(hjk["stop_status"], "breach")
        self.assertEqual(hjk["position"], "below")
        self.assertTrue(hjk["entry_breach_reason"])

        with tempfile.TemporaryDirectory() as td:
            md.render_all_charts(ctx, td)

        # 평일 3장 고정 (요약 · 상위 종목 단일 장표 · 시장 폭), B등급 초입 및 유지 표기 포함
        self.assertEqual(ctx["chart_files"], list(md.WEEKDAY_CHARTS))
        all_chart_text = "\n".join(ctx["chart_texts"])
        for nm in ("한진칼", "B등급 초입", "기존 유지 6종목", "momofort.com"):
            self.assertIn(nm, all_chart_text)
        self.assertNotIn("외 ", all_chart_text)

        post_md, _ = md.build_post_markdown(ctx)
        self.assertNotIn("분류 기준 정정", post_md)
        self.assertNotIn("내일 할 것", post_md)
        self.assertNotIn("좁은 장", post_md)

        rep = md.run_verification_gate(ctx, post_md, momo)
        self.assertEqual(rep["status"], "PASSED", rep["failed_checks"])
        self.assertEqual(rep["icon_audit"]["size_px"], md.ICON_SIZE_PX)
        self.assertEqual(rep["icon_audit"]["charts_rendered"], len(ctx["chart_files"]))
        self.assertEqual(rep["internal_pattern_scan"]["hits"], [])

    def test_homepage_count_mismatch_blocks_generation(self):
        """홈피 STAGE_COUNTS 숫자와 장표 숫자가 다르면 즉시 검증 실패."""
        momo = self._sample_momo_20261216()
        kp_rows = [{"date": "2026-12-15", "c": 5010.04}, {"date": "2026-12-16", "c": 5039.69}]
        kq_rows = [{"date": "2026-12-15", "c": 740.52}, {"date": "2026-12-16", "c": 732.52}]
        ctx = md.build_context("2026-12-16", momo, kp_rows, kq_rows, {"available": False, "reason": "test"})
        with tempfile.TemporaryDirectory() as td:
            md.render_all_charts(ctx, td)
        post_md, _ = md.build_post_markdown(ctx)

        # STAGE_COUNTS가 불일치하는 상황 주입
        momo_bad = dict(momo)
        momo_bad["STAGE_COUNTS"] = {"onset": 20, "progress": 3, "warning": 7, "longterm": 0}
        rep = md.run_verification_gate(ctx, post_md, momo_bad)
        failed = {f["check"] for f in rep["failed_checks"]}
        self.assertIn("homepage_stage_parity", failed)

    def test_missing_icon_asset_aborts_loudly(self):
        """아이콘 자산이 없으면 이모지·도형으로 대체하지 않고 FileNotFoundError로 즉시 중단."""
        with patch("momofort_daily.os.path.isfile", return_value=False):
            with self.assertRaises(FileNotFoundError):
                md.resolve_icon_path()

    def test_comment_quality_gates_block_adjectives_preaching_and_abbrev_repeat(self):
        """근거 없는 형용사, 전망·훈계, 문단 3문장 초과, 약어 정의 중복은 반드시 차단."""
        momo = self._sample_momo_20261216()
        kp_rows = [{"date": "2026-12-15", "c": 5010.04}, {"date": "2026-12-16", "c": 5039.69}]
        kq_rows = [{"date": "2026-12-15", "c": 740.52}, {"date": "2026-12-16", "c": 732.52}]
        ctx = md.build_context("2026-12-16", momo, kp_rows, kq_rows, {"available": False, "reason": "test"})
        with tempfile.TemporaryDirectory() as td:
            md.render_all_charts(ctx, td)

        ctx["chart_texts"].append("RS = 중복 정의")
        bad_md = "# 제목\n\n주목할 만한 흐름이다. 앞으로 더 오를 것이다. 반드시 사야 한다."
        rep = md.run_verification_gate(ctx, bad_md, momo)
        failed = {f["check"] for f in rep["failed_checks"]}
        self.assertIn("comment_no_forbidden_adjectives_or_preaching", failed)
        self.assertIn("post_substantive_length", failed)
        self.assertIn("comment_abbrev_defined_once", failed)

    def test_regression_nhn_zero_breach_and_entry_breach_gate_blocks(self):
        """회귀 차단: '+0.0% 이탈', '-0.0%', 사유 없는 신규+이탈은 반드시 게이트 실패."""
        momo = self._sample_momo_20261216()
        kp_rows = [{"date": "2026-12-15", "c": 5010.04}, {"date": "2026-12-16", "c": 5039.69}]
        kq_rows = [{"date": "2026-12-15", "c": 740.52}, {"date": "2026-12-16", "c": 732.52}]
        ctx = md.build_context("2026-12-16", momo, kp_rows, kq_rows, {"available": False, "reason": "test"})
        with tempfile.TemporaryDirectory() as td:
            md.render_all_charts(ctx, td)

        ctx["chart_texts"].append("NHN +0.0% 이탈")
        for s in ctx["all_states"]:
            if s["name"] == "한진칼":
                s["entry_breach_reason"] = ""
        post_md, _ = md.build_post_markdown(ctx)
        rep = md.run_verification_gate(ctx, post_md, momo)
        failed = {f["check"] for f in rep["failed_checks"]}
        self.assertIn("stop_distance_zero_and_sign_guard", failed)
        self.assertIn("no_unexplained_entry_breach", failed)

    def test_regression_pullback_4plus_repeat_gate_blocks(self):
        """회귀 차단: 눌림 거리 1자리 소수 동일값(-5.2% 등) 4개 이상 반복 시 반드시 실패."""
        momo = self._sample_momo_20261216()
        kp_rows = [{"date": "2026-12-15", "c": 5010.04}, {"date": "2026-12-16", "c": 5039.69}]
        kq_rows = [{"date": "2026-12-15", "c": 740.52}, {"date": "2026-12-16", "c": 732.52}]
        ctx = md.build_context("2026-12-16", momo, kp_rows, kq_rows, {"available": False, "reason": "test"})
        with tempfile.TemporaryDirectory() as td:
            md.render_all_charts(ctx, td)

        ctx["buy_plans"] = [
            {"ticker": f"00000{i}", "name": f"종목{i}", "population": "초입", "cur": 100000.0,
             "band_low": 92000, "band_high": 94800, "position": "above", "pull_pct": -5.2,
             "stop": 80000.0, "stop_dist_exact": 20.0, "stop_status": "safe"}
            for i in range(4)
        ]
        post_md, _ = md.build_post_markdown(ctx)
        rep = md.run_verification_gate(ctx, post_md, momo)
        self.assertIn("pullback_no_4plus_repeat", {f["check"] for f in rep["failed_checks"]})

    def test_v10_top_stocks_single_chart_substantive_post_and_gates(self):
        """v10 확정 게이트: 장표 구성·상위종목 단일장표 8행 제한·홈피 안내·원고 글밥 유지·지수방향·신규진입 검증."""
        momo = self._sample_momo_20261216()
        kp_rows = [{"date": "2026-12-15", "c": 5010.04}, {"date": "2026-12-16", "c": 5039.69}]
        kq_rows = [{"date": "2026-12-15", "c": 740.52}, {"date": "2026-12-16", "c": 732.52}]
        ctx = md.build_context("2026-12-16", momo, kp_rows, kq_rows, {"available": False, "reason": "test"})
        with tempfile.TemporaryDirectory() as td:
            md.render_all_charts(ctx, td)
        post_md, post_html = md.build_post_markdown(ctx)
        self.assertIn('href="https://momofort.com"', post_html)

        rep = md.run_verification_gate(ctx, post_md, momo)
        self.assertEqual(rep["status"], "PASSED", rep["failed_checks"])

        # 1) 비정상 장표 구성 차단
        ctx_5 = copy.deepcopy(ctx)
        ctx_5["chart_files"].append("05_staying_all.png")
        failed_5 = {f["check"] for f in md.run_verification_gate(ctx_5, post_md, momo)["failed_checks"]}
        self.assertIn("chart_set_valid", failed_5)

        # 2) 상위 종목 장표 8행 초과 및 모집단 합계 불일치 차단
        ctx_row = copy.deepcopy(ctx)
        ctx_row["chart_row_audits"][0]["displayed_rows"] = 9
        failed_row = {f["check"] for f in md.run_verification_gate(ctx_row, post_md, momo)["failed_checks"]}
        self.assertIn("single_top_stocks_chart", failed_row)

        # 3) 홈피 안내 누락 차단
        failed_hp0 = {f["check"] for f in md.run_verification_gate(ctx, post_md.replace("momofort.com", ""), momo)["failed_checks"]}
        self.assertIn("homepage_guide_present", failed_hp0)

        # 4) 시장 폭 장표 내 동일 핵심 수치 중복 차단
        ctx_dup = copy.deepcopy(ctx)
        ctx_dup["chart_texts_by_key"]["03_market_breadth"].append("전체 8.0%")
        failed_dup = {f["check"] for f in md.run_verification_gate(ctx_dup, post_md, momo)["failed_checks"]}
        self.assertIn("no_duplicate_key_metric_in_breadth_chart", failed_dup)

        # 5) 원고 과도 축약(글밥 부족) 차단
        md_short = "# 제목\n\n짧은 문단 하나."
        failed_short = {f["check"] for f in md.run_verification_gate(ctx, md_short, momo)["failed_checks"]}
        self.assertIn("post_substantive_length", failed_short)
        self.assertIn("index_direction_match", failed_short)
        self.assertIn("entered_stocks_verified", failed_short)

    def test_regression_internal_text_omission_and_verdict_phrase_blocks(self):
        """회귀: journal_history.json·icon-512.png 내부 문구 노출, '외 9종목' 생략, '좁은 장' 2회 이상 차단."""
        momo = self._sample_momo_20261216()
        kp_rows = [{"date": "2026-12-15", "c": 5010.04}, {"date": "2026-12-16", "c": 5039.69}]
        kq_rows = [{"date": "2026-12-15", "c": 740.52}, {"date": "2026-12-16", "c": 732.52}]
        ctx = md.build_context("2026-12-16", momo, kp_rows, kq_rows, {"available": False, "reason": "test"})
        with tempfile.TemporaryDirectory() as td:
            md.render_all_charts(ctx, td)

        ctx["chart_texts"].append("journal_history.json icon-512.png 저장 완료")
        ctx["chart_texts"].append("유지 외 9종목")
        ctx["chart_texts"].append("좁은 장")
        ctx["chart_texts"] = [t.replace("IPARK현대산업개발", "IPARK현대산업") for t in ctx["chart_texts"]]
        ctx["chart_texts_by_key"] = {k: [t.replace("IPARK현대산업개발", "IPARK현대산업") for t in v] for k, v in ctx["chart_texts_by_key"].items()}
        bad_md = "# 제목\n\n오늘은 좁은 장이며 내일 할 것: 매수 대기. PASSED."
        rep = md.run_verification_gate(ctx, bad_md, momo)
        failed = {f["check"] for f in rep["failed_checks"]}
        self.assertIn("no_internal_text_exposure", failed)
        self.assertIn("no_vague_omission_pattern", failed)
        self.assertIn("verdict_phrase_combined_max_once", failed)
        self.assertIn("post_substantive_length", failed)

    def test_holdings_state_does_not_change_output(self):
        kp_rows = [{"date": "2026-12-15", "c": 5010.04}, {"date": "2026-12-16", "c": 5039.69}]
        kq_rows = [{"date": "2026-12-15", "c": 740.52}, {"date": "2026-12-16", "c": 732.52}]
        fx_unavail = {"available": False, "reason": "test"}
        ctx1 = md.build_context("2026-12-16", self._sample_momo_20261216([]), kp_rows, kq_rows, fx_unavail)
        ctx2 = md.build_context("2026-12-16", self._sample_momo_20261216([{"ticker": "064400", "weightPct": 25.0}]), kp_rows, kq_rows, fx_unavail)
        self.assertEqual(md.build_post_markdown(ctx1), md.build_post_markdown(ctx2))

    def test_privacy_stamps_and_breadth_gates_block(self):
        momo = self._sample_momo_20261216()
        kp_rows = [{"date": "2026-12-15", "c": 5010.04}, {"date": "2026-12-16", "c": 5039.69}]
        kq_rows = [{"date": "2026-12-15", "c": 740.52}, {"date": "2026-12-16", "c": 732.52}]
        ctx = md.build_context("2026-12-16", momo, kp_rows, kq_rows, {"available": False, "reason": "test"})
        ctx["chart_files"] = ["01_a.png", "02_my_positions.png"]
        ctx["chart_texts"] = ["보유 종목", "좁은 장 · 분할만"]
        ctx["chart_texts_by_key"] = {"01": ["8.0%"], "07": ["8.0%"]}
        bad_md = "# 제목\n\n현금으로 대기."
        rep = md.run_verification_gate(ctx, bad_md, momo)
        failed = {f["check"] for f in rep["failed_checks"]}
        self.assertIn("privacy_no_forbidden_in_post", failed)
        self.assertIn("privacy_no_forbidden_in_charts", failed)
        self.assertIn("privacy_no_forbidden_in_filenames", failed)
        self.assertIn("no_top_right_stamps", failed)
        self.assertIn("breadth_only_in_one_chart", failed)

    def test_friday_weekly_review_and_fx_crosscheck_drift(self):
        momo = {
            "meta": {"priceSession": "CLOSED", "priceDate": "2026-12-18"},
            "STAGE_COUNTS": {"onset": 2, "progress": 0, "warning": 0, "longterm": 0},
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
            md.render_all_charts(ctx, td)
        self.assertEqual(ctx["chart_files"], list(md.FRIDAY_CHARTS))
        post_md, _ = md.build_post_markdown(ctx)
        rep = md.run_verification_gate(ctx, post_md, momo)
        self.assertEqual(rep["status"], "PASSED", rep["failed_checks"])

        bad_fx = {"available": True, "last": 1358.9, "diff_won": 17.9, "chg_pct": 1.33, "ext_yahoo_1530": 1349.68, "ext_diff_pct": 0.683}
        ctx_bad = md.build_context("2026-12-18", momo, kp_rows, kq_rows, bad_fx)
        with tempfile.TemporaryDirectory() as td:
            md.render_all_charts(ctx_bad, td)
        bad_md, _ = md.build_post_markdown(ctx_bad)
        rep_bad = md.run_verification_gate(ctx_bad, bad_md, momo)
        self.assertIn("fx_1530_external_crosscheck", {f["check"] for f in rep_bad["failed_checks"]})



    def test_20261217_zero_price_w_grade_label_and_nhn_exit_reason(self):
        """2026-12-17 회귀: W등급 신규진입 실종가 반영·0원 제외·모집단 표기 일치·NHN 정배열 유지 사유·0원 게이트 차단."""
        # 1) NHN 이탈 사유: '이탈신호 없음'을 '정배열 붕괴'로 오분류하지 않아야 함
        nhn_ex = {
            "ticker": "181710",
            "name": "NHN",
            "toStage": "warning",
            "reason": "확산 · 정배열 3주(중기 86주) · 건강도 경계(MDD 24% ≥ 20%) — 정배열 유지·이탈신호 없음 · 건강도 경계 · 고점 -24%",
        }
        self.assertEqual(md.classify_exit_reason(nhn_ex), "정배열 유지 · 건강도 경계(MDD 24%)")
        self.assertEqual(md.classify_exit_one_word(nhn_ex), "경계")

        # 2) W등급 신규 진입(롯데손해보험 2,650원) 포함 시 0원 방지 + W등급 포함 표기 일치
        momo = self._sample_momo_20261216()
        momo["STOCKS_DATA"].append({
            "ticker": "000400", "name": "롯데손해보험", "stage": "onset", "rightBadge": "W",
            "price": 2650, "lastClose": "2,650원", "trailingStopPrice": "2,065원",
            "rsPercentile": 89, "alignWeeks": 10, "weeklyCandles": [{"ma4": 2620}],
        })
        momo["STAGE_COUNTS"]["onset"] += 1
        momo["ONSET_TRANSITIONS"]["entered"] = [
            {"ticker": "241710", "name": "코스메카코리아", "rightBadge": "B", "rsPercentile": 91},
            {"ticker": "000400", "name": "롯데손해보험", "rightBadge": "W", "lastClose": "2,650원", "rsPercentile": 89},
        ]
        momo["ONSET_TRANSITIONS"]["exited"] = [nhn_ex]

        kp_rows = [{"date": "2026-12-15", "c": 5010.04}, {"date": "2026-12-16", "c": 5039.69}]
        kq_rows = [{"date": "2026-12-15", "c": 740.52}, {"date": "2026-12-16", "c": 732.52}]
        ctx = md.build_context("2026-12-16", momo, kp_rows, kq_rows, {"available": False, "reason": "test"})
        with tempfile.TemporaryDirectory() as td:
            md.render_all_charts(ctx, td)

        ts_blob = "\n".join(ctx["chart_texts_by_key"]["02_top_stocks"])
        self.assertIn("2,650원", ts_blob)
        self.assertNotIn("0원", ts_blob.replace("00원", "").replace("50원", ""))
        self.assertIn("W등급 포함", ts_blob)
        self.assertIn("[신규·W]", ts_blob)

        post_md, _ = md.build_post_markdown(ctx)
        self.assertIn("NHN(정배열 유지 · 건강도 경계(MDD 24%))", post_md)
        self.assertNotIn("정배열 붕괴", post_md)

        rep = md.run_verification_gate(ctx, post_md, momo)
        self.assertEqual(rep["status"], "PASSED", rep["failed_checks"])

        # 3) 0원 텍스트 주입 시 no_zero_price_in_top_stocks 게이트 반드시 실패
        ctx_zero = copy.deepcopy(ctx)
        ctx_zero["chart_texts_by_key"]["02_top_stocks"].append("롯데손해보험 0원")
        failed_z = {f["check"] for f in md.run_verification_gate(ctx_zero, post_md, momo)["failed_checks"]}
        self.assertIn("no_zero_price_in_top_stocks", failed_z)

        # 4) 가격 0원 종목(재조회도 0원)은 select_top_stocks에서 제외
        ctx_zero_row = copy.deepcopy(ctx)
        ctx_zero_row["entered"].append({
            "ticker": "999999", "name": "영원테스트", "cur": 0.0, "grade": "B",
            "rs": 99, "align_weeks": 1, "stop_status": "safe", "stop_dist_display": "+10.0%",
        })
        with patch("momofort_daily.fetch_stock_close_fallback", return_value=0.0):
            rows_filtered = md.select_top_stocks(ctx_zero_row, max_rows=6)
        self.assertNotIn("영원테스트", [r["name"] for r in rows_filtered])


    def test_four_stage_parity_with_warning_and_longterm(self):
        """4단계(초입·진행·경계·장기) 동시 존재 시 합계·개별 일치 통과 및 단 1단계 불일치 차단."""
        momo = self._sample_momo_20261216()
        momo["STOCKS_DATA"].extend([
            {"ticker": "005930", "name": "장기테스트A", "stage": "longterm", "rightBadge": "장기", "price": 85000, "trailingStopPrice": "72,000원", "rsPercentile": 92, "alignWeeks": 40, "weeklyCandles": [{"ma4": 83000}]},
            {"ticker": "000660", "name": "장기테스트B", "stage": "longterm", "rightBadge": "장기", "price": 210000, "trailingStopPrice": "180,000원", "rsPercentile": 95, "alignWeeks": 52, "weeklyCandles": [{"ma4": 205000}]},
        ])
        momo["STAGE_COUNTS"] = {"onset": 9, "progress": 1, "warning": 2, "longterm": 2, "exit": 1}

        kp_rows = [{"date": "2026-12-15", "c": 5010.04}, {"date": "2026-12-16", "c": 5039.69}]
        kq_rows = [{"date": "2026-12-15", "c": 740.52}, {"date": "2026-12-16", "c": 732.52}]
        ctx = md.build_context("2026-12-16", momo, kp_rows, kq_rows, {"available": False, "reason": "test"})

        self.assertEqual(ctx["onset_count"], 9)
        self.assertEqual(ctx["progress_count"], 1)
        self.assertEqual(ctx["progress_warning_count"], 2)
        self.assertEqual(ctx["progress_longterm_count"], 2)
        self.assertEqual(ctx["total_candidates"], 14)

        with tempfile.TemporaryDirectory() as td:
            md.render_all_charts(ctx, td)
        post_md, _ = md.build_post_markdown(ctx)

        self.assertIn("초입 9 · 진행 1 · 경계 2 · 장기 2", post_md)
        self.assertIn("총 14종목", post_md)
        all_chart_text = "\n".join(ctx["chart_texts"])
        self.assertIn("초입 9 · 진행 1 · 경계 2 · 장기 2", all_chart_text)

        rep = md.run_verification_gate(ctx, post_md, momo)
        self.assertEqual(rep["status"], "PASSED", rep["failed_checks"])

        # 총합(14)은 같지만 progress↔longterm 배분이 어긋난 경우도 반드시 차단
        momo_shifted = copy.deepcopy(momo)
        momo_shifted["STAGE_COUNTS"] = {"onset": 9, "progress": 2, "warning": 2, "longterm": 1, "exit": 1}
        rep_bad = md.run_verification_gate(ctx, post_md, momo_shifted)
        self.assertIn("homepage_stage_parity", {f["check"] for f in rep_bad["failed_checks"]})

if __name__ == "__main__":
    unittest.main(verbosity=2)
