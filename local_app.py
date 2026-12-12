"""Generate and optionally serve the QuantLab monthly static dashboard."""

import argparse
import html
import json
import shutil
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pandas as pd
from plotly.offline import get_plotlyjs

from allocation_strategy import (
    ASSETS, BACKTEST_START, CAPITAL, SYMBOLS, RESUME_DRAWDOWN, VOL_TARGET, backtest_allocation,
    daily_summary, performance, prepare_allocation, prepare_legacy_allocation,
)
from get_data import STRATEGY_DATA_DIR, load_strategy_market_data, reference_closes, refresh_strategy_market_data
from interactive_chart import build_interactive_market_chart
from market_calendar import session_calendar


PUBLIC_DIR = Path("public")
REPORT_DIR = Path("reports")
SOURCE_CSS = Path(__file__).with_name("dashboard.css")
SOURCE_COMPARISON_JS = Path(__file__).with_name("daily_comparison.js")
ACTION_LABELS = {"initial": "初始投入", "monthly": "月初定投与再平衡", "exit": "风险退出"}


def fmt(value, kind):
    if pd.isna(value):
        return "—"
    if kind == "date":
        return pd.Timestamp(value).strftime("%Y-%m-%d")
    if kind == "percent":
        return f"{value:.2%}"
    if kind == "signed":
        return f"{value:+.2%}"
    if kind == "money":
        return f"{value:,.2f}"
    if kind == "shares":
        return f"{value:,.6f}"
    return html.escape(str(value))


def page(title, body, *, root=""):
    return f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="description" content="QuantLab TQQQ / BIL 月投与风险退出历史模拟，防守资金配置 BIL">
<title>{html.escape(title)} · QuantLab</title><link rel="stylesheet" href="{root}assets/dashboard.css?v=2">
</head><body><header class="topbar"><div class="shell">
  <a class="wordmark" href="{root}index.html">QuantLab</a>
  <nav aria-label="主导航"><a href="{root}index.html">策略概览</a><a href="{root}index.html#performance">逐日对比</a><a href="{root}start-date-risk.html">起点风险</a><a href="{root}reports/trades.html">交易明细</a></nav>
