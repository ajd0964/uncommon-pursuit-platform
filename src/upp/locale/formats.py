"""Dates, times, numbers and money in the reader's language (decision 0068), from the
Unicode CLDR data that Babel carries. English keeps the platform's own forms exactly; every
other language takes its own order and words ("9 de diciembre de 2026", "4:30 p.m.")."""

from __future__ import annotations

from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache

from babel import Locale, UnknownLocaleError
from babel.dates import format_skeleton, format_time
from babel.numbers import format_currency, format_decimal, get_currency_precision

from upp.locale.catalog import SOURCE_LANGUAGE, current

# The country the doors format for until a property outside the United States joins.
DEFAULT_REGION = "US"


@lru_cache(maxsize=64)
def babel_locale(lang: str, region: str = DEFAULT_REGION) -> Locale:
    """es -> es_US where CLDR has it, else es. zh-Hans -> zh_Hans."""
    base = lang.replace("-", "_")
    for candidate in (f"{base}_{region}", base):
        try:
            return Locale.parse(candidate)
        except (UnknownLocaleError, ValueError):
            continue
    return Locale.parse("en_US")


def direction(lang: str | None = None) -> str:
    return babel_locale(lang or current.get()).character_order == "right-to-left" and "rtl" or "ltr"


def minor_units(currency: str) -> int:
    return get_currency_precision(currency)


def round_minor(amount, currency: str = "USD") -> Decimal:
    """An amount rounded half up to the currency's ISO 4217 minor units (JPY 0, KWD 3)."""
    q = Decimal(1).scaleb(-minor_units(currency))
    return Decimal(amount).quantize(q, rounding=ROUND_HALF_UP)


def money(value, currency: str = "USD", lang: str | None = None) -> str:
    lang = lang or current.get()
    v = Decimal(value or 0)
    if lang == SOURCE_LANGUAGE and currency == "USD":
        sign = "-" if v < 0 else ""
        return f"{sign}${abs(v):,.2f}"
    return format_currency(round_minor(v, currency), currency, locale=babel_locale(lang))


def number(value, lang: str | None = None) -> str:
    return format_decimal(Decimal(value or 0), locale=babel_locale(lang or current.get()))


_SKELETONS = {"long": "yMMMMd", "short": "MMMd", "weekday": "MMMMEEEEd"}


def day(value: date | datetime | None, fmt: str = "long", lang: str | None = None) -> str:
    if value is None:
        return ""
    lang = lang or current.get()
    if lang == SOURCE_LANGUAGE:
        if fmt == "short":
            return f"{value:%b} {value.day}"
        if fmt == "weekday":
            return f"{value:%A}, {value:%B} {value.day}"
        return f"{value:%B} {value.day}, {value.year}"
    return format_skeleton(_SKELETONS.get(fmt, "yMMMMd"), value, locale=babel_locale(lang))


def time_of_day(value: datetime, lang: str | None = None) -> str:
    lang = lang or current.get()
    if lang == SOURCE_LANGUAGE:
        return f"{value:%I:%M %p}".lstrip("0")
    return format_time(value, "short", locale=babel_locale(lang))


def weekday(value: datetime, lang: str | None = None) -> str:
    lang = lang or current.get()
    if lang == SOURCE_LANGUAGE:
        return f"{value:%A}"
    return format_skeleton("EEEE", value, locale=babel_locale(lang))
