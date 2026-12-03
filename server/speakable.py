"""Turn written study text into something a TTS engine reads correctly.

This is rule-based on purpose: no model, no network, predictable output. It
handles the things students actually hit -- numbers, years, dates, ranges,
currency, units, simple math, common abbreviations and acronyms -- and leaves
ordinary prose alone.
"""
from __future__ import annotations

import re

_ONES = [
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
    "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen",
    "seventeen", "eighteen", "nineteen",
]
_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
_SCALES = [(10**12, "trillion"), (10**9, "billion"), (10**6, "million"), (1000, "thousand")]

_ABBREVIATIONS = {
    "e.g.": "for example",
    "i.e.": "that is",
    "etc.": "et cetera",
    "vs.": "versus",
    "v.": "versus",
    "cf.": "compare",
    "et al.": "and others",
    "approx.": "approximately",
    "ca.": "approximately",
    "Dr.": "Doctor",
    "Mr.": "Mister",
    "Mrs.": "Missus",
    "Ms.": "Miss",
    "Prof.": "Professor",
    "Fig.": "Figure",
    "Figs.": "Figures",
    "Eq.": "Equation",
    "Eqs.": "Equations",
    "Ch.": "Chapter",
    "Sec.": "Section",
    "Vol.": "Volume",
    "pp.": "pages",
    "p.": "page",
    "ed.": "editor",
    "eds.": "editors",
    "no.": "number",
    "Nos.": "numbers",
    "Jan.": "January",
    "Feb.": "February",
    "Mar.": "March",
    "Apr.": "April",
    "Jun.": "June",
    "Jul.": "July",
    "Aug.": "August",
    "Sep.": "September",
    "Sept.": "September",
    "Oct.": "October",
    "Nov.": "November",
    "Dec.": "December",
    "Mon.": "Monday",
    "Tue.": "Tuesday",
    "Wed.": "Wednesday",
    "Thu.": "Thursday",
    "Fri.": "Friday",
    "Sat.": "Saturday",
    "Sun.": "Sunday",
    "a.m.": "A M",
    "p.m.": "P M",
    "U.S.": "U S",
    "U.K.": "U K",
    "E.U.": "E U",
    "U.N.": "U N",
    "Ph.D.": "P H D",
    "B.Sc.": "B S c",
    "M.Sc.": "M S c",
    "incl.": "including",
    "esp.": "especially",
    "min.": "minimum",
    "max.": "maximum",
    "avg.": "average",
    "std.": "standard",
}

# Say-as-word acronyms. Anything else all-caps gets spelled out.
_WORD_ACRONYMS = {
    "NASA", "NATO", "UNESCO", "UNICEF", "OPEC", "AIDS", "SARS", "COVID", "LASER",
    "RADAR", "SCUBA", "GIF", "JPEG", "PNG", "PDF", "RAM", "ROM", "SQL", "URL",
    "CPU", "GPU", "API", "GUI", "HTML", "HTTP", "HTTPS", "JSON", "XML", "CSV",
    "USB", "SSD", "HDD", "LCD", "LED", "DNA", "RNA", "ATP", "GDP", "CEO", "CFO",
    "CTO", "HR", "PR", "AI", "ML", "NLP", "OCR", "IDE", "OS", "LAN", "WAN",
    "VPN", "DNS", "FTP", "SSH", "TCP", "UDP", "IP", "BIOS", "CMOS", "FIFO",
    "LIFO", "MVC", "CRUD", "REST", "SOAP", "SDK", "ORM", "JWT", "CORS", "DOM",
    "CSS", "JS", "TS", "YAML", "TOML", "INI", "AWS", "GCP", "VM", "I/O",
}

# Acronyms whose letters should be spaced individually.
_SPELL_OUT = re.compile(r"\b[A-Z]{2,5}\b")

_MONTHS = {
    1: "January", 2: "February", 3: "March", 4: "April", 5: "May", 6: "June",
    7: "July", 8: "August", 9: "September", 10: "October", 11: "November", 12: "December",
}