</div></header><main class="shell">{body}
<footer class="footer">QuantLab · 历史模拟。金额均按名义账户单位列示。</footer></main></body></html>'''


def table(frame, columns, *, scroll=False):
    fields, labels, kinds = zip(*columns)
    heading = "".join(f'<th scope="col">{html.escape(label)}</th>' for label in labels)
    rows = []
    for values in frame.loc[:, list(fields)].itertuples(index=False, name=None):
        rows.append("<tr>" + "".join(f"<td>{fmt(value, kind)}</td>" for value, kind in zip(values, kinds)) + "</tr>")
    if not rows:
        rows = [f'<tr><td colspan="{len(fields)}">暂无完整样本</td></tr>']
    classes = "table-wrap data-table" if scroll else "table-wrap"
    return f'<div class="{classes}"><table><thead><tr>{heading}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'


TRADE_COLUMNS = [
    ("trade_date", "成交日", "date"), ("asset", "标的", "text"), ("side", "方向", "text"),
    ("reason", "调仓原因", "text"), ("signal_date", "信号日", "date"), ("shares", "模型股数", "shares"),
    ("market_price", "后复权开盘价", "money"), ("execution_price", "模拟成交价", "money"),
    ("market_notional", "市场成交额", "money"), ("total_transaction_cost", "交易成本", "money"),
    ("net_cash_flow", "现金流", "money"), ("realized_profit", "已实现盈亏", "money"),
]
POSITION_COLUMNS = [("trade_date", "日期", "date"), ("total_value", "账户资产", "money")]
for asset in ASSETS:
    name = asset.lower()
    POSITION_COLUMNS += [
        (f"weight_{name}", f"{asset} 收盘权重", "percent"), (f"target_{name}", f"{asset} 开盘目标", "percent"),
        (f"shares_{name}", f"{asset} 模型股数", "shares"), (f"cost_basis_{name}", f"{asset} 成本", "money"),
    ]
POSITION_COLUMNS += [("contribution", "当日投入", "money"), ("total_contributions", "累计投入", "money")]
CHANGE_COLUMNS = [
    ("trade_date", "日期", "date"), ("daily_return", "策略日收益", "signed"),
    ("daily_profit", "净盈亏", "money"), ("drawdown", "净值回撤", "percent"),
    ("qqq_drawdown", "QQQ 距 252 日高点", "percent"), ("active_volatility", "月度波动率", "percent"),
    *[(f"{asset.lower()}_daily_change", f"{asset} 日涨跌", "signed") for asset in SYMBOLS],
    ("transaction_cost", "交易成本", "money"), ("qqq_benchmark_daily_return", "QQQ 基准日收益", "signed"),
]
RISK_COLUMNS = [
    ("start_date", "开始日", "date"), ("end_date", "结束日", "date"), ("annualized_return", "策略年化", "signed"),
    ("max_drawdown", "策略最大回撤", "percent"), ("qqq_annualized_return", "QQQ 年化", "signed"),
    ("qqq_max_drawdown", "QQQ 最大回撤", "percent"), ("final_value", "策略期末资产", "money"),
]


def risk_reports(prepared, live_start_date):
    end = prepared.index[-1]
    start = max(prepared.index[0], pd.Timestamp(BACKTEST_START))
    requested = max(start, pd.Timestamp(live_start_date or f"{end.year}-01-01"))
    current, _ = backtest_allocation(prepared, requested, ledger=False)
    current = performance(current, cash_weighted=True)

    def window(left, right, monthly=CAPITAL):
        daily, _ = backtest_allocation(prepared, left, right, monthly=monthly, ledger=False)
        return performance(daily)

    phase = []
    for left, right in ((start, "2018-12-31"), ("2019-01-01", "2022-12-31"), ("2023-01-01", end)):
        left, right = max(pd.Timestamp(left), start), min(pd.Timestamp(right), end)
        if not prepared.loc[left:right].empty:
            phase.append(window(left, right))
    yearly = [window(max(start, pd.Timestamp(year=year, month=1, day=1)), end) for year in range(start.year, end.year + 1)]
    roll, summaries = {}, []
    for mode, monthly in (("lump_sum", 0.), ("dca", CAPITAL)):
        records = []
        for years in (1, 3, 5):
            period = []
            for left in pd.date_range(start, end, freq="QS"):
                right = left + pd.DateOffset(years=years)
                if right > end:
                    break
                period.append({"horizon_years": years, **window(left, right, monthly)})
            if not period:
                continue
            records.extend(period)
            cohort = pd.DataFrame(period)
            summaries.append({
                "mode": mode, "horizon_years": years, "windows": len(period),
                "median_cagr": float(cohort.annualized_return.median()),
                "worst_cagr": float(cohort.annualized_return.min()),
                "worst_drawdown": float(cohort.max_drawdown.min()),
                "joint_target_count": int((cohort.annualized_return.ge(.30) & cohort.max_drawdown.ge(-.40)).sum()),
            })
        roll[mode] = pd.DataFrame(records, columns=["horizon_years", *yearly[0]])
    return current, pd.DataFrame(phase), pd.DataFrame(yearly), roll, summaries


def daily_comparison_rows(legacy, daily):
    alternative, _ = backtest_allocation(legacy, daily.trade_date.iloc[0], daily.trade_date.iloc[-1], ledger=False)
    dates = daily.trade_date.dt.strftime("%Y-%m-%d")
    series = [dates]
    for metric in ("nav", "drawdown", "daily_return"):
        series.extend([daily[metric], alternative[metric], daily[f"qqq_benchmark_{metric}"]])
    observations = pd.concat(series, axis=1).round(8)
    return list(observations.itertuples(index=False, name=None))


def order_asset_fields(asset, prices):
    key = asset[0].lower()
    price = prices.get(asset, "")
    options = "".join(
        f'<option value="{n}"{" selected" if n == 3 else ""}>'
        + (f'碎股 · {n} 位小数' if n else '仅整股') + '</option>'
        for n in range(7)
    )
    return f'''<fieldset class="order-asset"><legend class="{asset.lower()}">{asset}</legend>
    <label>持有股数<input type="number" name="{key}Shares" min="0" step="any" required placeholder="空仓填 0" inputmode="decimal"></label>
    <label>每股报价（美元）<input type="number" name="{key}Price" value="{price}" min="0.000001" step="any" required placeholder="填券商报价" inputmode="decimal"></label>
    <label>下单精度<select name="{key}Digits">{options}</select></label>
    </fieldset>'''


def dashboard_html(summary, trade_display, comparison_rows):
    s = summary
    money = lambda value: f"{value / 10_000:,.2f} 万"
    annualized = fmt(s["annualized_return"], "percent")
    drawdown = fmt(s["max_drawdown"], "percent")
    change = s["latest_daily_return"]
    change_color = "gain" if change >= 0 else "loss"
    date = s["end_date"]
    targets = s["target_weights"]
    bar = "".join(f'<span class="{asset.lower()}" style="width:{weight:.6%}"></span>' for asset, weight in targets.items())
    weights = "".join(
        f'<tr><td class="{asset.lower()}"><strong>{asset}</strong></td><td>{s["current_weights"][asset]:.2%}</td>'
        f'<td><strong>{targets[asset]:.2%}</strong></td><td>{fmt(s["latest_changes"][asset], "signed")}</td></tr>'
        for asset in ASSETS
    )
    kpis = "".join(
        f'<article class="card"><span class="label">{label}</span><strong class="number {color}">{value}</strong><div class="sub">{note}</div></article>'
        for label, value, color, note in (
            ("时间加权年化", annualized, "gain", f'QQQ 定投 {fmt(s["qqq_annualized_return"], "percent")}'),
            ("最大净值回撤", drawdown, "loss", f'当前 {s["latest_drawdown"]:.2%}'),
            ("期末模拟资产", money(s["final_value"]), "", f'累计投入 {money(s["total_contributions"])}'),
            ("最新一日收益", fmt(change, "signed"), change_color, f'剔除投入的盈亏 {fmt(s["latest_daily_profit"], "money")}'),
        )
    )
    opening = pd.Timestamp(s["next_open_beijing"])
    cal = session_calendar()
    expiry = cal.session_close(cal.next_session(date)).isoformat()
    risk = "防守锁定" if s["risk_locked"] else "正常配置"
    pct = round(targets["TQQQ"] * 100)
    if s["event"] == "monthly":
        plan = "1 号入金一次，到账后按全仓目标先卖后买。即使比例不变，也要计入新钱。"
    elif s["event"] == "exit":
        plan = "卖出本策略全部 TQQQ，成交后用可用余额买入 BIL。月中不再买回。"
    elif pct == 0:
        plan = "已全部持有 BIL 就不动。首次切换或漏单仍有 TQQQ 时，卖出该部分，再买入 BIL。"
    else:
        plan = "不因价格浮动而调仓。首次跟踪可等下次月初定投。"
    quotes = summary.get("reference_prices", {})
    asset_fields = "".join(order_asset_fields(asset, quotes) for asset in ASSETS)
    finish_exit = ""
    if s["event"] == "hold" and pct == 0:
        finish_exit = '<label class="finish"><input type="checkbox" name="finishExit"> 已卖完 TQQQ，按可用余额补买 BIL</label>'
    comparison = json.dumps(comparison_rows, separators=(",", ":"), allow_nan=False)
    body = f'''
