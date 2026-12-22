import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from pydantic import SecretStr

from modelyx_wb import tools
from modelyx_wb.apify_client import review_sample
from modelyx_wb.config import Settings
from modelyx_wb.models import Product, Review
from modelyx_wb.observability import Trace, completeness
from modelyx_wb.wb import WB, result

ARTICLE = "28086948"


def feedbacks(nm):
    return [
        {"productId": nm + 1, "id": "variant", "text": "wrong"},
        {"productId": str(nm), "id": "string", "text": "wrong"},
        {"productId": True, "id": "bool", "text": "wrong"},
        {"productId": nm, "id": "empty", "text": "  ", "pros": None},
        {"productId": nm, "id": "a", "pros": "  качество  "},
        {"productId": nm, "id": "a", "text": "duplicate"},
        {"productId": nm, "id": "b", "cons": "брак"},
        {"productId": nm, "id": "c", "text": "текст"},
    ]


def test_review_filter():
    reviews = review_sample(feedbacks(1), "1")
    assert [r.id for r in reviews] == ["a", "b", "c"]
    assert reviews[0].pros == "качество"
    assert review_sample(None, ARTICLE) is None
    assert review_sample(feedbacks(1), ARTICLE) == []


@pytest.fixture
def actor(monkeypatch):
    cfg = Settings.load().model_copy(
        update={
            "wb_provider": "apify",
            "apify_token": SecretStr("fixture"),
            "proxy": SecretStr(""),
        }
    )
    monkeypatch.setattr(tools, "settings", cfg)
    state = SimpleNamespace(posts=[], fail=None, static=False)

    def handler(request):
        if request.method == "POST":
            body = json.loads(request.content)
            state.posts.append(body)
            is_detail = bool(body["productIds"])
            if state.fail == ("detail" if is_detail else "search"):
                raise httpx.ReadTimeout("private")
            dataset = body["productIds"][0] if is_detail else "search"
            return httpx.Response(
                201, json={"data": {"status": "SUCCEEDED", "defaultDatasetId": dataset}}
            )
        key = request.url.path.split("/")[-2]
        row = {
            "city": "Moscow",
            "destination": 1259570991,
            "name": "Кружка",
            "rating": {"count": 123, "value": 4.9},
            "price": {"currency": "RUB", "value": 419},
        }
        if key == "search":
            return httpx.Response(
                200,
                json=[
                    dict(row, id=i, query="Кружка", position=i) for i in range(1, 22)
                ],
            )
        nm = int(key)
        return httpx.Response(
            200,
            json=[
                dict(
                    row,
                    id=nm,
                    requestedProductId=nm,
                    reviews=feedbacks(nm),
                    reviewsSummary={"count": 999},
                )
            ],
        )

    async def probe(self, article):
        if state.static:
            return result(
                {},
                self.dest,
                1,
                [Product(article=article, name="Кружка")],
                [Review(id="s", text="текст", pros=None, cons=None)],
            )
        return result({}, self.dest, 1, [])

    monkeypatch.setattr(WB, "probe", probe)
    monkeypatch.setattr(tools, "WB", lambda s: WB(s, httpx.MockTransport(handler)))
    return state


def test_compare_fallback(actor):
    url = "https://www.wildberries.ru/catalog/{}/detail.aspx"
    r = asyncio.run(tools.wb_compare(url.format(ARTICLE), url.format("1803722237")))
    assert len(actor.posts) == 2 and all(p["includeReviews"] for p in actor.posts)
    for p in r.products:
        assert p.feedbacks == 123 and r.reviews[p.article].sample == 3


@pytest.mark.parametrize("static", [True, False])
def test_analyze_source(actor, static):
    actor.static = static
    r = asyncio.run(tools.wb_analyze(ARTICLE))
    assert r.card.feedbacks == 123 and r.reviews.sample == (1 if static else 3)
    assert r.received == 20
    detail, search = actor.posts
    assert detail["includeReviews"] is not static
    assert not search["includeReviews"] and search["maxItemsPerQuery"] == 21


