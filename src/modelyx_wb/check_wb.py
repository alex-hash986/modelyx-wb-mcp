"""Check the two catalog adapters. Never print connection details or response bodies."""

import asyncio
from datetime import UTC, datetime

from .config import Settings
from .models import Search
from .wb import DETAIL, SEARCH, WB


async def main():
    settings = Settings.load()
    print(
        datetime.now(UTC).isoformat(),
        "dest",
        settings.dest,
        "proxy",
        bool(settings.proxy),
    )
    async with WB(settings) as wb:
        search = await wb.search(Search(query="термокружка 450 мл", limit=1))
        detail = await wb.detail("197247620")
        print(
            "search v9",
            search.sources.get(SEARCH),
            "valid products",
            len(search.products) or "нет данных",
        )
        print(
            "detail v2",
            detail.sources.get(DETAIL),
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