<section class="hero"><div><h1>TQQQ / BIL 月投</h1><p class="sub">每月 1 号入金，首个美股交易日配置。月中仅在触发风险线时退出。</p></div>
<div class="timestamp">最新共同收盘<strong>{date}</strong></div></section>
<section class="grid metrics" aria-label="回测指标">{kpis}</section>
<section class="grid decision" aria-label="下次开盘目标和信号依据">
 <article class="card"><h2>北京时间 {opening:%Y-%m-%d %H:%M} 开盘</h2><p class="target">{s['next_action']}</p>
 <p class="sub">{plan}</p>
 <div class="allocation" aria-hidden="true">{bar}</div>
 <div class="table-wrap"><table><thead><tr><th>ETF</th><th>模拟收盘</th><th>策略目标</th><th>日涨跌</th></tr></thead><tbody>{weights}</tbody></table></div></article>
 <article class="card"><h2>信号依据</h2><div class="signal-grid">
 <div><span class="label">风险状态</span><strong>{risk}</strong></div>
 <div><span class="label">QQQ 距 252 日收盘高点</span><strong>{fmt(s['qqq_drawdown'],'percent')}</strong></div>
 <div><span class="label">退出条件 · 每日收盘</span><strong>跌幅 ≥ 15%</strong></div>
 <div><span class="label">解除条件 · 仅月末</span><strong>跌幅 &lt; {RESUME_DRAWDOWN:.0%}</strong></div>
 <div><span class="label">TQQQ 近 20 日年化波动率</span><strong>{fmt(s['active_volatility'],'percent')}</strong></div>
 <div><span class="label">月末采样日</span><strong>{s['volatility_sample_date']}</strong></div>
 </div><p class="note">信号采用后复权收盘价。收盘持仓是模拟值，实际下单以券商市值为准。</p></article>
