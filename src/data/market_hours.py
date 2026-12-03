import datetime
from functools import lru_cache
from zoneinfo import ZoneInfo
from typing import Tuple, Dict, Any, Optional

import holidays
from config.settings import settings
from config.default_universe import EU_STOCKS

# European suffixes commonly used on Yahoo Finance
EU_SUFFIXES = (
    ".AS", ".DE", ".PA", ".BR", ".MC", ".MI", ".L",
    ".ST", ".SW", ".HE", ".VI", ".CO", ".OL", ".LS"
)

def is_eu_ticker(ticker: str) -> bool:
    t = ticker.upper().strip()
    if any(t.endswith(sfx) for sfx in EU_SUFFIXES):
        return True
    eu_tickers = {s["ticker"].upper() for s in EU_STOCKS}
    return t in eu_tickers

# Exchange holiday calendars (python-holidays, ISO MIC codes). Helsinki and Copenhagen have none there,
# so they and suffix-less EU tickers fall back to Euronext Amsterdam. Early-close half days are not modelled.
EXCHANGE_BY_SUFFIX = {
    ".AS": "XAMS", ".PA": "XPAR", ".BR": "XBRU", ".LS": "XLIS", ".MI": "XMIL", ".OL": "XOSL",
    ".DE": "XETR", ".L": "XLON", ".ST": "XSTO", ".SW": "XSWX", ".VI": "XWBO", ".MC": "XMAD",
}
MARKET_EXCHANGE = {"EU": "XAMS", "US": "XNYS"}


@lru_cache(maxsize=None)
def _calendar(exchange: str):
    return holidays.financial_holidays(exchange)


def ticker_exchange(ticker: str) -> str:
    t = ticker.upper().strip()
    if not is_eu_ticker(t):
        return "XNYS"
    return next((mic for sfx, mic in EXCHANGE_BY_SUFFIX.items() if t.endswith(sfx)), "XAMS")


def exchange_holiday(exchange: str, day: datetime.date) -> Optional[str]:
    """Holiday name when that exchange is shut all day, else None. `exchange` is a MIC or a market (EU/US)."""
    return _calendar(MARKET_EXCHANGE.get(exchange.upper(), exchange.upper())).get(day)


# Each exchange is evaluated in its own timezone so DST differences between the
# US and EU (e.g. late March and the last week of October) are handled correctly.
EU_EXCHANGE_TZ = "Europe/Amsterdam"
US_EXCHANGE_TZ = "America/New_York"
US_OPEN_LOCAL = datetime.time(9, 30)
US_CLOSE_LOCAL = datetime.time(16, 0)


def us_session_local(now: datetime.datetime) -> Tuple[datetime.datetime, datetime.datetime]:
    """US session (09:30-16:00 New York) for now's date, expressed in now's timezone."""
    ny = ZoneInfo(US_EXCHANGE_TZ)
    open_dt = datetime.datetime.combine(now.date(), US_OPEN_LOCAL, tzinfo=ny).astimezone(now.tzinfo)
    close_dt = datetime.datetime.combine(now.date(), US_CLOSE_LOCAL, tzinfo=ny).astimezone(now.tzinfo)
    return open_dt, close_dt


def _eu_session() -> Tuple[datetime.time, datetime.time]:
    return (
        datetime.time(settings.EU_OPEN_HOUR, settings.EU_OPEN_MINUTE),
        datetime.time(settings.EU_CLOSE_HOUR, settings.EU_CLOSE_MINUTE),
    )


