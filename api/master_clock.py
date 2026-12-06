"""Master Clock: when a channel or an advertisement stops running.

Kept free of model imports so models, mutations and the scheduler can all use it.
"""
from datetime import datetime, time, timedelta, timezone as _utc
from zoneinfo import ZoneInfo


def compute_master_clock_expiry(end_date):
    """expiry_at is 3:00 AM Toronto on the day after end_date (end_date is the last
    full day it runs, so it is inclusive).

    3 AM Toronto == midnight Vancouver, ensuring all Canadian timezones
    have crossed midnight before phase-out. Handles EDT/EST automatically.
    Returns a UTC datetime, or None if end_date is None (it runs until stopped).
    """
    if end_date is None:
        return None
    phase_out_date = end_date + timedelta(days=1)
    toronto_3am = datetime.combine(phase_out_date, time(3, 0, 0), tzinfo=ZoneInfo("America/Toronto"))
    return toronto_3am.astimezone(_utc.utc)
