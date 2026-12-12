import math
import os
import tempfile
from datetime import date
from pathlib import Path

import pandas as pd
from quantdash import QuantDash


TREASURY_3M_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS3MO"
STRATEGY_DATA_DIR = Path(".market-data")
STRATEGY_CACHE = "adjusted_prices.csv"


def _get_daily_data(symbol, *, adjust="backward", count=10000):
    """默认获取后复权日线，计算器单独请求未复权收盘价。"""
    api_key = os.getenv("QUANTDASH_API_KEY")
    if not api_key:
        api_key_path = Path("api.txt")
        if not api_key_path.exists():
            raise RuntimeError("缺少 QUANTDASH_API_KEY 环境变量或 api.txt")
        api_key = api_key_path.read_text(encoding="utf-8").strip()
    if not api_key:
        raise RuntimeError("QuantDash API Key 不能为空")

    qd = QuantDash(api_key=api_key)
    return qd.klines.get(
        symbol,
        period="1d",
        count=count,
        adjust=adjust,
        to_dataframe=True,
    )


def reference_closes(signal_day):
    """Optional USD quotes for order estimates. Never use adjusted or stale prices."""
    from allocation_strategy import ASSETS

    quotes = {}
    for symbol in ASSETS:
        try:
            bars = _get_daily_data(f"{symbol}.US", adjust="none", count=5)
            exact = bars.loc[pd.to_datetime(bars.trade_date).dt.normalize().eq(pd.Timestamp(signal_day)), "close"]
            price = float(exact.item())
            if not math.isfinite(price) or price <= 0:
                raise ValueError("无效价格")
            quotes[symbol] = price
        except Exception:
            # A quote failure must not suppress the risk email. No API details in logs.
            print(f"{symbol} 缺少当日未复权收盘价，计算器将提示填写券商报价")
    return quotes


def get_qqq_data():
    """获取 QQQ 从上市至今的后复权日线行情。"""
    return _get_daily_data("QQQ.US")


def get_tqqq_data():
    """获取 TQQQ 从上市至今的后复权日线行情。"""
    return _get_daily_data("TQQQ.US")


def get_bil_data():
    """获取 BIL 从上市至今的后复权日线行情。"""
    return _get_daily_data("BIL.US")


def get_treasury_3m_data():
    """获取 FRED 三个月期美国国债每日年化收益率。"""
    frame = pd.read_csv(TREASURY_3M_URL)
    frame = frame.rename(
        columns={
            "observation_date": "trade_date",
            "DATE": "trade_date",
            "DGS3MO": "yield_percent",
        }
    )
    frame["trade_date"] = pd.to_datetime(frame["trade_date"], errors="coerce")
    frame["yield_percent"] = pd.to_numeric(frame["yield_percent"], errors="coerce")
    return frame.dropna().sort_values("trade_date").drop_duplicates("trade_date")


def validate_treasury_data(frame, required_start="1999-03-10"):
    """确认国债收益率足以覆盖 QQQ 历史且数值合理。"""
    if frame.empty or not {"trade_date", "yield_percent"}.issubset(frame.columns):
        raise ValueError("三个月期国债收益率数据为空或缺少必要列")
    dates = pd.to_datetime(frame["trade_date"], errors="coerce")
    values = pd.to_numeric(frame["yield_percent"], errors="coerce")
    if dates.isna().any() or values.isna().any():
        raise ValueError("三个月期国债收益率包含无效数据")
    if dates.duplicated().any() or not dates.is_monotonic_increasing:
        raise ValueError("三个月期国债收益率日期重复或未升序排列")
    if dates.iloc[0] > pd.Timestamp(required_start):
        raise ValueError("三个月期国债收益率无法覆盖 1999 年起的历史")
    if not values.between(0, 30).all():
        raise ValueError("三个月期国债收益率超出合理范围")
    return {
        "treasury_rows": int(len(frame)),
        "treasury_start_date": dates.iloc[0].strftime("%Y-%m-%d"),
        "treasury_latest_date": dates.iloc[-1].strftime("%Y-%m-%d"),
    }