_UNITS = {
    "km": ("kilometer", "kilometers"),
    "m": ("meter", "meters"),
    "cm": ("centimeter", "centimeters"),
    "mm": ("millimeter", "millimeters"),
    "nm": ("nanometer", "nanometers"),
    "kg": ("kilogram", "kilograms"),
    "g": ("gram", "grams"),
    "mg": ("milligram", "milligrams"),
    "lb": ("pound", "pounds"),
    "lbs": ("pounds", "pounds"),
    "oz": ("ounce", "ounces"),
    "ml": ("milliliter", "milliliters"),
    "mL": ("milliliter", "milliliters"),
    "l": ("liter", "liters"),
    "L": ("liter", "liters"),
    "s": ("second", "seconds"),
    "ms": ("millisecond", "milliseconds"),
    "min": ("minute", "minutes"),
    "h": ("hour", "hours"),
    "hr": ("hour", "hours"),
    "hrs": ("hours", "hours"),
    "Hz": ("hertz", "hertz"),
    "kHz": ("kilohertz", "kilohertz"),
    "MHz": ("megahertz", "megahertz"),
    "GHz": ("gigahertz", "gigahertz"),
    "GB": ("gigabyte", "gigabytes"),
    "MB": ("megabyte", "megabytes"),
    "KB": ("kilobyte", "kilobytes"),
    "TB": ("terabyte", "terabytes"),
    "W": ("watt", "watts"),
    "kW": ("kilowatt", "kilowatts"),
    "V": ("volt", "volts"),
    "A": ("ampere", "amperes"),
    "Pa": ("pascal", "pascals"),
    "°C": ("degree Celsius", "degrees Celsius"),
    "°F": ("degree Fahrenheit", "degrees Fahrenheit"),
    "°": ("degree", "degrees"),
    "K": ("kelvin", "kelvin"),
    "mol": ("mole", "moles"),
    "m/s": ("meters per second", "meters per second"),
    "km/h": ("kilometers per hour", "kilometers per hour"),
}

_MATH = [
    (r"\s*\^\s*2\b", " squared"),
    (r"\s*\^\s*3\b", " cubed"),
    (r"\s*\^\s*(\d+)", r" to the power of \1"),
    (r"≤", " less than or equal to "),
    (r"≥", " greater than or equal to "),
    (r"≠", " not equal to "),
    (r"≈", " approximately equal to "),
    (r"∑", " sum of "),
    (r"√", " square root of "),
    (r"∞", " infinity "),
    (r"π", " pi "),
    (r"±", " plus or minus "),
    (r"→", " becomes "),
    (r"⇒", " implies "),
    (r"\s=\s", " equals "),
    (r"\+", " plus "),
    (r"\s*×\s*", " times "),
    (r"\s*÷\s*", " divided by "),
    (r"&", " and "),
    (r"@", " at "),
    (r"#(?=\d)", " number "),
    (r"~(?=\d)", " about "),
]


def _under_thousand(n: int) -> str:
    parts: list[str] = []
    if n >= 100:
        parts.append(f"{_ONES[n // 100]} hundred")
        n %= 100
    if n >= 20:
        tens, ones = divmod(n, 10)
        parts.append(_TENS[tens] + (f"-{_ONES[ones]}" if ones else ""))
    elif n > 0:
        parts.append(_ONES[n])
    return " ".join(parts)


def int_to_words(n: int) -> str:
    if n == 0:
        return "zero"
    if n < 0:
        return "minus " + int_to_words(-n)
    parts: list[str] = []
    for value, name in _SCALES:
        if n >= value:
            count, n = divmod(n, value)
            parts.append(f"{int_to_words(count)} {name}")
    if n:
        parts.append(_under_thousand(n))
    return " ".join(p for p in parts if p)


