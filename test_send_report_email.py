import json
import os
import tempfile
import unittest

import pandas as pd
from pathlib import Path
from unittest.mock import patch

from allocation_strategy import backtest_allocation, daily_summary, prepare_allocation
from send_report_email import build_message, send_email, skip_non_session
from test_monthly import prices, run_case


class DailyEmailTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def write(self, day, **updates):
        data = daily_summary(*run_case(day))
        data.update(updates)
        (self.root / "summary.json").write_text(json.dumps(data), encoding="utf-8")

    def preview(self, **kwargs):
        return build_message(self.root, "from@example.com", ["to@example.com"],
                             build_result="success", deploy_result="success", **kwargs)

    def test_same_target_monthly_order_explains_existing_shares_and_deposit(self):
        self.write("2026-11-30")
        with patch.dict(os.environ, {"BUILD_RESULT": "success", "DEPLOY_RESULT": "success"}, clear=True):
            msg = send_email(self.root, dry_run=True)
        self.assertIn("月初定投", msg["Subject"])
        body = msg.get_content()
        for key in ("2026-12-01 22:30", "只用新钱", "买入 TQQQ", "股数", "报价", "未到账", "75%", "2026-11-30"):
            self.assertIn(key, body)
        self.assertNotIn("卖出全部", body)
        self.assertNotIn("买入 BIL", body)
        self.assertIn("#orders-2026-11-30", body)

    def test_first_session_after_new_year_funds_bil_only(self):
        self.write("2026-12-31")
        msg = self.preview()
        self.assertIn("月初定投", msg["Subject"])
        self.assertIn("2027-01-04 22:30", msg.get_content())
        self.assertIn("买入 BIL", msg.get_content())
        self.assertIn("12%", msg.get_content())
        self.assertIn("加买 BIL", msg["Subject"])

    def test_exit_orders_sell_and_wait_without_monthly_deposit(self):
        self.write("2026-12-11")
        msg = self.preview()
        self.assertIn("风险退出", msg["Subject"])
        self.assertIn("卖出全部 TQQQ", msg.get_content())
        self.assertIn("买入 BIL", msg.get_content())
        self.assertNotIn("月初定投", msg["Subject"])

    def test_hold_covers_old_positions_without_repeated_orders(self):
        self.write("2026-12-14")
        msg = self.preview()
        self.assertIn("无需操作", msg["Subject"])
        self.assertIn("仍有 TQQQ", msg.get_content())
        self.assertIn("不要重复", msg.get_content())
        self.write("2026-12-03")
        msg = self.preview()
        self.assertIn("无需操作", msg["Subject"])
        self.assertIn("持有 TQQQ", msg["Subject"])
        self.assertNotIn("买入 BIL", msg.get_content())

    def test_month_end_return_includes_deposit_in_one_purchase(self):
        self.write("2027-01-29")
        msg = self.preview()
        self.assertIn("BIL → TQQQ", msg["Subject"])
        body = msg.get_content()
        self.assertIn("卖出全部 BIL", body)
        self.assertIn("买入 TQQQ", body)
        self.assertIn("合并", body)
        self.assertIn("2027-02-01", body)

    def test_end_of_month_exit_does_not_wait_for_new_deposit(self):
        sample = prices("2026-11-30", shock=False)
        sample["QQQ"].loc[sample["QQQ"].trade_date.eq("2026-11-30"), "close"] = 80.
        d, t = backtest_allocation(prepare_allocation(sample), "2026-11-02")
        (self.root / "summary.json").write_text(json.dumps(daily_summary(d, t)), encoding="utf-8")
        msg = self.preview()
        self.assertIn("TQQQ → BIL", msg["Subject"])
        self.assertIn("新钱未到账也先退出", msg.get_content())
        self.assertIn("卖出全部 TQQQ", msg.get_content())
        self.assertIn("买入 BIL", msg.get_content())

    def test_failure_never_reuses_an_old_order(self):
        self.write("2026-11-30")
        msg = build_message(self.root, "from@example.com", ["to@example.com"],
                            build_result="failure", deploy_result="skipped")
        self.assertIn("不可用", msg["Subject"])
        self.assertNotIn("90%", msg.get_content())
        with patch("send_report_email.latest_closed_session", return_value=pd.Timestamp("2026-12-01")):
            self.assertIn("不可用", self.preview(require_current_session=True)["Subject"])

    def test_invalid_summary_cannot_issue_orders(self):
        for updates in ({"strategy_id": "tqqq-bil-monthly-v1"}, {"strategy_id": "qqq-tqqq-5050-bil"}, {"target_weights": {"TQQQ": .6, "BIL": .5}},
                        {"event": "hold"}, {"risk_locked": True}, {"next_open_beijing": "2026-12-02"},
                        {"target_weights": {"TQQQ": .9, "BIL": .1}},
                        {"strategy_id": "tqqq-bil-monthly-v2"}, {"active_volatility": .75},
                        {"target_asset": "BIL"}, {"current_weights": {"TQQQ": .7, "BIL": .3}},
                        {"target_changed": True}, {"volatility_sample_date": "2026-11-27"}):
            with self.subTest(updates=updates):
                self.write("2026-11-30", **updates)
                self.assertIn("不可用", self.preview()["Subject"])
                with self.assertRaisesRegex(RuntimeError, "有效"):
                    self.preview(require_summary=True)

    def test_scheduled_holiday_does_not_duplicate_friday_orders(self):
        with patch.dict(os.environ, {"GITHUB_EVENT_NAME": "schedule"}, clear=True):
            self.assertTrue(skip_non_session("2027-01-01T23:30:00Z"))
            self.assertFalse(skip_non_session("2026-12-31T23:30:00Z"))

    def test_bad_signal_never_overrides_the_guard_or_volatility(self):
        for bad in ({"qqq_drawdown": -.19}, {"target_weights": {"TQQQ": .3, "BIL": .7}}):
            self.write("2026-11-30", **bad)
            self.assertIn("不可用", self.preview()["Subject"])
