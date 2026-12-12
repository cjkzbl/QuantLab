import unittest

from allocation_strategy import daily_summary
from local_app import dashboard_html
from test_monthly import run_case


class DashboardTests(unittest.TestCase):
    def test_monthly_decision_and_calculator_date_are_bound_to_signal(self):
        d, t = run_case("2026-11-30")
        page = dashboard_html(daily_summary(d,t), t, [])
        for phrase in ("月初定投", "2026-12-01 22:30", "orders-2026-11-30", "已含", "60%", "BIL"):
            self.assertIn(phrase, page)
        self.assertNotIn("防守清零", page)
