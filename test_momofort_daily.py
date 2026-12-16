#!/usr/bin/env python3
"""momofort_daily.py 단위 테스트 및 2026-12-16 회귀 테스트 스위트."""
import unittest
from momofort_daily import (
    BriefValidationError,
    _dir,
    arrow,
    check_session_gate,
    compute_daily_change,
    draft_text,
    verify_onset_transitions,
    verify_pre_publish,
)


def _bar(d_str, c):
    return {"date": d_str, "ts": 0, "o": c, "h": c, "l": c, "c": float(c)}


class TestDailyReturnAndDates(unittest.TestCase):
    def test_2026_12_16_kospi_up(self):
        rows = [_bar("2026-12-14", 5131.24), _bar("2026-12-15", 5010.04), _bar("2026-12-16", 5039.69)]
        res = compute_daily_change(rows, target_date="2026-12-16", check_krx_prev_day=True, name="코스피")
        self.assertAlmostEqual(res["last"], 5039.69, places=2)
        self.assertAlmostEqual(res["chg"], 0.59, places=2)
        self.assertEqual(_dir(res["chg"]), "상승")
        self.assertEqual(arrow(res["chg"]), "▲")

    def test_2026_12_16_kosdaq_down(self):
        rows = [_bar("2026-12-14", 734.17), _bar("2026-12-15", 740.52), _bar("2026-12-16", 732.52)]
        res = compute_daily_change(rows, target_date="2026-12-16", check_krx_prev_day=True, name="코스닥")
        self.assertAlmostEqual(res["last"], 732.52, places=2)
        self.assertAlmostEqual(res["chg"], -1.08, places=2)
        self.assertEqual(_dir(res["chg"]), "하락")
        self.assertEqual(arrow(res["chg"]), "▼")

    def test_2026_12_16_usdkrw_fixture(self):
        # 종가 1,350.0원, 전일 대비 +5.6원 -> 전일 1,344.4원, 등락률 약 +0.42%
        rows = [_bar("2026-12-15", 1344.4), _bar("2026-12-16", 1350.0)]
        res = compute_daily_change(rows, target_date="2026-12-16", check_krx_prev_day=True, name="원/달러")
        self.assertAlmostEqual(res["diff"], 5.6, places=1)
        self.assertAlmostEqual(res["chg"], 0.42, places=2)
        self.assertNotAlmostEqual(res["chg"], 2.52, places=1)

    def test_flat_zero_percent(self):
        rows = [_bar("2026-12-15", 5000.0), _bar("2026-12-16", 5000.0)]
        res = compute_daily_change(rows, target_date="2026-12-16", check_krx_prev_day=True, name="보합")
        self.assertAlmostEqual(res["chg"], 0.0, places=4)
        self.assertEqual(_dir(res["chg"]), "보합")
        self.assertEqual(arrow(res["chg"]), "—")

    def test_monday_uses_friday_prev_close(self):
        # 2026-12-14(월) 직전 거래일 = 2026-12-11(금)
        rows = [_bar("2026-12-11", 5064.32), _bar("2026-12-14", 5131.24)]
        res = compute_daily_change(rows, target_date="2026-12-14", check_krx_prev_day=True, name="코스피")
        self.assertEqual(res["prev_date"], "2026-12-11")
        self.assertAlmostEqual(res["chg"], (5131.24 / 5064.32 - 1) * 100, places=4)

    def test_missing_prev_trading_day_aborts(self):
        # 2026-12-15 결측 시 (Yahoo 장애 재현) 반드시 실패해야 함
        rows = [_bar("2026-12-14", 5131.24), _bar("2026-12-16", 5039.69)]
        with self.assertRaises(BriefValidationError) as ctx:
            compute_daily_change(rows, target_date="2026-12-16", check_krx_prev_day=True, name="코스피")
        self.assertEqual(ctx.exception.check_name, "series_prev_trading_day")


