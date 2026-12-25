"""View formatting. All admission and numeric comparisons precede rounding."""

import re

from decimal import Decimal, ROUND_HALF_UP


from src.intevia.services import education_release_reads as reads, text_display


def formatted(lo, user, source):
    words = dict(source=source)
    reads._admit(lo, user, (), [words], formatted=True)
    return words["source"]


def note(fields):
    return any(text_display.BLOCKED_DOCUMENT in str(value) for value in fields)


def _number(value):
    return format(value, ",f").rstrip("0").rstrip(".") if "." in str(value) else format(value, ",")


def measure(label, amount, limit, *, byte_count=False, institutional=False, ask=None):
    if limit is None or limit == 0:
        value = None if amount is None else (_number(Decimal(amount) / 10**6) + " MB" if byte_count else str(amount))
        return dict(title=label, value=value, tone="warning", ask=None,
                    note="No figure available." if amount is None else "No trial figure has been set.")
    unit = (10**9 if limit >= 10**9 else 10**6) if byte_count else 1
    suffix = " GB" if unit == 10**9 else " MB" if byte_count else ""
    cap = Decimal(limit) / unit
    basis = "limit" if institutional else "free allowance"
    card = dict(title=label, cap=_number(cap) + suffix)
    if amount is None:
        return dict(card, tone="warning", note="No figure available.", ask=None)
    side = (amount > limit) - (amount < limit)

    def rounded(raw, boundary, places):
        step = Decimal(places)
        value = raw.quantize(step, rounding=ROUND_HALF_UP)
        if side and value == boundary:
            value += side * step
        return value

    value = rounded(Decimal(amount) / unit, cap, ".01")
    ratio = Decimal(amount) * 100 / limit
    percent = rounded(ratio, 100, ".1")
    distance = abs(limit - amount)
    delta = (f"{_number((Decimal(distance) / unit).quantize(Decimal('.01'), rounding=ROUND_HALF_UP))}{suffix}"
             if byte_count else f"{distance:,}")
    if byte_count and 0 < distance < unit / 100:
        delta = f"less than 0.01{suffix}"
    if side < 0:
        tone, line = "success", f"Within the {basis}. {delta} remaining."
    elif side == 0:
        tone, line = "warning", f"At the {basis}. None remaining."
    else:
        tone, line = "error", f"Above the {basis} by {delta}. None remaining."
    return dict(card, tone=tone, note=line, value=_number(value),
                # The ring has room for a short figure. The exact amounts stand beside it.
                percent="under 0.1%" if 0 < ratio < Decimal(".1") else "over 999%" if percent > 999 else _number(percent) + "%",
                arc=str(min(100, max(Decimal(".1"), percent))) if amount else "0",
                ask=ask if side > 0 else None)


def compare(current, proposed):
    def column(order, other, label):
        return [dict(title=name, number=i, moved=other.get(key) != i, label=label)
                for i, (key, name) in enumerate(order, 1)]
    def positions(rows):
        return {key: n for n, (key, _) in enumerate(rows, 1)}
    return (column(current, positions(proposed), "Current position"),
            column(proposed, positions(current), "Proposed position"))


def summary(text, limit=180):
    # CY3: plain words, cut at the last whole word within the limit.
    words = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text or "")
    words = " ".join(re.sub(r"[#*_`>]+", " ", words).split())
    if len(words) <= limit:
        return words
    return words[:limit + 1].rsplit(" ", 1)[0].rstrip(" ,;:.") + "…"
