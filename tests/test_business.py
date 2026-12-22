import os
import time
from datetime import UTC, datetime, timedelta
from io import BytesIO
from urllib.parse import urlsplit

import pytest
from openpyxl import load_workbook
from starlette.testclient import TestClient

from modelyx_wb.storage import database, pending
from modelyx_wb.wb import DETAIL, SEARCH, WB


@pytest.fixture
def service(monkeypatch, tmp_path):
    for key in [
        "MCP_TOKEN",
        "LANGFUSE_PUBLIC_KEY",
        "LANGFUSE_SECRET_KEY",
        "WB_PROXY_URL",
    ]:
        monkeypatch.setenv(key, "")
    monkeypatch.setenv("WB_PRICE_CONFIRMED", "1")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://test.example")
    from modelyx_wb.app import app

    state = {"size": 50, "start": 1}

    async def read(self, url, states, params=None):
        states[url] = "200"
        if url in (SEARCH, DETAIL):
            if state["size"] == "timeout":
                raise TimeoutError
            if not state["size"] or url == DETAIL:
                states[url] = "403"
                return None
            return {
                "products": [
                    {
                        "id": i,
                        "supplierId": i % 6 + 1,
                        "supplier": "store",
                        "name": "=1+1",
                        "brand": "b",
                        "feedbacks": i,
                        "reviewRating": 4,
                        "sizes": [{"price": {"product": 100 + i}}],
                    }
                    for i in range(state["start"], state["start"] + state["size"])
                ]
            }
        if "feedbacks" in url:
            return {
                "feedbacks": [
                    {"id": "1", "nmId": 197247620, "pros": "удобная", "cons": "течёт"},
                    {"id": "2", "nmId": 180373563, "text": "другой вариант"},
                ]
            }
        nm = int(url.split("/info")[0].split("/")[-1])
        if url.endswith("sellers.json"):
            return {"nmId": nm, "supplierId": 1, "supplierName": "shop"}
        return {
            "nm_id": nm,
            "imt_id": 2,
            "imt_name": "123456 brand кружка, 450 мл, серия",
            "selling": {"brand_name": "brand", "supplier_id": 1},
        }

    monkeypatch.setattr(WB, "_read", read)
    with TestClient(app) as c:

        def call(name, **kwargs):
            result = c.post(
                "/mcp",
                headers={"Accept": "application/json, text/event-stream"},
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "wb_" + name, "arguments": kwargs},
                },
            ).json()["result"]
            if result.get("isError"):
                return None
            return result["structuredContent"]

        yield call, c, state


A = "https://www.wildberries.ru/catalog/197247620/detail.aspx"
B = A.replace("197247620", "180373563")


def test_contract(service):
    call, _, state = service
    for url in [
        A.replace("https", "http"),
        A.replace(".ru", ".ru.evil"),
        A.replace("www.", "user@"),
        A + "/x",
        A.replace("197247620", "000"),
    ]:
        assert call("compare", my_url=url, competitor_url=B) is None
    assert call("search", query="test", extra=1) is None
    assert call("search", query="test", limit=True) is None
    assert call("weekly", query="test", action="start") is None
    assert call("analyze", article=123) is None
    assert call("search", query="test")["received"] == 10
    state["size"] = 0
    r = call("compare", my_url=A, competitor_url=B)
    assert r["mine"]["seller"] == "shop" and r["competitor"]["article"] == "180373563"
    assert r["mine_minus_competitor"]["rating"] is None
    r = call("analyze", article="197247620")
    assert r["status"] == "partial" and r["reviews"]["sample"] == 1
    assert r["reviews"]["criticism"] == {"герметичность": 1}
    assert r["products"] is None and "403" in r["message"]
    state["size"] = 50
    r = call("analyze", article="197247620")
    assert r["query"] == "кружка 450 мл" and len(r["products"]) == 20
    assert all(x["seller_id"] != 1 for x in r["products"])
    state["size"] = "timeout"
    r = call("search", query="abc")
    assert r["status"] == "error" and "таймаут" in r["sources"].values()


def test_history(service, tmp_path):
    call, c, state = service
    q = "Зеркало"
    r = call("report", query=q)
    assert r["saved"] and r["metrics"]["median_rub"] == 1.255
    assert len(r["metrics"]["sellers"]) == 5
    path = urlsplit(r["excel"]).path
    book = load_workbook(BytesIO(c.get(path).content))
    sheet = book["Карточки"]
    assert sheet["C2"].data_type == "s" and sheet["G2"].value == 1.01
    assert sheet["J2"].hyperlink.target.endswith("/1/detail.aspx")
    file = tmp_path / (path.split("/")[-1] + ".xlsx")
    os.utime(file, (time.time() - 86500,) * 2)
    assert c.get(path).status_code == 404

    def weekly(action):
        return call("weekly", query=q.lower(), action=action)

    due = weekly("enable")["next_run"]
    assert due and weekly("enable")["next_run"] == due
    state["size"] = 0
    failed = weekly("run")
    assert not failed["saved"] and failed["metrics"]["min_rub"] is None
    assert weekly("latest")["collected_at"] == r["collected_at"]
    state.update(start=2, size=10)
    assert weekly("run")["diff"]["exited"] is None
    state["size"] = 50
    d = weekly("run")
    assert d["diff"]["exited"] == ["1"] and d["diff"]["entered"] == ["51"]
    assert d["diff"]["common"]["2"]["position"] == -1
    assert d["diff"]["prices_rub"]["median_rub"] == 0.01
    assert "Изменения" in load_workbook(
        BytesIO(c.get(urlsplit(d["excel"]).path).content)
    )
    with database() as db:
        assert db.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0] == 3
        db.execute(
            "UPDATE schedules SET due=?",
            ((datetime.now(UTC) - timedelta(days=16)).isoformat(),),
        )
    from modelyx_wb.tools import process

    q, slot = pending(r["dest"])[0]
    c.portal.call(process, q, "run", slot)
    assert not pending(r["dest"])
    assert not weekly("disable")["enabled"]


def test_price_guard(service, monkeypatch):
    monkeypatch.delenv("WB_PRICE_CONFIRMED")
    call, _, _ = service
    report = call("report", query="q")
    assert report["status"] == "partial"
    assert report["metrics"]["prices"] == 0
    assert report["metrics"]["median_rub"] is None
