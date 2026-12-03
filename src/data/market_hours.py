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
# so they and suffix-less EU tickers fall back to Euronext Amsterdam.
EXCHANGE_BY_SUFFIX = {
    ".AS": "XAMS", ".PA": "XPAR", ".BR": "XBRU", ".LS": "XLIS", ".MI": "XMIL", ".OL": "XOSL",
    ".DE": "XETR", ".L": "XLON", ".ST": "XSTO", ".SW": "XSWX", ".VI": "XWBO", ".MC": "XMAD",
}
MARKET_EXCHANGE = {"EU": "XAMS", "US": "XNYS"}


@lru_cache(maxsize=None)
def _calendar(exchange: str):
    # Years filled up front: lazy expansion of a new year is not thread-safe (to_thread callers)
    year = datetime.date.today().year
    return holidays.financial_holidays(exchange, years=range(year - 1, year + 3))


def ticker_exchange(ticker: str) -> str:
    t = ticker.upper().strip()
    if not is_eu_ticker(t):
        return "XNYS"
    return next((mic for sfx, mic in EXCHANGE_BY_SUFFIX.items() if t.endswith(sfx)), "XAMS")


def exchange_holiday(exchange: str, day: datetime.date) -> Optional[str]:
    """Holiday name when that exchange is shut all day, else None. `exchange` is a MIC or a market (EU/US)."""
    return _calendar(MARKET_EXCHANGE.get(exchange.upper(), exchange.upper())).get(day)


# Half-day close times for 24 and 31 Dec, in Amsterdam time like the EU session check
_EU_YEAR_END_CLOSE = {mic: datetime.time(14, 5) for mic in ("XAMS", "XPAR", "XBRU", "XLIS")}
_EU_YEAR_END_CLOSE.update(XLON=datetime.time(13, 30), XMAD=datetime.time(14, 0))


def early_close(exchange: str, day: datetime.date) -> Optional[datetime.time]:
    """Early close time on a half day (New York time for XNYS, Amsterdam time for EU), else None."""
    exchange = MARKET_EXCHANGE.get(exchange.upper(), exchange.upper())
    if exchange == "XNYS":
        after_thanksgiving = day.month == 11 and "Thanksgiving" in (_calendar("XNYS").get(day - datetime.timedelta(days=1)) or "")
        if after_thanksgiving or (day.month, day.day) in ((7, 3), (12, 24)):
            return datetime.time(13, 0)
        return None
    if (day.month, day.day) in ((12, 24), (12, 31)):
        return _EU_YEAR_END_CLOSE.get(exchange)
    return None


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
    exchange = ticker_exchange(ticker)
    holiday = exchange_holiday(exchange, local_now.date())
    if holiday:
        return False, f"Market is closed today for a holiday ({holiday}, {current_time_str})."

    # 2. Market-specific hours check
    current_time = local_now.time()
    if is_eu:
        open_time, close_time = _eu_session()
        close_time = early_close(exchange, local_now.date()) or close_time
        if open_time <= current_time <= close_time:
            return True, f"European market is OPEN ({current_time_str})."
        return False, (
            f"European market (AEX/DAX/CAC) is currently CLOSED at {current_time_str}. "
            f"Trading hours are Mon-Fri {open_time.strftime('%H:%M')} - {close_time.strftime('%H:%M')} "
            f"{local_now.tzname()} (Amsterdam time)."
        )

    if US_OPEN_LOCAL <= current_time <= (early_close("XNYS", local_now.date()) or US_CLOSE_LOCAL):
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
    eu_close_today = early_close("EU", eu_now.date()) or eu_close_t
    us_close_today = early_close("US", us_now.date()) or US_CLOSE_LOCAL
    eu_is_open = (eu_now.weekday() < 5) and not eu_holiday and (eu_open_t <= eu_now.time() <= eu_close_today)
    us_is_open = (us_now.weekday() < 5) and not us_holiday and (US_OPEN_LOCAL <= us_now.time() <= us_close_today)

    # Express the US session in the configured (CET) timezone for today's DST state.
    us_open_cet, us_close_cet = us_session_local(now)

    return {
        "current_time_cet": now.strftime("%Y-%m-%d %H:%M:%S CET"),
        "is_weekend": now.weekday() >= 5,
        "eu_market": {
            "status": "OPEN" if eu_is_open else "CLOSED",
            "is_open": eu_is_open,
            "hours": f"{eu_open_t.strftime('%H:%M')} - {eu_close_t.strftime('%H:%M')} CET"
        },
        "us_market": {
            "status": "OPEN" if us_is_open else "CLOSED",
            "is_open": us_is_open,
            "hours": f"{us_open_cet.strftime('%H:%M')} - {us_close_cet.strftime('%H:%M')} CET"
        }
    }