def _year_words(value: int) -> str:
    if 2000 <= value <= 2009:
        return "two thousand" if value == 2000 else f"two thousand {_ONES[value - 2000]}"
    if 2010 <= value <= 2099:
        return f"twenty {_under_thousand(value - 2000)}"
    if 1100 <= value <= 1999:
        high, low = divmod(value, 100)
        base = f"{_under_thousand(high)} hundred" if low == 0 else f"{_under_thousand(high)} {_under_thousand(low)}"
        return base.replace("zero ", "")
    return int_to_words(value)


def _number_words(raw: str, *, year_hint: bool = False) -> str:
    raw = raw.replace(",", "").replace(" ", "")
    negative = raw.startswith("-")
    raw = raw.lstrip("+-")
    if raw.count(".") == 1:
        whole, frac = raw.split(".")
        whole_words = int_to_words(int(whole or 0))
        frac_words = " ".join(_ONES[int(ch)] for ch in frac if ch.isdigit())
        out = f"{whole_words} point {frac_words}"
    else:
        value = int(raw)
        if year_hint and 1000 <= value <= 2099 and len(raw) == 4:
            out = _year_words(value)
        else:
            out = int_to_words(value)
    return ("minus " + out) if negative else out


def _ordinal_words(value: int) -> str:
    words = int_to_words(value)
    replacements = {
        "one": "first", "two": "second", "three": "third", "five": "fifth",
        "eight": "eighth", "nine": "ninth", "twelve": "twelfth",
    }
    for base, ordinal in replacements.items():
        if words == base:
            return ordinal
    if words.endswith("y"):
        return words[:-1] + "ieth"
    return words + "th"


def _date_repl(match: re.Match) -> str:
    year, month, day = match.group(1), int(match.group(2)), int(match.group(3))
    return f"{_MONTHS.get(month, '')} {_ordinal_words(day)}, {_year_words(int(year))}"


def _us_date_repl(match: re.Match) -> str:
    month, day, year = int(match.group(1)), int(match.group(2)), int(match.group(3))
    if month > 12:
        return match.group(0)
    return f"{_MONTHS.get(month, '')} {_ordinal_words(day)}, {_year_words(year)}"


def _currency_repl(match: re.Match) -> str:
    symbol, whole, cents = match.group(1), match.group(2), match.group(3)
    names = {"$": ("dollar", "cent"), "£": ("pound", "penny"), "€": ("euro", "cent")}
    major, minor = names.get(symbol, ("unit", "cent"))
    amount = int(whole.replace(",", "") or 0)
    words = f"{int_to_words(amount)} {major if amount == 1 else major + 's'}"
    if cents:
        value = int(cents)
        words += f" and {int_to_words(value)} {minor if value == 1 else minor + 's'}"
    return words


def _unit_repl(match: re.Match) -> str:
    number, unit = match.group(1), match.group(2)
    entry = _UNITS.get(unit)
    if not entry:
        return match.group(0)
    singular, plural = entry
    try:
        value = float(number.replace(",", ""))
        word = singular if value == 1 else plural
    except ValueError:
        word = plural
    return f"{_number_words(number)} {word}"


def _acronym_repl(match: re.Match) -> str:
    value = match.group(0)
    if value in _WORD_ACRONYMS or value in {"I/O"}:
        return value.replace("/", " slash ")
    if value in {"OK"}:
        return "okay"
    return " ".join(value)


_TIME = re.compile(r"\b(\d{1,2}):(\d{2})(?::(\d{2}))?\s*([ap])\.?\s?m\.?", re.I)
_BARE_TIME = re.compile(r"\b(\d{1,2}):(\d{2})(?::(\d{2}))?\b")


def _time_words(hour: int, minute: int, second: str | None, meridiem: str | None) -> str:
    hour12 = hour % 12 or 12
    words = f"{_under_thousand(hour12)}"
    if minute == 0 and not second:
        words += " o'clock"
    elif minute < 10:
        words += f" oh {_ONES[minute]}"
    else:
        words += f" {_under_thousand(minute)}"
    if second:
        words += f" and {_under_thousand(int(second))} seconds"
    if meridiem:
        words += f" {meridiem.upper()} M"
    return words


