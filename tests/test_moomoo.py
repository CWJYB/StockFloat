"""moomoo 港股报价：签名、快照解析与配置校验（不访问网络）。"""
from __future__ import annotations

import base64

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, padding, rsa

from data.models import DataStatus
from providers.base import ProviderError
from providers.moomoo import MoomooClient, parse_snapshot_quote, to_moomoo_code


def test_to_moomoo_code():
    assert to_moomoo_code("00700") == "HK.00700"
    assert to_moomoo_code("700") == "HK.00700"
    assert to_moomoo_code("600519") is None


def test_parse_snapshot_quote():
    item = {
        "code": "HK.00700",
        "sc_name": "腾讯控股",
        "last_price": 380.0,
        "prev_close_price": 375.0,
        "open_price": 376.0,
        "high_price": 382.0,
        "low_price": 374.0,
        "volume": 1000000,
        "turnover": 380000000.0,
        "turnover_rate": 0.5,
        "update_time": 1795406397000,
    }
    quote = parse_snapshot_quote(item)
    assert quote is not None
    assert quote.symbol == "00700"
    assert quote.exchange == "HK"
    assert quote.name == "腾讯控股"
    assert quote.last_price == 380.0
    assert quote.pre_close == 375.0
    assert quote.change == 5.0
    assert quote.change_pct == pytest.approx(1.3333, rel=1e-3)
    assert quote.volume == 1000000
    assert quote.amount == 380000000.0
    assert quote.source == "moomoo"
    assert quote.data_status == DataStatus.LIVE
    assert quote.timestamp is not None


def test_parse_snapshot_quote_rejects_non_hk_and_zero_price():
    assert parse_snapshot_quote({"code": "US.AAPL", "last_price": 200}) is None
    assert parse_snapshot_quote({"code": "00700", "last_price": 380}) is None
    item = {"code": "HK.00700", "last_price": 0, "prev_close_price": 0}
    quote = parse_snapshot_quote(item)
    assert quote is not None
    assert quote.last_price is None
    assert quote.pre_close is None
    assert quote.change is None


def _write_key(tmp_path, key) -> str:
    path = tmp_path / "private.pem"
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return str(path)


def test_sign_with_ed25519(tmp_path):
    key = ed25519.Ed25519PrivateKey.generate()
    client = MoomooClient("app-key", _write_key(tmp_path, key))
    message = b"1795406397000\nPOST\n/api/v1.0/quote/snapshot\n\n{\"code_list\":[\"HK.00700\"]}"
    signature = base64.b64decode(client._sign(message))
    key.public_key().verify(signature, message)


def test_sign_with_rsa_sha256(tmp_path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    client = MoomooClient("app-key", _write_key(tmp_path, key))
    message = b"1795406397000\nGET\n/api/v1.0/quote/permissions\n\n"
    signature = base64.b64decode(client._sign(message))
    key.public_key().verify(signature, message, padding.PKCS1v15(), hashes.SHA256())


def test_sign_requires_configuration(tmp_path):
    with pytest.raises(ProviderError):
        MoomooClient("", "")._sign(b"x")
    with pytest.raises(ProviderError):
        MoomooClient("app-key", str(tmp_path / "missing.pem"))._sign(b"x")


def test_rt_data_parses_sections():
    client = MoomooClient("app-key", "unused.pem")
    rt_payload = {
        "section_list": [
            {
                "sc_name": "腾讯控股",
                "last_close": 339.2,
                "point_list": [
                    {"time": 1796693400000, "cur_price": 343, "volume": 100, "turnover": 34300},
                    {"time": 1796693460000, "cur_price": 344, "volume": 200, "turnover": 68800},
                    {"time": 1796693520000},
                ],
            }
        ],
        "volume_precision": 0,
    }
    client.request = lambda method, path, params=None, payload=None: rt_payload
    series = client.rt_data("00700")
    assert series.symbol == "00700"
    assert series.name == "腾讯控股"
    assert series.pre_close == 339.2
    assert series.source == "moomoo"
    assert len(series.points) == 2
    assert series.points[-1].price == 344
    assert series.points[-1].volume == 200
    assert series.points[-1].avg_price == pytest.approx((34300 + 68800) / 300)


def test_stock_money_flow_uses_last_nonzero_point():
    client = MoomooClient("app-key", "unused.pem")
    intraday = {
        "flow_list": [
            {"capital_flow_item_time": 1796693400000, "in_flow": 0},
            {
                "capital_flow_item_time": 1796693460000,
                "in_flow": 100,
                "super_in_flow": 60,
                "big_in_flow": 20,
                "mid_in_flow": 10,
                "sml_in_flow": 10,
            },
            {"capital_flow_item_time": 1796716800000, "in_flow": 0},
        ]
    }
    history = {
        "flow_list": [
            {
                "capital_flow_item_time": 1796600000000,
                "main_in_flow": 100,
                "super_in_flow": 60,
                "big_in_flow": 40,
                "mid_in_flow": -10,
                "sml_in_flow": -90,
            },
            {
                "capital_flow_item_time": 1796686400000,
                "main_in_flow": 200,
                "super_in_flow": 120,
                "big_in_flow": 80,
                "mid_in_flow": -20,
                "sml_in_flow": -180,
            },
        ]
    }

    def fake_request(method, path, params=None, payload=None):
        return history if path.endswith("/history") else intraday

    client.request = fake_request
    flow, daily = client.stock_money_flow("00700")
    assert flow.main_net_inflow == 80
    assert flow.super_large_net_inflow == 60
    assert flow.large_net_inflow == 20
    assert flow.source == "moomoo"
    assert len(daily) == 2
    assert flow.five_day_main == 300
