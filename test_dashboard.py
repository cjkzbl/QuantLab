import unittest

from allocation_strategy import daily_summary
from local_app import dashboard_html
from test_monthly import run_case


class DashboardTests(unittest.TestCase):
    def test_monthly_decision_and_calculator_date_are_bound_to_signal(self):
        d, t = run_case("2026-11-30")
        page = dashboard_html(daily_summary(d,t), t, [])
        for phrase in ("月初定投", "2026-12-01 22:30", "orders-2026-11-30", "已含", "90%", "BIL", "计算买卖股数", "45%", "12%", "未复权"):
            self.assertIn(phrase, page)
        self.assertNotIn("防守清零", page)

    def test_quote_inputs_use_only_separate_reference_prices(self):
        d, t = run_case("2026-11-30")
        s = daily_summary(d, t)
        self.assertIn('name="tPrice" value=""', dashboard_html(s, t, []))
        s["reference_prices"] = {"TQQQ": 45.92, "BIL": 91.51}
        page = dashboard_html(s, t, [])
        self.assertIn('name="tPrice" value="45.92"', page)
        self.assertIn('name="bPrice" value="91.51"', page)