def save_data(df, filename):
    """把行情 DataFrame 保存为 UTF-8 CSV 文件。"""
    path = Path(filename)
    df.to_csv(path, index=False, encoding="utf-8-sig")
    return path


def load_data(filename):
    """从 CSV 文件读取行情 DataFrame。"""
    return pd.read_csv(filename, encoding="utf-8-sig")


def validate_market_data(qqq_df, tqqq_df, bil_df=None, max_age_days=7, today=None):
    """确认行情完整、最新日期一致，并且没有过期。"""
    frames = {"QQQ": qqq_df, "TQQQ": tqqq_df}
    if bil_df is not None:
        frames["BIL"] = bil_df
    details = {}

    for symbol, frame in frames.items():
        if frame.empty:
            raise ValueError(f"{symbol} 行情为空")
        if "trade_date" not in frame.columns:
            raise ValueError(f"{symbol} 行情缺少 trade_date 列")

        dates = pd.to_datetime(frame["trade_date"], errors="coerce").dt.normalize()
        if dates.isna().any():
            raise ValueError(f"{symbol} 行情包含无法解析的交易日期")
        if dates.duplicated().any():
            raise ValueError(f"{symbol} 行情包含重复交易日期")
        if not dates.is_monotonic_increasing:
            raise ValueError(f"{symbol} 行情没有按交易日期升序排列")

        details[symbol] = {
            "rows": int(len(frame)),
            "start_date": dates.iloc[0],
            "latest_date": dates.iloc[-1],
        }

    qqq_latest = details["QQQ"]["latest_date"]
    latest_dates = {symbol: item["latest_date"] for symbol, item in details.items()}
    if len(set(latest_dates.values())) != 1:
        detail_text = "，".join(
            f"{symbol}={latest:%Y-%m-%d}" for symbol, latest in latest_dates.items()
        )
        raise ValueError(
            f"QQQ、TQQQ 与 BIL 最新交易日不一致：{detail_text}"
        )

    reference_date = pd.Timestamp(today or date.today()).normalize()
    age_days = int((reference_date - qqq_latest).days)
    if age_days < 0:
        raise ValueError("行情最新交易日晚于当前日期")
    if max_age_days is not None and age_days > max_age_days:
        raise ValueError(
            f"行情已经过期：最新交易日 {qqq_latest:%Y-%m-%d}，"
            f"距离当前日期 {age_days} 天，允许最多 {max_age_days} 天"
        )

    result = {
        "latest_date": qqq_latest.strftime("%Y-%m-%d"),
        "age_days": age_days,
        "qqq_rows": details["QQQ"]["rows"],
        "tqqq_rows": details["TQQQ"]["rows"],
    }
    if "BIL" in details:
        result["bil_rows"] = details["BIL"]["rows"]
    return result


def save_market_data_pair(
    qqq_df,
    tqqq_df,
    qqq_filename="qqq_daily.csv",
    tqqq_filename="tqqq_daily.csv",
    max_age_days=7,
    today=None,
):
    """校验后写入临时文件，再替换两份正式 CSV，并重新读取确认。"""
    expected = validate_market_data(
        qqq_df,
        tqqq_df,
        max_age_days=max_age_days,
        today=today,
    )
    qqq_path = Path(qqq_filename)
    tqqq_path = Path(tqqq_filename)
    qqq_temp = qqq_path.with_name(f".{qqq_path.name}.tmp")
    tqqq_temp = tqqq_path.with_name(f".{tqqq_path.name}.tmp")

    try:
        save_data(qqq_df, qqq_temp)
        save_data(tqqq_df, tqqq_temp)
        saved = validate_market_data(
            load_data(qqq_temp),
            load_data(tqqq_temp),
            max_age_days=max_age_days,
            today=today,
        )
        if saved != expected:
            raise RuntimeError("CSV 写入后校验结果与下载数据不一致")
        qqq_temp.replace(qqq_path)
        tqqq_temp.replace(tqqq_path)
    finally:
        qqq_temp.unlink(missing_ok=True)
        tqqq_temp.unlink(missing_ok=True)

    return validate_market_data(
        load_data(qqq_path),
        load_data(tqqq_path),
        max_age_days=max_age_days,
        today=today,
    )


