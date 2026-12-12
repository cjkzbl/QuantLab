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

from allocation_strategy import ACTIONS, ASSETS, EXIT_DRAWDOWN, MAX_WEIGHT, STRATEGY_ID, monthly_weight
from market_calendar import latest_closed_session, next_open_beijing, session_calendar

SUBJECT_PREFIX = "[QuantLab 月投]"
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
        if data["strategy_id"] != STRATEGY_ID or data["next_action"] != ACTIONS[event]:
            return None
        day = date.fromisoformat(data["end_date"])
        opening = next_open_beijing(day.isoformat())
        if day.isoformat() != data["end_date"] or data["next_open_beijing"] != opening.isoformat():
            return None
        if (event == "monthly") != (opening.month != day.month):
            return None
        weights = data["target_weights"]
        if not isinstance(weights, dict) or set(weights) != set(ASSETS):
            return None
        if any(type(w) not in (float, int) or not 0 <= w <= 1 for w in weights.values()):
            return None
        if not math.isclose(sum(weights.values()), 1., abs_tol=1e-9, rel_tol=0):
            return None
        w = weights["TQQQ"]
        if w > MAX_WEIGHT or round(w, 1) != w or type(data["risk_locked"]) is not bool:
            return None
        if data["risk_locked"] and w != 0:
            return None
        if event == "exit" and (not data["risk_locked"] or not data["target_changed"]):
            return None
        if event == "hold" and data["target_changed"]:
            return None
        if not -1 < data["qqq_drawdown"] <= 0 or not 0 < data["active_volatility"] < math.inf:
            return None
        if data["qqq_drawdown"] < -EXIT_DRAWDOWN - 1e-10 and not data["risk_locked"]:
            return None
        if not data["risk_locked"] and w != monthly_weight(data["active_volatility"]):
            return None
        return data
    except (OSError, KeyError, TypeError, ValueError, OverflowError):
        return None


def order_lines(summary):
    """No private balances in the report. Explicitly separate new cash from existing assets."""
    event = summary["event"]
    w = round(100 * summary["target_weights"]["TQQQ"])
    if event == "hold":
        if w == 0:
            return ["已全部转入 BIL 就无需操作，不要重复下单。",
                    "旧策略或漏单仍有 TQQQ 时，仅在本策略账户内卖出全部 TQQQ，成交后用可用余额买入 BIL。"]
        return ["今天不入金、不调仓，允许持仓比例随价格浮动。首次跟踪可等下一次月初定投。"]
    if event == "exit":
        return ["1. 卖出全部 TQQQ，只处理本策略的持仓。",
                "2. 成交后用可用资金买入 BIL。已完成就不要重复下单。",
                "本次不追加资金。月中不买回 TQQQ，等月末复核。"]
    lines = ["1. 每月 1 号按计划入金一次。已入金不要重复，未到账先等资金可用。"]
    if w == 0:
        lines += ["2. 若本策略仍有 TQQQ，先全部卖出。",
                  "3. 保留原有 BIL，用新增资金和卖出后的可用余额买入 BIL。"]
    else:
        lines += [f"2. 只看本策略。总额 = TQQQ 市值 + BIL 市值 + 可用现金（已含本月入金，只计一次）。",
                  f"3. TQQQ 应持总额的 {w}%，BIL 应持 {100-w}%。各自用目标金额减现有市值，正数买入，负数卖出。先卖后买。",
                  f"若从空仓开始，每 1,000 美元买 TQQQ {w*10} 美元、BIL {(100-w)*10} 美元。已有持仓请按总额算。"]
    return lines + ["按券商实际可用资金执行，预留费用。不支持碎股时向下取整，余款保留，不借款。"]


def build_message(report_dir, sender, recipients, *, build_result, deploy_result, workflow_url="", require_summary=False,
                  require_current_session=False):
    summary = load_summary(Path(report_dir)) if build_result == "success" else None
    if summary and require_current_session:
        opening = pd.Timestamp(summary["next_open_beijing"])
        if summary["end_date"] != latest_closed_session().date().isoformat() or pd.Timestamp.now(tz="UTC") >= opening:
            summary = None
    if require_summary and summary is None:
        raise RuntimeError("缺少有效的月投目标仓位")
    message = EmailMessage()
    message["From"] = sender
    message["To"] = ", ".join(recipients)
    if summary:
        signal_date = summary["end_date"]
        opening = pd.Timestamp(summary["next_open_beijing"])
        action = summary["next_action"]
        if summary["event"] == "hold" and summary["risk_locked"]:
            action = "已防守无需操作，仍有 TQQQ 请核对"
        w = round(summary["target_weights"]["TQQQ"] * 100)
        allocation = f"TQQQ {w}% / BIL {100-w}%"
        message["Subject"] = f"{SUBJECT_PREFIX} {opening:%m-%d %H:%M} 北京时间 · {action} · {allocation}"
        lines = [f"北京时间 {opening:%Y-%m-%d %H:%M} 开盘 · {action}", f"全仓目标  {allocation}", "",
                 *order_lines(summary), ""]
        if deploy_result == "success":
            lines.append(f"按实际市值计算买卖金额  {DASHBOARD}#orders-{signal_date}")
        lines.append(f"美东 {signal_date} 收盘，QQQ 距近 252 日最高收盘 {summary['qqq_drawdown']:.2%}。")
        if summary["risk_locked"]:
            lines.append("防守中。仅在月末跌幅收窄至不足 10% 时解除，次月首个交易日再配置。")
        else:
            lines.append(f"月末采样的 TQQQ 年化波动率为 {summary['active_volatility']:.1%}。QQQ 回撤达到 15% 时触发退出。")
        lines.append("未连接券商。仅核对本次开盘，已执行请勿重复。")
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
    parser = argparse.ArgumentParser(description="发送 QuantLab 月投操作提醒")
    parser.add_argument("--report-dir", type=Path, default=Path("reports"))
    parser.add_argument("--dry-run", action="store_true", help="只生成邮件，不连接 SMTP")
    args = parser.parse_args()
    send_email(args.report_dir, args.dry_run)


if __name__ == "__main__":
    main()
