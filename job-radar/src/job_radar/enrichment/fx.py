"""Lightweight FX currency conversion and compensation annualization to USD."""

from __future__ import annotations

# Approximate reference FX rates (1 unit of currency -> USD) for Stage A apples-to-apples filtering.
FX_TO_USD: dict[str, float] = {
    "USD": 1.0,
    "EUR": 1.08,
    "GBP": 1.27,
    "CAD": 0.73,
    "AUD": 0.65,
    "INR": 0.012,
    "SGD": 0.74,
    "CHF": 1.13,
    "JPY": 0.0065,
    "SEK": 0.095,
    "PLN": 0.25,
    "BRL": 0.18,
    "MXN": 0.052,
}

ANNUAL_HOURS = 2080
MONTHS_PER_YEAR = 12


def annualize_amount(amount: int | float | None, interval: str | None = "annual") -> int | None:
    """Convert hourly/monthly/annual compensation into an annualized integer."""
    if amount is None or amount <= 0:
        return None
    norm = (interval or "annual").strip().lower()
    if norm in ("hour", "hourly", "hr", "per_hour"):
        return round(amount * ANNUAL_HOURS)
    if norm in ("month", "monthly", "mo", "per_month"):
        return round(amount * MONTHS_PER_YEAR)
    # Heuristic safeguard: small numbers (< 500) in job postings are almost always hourly rates
    if amount < 500 and norm == "annual":
        return round(amount * ANNUAL_HOURS)
    return round(amount)


def to_usd(amount: int | None, currency: str | None) -> int | None:
    """Convert an annualized salary amount to integer USD using FX_TO_USD."""
    if amount is None or amount <= 0:
        return None
    code = (currency or "USD").strip().upper()
    rate = FX_TO_USD.get(code)
    if rate is None:
        return None
    return round(amount * rate)


def normalize_salary_to_usd(
    salary_min: int | None,
    salary_max: int | None,
    currency: str | None,
    interval: str | None = "annual",
) -> tuple[int | None, int | None, int | None, int | None, str | None]:
    """Annualize raw salary range and compute USD equivalents.

    Returns (annual_min, annual_max, min_usd, max_usd, normalized_currency).
    """
    code = currency.strip().upper() if currency else None
    ann_min = annualize_amount(salary_min, interval)
    ann_max = annualize_amount(salary_max, interval)
    if ann_min is not None and ann_max is not None and ann_min > ann_max:
        ann_min, ann_max = ann_max, ann_min
    min_usd = to_usd(ann_min, code) if code else None
    max_usd = to_usd(ann_max, code) if code else None
    return ann_min, ann_max, min_usd, max_usd, code