class TestOnsetTransitionsAndGates(unittest.TestCase):
    def _sample_momo_20261216(self):
        entered_names = ["NHN", "LG씨엔에스", "삼성에스디에스", "한진칼", "코스메카코리아", "프로텍"]
        stocks = [{"name": n, "stage": "onset"} for n in entered_names + ["심텍홀딩스", "디케이티", "코스맥스"]]
        stocks.append({"name": "드림시큐리티", "stage": "exit"})
        return {
            "meta": {
                "priceDate": "2026-12-16",
                "updatedAt": "2026-12-16 18:37 KST (KRX 15:30 정규장 종가)",
                "priceSession": "CLOSED",
                "thermometerScore": 46.2,
            },
            "PARTICIPATION": {
                "weeklyAlignedRatio": 8.0,
                "kospiBreakdown": {"alignedRatio": 8.1},
                "kosdaqBreakdown": {"alignedRatio": 8.0},
            },
            "STOCKS_DATA": stocks,
            "ONSET_TRANSITIONS": {
                "entered": [{"name": n, "rsPercentile": 90} for n in entered_names],
                "toProgress": [],
                "exited": [{"name": "드림시큐리티"}],
            },
        }

    def test_2026_12_16_onset_regression_passes(self):
        momo = self._sample_momo_20261216()
        res = verify_onset_transitions(momo)
        self.assertEqual(len(res["entered"]), 6)
        self.assertEqual([n for n, _ in res["exited"]], ["드림시큐리티"])

    def test_inverted_entered_exited_aborts(self):
        momo = self._sample_momo_20261216()
        # 방향 뒤집기 재현
        momo["ONSET_TRANSITIONS"]["entered"], momo["ONSET_TRANSITIONS"]["exited"] = (
            momo["ONSET_TRANSITIONS"]["exited"],
            momo["ONSET_TRANSITIONS"]["entered"],
        )
        with self.assertRaises(BriefValidationError):
            verify_onset_transitions(momo)

    def test_overlap_entered_exited_aborts(self):
        momo = self._sample_momo_20261216()
        momo["ONSET_TRANSITIONS"]["exited"].append({"name": "NHN"})
        with self.assertRaises(BriefValidationError) as ctx:
            verify_onset_transitions(momo)
        self.assertEqual(ctx.exception.check_name, "onset_overlap")

    def test_intraday_session_aborts(self):
        momo = self._sample_momo_20261216()
        momo["meta"]["priceSession"] = "INTRADAY"
        with self.assertRaises(BriefValidationError) as ctx:
            check_session_gate(momo, today_str="2026-12-16", allow_intraday=False)
        self.assertEqual(ctx.exception.check_name, "session_not_closed")
        self.assertEqual(ctx.exception.expected, "CLOSED")
        self.assertEqual(ctx.exception.actual, "INTRADAY")

    def test_tone_and_pre_publish_gate_2026_12_16(self):
        momo = self._sample_momo_20261216()
        d = {
            "date": "2026-12-16",
            "asof": "2026-12-16 기준",
            "meta": momo["meta"],
            "breadth_kospi": 8.1,
            "breadth_kosdaq": 8.0,
            "thermometer": 46.2,
            "cards": [{"name": f"c{i}", "value": "1", "chg": 0.1, "sub": ""} for i in range(8)],
            "sectors": [("반도체", 90, 12.0, 3), ("조선", 80, 8.0, 2), ("자동차", 40, -2.0, 0)],
            "kospi": {"last": 5039.69, "chg": 0.59},
            "kosdaq": {"last": 732.52, "chg": -1.08},
            "usdkrw": {"last": 1350.0, "chg": 0.42},
            "onset": {
                "entered": [(n, 90) for n in ["NHN", "LG씨엔에스", "삼성에스디에스", "한진칼", "코스메카코리아", "프로텍"]],
                "promoted": [],
                "exited": [("드림시큐리티", None)],
                "top": [("심텍홀딩스", "반도체", 10000, 1.0, 20.0, 97),
                        ("디케이티", "반도체", 10000, 1.0, 19.0, 97),
                        ("코스맥스", "화장품", 10000, 1.0, 18.0, 95)],
            },
        }
        title, body = draft_text(d)
        self.assertFalse(title.startswith("밀린 날"))
        self.assertNotIn("코스피는 밀리고", title)
        self.assertIn("코스피 5,039.69 (+0.59% 상승)", body)
        self.assertIn("코스닥 732.52 (-1.08% 하락)", body)
        self.assertIn("초입 신규 진입 6종목", body)
        rep = verify_pre_publish(d, momo, title, body, "20261216")
        self.assertEqual(rep["status"], "PASSED")

        # 체온 불일치(45.9 vs 46.2) 시 반드시 중단
        d_bad = {**d, "thermometer": 45.9}
        with self.assertRaises(BriefValidationError) as ctx:
            verify_pre_publish(d_bad, momo, title, body, "20261216")
        self.assertEqual(ctx.exception.check_name, "thermometer_exact")


if __name__ == "__main__":
    unittest.main(verbosity=2)