@pytest.mark.parametrize(
    "failure,static,expected",
    [("detail", False, 1), ("detail", True, 1), ("search", False, 2)],
)
def test_timeout_and_duplicate_mcp(actor, failure, static, expected):
    actor.fail = failure
    actor.static = static

    async def run():
        a, b = await asyncio.gather(
            tools.wb_analyze(ARTICLE), tools.wb_analyze(ARTICLE)
        )
        c = await tools.wb_analyze(ARTICLE)
        assert a.collected_at == b.collected_at == c.collected_at
        assert "без нового" in c.warnings[-1]
        return a

    r = asyncio.run(run())
    assert len(actor.posts) == expected
    assert "таймаут" in r.message and "private" not in r.model_dump_json()
    if static or failure == "search":
        assert r.status == "partial" and r.card and r.reviews.sample
    else:
        assert r.status == "error" and not r.card


def test_scores():
    p = {
        "name": "a",
        "brand": "b",
        "price_kopecks": 123,
        "rating": 0,
        "feedbacks": 0,
        "seller": "s",
        "article": ARTICLE,
    }
    data = {"products": [p], "requested": 2, "status": "partial"}
    assert completeness("wb_search", data) == 0.5
    data["requested"] = 1
    assert completeness("wb_search", data) == 1
    assert completeness(
        "wb_search", dict(data, products=[dict(p, brand=None)])
    ) == pytest.approx(5 / 6)
    assert completeness(
        "wb_analyze", dict(data, card=p, reviews={"sample": None})
    ) == pytest.approx(2 / 3)
    assert (
        completeness(
            "wb_compare", dict(data, requested=2, reviews={ARTICLE: {"sample": 3}})
        )
        == 0.5
    )
    report = dict(
        data,
        requested=50,
        products=[p] * 50,
        metrics={
            "min_rub": 1,
            "max_rub": 3,
            "median_rub": 2,
            "seller_pairs": 50,
            "sellers": [{"name": "store"}] * 5,
        },
        excel="present",
    )
    assert completeness("wb_report", report) == 1
    assert completeness("wb_report", dict(report, excel=None)) == 0.75
    assert completeness("wb_weekly", dict(report, saved=True), "run") == pytest.approx(
        5 / 6
    )
    assert completeness("wb_report", dict(report, status="error")) == 0


def test_score_does_not_log_content():
    client = Mock()
    trace = Trace(client)

    async def invoke(_):
        return SimpleNamespace(
            is_error=False,
            structured_content={
                "requested": 1,
                "status": "partial",
                "products": [{"name": "private", "feedbacks": 0}],
                "excel": "private",
            },
        )

    async def run():
        await trace.on_call_tool(
            SimpleNamespace(message=SimpleNamespace(name="wb_search", arguments={})),
            invoke,
        )
        await trace.finish()

    asyncio.run(run())
    span = client.start_observation.return_value
    span.score_trace.assert_called_once_with(
        name="completeness", value=pytest.approx(2 / 6)
    )
    assert "private" not in str(client.mock_calls)


def test_cancelled_caller_does_not_repeat_paid_detail(actor, monkeypatch):
    original = tools._analyze

    async def run():
        started = asyncio.Event()
        proceed = asyncio.Event()

        async def delayed(article):
            started.set()
            await proceed.wait()
            return await original(article)

        monkeypatch.setattr(tools, "_analyze", delayed)
        caller = asyncio.create_task(tools.wb_analyze(ARTICLE))
        await started.wait()
        caller.cancel()
        with pytest.raises(asyncio.CancelledError):
            await caller
        proceed.set()
        return await tools.wb_analyze(ARTICLE)

    assert asyncio.run(run()).received == 20
    assert len(actor.posts) == 2


def test_remaining_budget_prevents_search(actor, monkeypatch):
    original = WB.detail

    async def consume_budget(self, *args, **kwargs):
        result = await original(self, *args, **kwargs)
        self.apify.deadline = asyncio.get_running_loop().time() + 5
        return result

    monkeypatch.setattr(WB, "detail", consume_budget)
    r = asyncio.run(tools.wb_analyze(ARTICLE))
    assert r.card.feedbacks == 123 and r.reviews.sample == 3
    assert r.status == "partial" and "таймаут" in r.message and len(actor.posts) == 1


def test_actor_timeout_status(actor, monkeypatch):
    async def timed_out(self, *args, **kwargs):
        actor.posts.append(1)
        return httpx.Response(
            201,
            request=httpx.Request("POST", "https://api.apify.com"),
            json={"data": {"status": "TIMED-OUT"}},
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", timed_out)
    r = asyncio.run(tools.wb_analyze(ARTICLE))
    assert "таймаут" in r.message and len(actor.posts) == 1