def _time_repl(match: re.Match) -> str:
    return _time_words(int(match.group(1)), int(match.group(2)), match.group(3), match.group(4))


def _bare_time_repl(match: re.Match) -> str:
    return _time_words(int(match.group(1)), int(match.group(2)), match.group(3), None)


def speakable(text: str) -> str:
    if not text:
        return ""
    out = f" {text} "

    # Times first: their "a.m." would otherwise be eaten by the abbreviation
    # pass, and "9:30" would be split into two separate numbers.
    out = _TIME.sub(_time_repl, out)
    out = _BARE_TIME.sub(_bare_time_repl, out)

    # Abbreviations before everything else so their periods are not read as
    # sentence ends, then single initials (A. Smith).
    for abbr in sorted(_ABBREVIATIONS, key=len, reverse=True):
        out = re.sub(rf"(?<!\w){re.escape(abbr)}", f" {_ABBREVIATIONS[abbr]} ", out)
    out = re.sub(r"(?<!\w)([A-Z])\.(?=\s+[A-Z])", r"\1 ", out)

    out = re.sub(r"\b(\d{4})-(\d{2})-(\d{2})\b", _date_repl, out)
    out = re.sub(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", _us_date_repl, out)
    out = re.sub(r"([$£€])\s?(\d[\d,]*)(?:\.(\d{2}))?", _currency_repl, out)

    out = re.sub(r"(\d+(?:\.\d+)?)\s?%", lambda m: f"{_number_words(m.group(1))} percent", out)
    out = re.sub(r"\b(\d{1,3})(?:st|nd|rd|th)\b", lambda m: _ordinal_words(int(m.group(1))), out)

    def _range(match: re.Match) -> str:
        return f"{_number_words(match.group(1))} to {_number_words(match.group(2))}"

    out = re.sub(
        r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)\s*[–—-]\s*(\d[\d,]*(?:\.\d+)?)(?!\w)",
        _range,
        out,
    )

    out = re.sub(
        r"\b(\d{1,2})/(\d{1,2})\b",
        lambda m: (
            {"1/2": "one half", "1/4": "one quarter", "3/4": "three quarters"}.get(
                f"{m.group(1)}/{m.group(2)}",
                f"{int_to_words(int(m.group(1)))} over {int_to_words(int(m.group(2)))}",
            )
        ),
        out,
    )

    # Units run before the number pass: "850 ms" is one idea, and afterwards
    # there are no digits left to anchor on.
    unit_pattern = r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)\s*(" + "|".join(
        re.escape(u) for u in sorted(_UNITS, key=len, reverse=True)
    ) + r")\b"
    out = re.sub(unit_pattern, _unit_repl, out)

    # Superscripts also run while "^2" still holds a digit.
    out = re.sub(r"\s*\^\s*2\b", " squared", out)
    out = re.sub(r"\s*\^\s*3\b", " cubed", out)
    out = re.sub(r"\s*\^\s*(\d+)\b", r" to the power of \1", out)

    out = re.sub(
        r"(?<![\w.])\d{4}(?!\w)", lambda m: _number_words(m.group(0), year_hint=True), out
    )
    out = re.sub(
        r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+\.\d+|\d+)(?!\w)",
        lambda m: _number_words(m.group(0)),
        out,
    )

    for pattern, replacement in _MATH:
        out = re.sub(pattern, replacement, out)

    # A dash is a pause, not a word; keep it out of the tokenizer's way.
    out = re.sub(r"\s+[—–]+\s+", ", ", out)
    out = out.replace("—", ", ").replace("–", "-")

    out = _SPELL_OUT.sub(_acronym_repl, out)
    out = re.sub(r"\s+([,.;:!?])", r"\1", out)
    out = re.sub(r"\s{2,}", " ", out)
    return out.strip()
