"""The option formula behind the demo's chains and the Greeks of past candles."""
import math

import pytest

from dhan_gateway.greeks import RATE, black_scholes, implied_volatility

MONTH = 30 / 365


@pytest.mark.parametrize("option_type", ["CE", "PE"])
@pytest.mark.parametrize("strike", [9_800, 10_000, 10_200])
@pytest.mark.parametrize("volatility", [0.1, 0.14, 0.9])
def test_the_volatility_of_a_price_gives_that_price_back(option_type, strike, volatility):
    price = getattr(black_scholes(10_000, strike, MONTH, volatility), option_type).price
    found = implied_volatility(price, 10_000, strike, MONTH, option_type)
    assert found == pytest.approx(volatility, abs=1e-4)


def test_put_call_parity():
    call, put = black_scholes(10_000, 10_100, MONTH, 0.14)
    assert call.price - put.price == pytest.approx(10_000 - 10_100 * math.exp(-RATE * MONTH))
    assert call.delta - put.delta == pytest.approx(1)


@pytest.mark.parametrize("price, strike, option_type", [
    (499, 9_500, "CE"),  # less than exercising it is worth
    (0, 10_000, "CE"),
    (-1, 10_000, "PE"),
    (10_001, 10_000, "CE"),  # more than the index itself
])
def test_an_impossible_price_has_no_volatility(price, strike, option_type):
    assert implied_volatility(price, 10_000, strike, MONTH, option_type) is None


@pytest.mark.parametrize("spot, years", [(10_000, 0), (10_000, -1), (0, MONTH)])
def test_no_time_or_no_index_has_no_volatility(spot, years):
    assert implied_volatility(100, spot, 10_000, years, "CE") is None


@pytest.mark.parametrize("option_type", ["CE", "PE"])
def test_the_last_minute_before_expiry_can_have_an_extreme_volatility(option_type):
    minute = 1 / (365 * 24 * 60)
    volatility = implied_volatility(30, 10_000, 10_000, minute, option_type)
    assert 5 < volatility < 6