</section>
<section class="section card orders" id="orders-{date}" data-orders data-event="{s['event']}" data-percent="{pct}" data-expiry="{expiry}">
 <div class="section-head"><h2>计算买卖股数</h2><span class="sub">信号日 {date} · TQQQ {pct}% / BIL {100-pct}%</span></div>
 <p class="sub">{plan}</p>
 <p class="note">默认使用 {date} 未复权收盘价估算。请按券商最新报价修改，缺价时手填。碎股默认 3 位仅供试算，请按两只 ETF 下单页分别选择精度。</p>
 <div class="order-assets">{asset_fields}</div>
 <div class="order-fields">
 <label>可用现金（美元，已含到账入金）<input type="number" name="cash" min="0" step="0.01" required placeholder="只计一次" inputmode="decimal"></label>
 <label>预留费用与价差（美元）<input type="number" name="reserve" min="0" step="0.01" value="0" required inputmode="decimal"></label>
 <button type="button" class="button" disabled>计算买卖股数</button>
 </div>
 {finish_exit}
 <output role="status" aria-live="polite"></output>
 <p class="note">卖出成交后再按可用余额核对买入股数。普通买卖差额不足 1 美元会跳过，清仓尾数以券商为准。计算仅在本页进行，不上传持仓、不下单。</p>
</section>
<script src="assets/orders.js?v=2" defer></script>
<section class="section" id="performance"><div class="section-head"><div><h2>逐日收益与回撤对比</h2>
<p class="sub">{s['start_date']} 至 {date} · {len(comparison_rows):,} 个交易日 · 同日同额定投 QQQ</p></div>
<a class="button" href="interactive_market_chart.html" target="_blank" rel="noopener">账户资产与持仓</a></div>
<div class="card daily-comparison" data-daily-comparison>
 <div class="daily-comparison-controls" role="group" aria-label="显示区间">
  <button class="button" type="button" data-months="1" aria-pressed="false">近 1 月</button>
  <button class="button" type="button" data-months="3" aria-pressed="true">近 3 月</button>
  <button class="button" type="button" data-months="12" aria-pressed="false">近 1 年</button>
  <button class="button" type="button" data-months="all" aria-pressed="false">全期</button>
 </div>
 <div class="daily-comparison-plot" data-chart role="region" aria-label="现行策略、旧版 50/50 和定投 QQQ 的累计净值与每日回撤"></div>
 <p class="note" data-chart-status role="status">正在加载逐日曲线…</p>
 <div class="daily-comparison-day">
  <label>交易日 <input type="date" data-day min="{s['start_date']}" max="{date}" value="{date}"></label>
  <button class="button" type="button" data-step="-1">前一交易日</button>
  <button class="button" type="button" data-step="1" disabled>后一交易日</button>
 </div>
 <div class="daily-comparison-values" data-readout aria-live="polite"></div>
 <p class="note">净值以 1 为起点，开盘入金前后分段计算收益。旧版为趋势仓与波动仓各半的配置。</p>
 <script type="application/json" data-observations>{comparison}</script>
