from dhan_gateway.dhanhq_client import DhanHQClient


def test_option_chain_mapping_preserves_tradeability_fields(monkeypatch):
    client = DhanHQClient()
    monkeypatch.setattr(client, "get_security_id", lambda symbol: ("13", "IDX_I", "INDEX"))
    monkeypatch.setattr(
        client,
        "_make_request",
        lambda path, payload: {
            "data": {
                "last_price": 24173.05,
                "oc": {
                    "24200.000000": {
                        "ce": {
                            "average_price": 125.5,
                            "greeks": {"delta": 0.51, "gamma": 0.001, "theta": -4.2, "vega": 9.1},
                            "implied_volatility": 15.2,
                            "last_price": 126,
                            "oi": 1000,
                            "previous_oi": 900,
                            "previous_volume": 2000,
                            "security_id": 12345,
                            "top_bid_price": 125.9,
                            "top_bid_quantity": 75,
                            "top_ask_price": 126.1,
                            "top_ask_quantity": 150,
                            "volume": 3000,
                        },
                        "pe": {
                            "average_price": 120.5,
                            "greeks": {"delta": -0.49, "gamma": 0.001, "theta": -4.0, "vega": 8.9},
                            "implied_volatility": 16.1,
                            "last_price": 121,
                            "oi": 1100,
                            "previous_oi": 950,
                            "previous_volume": 2100,
                            "security_id": 12346,
                            "top_bid_price": 120.9,
                            "top_bid_quantity": 50,
                            "top_ask_price": 121.1,
                            "top_ask_quantity": 125,
                            "volume": 3100,
                        },
                    }
                },
            }
        },
    )

    chain = client.get_option_chain("NIFTY", "2026-04-28")
    row = chain["option_chain"][0]

    assert row["ce"]["topBidPrice"] == 125.9
    assert row["ce"]["topAskPrice"] == 126.1
    assert row["ce"]["topBidQuantity"] == 75
    assert row["ce"]["topAskQuantity"] == 150
    assert row["ce"]["previousOpenInterest"] == 900
    assert row["ce"]["securityId"] == 12345
    assert row["pe"]["topBidPrice"] == 120.9
    assert row["pe"]["topAskPrice"] == 121.1
