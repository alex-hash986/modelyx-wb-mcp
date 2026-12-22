"""Check the deployed WB adapter via authenticated MCP, without SSH."""

import json
import sys

import httpx

from modelyx_wb.apify_client import DETAIL_SOURCE, SEARCH_SOURCE
from modelyx_wb.app import ProbeResult
from modelyx_wb.config import Settings
from modelyx_wb.wb import DETAIL, SEARCH


def main():
    token = Settings.load().token.get_secret_value()
    if not token:
        sys.exit("Задайте MCP_TOKEN в .env")
    response = httpx.post(
        "https://wb-mcp-production-1f938722.up.railway.app/mcp",
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/json, text/event-stream",
        },
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "wb_probe", "arguments": {"article": "197247620"}},
        },
        timeout=130,
        trust_env=False,
    )
    if response.status_code != 200:
        sys.exit(f"Railway HTTP {response.status_code}. Проверьте доступ к MCP.")
    data = ProbeResult.model_validate_json(
        json.dumps(response.json()["result"]["structuredContent"])
    )
    print(data.collected_at, "dest", data.dest, "cached", data.cached)
    print(
        "Apify search" if SEARCH_SOURCE in data.sources else "search v9",
        data.sources.get(SEARCH_SOURCE) or data.sources.get(SEARCH),
        "products",
        data.search_count or "нет данных",
    )
    print(
        "Apify detail" if DETAIL_SOURCE in data.sources else "detail v2",
        data.sources.get(DETAIL_SOURCE) or data.sources.get(DETAIL),
        "price_kopecks",
        data.price_kopecks or "нет данных",
    )
    if data.cached:
        print("Кэш. Для новой проверки подождите 35 секунд.")


if __name__ == "__main__":
    try:
        main()
    except (httpx.HTTPError, ValueError, KeyError, TypeError, UnicodeError):
        sys.exit("Нет данных. Проверьте настройки, доступность и версию сервиса.")