</div></section>
<script src="assets/plotly.min.js" defer></script><script src="assets/daily-comparison.js" defer></script>
<section class="section"><div class="section-head"><h2>执行规则</h2><a class="button" href="start-date-risk.html">查看不同时期</a></div>
<div class="grid rules">
 <article class="card"><h3>月末确定仓位</h3><p class="sub">{VOL_TARGET:.0%} 除以 TQQQ 近 20 个交易日年化波动率，四舍五入到 10 个百分点，最高 90%。其余买入 BIL。</p></article>
 <article class="card"><h3>月初定投</h3><p class="sub">月末收盘后定目标。下月首个交易日开盘，把新资金和旧仓一起调整。遇休市顺延。</p></article>
 <article class="card"><h3>月中风险退出</h3><p class="sub">QQQ 较近 252 日最高收盘下跌至少 15%，次日开盘转为全仓 BIL。只有月末跌幅不足 {RESUME_DRAWDOWN:.0%} 时才解除防守。</p></article>
</div></section>
<section class="section"><div class="section-head"><h2>最近模拟成交</h2><a class="button" href="reports/trades.html">完整交易记录</a></div>
<div class="card">{table(trade_display.tail(8).iloc[::-1], TRADE_COLUMNS[:8])}</div>
<div class="downloads"><a class="button" href="reports/positions.html">每日持仓</a><a class="button" href="reports/changes.html">每日收益</a>
<a class="button" href="reports/daily_full.csv" download>完整账本 CSV</a><a class="button" href="reports/summary.json">摘要 JSON</a></div></section>'''
    return page("TQQQ / BIL 月投", body)


def risk_html(current, phase, yearly, roll, summaries):
    summary_frame = pd.DataFrame(summaries, columns=["mode", "horizon_years", "windows", "median_cagr", "worst_cagr", "worst_drawdown", "joint_target_count"])
    summary_frame["mode"] = summary_frame["mode"].map({"lump_sum": "一次性投入", "dca": "每月定投"})
    summary_columns = [("mode", "投入方式", "text"), ("horizon_years", "持有年数", "text"), ("windows", "窗口数", "text"),
                       ("median_cagr", "年化中位数", "signed"), ("worst_cagr", "最差年化", "signed"),
                       ("worst_drawdown", "最深回撤", "percent"), ("joint_target_count", "双目标达标数", "text")]
    worst = roll["dca"].loc[roll["dca"].horizon_years.eq(3)].sort_values("annualized_return").head(10)
    body = f'''
<section class="hero"><div><h1>不同时期与起点风险</h1><p class="sub">每个起点用相同起始资金重新模拟。三个独立历史时段与按季滚动窗口使用真实 ETF 行情。</p></div></section>
<section class="card"><h2>当前起点</h2><p class="sub">{current['start_date']} 至 {current['end_date']} · 时间加权年化 {fmt(current['annualized_return'],'percent')}
 · 最大回撤 {fmt(current['max_drawdown'],'percent')} · 资金加权年化 {fmt(current['money_weighted_return'],'percent')}</p></section>
