"""Render the next exchange session’s instructions from the published strategy."""

import argparse
import json
import math
import os
import smtplib
import ssl
from datetime import date
from email.message import EmailMessage
from pathlib import Path

import pandas as pd

from allocation_strategy import (
    ASSETS, EXIT_DRAWDOWN, RESUME_DRAWDOWN, STRATEGY_ID, SWITCH_VOL_WINDOW, VOL_LIMIT,
    action_label, order_lines, switch_conditions,
)
from market_calendar import latest_closed_session, next_open_beijing, session_calendar

SUBJECT_PREFIX = "[QuantLab 全仓]"
DASHBOARD = "https://cjkzbl.github.io/QuantLab/"


def skip_non_session(at=None):
    now = pd.Timestamp.now(tz="UTC") if at is None else pd.Timestamp(at)
    today = now.tz_convert("America/New_York").date()
    return os.getenv("GITHUB_EVENT_NAME") == "schedule" and not session_calendar().is_session(today)


def required_env(name):
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"缺少环境变量或 GitHub Secret：{name}")
    return value


def load_summary(report_dir):
    try:
        data = json.loads((report_dir / "summary.json").read_text(encoding="utf-8"))
        event = data["event"]
        if data["strategy_id"] != STRATEGY_ID:
            return None
        day = date.fromisoformat(data["end_date"])
        opening = next_open_beijing(day.isoformat())
        if day.isoformat() != data["end_date"] or data["next_open_beijing"] != opening.isoformat():
            return None
        if not session_calendar().is_session(day) or data["volatility_sample_date"] != data["end_date"]:
            return None
        for name in ("target_weights", "current_weights"):
            weights = data[name]
            if not isinstance(weights, dict) or set(weights) != set(ASSETS):
                return None
            if any(type(w) not in (float, int) or w not in (0, 1) for w in weights.values()):
                return None
            if sum(weights.values()) != 1:
                return None
        close, peak = data["qqq_close"], data["qqq_peak"]
        vol, drawdown = data["active_volatility"], data["qqq_drawdown"]
        if any(type(v) not in (float, int) or not math.isfinite(v) for v in (close, peak, vol, drawdown)):
            return None
        if not 0 < close <= peak or vol < 0 or not math.isclose(drawdown, close / peak - 1, abs_tol=1e-12, rel_tol=0):
            return None
        month_end = opening.month != day.month
        stop, enter = switch_conditions(close, peak, vol, month_end)
        previous = data["current_weights"]["TQQQ"]
        target = 0 if stop else 1 if enter else previous
        asset = "TQQQ" if target else "BIL"
        changed = target != previous
        expected = "monthly" if month_end else "exit" if changed else "hold"
        if data["target_weights"]["TQQQ"] != target or data["target_asset"] != asset:
            return None
        if data["target_changed"] is not changed or data["risk_locked"] is not (target == 0):
            return None
        if event != expected or data["next_action"] != action_label(expected, asset, changed):
            return None
        return data
    except (OSError, KeyError, TypeError, ValueError, OverflowError):
        return None


def build_message(report_dir, sender, recipients, *, build_result, deploy_result, workflow_url="", require_summary=False,
                  require_current_session=False):
    summary = load_summary(Path(report_dir)) if build_result == "success" else None
    if summary and require_current_session:
        opening = pd.Timestamp(summary["next_open_beijing"])
        if summary["end_date"] != latest_closed_session().date().isoformat() or pd.Timestamp.now(tz="UTC") >= opening:
            summary = None
    if require_summary and summary is None:
        raise RuntimeError("缺少有效的全仓信号")
    message = EmailMessage()
    message["From"] = sender
    message["To"] = ", ".join(recipients)
    if summary:
        signal_date = summary["end_date"]
        opening = pd.Timestamp(summary["next_open_beijing"])
        action = summary["next_action"]
        message["Subject"] = f"{SUBJECT_PREFIX} {action} · {opening:%m-%d %H:%M} 北京时间"
        lines = [f"北京时间 {opening:%Y-%m-%d %H:%M} 开盘 · {action}", "", *order_lines(summary), ""]
        if deploy_result == "success":
            lines.append(f"计算买入股数  {DASHBOARD}#orders-{signal_date}")
        lines.extend([
            "按券商实际可用现金和最新报价算股数，预留费用。只处理本策略资金，已执行请勿重复。",
            "",
            f"美东 {signal_date} 收盘 · QQQ 较 252 日高点回落 {-summary['qqq_drawdown']:.2%}，"
            f"TQQQ 近 {SWITCH_VOL_WINDOW} 日年化波动率 {summary['active_volatility']:.2%}。",
            f"每日收盘检查，跌幅 ≥ {EXIT_DRAWDOWN:.0%} 或波动率 ≥ {VOL_LIMIT:.0%} 时转 BIL。",
            f"仅月末收盘，跌幅 < {RESUME_DRAWDOWN:.0%} 且波动率 < {VOL_LIMIT:.0%} 时可转回 TQQQ。",
            "仅供核对本次开盘。未连接券商，不自动下单。"
        ])
    else:
        message["Subject"] = f"{SUBJECT_PREFIX} 信号不可用 · 暂停按邮件交易"
        lines = ["未取得有效或仍在执行时段的信号。请勿沿用旧邮件。", f"构建 {build_result} · Pages {deploy_result}"]
        if workflow_url.startswith("https://"):
            lines.extend(["运行记录", workflow_url])
    message.set_content("\n".join(lines))
    return message


def send_email(report_dir, dry_run=False):
    if not dry_run and skip_non_session():
        print("美东休市，跳过重复提醒")
        return None
    username = os.getenv("SMTP_USERNAME", "").strip()
    if not dry_run:
        username = required_env("SMTP_USERNAME")
    sender = os.getenv("EMAIL_FROM", "").strip() or username or "dry-run@example.com"
    recipient_text = os.getenv("EMAIL_TO", "").strip() if dry_run else required_env("EMAIL_TO")
    recipients = [item.strip() for item in (recipient_text or "dry-run@example.com").replace(";", ",").split(",") if item.strip()]
    if not recipients:
        raise RuntimeError("EMAIL_TO 中没有有效的收件地址")
    build_result = os.getenv("BUILD_RESULT", "success" if dry_run else "unknown")
    message = build_message(
        report_dir, sender, recipients,
        build_result=build_result,
        deploy_result=os.getenv("DEPLOY_RESULT", "unknown"),
        workflow_url=os.getenv("WORKFLOW_URL", ""),
        require_summary=dry_run and build_result == "success",
        require_current_session=not dry_run,
    )
    if dry_run:
        print(f"邮件试生成成功 · {message['Subject']}")
        return message

    host = required_env("SMTP_HOST")
    password = required_env("SMTP_PASSWORD")
    port = int(os.getenv("SMTP_PORT", "").strip() or "465")
    context = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=30, context=context) as smtp:
            smtp.login(username, password)
            smtp.send_message(message)
    else:
        with smtplib.SMTP(host, port, timeout=30) as smtp:
            smtp.ehlo()
            smtp.starttls(context=context)
            smtp.ehlo()
            smtp.login(username, password)
            smtp.send_message(message)
    print(f"已发送：{message['Subject']}")
    return message


def main():
    parser = argparse.ArgumentParser(description="发送 QuantLab 全仓操作提醒")
    parser.add_argument("--report-dir", type=Path, default=Path("reports"))
    parser.add_argument("--dry-run", action="store_true", help="只生成邮件，不连接 SMTP")
    args = parser.parse_args()
    send_email(args.report_dir, args.dry_run)


if __name__ == "__main__":
    main()
