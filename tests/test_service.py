import asyncio

import httpx
import pytest
from pydantic import ValidationError
from starlette.testclient import TestClient

from modelyx_wb.config import Settings
from modelyx_wb.models import Search
from modelyx_wb.wb import WB, parse_reviews


@pytest.fixture
def settings(monkeypatch):
    for key in (
        "LANGFUSE_PUBLIC_KEY",
        "LANGFUSE_SECRET_KEY",
        "WB_PROXY_URL",
        "MCP_TOKEN",
    ):
        monkeypatch.setenv(key, "")
    return Settings.load()


@pytest.mark.parametrize(
    "args",
    [
        {"query": " "},
        {"query": "q", "limit": True},
        {"query": "q", "limit": 51},
        {"query": "q", "extra": 1},
    ],
)
def test_strict(args):
    with pytest.raises(ValidationError):
        Search(**args)


@pytest.mark.parametrize(
    "code,attempts", [(429, 3), (503, 3), (403, 1), (200, 1), (302, 1)]
)
def test_errors(settings, code, attempts):
    calls = []

    def handle(req):
        calls.append(req)
        return httpx.Response(code, text="bad response", headers={"retry-after": "0"})

    async def run():
        async with WB(settings, httpx.MockTransport(handle)) as wb:
            return await wb.search(Search(query="тест"))

    result = asyncio.run(run())
    assert result.status == "error" and len(calls) == attempts
    assert "bad response" not in result.model_dump_json()


def test_product(settings):
    def handle(req):
        return httpx.Response(
            200,
            json={
                "products": [
                    {
                        "id": 1,
                        "brand": "А",
                        "feedbacks": 0,
                        "sizes": [{"price": {"product": 12345}}],
                    },
                    {"id": 1},
                    {
                        "id": 2,
                        "currency": "USD",
                        "sizes": [{"price": {"product": 100}}],
                    },
                ]
            },
        )

    async def run():
        async with WB(settings, httpx.MockTransport(handle)) as wb:
            return await wb.search(Search(query="тест"))

    a, b = asyncio.run(run()).products
    assert (
        a.seller is None
        and a.feedbacks == 0
        and a.price_kopecks == 12345
        and b.price_kopecks is None
    )


def test_variants():
    row = {"nmId": 2, "id": "a", "pros": "тест"}
    assert (
        len(
            parse_reviews(
                [row, row, dict(row, nmId=1, id="b"), dict(row, id="c", pros=" ")], 2
            )
        )
        == 1
    )


def test_http(settings, monkeypatch):
    from modelyx_wb.app import app, trace

    assert trace.client is None
    with TestClient(app) as c:
        assert c.get("/health").status_code == 200
        assert c.get("/sse").status_code == 404

        def call(args):
            return c.post(
                "/mcp",
                headers={"accept": "application/json, text/event-stream"},
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "wb_probe", "arguments": args},
                },
            ).json()["result"]

        assert call({"article": "1"})["structuredContent"]["status"] == "error"
        from modelyx_wb.wb import DETAIL, SEARCH

        async def denied(self, url, states, params=None):
            states[url] = "403"

        monkeypatch.setattr(WB, "_read", denied)
        for article, phrase in [
            ("197247620", "термокружка 450 мл"),
            ("180373563", "зеркало с подсветкой"),
        ]:
            probe = call({"article": article})["structuredContent"]
            assert probe["sources"][SEARCH] == probe["sources"][DETAIL] == "403"
            assert probe["search_query"] == phrase
            assert probe["search_count"] is probe["price_kopecks"] is None

        for args in [
            {"article": 1},
            {"article": "1", "extra": 1},
            {"article": "https://example.org"},
        ]:
            assert call(args)["isError"]
        monkeypatch.setenv("RAILWAY_ENVIRONMENT_ID", "test")
        assert c.post("/mcp").status_code == 503


@pytest.mark.parametrize(
    "name",
    ["wb_probe", "wb_search", "wb_compare", "wb_analyze", "wb_report", "wb_weekly"],
)
def test_flush_after_end(name):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from modelyx_wb.observability import Trace

    async def run():
        client = Mock()
        trace = Trace(client)
        message = SimpleNamespace(name=name, arguments={"article": "197247620"})

        async def invoke(context):
            return SimpleNamespace(
                structured_content={"status": "partial"}, is_error=False
            )

        await trace.on_call_tool(SimpleNamespace(message=message), invoke)
        await trace.finish()
        span = client.start_observation.return_value
        assert client.start_observation.call_args.kwargs["as_type"] == "tool"
        assert client.start_observation.call_args.kwargs["name"] == name
        span.end.assert_called_once()
        span.score_trace.assert_called_once_with(name="completeness", value=0.5)
        assert client.mock_calls[-1][0] == "flush"

    asyncio.run(run())


def test_cache(settings, monkeypatch):
    from modelyx_wb import app
    from modelyx_wb.models import Product
    from modelyx_wb.wb import result

    calls = []

    async def probe(self, article):
        calls.append(article)
        return result({"card": "200"}, self.dest, 1, [Product(article=article)])

    async def denied(self, url, states, params=None):
        states[url] = "403"

    monkeypatch.setattr(WB, "probe", probe)
    monkeypatch.setattr(WB, "_read", denied)
    monkeypatch.setattr(app, "_cache", {})

    async def run():
        first = await app.wb_probe("197247620")
        second = await app.wb_probe("197247620")
        assert not first.cached and second.cached
        assert first.collected_at == second.collected_at
        assert len(second.warnings) == len(first.warnings) + 1
        await app.wb_probe("180373563")
        monkeypatch.setattr(app, "CACHE_SECONDS", 0)
        assert not (await app.wb_probe("197247620")).cached
        assert calls == ["197247620", "180373563", "197247620"]

    asyncio.run(run())


def test_proxy_check(settings, monkeypatch, capsys):
    from modelyx_wb.check_wb import main

    proxy = "http://proxy.invalid:8080"
    monkeypatch.setenv("WB_PROXY_URL", proxy)
    client = httpx.AsyncClient
    seen = []

    def create(**kwargs):
        assert kwargs.pop("proxy") == proxy
        assert kwargs["trust_env"] is False
        kwargs["transport"] = httpx.MockTransport(deny)
        return client(**kwargs)

    def deny(request):
        seen.append(request.url.host)
        return httpx.Response(403)

    monkeypatch.setattr(httpx, "AsyncClient", create)
    asyncio.run(main())
    output = capsys.readouterr().out
    assert "proxy True" in output and proxy not in output
    assert seen == ["search.wb.ru", "card.wb.ru"]
    assert output.count("403") == 2 and "нет данных" in output
