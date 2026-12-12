import unittest

from allocation_strategy import daily_summary
from local_app import dashboard_html
from test_monthly import run_case


class DashboardTests(unittest.TestCase):
    def test_monthly_decision_and_calculator_date_are_bound_to_signal(self):
        d, t = run_case("2026-11-30")
        page = dashboard_html(daily_summary(d,t), t, [])
        for phrase in ("月初定投", "2026-12-01 22:30", "orders-2026-11-30", "只用新钱", "全仓切换", "BIL", "计算买入股数", "75%", "12%", "未复权"):
            self.assertIn(phrase, page)
        self.assertNotIn("持有股数", page)
        self.assertNotIn("data-percent", page)
        self.assertIn('data-asset="TQQQ"', page)

    def test_quote_inputs_use_only_separate_reference_prices(self):
        d, t = run_case("2026-11-30")
        s = daily_summary(d, t)
        self.assertIn('name="price" value=""', dashboard_html(s, t, []))
        s["reference_prices"] = {"TQQQ": 45.92, "BIL": 91.51}
        page = dashboard_html(s, t, [])
        self.assertIn('name="price" value="45.92"', page)
        self.assertNotIn('value="91.51"', page)

    def test_switch_and_hold(self):
        for date, asset, other in (("2026-12-11", "BIL", "TQQQ"), ("2027-01-29", "TQQQ", "BIL")):
            d, t = run_case(date)
            page = dashboard_html(daily_summary(d, t), t, [])
            self.assertIn(f'卖出全部 {other}', page)
            self.assertIn(f'data-asset="{asset}"', page)
            self.assertNotIn('name="catchUp"', page)
        d, t = run_case("2026-12-14")
        page = dashboard_html(daily_summary(d, t), t, [])
        self.assertIn('name="catchUp"', page)
        self.assertIn("无需操作", page)
