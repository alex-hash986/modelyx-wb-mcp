import asyncio
import json
from unittest.mock import patch

import httpx
import pytest
from pydantic import SecretStr

from modelyx_wb.config import Settings
from modelyx_wb.models import Search
from modelyx_wb.wb import WB

# Reduced shape from the 22 December control dataset. No network or files.
QUERY = "термокружка 450 мл"
ROW = {
    "id": 28086948,
    "name": "Термокружка",
    "brand": "TKK",
    "supplier": "IN Place",
    "city": "Moscow",
    "destination": 1259570991,
    "query": QUERY,
    "position": 1,
    "catalogAvailable": True,
    "price": {"value": 1971, "currency": "RUB"},
    "rating": {"value": 4.9, "count": 4783},
}


@pytest.fixture
def config(monkeypatch):
    for key in (
        "WB_PROXY_URL",
        "MCP_TOKEN",
        "LANGFUSE_PUBLIC_KEY",
        "LANGFUSE_SECRET_KEY",
    ):
        monkeypatch.setenv(key, "")
    monkeypatch.setenv("WB_PROVIDER", "auto")
    cfg = Settings.load()
    assert not cfg.use_apify
    cfg.apify_token = SecretStr("fixture")
    assert (
        cfg.use_apify and not cfg.model_copy(update={"wb_provider": "direct"}).use_apify
    )
    return cfg


def handler(rows):
    def respond(request):
        assert request.url.host == "api.apify.com" and "token" not in request.url.params
        if request.method == "POST":
            data = json.loads(request.content)
            assert not data["includeReviews"]
            assert (
                float(request.url.params["maxTotalChargeUsd"])
                == data["maxTotalChargeUsd"]
                <= 0.15
            )
            assert data["includeSellerDetails"] == bool(data["productIds"])
            return httpx.Response(
                201, json={"data": {"status": "SUCCEEDED", "defaultDatasetId": "test"}}
            )
        return httpx.Response(200, json=rows)

    return respond


def test_report(config, monkeypatch):
    from modelyx_wb import tools

    monkeypatch.setattr(tools, "settings", config)
    monkeypatch.setenv("WB_PRICE_CONFIRMED", "0")
    rows = [
        dict(
            ROW,
            id=2,
            position=2,
            supplier=" in   PLACE ",
            price={"value": 1.01, "currency": "RUB"},
        ),
        ROW,
    ]
    transport = httpx.MockTransport(handler(rows))
    with patch.object(tools, "WB", lambda s: WB(s, transport)):
        r = asyncio.run(tools.collect(QUERY))
    assert r.dest == 1259570991 and r.status == "partial"
    assert [p.price_kopecks for p in r.products] == [197100, 101]
    assert r.metrics.sellers[0].feedbacks == 9566 and r.metrics.sellers[0].id is None
    assert any("нормализованное" in w for w in r.warnings)


@pytest.mark.parametrize("available", [True, False])
def test_detail(config, available):
    row = dict(
        ROW,
        id=180373563,
        requestedProductId=180373563,
        position=None,
        query=None,
        available=available,
        sellerDetails={"id": 588711},
        reviewsSummary={"count": 999},
    )

    async def run():
        async with WB(config, httpx.MockTransport(handler([row]))) as wb:
            assert not (await wb.detail("197247620")).products
            return await wb.detail("180373563")

    p = asyncio.run(run()).products[0]
    assert p.available is available and p.seller_id == 588711 and p.seller == "IN Place"
    assert p.feedbacks == 4783 and p.rating == 4.9 and p.brand == "TKK"
    assert p.price_kopecks == (197100 if available else None)


@pytest.mark.parametrize(
    "failure",
    ["timeout", 403, 429, 500, [], [dict(ROW, id=True)], [dict(ROW, destination=1)]],
)
def test_errors(config, failure):
    posts = []

    def respond(req):
        if req.method == "POST":
            posts.append(1)
        if failure == "timeout":
            raise httpx.ReadTimeout("fixture")
        if isinstance(failure, int):
            return httpx.Response(failure, text="fixture")
        return handler(failure)(req)

    async def run():
        async with WB(config, httpx.MockTransport(respond)) as wb:
            return await wb.search(Search(query=QUERY))

    r = asyncio.run(run())
    assert posts == [1] and r.status == "error" and not r.products
    assert "Apify" in r.message and "fixture" not in r.model_dump_json()


def test_missing_price(config):
    async def run():
        rows = [dict(ROW, price={"value": 1, "currency": "USD"}, brand="")]
        async with WB(config, httpx.MockTransport(handler(rows))) as wb:
            return await wb.search(Search(query=QUERY, limit=1))

    r = asyncio.run(run())
    assert (
        r.status == "partial"
        and r.products[0].price_kopecks is None
        and not r.products[0].brand
    )


def test_weekly_excel_by_name(config, monkeypatch, tmp_path):
    from openpyxl import load_workbook

    from modelyx_wb import tools

    monkeypatch.setattr(tools, "settings", config)
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://test.example")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    rows = [
        dict(ROW, id=i, position=i, supplier=f"Store {i % 6}") for i in range(1, 51)
    ]
    transport = httpx.MockTransport(handler(rows))
    with patch.object(tools, "WB", lambda s: WB(s, transport)):
        first = asyncio.run(tools.wb_report(QUERY))
        second = asyncio.run(tools.wb_weekly(QUERY, "run"))
    assert first.saved and second.saved and second.metrics.seller_pairs == 50
    assert (
        second.diff.seller_ids_after is None
        and second.diff.prices_rub["median_rub"] == 0
    )
    assert len(second.metrics.sellers) == 5
    book = load_workbook(tmp_path / (second.excel.split("/")[-1] + ".xlsx"))
    assert book["Сводка"]["A7"].value == "нет данных"
    assert book["Сводка"]["B7"].value.startswith("Store")
    assert book["Карточки"].max_row == 51
    book.close()


def test_forced_missing_token(config):
    config.wb_provider = "apify"
    config.apify_token = SecretStr("")

    async def run():
        async with WB(
            config,
            httpx.MockTransport(lambda request: pytest.fail("unexpected request")),
        ) as wb:
            return await wb.detail("180373563")

    assert "APIFY_TOKEN" in asyncio.run(run()).message