def check_market_hours(ticker: str, now: datetime.datetime = None) -> Tuple[bool, str]:
    """
    Checks whether the appropriate stock exchange is currently open for the given ticker.
    European markets: Mon-Fri 09:00 - 17:30 Europe/Amsterdam
    US markets: Mon-Fri 09:30 - 16:00 America/New_York (15:30 - 22:00 CET outside DST mismatch weeks)
    Weekends: Closed
    """
    if not getattr(settings, "ENFORCE_MARKET_HOURS", True):
        return True, "Market hours check disabled by configuration."

    tz = ZoneInfo(settings.TIMEZONE)
    if now is None:
        now = datetime.datetime.now(tz)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=tz)
    else:
        now = now.astimezone(tz)

    is_eu = is_eu_ticker(ticker)
    exch_tz = ZoneInfo(EU_EXCHANGE_TZ if is_eu else US_EXCHANGE_TZ)
    local_now = now.astimezone(exch_tz)

    weekday = local_now.weekday()  # Monday is 0, Sunday is 6
    day_name = local_now.strftime("%A")
    current_time_str = now.strftime("%H:%M CET")

    # 1. Weekend Check (in the exchange's own timezone)
    if weekday >= 5:  # Saturday or Sunday
        return False, f"Markets are closed on weekends ({day_name}, {current_time_str}). Next trading session opens Monday."
    holiday = exchange_holiday(ticker_exchange(ticker), local_now.date())
    if holiday:
        return False, f"Market is closed today for a holiday ({holiday}, {current_time_str})."

    # 2. Market-specific hours check
    current_time = local_now.time()
    if is_eu:
        open_time, close_time = _eu_session()
        if open_time <= current_time <= close_time:
            return True, f"European market is OPEN ({current_time_str})."
        return False, (
            f"European market (AEX/DAX/CAC) is currently CLOSED at {current_time_str}. "
            f"Trading hours are Mon-Fri {open_time.strftime('%H:%M')} - {close_time.strftime('%H:%M')} "
            f"{local_now.tzname()} (Amsterdam time)."
        )

    if US_OPEN_LOCAL <= current_time <= US_CLOSE_LOCAL:
        return True, f"US market (NYSE/NASDAQ) is OPEN ({current_time_str})."
    return False, (
        f"US market (NYSE/NASDAQ) is currently CLOSED at {current_time_str} "
        f"({local_now.strftime('%H:%M %Z')}). "
        f"Trading hours are Mon-Fri {US_OPEN_LOCAL.strftime('%H:%M')} - {US_CLOSE_LOCAL.strftime('%H:%M')} "
        f"New York time."
    )

# Trading 212 and Yahoo quote US stocks outside the regular session (pre-market from 04:00, after-hours to 20:00 NY)
US_EXTENDED_OPEN_LOCAL = datetime.time(4, 0)
US_EXTENDED_CLOSE_LOCAL = datetime.time(20, 0)


def quotes_moving(ticker: str, now: datetime.datetime = None) -> bool:
    """True while the ticker's price can move: the regular session, plus pre/after-market for US stocks."""
    if check_market_hours(ticker, now)[0]:
        return True
    if is_eu_ticker(ticker):
        return False
    tz = ZoneInfo(settings.TIMEZONE)
    now = now or datetime.datetime.now(tz)
    ny = (now if now.tzinfo else now.replace(tzinfo=tz)).astimezone(ZoneInfo(US_EXCHANGE_TZ))
    return ny.weekday() < 5 and not exchange_holiday("US", ny.date()) and US_EXTENDED_OPEN_LOCAL <= ny.time() <= US_EXTENDED_CLOSE_LOCAL


def get_market_statuses(now: datetime.datetime = None) -> Dict[str, Any]:
    """Returns the live status of European and US markets."""
    tz = ZoneInfo(settings.TIMEZONE)
    if now is None:
        now = datetime.datetime.now(tz)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=tz)
    else:
        now = now.astimezone(tz)

    eu_now = now.astimezone(ZoneInfo(EU_EXCHANGE_TZ))
    us_now = now.astimezone(ZoneInfo(US_EXCHANGE_TZ))

    eu_open_t, eu_close_t = _eu_session()
    eu_holiday = exchange_holiday("EU", eu_now.date())
    us_holiday = exchange_holiday("US", us_now.date())
    eu_is_open = (eu_now.weekday() < 5) and not eu_holiday and (eu_open_t <= eu_now.time() <= eu_close_t)
    us_is_open = (us_now.weekday() < 5) and not us_holiday and (US_OPEN_LOCAL <= us_now.time() <= US_CLOSE_LOCAL)

    # Express the US session in the configured (CET) timezone for today's DST state.
    us_open_cet, us_close_cet = us_session_local(now)

    return {
        "current_time_cet": now.strftime("%Y-%m-%d %H:%M:%S CET"),
        "is_weekend": now.weekday() >= 5,
        "eu_market": {
            "status": "OPEN" if eu_is_open else "CLOSED",
            "is_open": eu_is_open,
            "holiday": eu_holiday,
            "hours": f"{eu_open_t.strftime('%H:%M')} - {eu_close_t.strftime('%H:%M')} CET"
        },
        "us_market": {
            "status": "OPEN" if us_is_open else "CLOSED",
            "is_open": us_is_open,
            "holiday": us_holiday,
            "hours": f"{us_open_cet.strftime('%H:%M')} - {us_close_cet.strftime('%H:%M')} CET"
        }
    }
