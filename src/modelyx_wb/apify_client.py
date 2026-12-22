"""Fixed Apify actor. Never retry a billed POST or forward WB proxy settings."""

import asyncio
import math
from decimal import Decimal

import httpx
from pydantic import BaseModel, ConfigDict, Field, PositiveInt

from .config import APIFY_DEST
from .models import Product, Review

ACTOR = "zinin~wildberries-scraper"
API = "https://api.apify.com/v2/"
SEARCH_SOURCE = "Apify zinin/wildberries-scraper Moscow search"
DETAIL_SOURCE = "Apify zinin/wildberries-scraper Moscow detail"


class External(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore", hide_input_in_errors=True)


class Run(External):
    status: str
    defaultDatasetId: str | None = Field(
        default=None, pattern=r"^[a-zA-Z0-9_-]{1,100}$"
    )


class Rating(External):
    value: float | None = Field(default=None, ge=0, le=5)
    count: int | None = Field(default=None, ge=0)


class Price(External):
    value: int | float | None = Field(default=None, gt=0, le=10**10)
    currency: str | None = None

    def kopecks(self):
        if self.currency != "RUB" or self.value is None:
            return None
        amount = Decimal(str(self.value)) * 100
        return int(amount) if amount == amount.to_integral_value() else None


class Seller(External):
    id: PositiveInt | None = None


class Feedback(External):
    id: str = Field(min_length=1, max_length=5000)
    productId: PositiveInt
    text: str | None = None
    pros: str | None = None
    cons: str | None = None


def review_sample(rows, article):
    if not isinstance(rows, list):
        return None
    found = {}
    for raw in rows:
        try:
            item = Feedback.model_validate(raw)
        except ValueError:
            continue
        if item.productId != int(article):
            continue
        key = item.id.strip()
        fields = {}
        for field in ("text", "pros", "cons"):
            value = (getattr(item, field) or "").strip()
            fields[field] = value if 0 < len(value) <= 5000 else None
        if key and any(fields.values()):
            found.setdefault(key, Review(id=key, **fields))
        if len(found) == 100:
            break
    return list(found.values())


class Row(External):
    id: PositiveInt
    requestedProductId: PositiveInt | None = None
    city: str
    destination: int
    position: PositiveInt | None = None
    query: str | None = None
    name: str | None = Field(default=None, max_length=5000)
    brand: str | None = Field(default=None, max_length=5000)
    supplier: str | None = Field(default=None, max_length=5000)
    sellerDetails: Seller | None = None
    price: Price | None = None
    rating: Rating | None = None
    available: bool | None = None
    catalogAvailable: bool | None = None

    def product(self):
        available = (
            self.available if self.available is not None else self.catalogAvailable
        )
        return Product(
            article=str(self.id),
            name=(self.name or "").strip() or None,
            brand=(self.brand or "").strip() or None,
            seller=(self.supplier or "").strip() or None,
            seller_id=self.sellerDetails.id if self.sellerDetails else None,
            available=available,
            price_kopecks=self.price.kopecks()
            if self.price and available is not False
            else None,
            rating=self.rating.value if self.rating else None,
            feedbacks=self.rating.count if self.rating else None,
        )


def parse(rows, count, query, article):
    if not isinstance(rows, list):
        raise TypeError
    reviews = None
    products = {}
    for raw in rows:
        try:
            row = Row.model_validate(raw)
            if row.city != "Moscow" or row.destination != APIFY_DEST:
                continue
            if article:
                if str(row.id) != article or row.requestedProductId not in (
                    None,
                    row.id,
                ):
                    continue
                position = 1
                if position not in products:
                    reviews = review_sample(raw.get("reviews"), article)
            else:
                position = row.position
                if row.query != query or not position or position > count:
                    continue
            products.setdefault(position, row.product())
        except ValueError:
            continue
    unique = {}
    for pos in sorted(products):
        p = products[pos]
        unique.setdefault(p.article, p)
    return list(unique.values()), reviews


class Apify:
    def __init__(self, settings, transport=None):
        self.settings = settings
        self.transport = transport
        self.deadline = None

    async def fetch(self, count, *, query=None, article=None, include_reviews=False):
        source = DETAIL_SOURCE if article else SEARCH_SOURCE
        token = self.settings.apify_token.get_secret_value()
        if not token:
            return source, "Apify — задайте APIFY_TOKEN. Нет данных.", [], None
        remaining = self.settings.apify_timeout_s
        if self.deadline is not None:
            remaining = min(
                remaining, self.deadline - asyncio.get_running_loop().time()
            )
            if remaining <= 0 or (not article and remaining < 10):
                return (
                    source,
                    "Apify — таймаут анализа близок. Новый запуск пропущен.",
                    [],
                    None,
                )
        seconds = math.ceil(remaining)
        budget = min(self.settings.apify_max_charge_usd, round(count * 0.003, 3))
        body = {
            "city": "Moscow",
            "includeReviews": bool(article and include_reviews),
            "includeSellerDetails": bool(article),
            "maxTotalChargeUsd": budget,
            "productIds": [article] if article else [],
            "searchQueries": [query] if query else [],
            "maxItemsPerQuery": count,
        }
        if body["includeReviews"]:
            body["maxReviewsPerProduct"] = 100
        try:
            async with (
                asyncio.timeout(remaining),
                httpx.AsyncClient(
                    base_url=API,
                    headers={"Authorization": "Bearer " + token},
                    trust_env=False,
                    transport=self.transport,
                    timeout=httpx.Timeout(seconds, connect=6),
                ) as client,
            ):
                response = await client.post(
                    f"acts/{ACTOR}/runs",
                    json=body,
                    params={
                        "timeout": seconds,
                        "waitForFinish": seconds,
                        "maxTotalChargeUsd": budget,
                    },
                )
                response.raise_for_status()
                run = Run.model_validate(response.json()["data"])
                if run.status in {"READY", "RUNNING", "TIMING-OUT", "TIMED-OUT"}:
                    raise TimeoutError
                if run.status != "SUCCEEDED":
                    return (
                        source,
                        "Apify — запуск не завершён. Проверьте консоль.",
                        [],
                        None,
                    )
                if not run.defaultDatasetId:
                    raise ValueError
                response = await client.get(
                    f"datasets/{run.defaultDatasetId}/items", params={"limit": count}
                )
                response.raise_for_status()
                rows = response.json()
                items, reviews = parse(rows, count, query, article)
                if not items:
                    return (
                        source,
                        "Apify — нет подходящих данных. Проверьте запрос, регион и формат.",
                        [],
                        None,
                    )
                return source, "200", items, reviews if include_reviews else None
        except (TimeoutError, httpx.TimeoutException):
            reason = "таймаут. Проверьте запуск в консоли перед повтором."
        except httpx.HTTPStatusError as exc:
            reason = f"HTTP {exc.response.status_code}. Проверьте доступ и лимиты."
        except httpx.HTTPError:
            reason = "сбой соединения. Проверьте запуск в консоли."
        except (ValueError, KeyError, TypeError):
            reason = "неожиданный формат ответа. Проверьте версию актора."
        return source, "Apify — нет данных, " + reason, [], None
