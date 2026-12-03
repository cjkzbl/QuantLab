"""US equity core sessions used to date strategy signals and their execution."""

import pandas as pd
from exchange_calendars import get_calendar


def latest_closed_session(at=None):
    now = pd.Timestamp.now(tz="UTC") if at is None else pd.Timestamp(at)
    calendar = get_calendar("XNYS")
    session = calendar.date_to_session(now.tz_convert("America/New_York").date(), direction="previous")
    if now < calendar.session_close(session):
        session = calendar.previous_session(session)
    return session


def next_open_beijing(signal_date):
    calendar = get_calendar("XNYS")
    return calendar.session_open(calendar.next_session(signal_date)).tz_convert("Asia/Shanghai")