def refresh_and_save_market_data(max_age_days=7):
    """同时下载三只 ETF 与国债收益率，验证后持久化到正式 CSV。"""
    qqq = get_qqq_data()
    tqqq = get_tqqq_data()
    bil = get_bil_data()
    treasury = get_treasury_3m_data()
    expected = validate_market_data(
        qqq, tqqq, bil, max_age_days=max_age_days
    )
    paths = {
        "QQQ": Path("qqq_daily.csv"),
        "TQQQ": Path("tqqq_daily.csv"),
        "BIL": Path("bil_daily.csv"),
        "TREASURY": Path("treasury_3m_daily.csv"),
    }
    frames = {"QQQ": qqq, "TQQQ": tqqq, "BIL": bil, "TREASURY": treasury}
    treasury_expected = validate_treasury_data(treasury)
    temp_paths = {
        symbol: path.with_name(f".{path.name}.tmp") for symbol, path in paths.items()
    }
    try:
        for symbol, frame in frames.items():
            save_data(frame, temp_paths[symbol])
        saved = validate_market_data(
            load_data(temp_paths["QQQ"]),
            load_data(temp_paths["TQQQ"]),
            load_data(temp_paths["BIL"]),
            max_age_days=max_age_days,
        )
        if saved != expected:
            raise RuntimeError("CSV 写入后校验结果与下载数据不一致")
        if (
            validate_treasury_data(load_data(temp_paths["TREASURY"]))
            != treasury_expected
        ):
            raise RuntimeError("国债收益率 CSV 写入后校验结果不一致")
        for symbol, path in paths.items():
            temp_paths[symbol].replace(path)
    finally:
        for temp_path in temp_paths.values():
            temp_path.unlink(missing_ok=True)
    result = validate_market_data(
        load_data(paths["QQQ"]),
        load_data(paths["TQQQ"]),
        load_data(paths["BIL"]),
        max_age_days=max_age_days,
    )
    result.update(validate_treasury_data(load_data(paths["TREASURY"])))
    return result


def load_strategy_market_data(directory=STRATEGY_DATA_DIR):
    from allocation_strategy import SYMBOLS

    directory = Path(directory)
    cache = directory / STRATEGY_CACHE
    if cache.is_file():
        frame = load_data(cache)
        return {symbol: frame[frame.symbol.eq(symbol)].drop(columns="symbol") for symbol in SYMBOLS}
    files = {symbol: directory / f"{symbol.lower()}_daily.csv" for symbol in SYMBOLS}
    if not all(path.is_file() for path in files.values()):
        raise FileNotFoundError(f"{directory} 缺少完整的 QQQ、TQQQ、BIL 行情，请运行 python local_app.py --refresh")
    return {symbol: load_data(path) for symbol, path in files.items()}


def refresh_strategy_market_data(directory=STRATEGY_DATA_DIR):
    """Fetch and validate the strategy's ETF prices before replacing the private cache."""
    from allocation_strategy import SYMBOLS, validate_prices
    from market_calendar import latest_closed_session

    cutoff = latest_closed_session()
    prices = {}
    for symbol in SYMBOLS:
        frame = _get_daily_data(f"{symbol}.US")
        prices[symbol] = frame.loc[pd.to_datetime(frame.trade_date) <= cutoff]
    normalized = validate_prices(prices)
    if normalized["QQQ"].index[-1] != cutoff:
        raise ValueError(f"尚未收到三只 ETF 在美东 {cutoff:%Y-%m-%d} 的完整收盘行情")
    frames = {symbol: frame.reset_index() for symbol, frame in normalized.items()}
    combined = pd.concat([frame.assign(symbol=symbol) for symbol, frame in frames.items()], ignore_index=True)
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=directory) as folder:
        staged = Path(folder) / STRATEGY_CACHE
        save_data(combined, staged)
        staged.replace(directory / STRATEGY_CACHE)
    print(f"QQQ、TQQQ 和 BIL 后复权行情已校验，最新交易日 {normalized['QQQ'].index[-1]:%Y-%m-%d}")
    return frames


if __name__ == "__main__":
    refresh_strategy_market_data()
