"""Check the two catalog adapters. Never print connection details or response bodies."""

import asyncio
from datetime import UTC, datetime

from .apify_client import DETAIL_SOURCE, SEARCH_SOURCE
from .config import Settings
from .models import Search
from .wb import DETAIL, SEARCH, WB


async def main():
    settings = Settings.load()
    print(
        datetime.now(UTC).isoformat(),
        "dest",
        settings.catalog_dest,
        "proxy",
        bool(settings.proxy),
    )
    async with WB(settings) as wb:
        search = await wb.search(Search(query="термокружка 450 мл", limit=1))
        detail = await wb.detail("197247620")
        print(
            "Apify search" if settings.use_apify else "search v9",
            search.sources.get(SEARCH_SOURCE if settings.use_apify else SEARCH),
            "valid products",
            len(search.products) or "нет данных",
        )
        print(
            "Apify detail" if settings.use_apify else "detail v2",
            detail.sources.get(DETAIL_SOURCE if settings.use_apify else DETAIL),
            "price_kopecks",
            (detail.products[0].price_kopecks if detail.products else None)
            or "нет данных",
        )


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:  # noqa: BLE001 - never expose transport errors
        raise SystemExit(
            "Нет данных. Проверьте WB_PROXY_URL и настройки подключения."
        ) from None
