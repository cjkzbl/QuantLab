import unittest

import numpy as np
import pandas as pd
from market_calendar import session_calendar

import allocation_strategy as model


def prices(end="2027-03-02", *, shock=True):
    dates = session_calendar().sessions_in_range("2025-09-02", end)
    qqq = pd.Series(100., index=dates)
    if shock:
        qqq.loc["2026-12-11":"2026-12-14"] = 85.
        qqq.loc["2026-12-15":"2026-12-31"] = 88.
        qqq.loc["2027-01-01":] = 89.
    tqqq = 100 * np.cumprod(1 + np.where(np.arange(len(dates)) % 2, .03, -.03))
    return {s: pd.DataFrame({"trade_date": dates, "open": c, "close": c})
            for s, c in (("QQQ", qqq.to_numpy()), ("TQQQ", tqqq), ("BIL", np.full(len(dates), 100.)))}


def run_case(end, **kwargs):
    return model.backtest_allocation(model.prepare_allocation(prices(end, **kwargs)), "2026-11-02")


class MonthlyTests(unittest.TestCase):
    def test_month_end_and_unchanged_target_still_fund(self):
        d, t = run_case("2026-12-02")
        daily = d.set_index("trade_date")
        self.assertEqual(daily.loc["2026-11-02", "target_tqqq"], 1.)
        self.assertEqual(daily.loc["2026-12-01", "target_tqqq"], 1.)
        self.assertEqual(daily.loc["2026-12-01", "contribution"], 10000)
        self.assertEqual(daily.loc["2026-12-02", "action"], "hold")
        self.assertEqual(t.trade_date.nunique(), 2)
        self.assertAlmostEqual(t.net_cash_flow.sum(), -20000.)
        self.assertEqual(t.side.tolist(), ["buy", "buy"])
        self.assertEqual(set(t.asset), {"TQQQ"})

    def test_risk_exit_next_open_once_and_recovery_requires_month_end(self):
        d, t = run_case("2027-02-04")
        daily = d.set_index("trade_date")
        self.assertEqual(daily.loc["2026-12-11", "target_tqqq"], 1.)
        self.assertEqual(daily.loc["2026-12-14", "target_tqqq"], 0.)
        self.assertEqual(daily.loc["2027-01-04", "target_tqqq"], 0.)
        self.assertEqual(daily.loc["2027-01-04", "contribution"], 10000)
        self.assertEqual(daily.loc["2027-01-29", "target_tqqq"], 0.)
        self.assertEqual(daily.loc["2027-02-01", "target_tqqq"], 1.)
        self.assertEqual(t.trade_date.nunique(), 5)
        self.assertEqual(t.loc[t.trade_date.eq("2026-12-14") & t.asset.eq("TQQQ"), "side"].tolist(), ["sell"])

    def test_truncation_does_not_fake_month_end(self):
        full, _ = run_case("2027-02-04")
        for end in ("2026-11-30", "2026-12-11", "2027-01-19"):
            d, t = run_case(end)
            pd.testing.assert_frame_equal(d, full[full.trade_date <= end])
        self.assertEqual(model.daily_summary(d, t).get("event"), "hold")

    def test_benchmark_and_strategy_split_the_overnight_gap_before_deposit(self):
        frames = prices("2026-12-02")
        for f in frames.values():
            f.loc[f.trade_date.ge("2026-12-01"), ["open", "close"]] *= 1.2
        d, _ = model.backtest_allocation(model.prepare_allocation(frames), "2026-11-02")
        day = d.set_index("trade_date").loc["2026-12-01"]
        self.assertAlmostEqual(day.daily_return, day.open_split_return)
        self.assertGreater(day.qqq_benchmark_daily_return, .15)

    def test_volatility_shock_alone_sells_at_next_open(self):
        f = prices("2026-12-10")
        f["TQQQ"]["close"] = 100. + np.arange(len(f["TQQQ"]))%2
        f["TQQQ"].loc[f["TQQQ"].trade_date.eq("2026-12-01"), "close"] = 70.
        d, t = model.backtest_allocation(model.prepare_allocation(f), "2026-11-02")
        self.assertEqual(d.iloc[-1].target_tqqq, 0.)
        self.assertEqual(t.trade_date.nunique(), 3)
        self.assertEqual(t.loc[t.side.eq("sell"), "trade_date"].tolist(), [pd.Timestamp("2026-12-02")])
        self.assertTrue(d.signal_tqqq[d.trade_date.ge("2026-12-01")].eq(0.).all())

    def test_missing_month_end_in_all_three_series_stops_instead_of_moving_signal(self):
        sample = prices()
        for key, frame in sample.items():
            sample[key] = frame.loc[frame.trade_date.ne("2026-11-30")]
        with self.assertRaisesRegex(ValueError, "交易日"):
            model.prepare_allocation(sample)

    def test_exit_on_month_end_takes_priority_and_funds_only_once(self):
        sample = prices("2026-12-02", shock=False)
        sample["QQQ"].loc[sample["QQQ"].trade_date.ge("2026-11-30"), "close"] = 80.
        d, t = model.backtest_allocation(model.prepare_allocation(sample), "2026-11-02")
        eom = d[d.trade_date.le("2026-11-30")]
        summary = model.daily_summary(eom, t[t.trade_date.le("2026-11-30")])
        self.assertEqual(summary["event"], "monthly")
        self.assertEqual(summary["target_weights"]["TQQQ"], 0.)
        self.assertEqual(d.contribution.sum(), 20000.)
        self.assertEqual(t.trade_date.nunique(), 2)
        self.assertEqual(t.loc[t.trade_date.eq("2026-12-01"), "side"].tolist(), ["sell", "buy"])

    def test_every_switch_sells_the_entire_position_then_buys_only_the_other_fund(self):
        d, t = run_case("2027-02-04")
        for prefix in ("target", "weight", "signal"):
            w = d[[prefix + "_tqqq", prefix + "_bil"]]
            self.assertTrue(w.isin([0., 1.]).all().all())
            self.assertTrue(w.sum(axis=1).eq(1.).all())
        self.assertEqual(t.side.tolist().count("sell"), 2)
        for order in t[t.side.eq("sell")].itertuples():
            before = d[d.trade_date.lt(order.trade_date)].iloc[-1]
            self.assertAlmostEqual(order.shares, before["shares_" + order.asset.lower()])
            day = t[t.trade_date.eq(order.trade_date)]
            self.assertEqual(day.side.tolist(), ["sell", "buy"])
            self.assertEqual(day.asset.nunique(), 2)
        self.assertEqual(t[t.trade_date.eq("2027-01-04")].asset.tolist(), ["BIL"])

    def test_risk_boundaries_and_no_midmonth_reentry(self):
        rule = model.switch_conditions
        self.assertEqual(rule(85., 100., .30, True), (True, False))
        self.assertEqual(rule(88., 100., .30, True), (False, False))
        self.assertEqual(rule(89., 100., .75, True), (True, False))
        self.assertEqual(rule(89., 100., .74, False), (False, False))
        self.assertEqual(rule(89., 100., .74, True), (False, True))
        self.assertEqual(rule(89., 100., 0., True), (False, True))

    def test_volatility_is_daily_and_measured_on_the_last_fifteen_returns(self):
        f = prices("2026-12-10")
        p = model.prepare_allocation(f)
        vol = f["TQQQ"].close.pct_change().tail(15).std() * np.sqrt(252)
        self.assertAlmostEqual(p.active_volatility.iloc[-1], vol)
        self.assertEqual(p.volatility_sample_date.iloc[-1], p.index[-1])
        self.assertTrue(p.loc[p.qqq_peak.isna(), "signal_tqqq"].eq(0).all())

    def test_midmonth_start_in_bil_does_not_reenter_in_buffer_zone(self):
        f = prices("2026-12-02")
        f["QQQ"].loc[f["QQQ"].trade_date.ge("2026-11-20"), "close"] = 87.
        d, t = model.backtest_allocation(model.prepare_allocation(f), "2026-11-19")
        self.assertTrue(d.signal_bil.eq(1.).all())
        self.assertTrue(d.target_bil.eq(1.).all())
        self.assertEqual(t.side.tolist(), ["buy", "buy"])
