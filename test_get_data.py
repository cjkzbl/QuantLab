import get_data
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd

from get_data import refresh_strategy_market_data, validate_market_data, validate_treasury_data
from market_calendar import latest_closed_session, next_open_beijing


class MarketDataValidationTests(unittest.TestCase):
    def test_unadjusted_quotes_reject_missing_stale_or_intraday(self):
        bars = pd.DataFrame({"trade_date": ["2026-12-01", "2026-12-02"], "close": [45.92, 48.]})
        with patch("get_data._get_daily_data", side_effect=[bars, bars.iloc[1:]]) as get:
            self.assertEqual(get_data.reference_closes("2026-12-01"), {"TQQQ": 45.92})
            self.assertEqual(get.call_args_list[0].kwargs["adjust"], "none")
        with patch("get_data._get_daily_data", side_effect=[TimeoutError(), bars.assign(close=float("inf"))]):
            self.assertEqual(get_data.reference_closes("2026-12-01"), {})

    def test_intraday_row_never_becomes_a_close_signal(self):
        days = pd.to_datetime(["2026-12-01", "2026-12-02"])
        data = pd.DataFrame({"trade_date": days, "open": [100.0, 98.0], "close": [99.0, 98.5]})
        cutoff = latest_closed_session("2026-12-02T18:20:57Z")
        self.assertEqual(cutoff, days[0])
        self.assertEqual(latest_closed_session("2026-12-02T21:00:00Z"), days[1])
        with tempfile.TemporaryDirectory() as folder:
            with patch("get_data._get_daily_data", return_value=data), patch("market_calendar.latest_closed_session", return_value=cutoff):
                frames = refresh_strategy_market_data(folder)
            self.assertTrue(all(frame.trade_date.tolist() == [days[0]] for frame in frames.values()))
            with patch("get_data._get_daily_data", return_value=data.iloc[:1]), patch("market_calendar.latest_closed_session", return_value=days[1]):
                with self.assertRaisesRegex(ValueError, "完整收盘"):
                    refresh_strategy_market_data(folder)

    def test_holiday_early_close_and_next_open(self):
        self.assertEqual(latest_closed_session("2026-11-27T17:59:00Z"), pd.Timestamp("2026-11-25"))
        self.assertEqual(latest_closed_session("2026-11-27T18:00:00Z"), pd.Timestamp("2026-11-27"))
        self.assertEqual(next_open_beijing("2026-11-25").isoformat(), "2026-11-27T22:30:00+08:00")

    def test_treasury_data_must_cover_1999(self):
        frame = pd.DataFrame(
            {
                "trade_date": pd.to_datetime(["1999-03-09", "1999-03-10"]),
                "yield_percent": [4.5, 4.6],
            }
        )
        result = validate_treasury_data(frame)
        self.assertEqual(result["treasury_rows"], 2)
        with self.assertRaisesRegex(ValueError, "无法覆盖"):
            validate_treasury_data(
                pd.DataFrame(
                    {
                        "trade_date": pd.to_datetime(["1999-03-11"]),
                        "yield_percent": [4.6],
                    }
                )
            )

    def test_three_etfs_must_share_latest_trade_date(self):
        dates = pd.to_datetime(["2026-08-18", "2026-08-19"])
        frame = pd.DataFrame({"trade_date": dates, "close": [1.0, 1.1]})
        result = validate_market_data(
            frame, frame.copy(), frame.copy(), max_age_days=None, today="2026-08-20"
        )
        self.assertEqual(result["latest_date"], "2026-08-19")
        self.assertEqual(result["bil_rows"], 2)

        stale_bil = frame.iloc[:1].copy()
        with self.assertRaisesRegex(ValueError, "最新交易日不一致"):
            validate_market_data(
                frame,
                frame.copy(),
                stale_bil,
                max_age_days=None,
                today="2026-08-20",
            )


if __name__ == "__main__":
    unittest.main()
