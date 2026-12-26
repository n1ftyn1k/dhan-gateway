"""Black-Scholes prices, Greeks and implied volatility."""

import math
from typing import NamedTuple

# Reproduces the volatility Dhan reports for past option prices on most days
RATE = 0.10
# In its last minutes an option can have a volatility of many hundred percent
MAX_VOLATILITY = 100.0


class Option(NamedTuple):
    price: float
    delta: float
    gamma: float
    theta: float
    vega: float


class Pair(NamedTuple):
    CE: Option
    PE: Option


def black_scholes(spot: float, strike: float, years: float, volatility: float) -> Pair:
    """Call and put in Dhan's units: theta per day, vega per percentage point of volatility."""
    deviation = volatility * math.sqrt(years)
    d1 = (math.log(spot / strike) + (RATE + volatility ** 2 / 2) * years) / deviation
    d2 = d1 - deviation
    density = math.exp(-d1 ** 2 / 2) / math.sqrt(math.tau)
    discounted = strike * math.exp(-RATE * years)
    gamma, vega = density / (spot * deviation), spot * density * math.sqrt(years) / 100
    decay = -spot * density * volatility / (2 * math.sqrt(years))

    def leg(sign: int) -> Option:
        in_the_money = _normal_cdf(sign * d2)
        return Option(
            price=sign * (spot * _normal_cdf(sign * d1) - discounted * in_the_money),
            delta=sign * _normal_cdf(sign * d1),
            gamma=gamma,
            theta=(decay - sign * RATE * discounted * in_the_money) / 365,
            vega=vega,
        )

    return Pair(leg(1), leg(-1))


def _normal_cdf(x: float) -> float:
    return math.erfc(-x / math.sqrt(2)) / 2


def implied_volatility(price: float, spot: float, strike: float, years: float, option_type: str) -> float | None:
    """The volatility that gives an option its price, as a fraction; None if no volatility does.

    Args:
        option_type: 'CE' or 'PE'.
    """
    if min(price, spot, years) <= 0:
        return None

    def price_at(volatility: float) -> float:
        return getattr(black_scholes(spot, strike, years, volatility), option_type).price

    low, high = 1e-3, MAX_VOLATILITY
    if not price_at(low) < price < price_at(high):
        return None
    while high - low > 1e-6:
        middle = (low + high) / 2
        if price_at(middle) < price:
            low = middle
        else:
            high = middle
    return (low + high) / 2