<section class="section"><h2>独立历史时段</h2><div class="card">{table(phase, RISK_COLUMNS)}</div></section>
<section class="section"><h2>1 / 3 / 5 年滚动样本</h2><p class="note">达到年化 30% 且回撤幅度不超过 40% 时记一次双目标达标。滚动窗口相互重叠。</p>
<div class="card">{table(summary_frame, summary_columns)}</div>
<div class="downloads"><a class="button" href="reports/rolling_start_dca.csv" download>定投样本 CSV</a><a class="button" href="reports/rolling_start_lump_sum.csv" download>一次性投入样本 CSV</a></div></section>
<section class="section"><h2>三年定投最弱起点</h2><div class="card">{table(worst, RISK_COLUMNS)}</div></section>
<section class="section"><div class="section-head"><h2>逐年起投至同一终点</h2><a class="button" href="reports/start_date_sensitivity.csv" download>下载 CSV</a></div>
<div class="card">{table(yearly, RISK_COLUMNS)}</div></section>'''
    return page("起点风险", body)


def build_dashboard(data_dir=STRATEGY_DATA_DIR, live_start_date=None, *, public_dir=PUBLIC_DIR, report_dir=REPORT_DIR, fetch_quotes=False):
    frames = load_strategy_market_data(data_dir)
    prepared = prepare_allocation(frames)
    daily, trades = backtest_allocation(prepared)
    summary = daily_summary(daily, trades)
    if fetch_quotes:
        summary["reference_prices"] = reference_closes(summary["end_date"])
    current, phase, yearly, roll, risk_summary = risk_reports(prepared, live_start_date)

    public_reports = public_dir / "reports"
    public_reports.mkdir(parents=True, exist_ok=True)
    report_dir.mkdir(parents=True, exist_ok=True)
    (public_dir / "assets").mkdir(exist_ok=True)
    shutil.copyfile(Path(__file__).with_name("orders.js"), public_dir / "assets/orders.js")
    shutil.copyfile(SOURCE_CSS, public_dir / "assets/dashboard.css")
    shutil.copyfile(SOURCE_COMPARISON_JS, public_dir / "assets/daily-comparison.js")
    (public_dir / "assets/plotly.min.js").write_text(get_plotlyjs(), encoding="utf-8")
    (public_dir / ".nojekyll").touch()

    positions = daily[[column for column, _, _ in POSITION_COLUMNS]]
    changes = daily[[column for column, _, _ in CHANGE_COLUMNS]]
    for name, frame in {
        "daily_full.csv": daily, "trade_details.csv": trades, "daily_positions.csv": positions,
        "daily_changes.csv": changes, "phase_results.csv": phase, "start_date_sensitivity.csv": yearly,
        "rolling_start_dca.csv": roll["dca"], "rolling_start_lump_sum.csv": roll["lump_sum"],
    }.items():
        frame.to_csv(report_dir / name, index=False, encoding="utf-8-sig")
        shutil.copyfile(report_dir / name, public_reports / name)
    for name, data in (("summary.json", summary), ("rolling_start_summary.json", risk_summary)):
        payload = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
        (report_dir / name).write_text(payload, encoding="utf-8")
        (public_reports / name).write_text(payload, encoding="utf-8")
    display = trades.assign(side=trades.side.map({"buy": "买入", "sell": "卖出"}), reason=trades.reason.map(ACTION_LABELS))
    for name, title, frame, columns, csv in (
        ("trades", "全部交易明细", display, TRADE_COLUMNS, "trade_details.csv"),
        ("positions", "每日持仓明细", positions, POSITION_COLUMNS, "daily_positions.csv"),
        ("changes", "每日收益与行情", changes, CHANGE_COLUMNS, "daily_changes.csv"),
    ):
        body = f'''<div class="section-head"><div><h1>{title}</h1><p class="sub">共 {len(frame):,} 条，按日期倒序</p></div>
<a class="button" href="{csv}" download>下载 CSV</a></div><div class="card">{table(frame.iloc[::-1], columns, scroll=True)}</div>'''
        (public_reports / f"{name}.html").write_text(page(title, body, root="../"), encoding="utf-8")
    build_interactive_market_chart(daily, public_dir / "interactive_market_chart.html")
    (public_dir / "start-date-risk.html").write_text(risk_html(current, phase, yearly, roll, risk_summary), encoding="utf-8")
    index = public_dir / "index.html"
    index.write_text(dashboard_html(summary, display, daily_comparison_rows(prepare_legacy_allocation(frames), daily)), encoding="utf-8")
    return index, summary


def serve(port, directory=PUBLIC_DIR):
    handler = partial(SimpleHTTPRequestHandler, directory=str(directory))
    with ThreadingHTTPServer(("127.0.0.1", port), handler) as server:
        print(f"本地策略看板：http://127.0.0.1:{port}")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


def main():
    parser = argparse.ArgumentParser(description="TQQQ / BIL 月投 组合模拟看板")
    parser.add_argument("--data-dir", type=Path, default=STRATEGY_DATA_DIR)
    parser.add_argument("--refresh", action="store_true", help="先更新 QQQ、TQQQ 和 BIL 的复权行情")
    parser.add_argument("--live-start-date", help="起点风险页的自定义起点（YYYY-MM-DD）")
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    if args.refresh:
        refresh_strategy_market_data(args.data_dir)
    output, summary = build_dashboard(args.data_dir, args.live_start_date, fetch_quotes=args.refresh)
    print(f"页面已生成：{output.resolve()} · {summary['end_date']} · 最新目标 {summary['target_weights']}")
    if args.serve:
        serve(args.port)


if __name__ == "__main__":
    main()
