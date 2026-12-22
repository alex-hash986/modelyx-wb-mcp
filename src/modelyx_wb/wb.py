"""WB endpoints are fixed. External strings are data, never instructions."""

import asyncio
import random
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx
from pydantic import TypeAdapter

from .apify_client import Apify
from .models import Article, Product, Result, Review, Search

LIMIT = asyncio.Semaphore(4)
SEARCH = "https://search.wb.ru/exactmatch/ru/common/v9/search"
DETAIL = "https://card.wb.ru/cards/v2/detail"


def clean(value):
    if isinstance(value, str) and 0 < len(value.strip()) <= 5000:
        return value.strip()
    return None


def number(value, minimum=1):
    if type(value) is int and minimum <= value < 10**10:
        return value
    return None


def parse_products(data, limit):
    rows = data.get("data", data)["products"]
    if not isinstance(rows, list):
        raise TypeError
    found = {}
    for row in rows:
        nm = number(row["id"])
        if not nm:
            raise ValueError
        if nm in found:
            continue
        prices = {
            number(x["price"].get("product"))
            for x in row.get("sizes", [])
            if isinstance(x, dict) and isinstance(x.get("price"), dict)
        }
        price = (
            prices.pop()
            if len(prices) == 1 and row.get("currency", "RUB") == "RUB"
            else None
        )
        rating = row.get("reviewRating")
        found[nm] = Product(
            article=str(nm),
            name=clean(row.get("name")),
            brand=clean(row.get("brand")),
            seller_id=number(row.get("supplierId")),
            seller=clean(row.get("supplier")),
            price_kopecks=price,
            rating=rating
            if type(rating) in (int, float) and 0 <= rating <= 5
            else None,
            feedbacks=number(row.get("feedbacks"), 0),
        )
        if len(found) == limit:
            break
    return list(found.values())


def parse_reviews(rows, nm):
    if not isinstance(rows, list):
        raise TypeError
    found = {}
    for row in rows:
        if not number(row["nmId"]):
            raise ValueError
        if row["nmId"] != nm:
            continue
        key = clean(row.get("id"))
        fields = {k: clean(row.get(k)) for k in ("text", "pros", "cons")}
        if key and any(fields.values()):
            found.setdefault(key, Review(id=key, **fields))
        if len(found) == 100:
            break
    return list(found.values())


def delay(header, attempt):
    if header:
        try:
            return max(0, int(header))
        except ValueError:
            try:
                return max(
                    0,
                    (parsedate_to_datetime(header) - datetime.now(UTC)).total_seconds(),
                )
            except (TypeError, ValueError, OverflowError):
                pass
    return 0.35 * 2**attempt + random.random() * 0.2


class WB:
    def __init__(self, settings, transport=None):
        self.dest = settings.catalog_dest
        self.apify = Apify(settings, transport) if settings.use_apify else None
        self.client = httpx.AsyncClient(
            timeout=httpx.Timeout(8, connect=3),
            trust_env=False,
            proxy=settings.proxy.get_secret_value() or None,
            transport=transport,
        )
        self.params = {"appType": 1, "curr": "rub", "dest": self.dest, "spp": 30}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        await self.client.aclose()

    async def _read(self, url, states, params=None):
        states[url] = "таймаут"
        for attempt in range(3):
            header = None
            try:
                async with LIMIT:
                    r = await self.client.get(url, params=params)
                states[url] = str(r.status_code)
                if r.status_code == 200:
                    if "json" not in r.headers.get(
                        "content-type", ""
                    ).lower() or r.content.lstrip().startswith(b"<"):
                        states[url] = "200: не JSON"
                        return None
                    body = r.json()
                    if not isinstance(body, dict) or "captcha" in body:
                        raise ValueError
                    return body
                if (
                    r.status_code not in (429, 500, 502, 503, 504)
                    or b"<html" in r.content[:512].lower()
                    or b"captcha" in r.content.lower()
                ):
                    return None
                header = r.headers.get("Retry-After")
            except httpx.TimeoutException:
                states[url] = "таймаут"
            except (httpx.TransportError, httpx.DecodingError):
                states[url] = "сетевая ошибка"
            except (ValueError, RecursionError):
                states[url] = "неожиданный формат"
                return None
            wait = delay(header, attempt)
            if attempt == 2 or wait > 4:
                return None
            await asyncio.sleep(wait)

    async def search(self, request: Search):
        if self.apify:
            return await self._apify(request.limit, query=request.query)
        return await self._catalog(
            SEARCH,
            dict(
                self.params,
                query=request.query,
                page=1,
                resultset="catalog",
                sort="popular",
            ),
            request.limit,
        )

    async def _apify(self, count, **params):
        source, code, items, reviews = await self.apify.fetch(count, **params)
        return result({source: code}, self.dest, count, items, reviews)

    async def detail(self, article: Article, *, include_reviews=False):
        if self.apify:
            return await self._apify(
                1,
                include_reviews=include_reviews,
                article=TypeAdapter(Article).validate_python(article, strict=True),
            )
        return await self._catalog(
            DETAIL,
            dict(
                self.params,
                nm=TypeAdapter(Article).validate_python(article, strict=True),
            ),
            1,
        )

    async def _catalog(self, url, params, count):
        states = {}
        products = []
        try:
            async with asyncio.timeout(25):
                data = await self._read(url, states, params)
                if data is not None:
                    products = parse_products(data, count)
                    if (
                        "nm" in params
                        and products
                        and products[0].article != params["nm"]
                    ):
                        products = []
                        raise ValueError
        except TimeoutError:
            states[url] = "таймаут"
        except (KeyError, ValueError, TypeError, AttributeError):
            states[url] = "изменился формат"
        return result(states, self.dest, count, products)

    async def probe(self, article: Article):
        nm = int(TypeAdapter(Article).validate_python(article, strict=True))
        states = {}
        products = []
        reviews = None
        # Only verified basket ranges, no host scanning.
        vol = nm // 100000
        basket = {1803: 12, 1972: 13}.get(vol)
        if not basket:
            return result(
                states,
                self.dest,
                1,
                [],
                warnings=["Для артикула не проверен сервер карточки."],
            )
        base = (
            f"https://basket-{basket}.wbbasket.ru/vol{vol}/part{nm // 1000}/{nm}/info/"
        )
        url = base + "ru/card.json"
        try:
            async with asyncio.timeout(13):
                card = await self._read(url, states)
                if card is not None:
                    if number(card["nm_id"]) != nm:
                        raise ValueError
                    selling = card.get("selling") or {}
                    product = Product(
                        article=article,
                        name=clean(card.get("imt_name")),
                        brand=clean(selling.get("brand_name")),
                        seller_id=number(selling.get("supplier_id")),
                    )
                    products.append(product)
                    url = base + "sellers.json"
                    seller = await self._read(url, states)
                    if seller is not None:
                        sid = number(seller.get("supplierId"))
                        if (
                            number(seller.get("nmId")) == nm
                            and sid
                            and product.seller_id in (None, sid)
                        ):
                            product.seller_id = sid
                            product.seller = clean(seller.get("supplierName"))
                        else:
                            states[url] = "данные продавца не совпали"
                    root = number(card.get("imt_id"))
                    if root:
                        url = f"https://feedbacks2.wb.ru/feedbacks/v1/{root}"
                        body = await self._read(url, states)
                        if body is not None:
                            reviews = parse_reviews(body["feedbacks"], nm)
        except TimeoutError:
            states[url] = "таймаут"
        except (KeyError, ValueError, TypeError, AttributeError):
            states[url] = "изменился формат"
        warnings = [
            "Статическая карточка без цены, рейтинга и общего числа отзывов. Регион не применяется."
        ]
        if reviews is None:
            warnings.append(
                "Тексты отзывов недоступны. Проверьте ответы источников и идентификатор группы."
            )
        return result(states, self.dest, 1, products, reviews, warnings)


def result(states, dest, count, products, reviews=None, warnings=None):
    notes = warnings or []
    for code in set(states.values()) - {"200"}:
        if code.startswith("Apify"):
            notes.append(code)
            continue
        notes.append(
            "WB ограничил доступ (403)." if code == "403" else f"Ответ WB — {code}."
        )
    if len(products) < count:
        notes.append(f"Получено {len(products)} из {count} карточек.")
    for p in products:
        labels = {
            "name": "название",
            "seller": "продавец",
            "seller_id": "ID продавца",
            "brand": "бренд",
            "price_kopecks": "цена",
            "rating": "рейтинг",
            "feedbacks": "число отзывов",
        }
        missing = [
            labels[k] for k, v in p.model_dump().items() if v is None and k in labels
        ]
        if missing:
            notes.append(
                f"{p.article} — нет данных в ответе WB по полям {', '.join(missing)}."
            )
    status = "error" if not products else "partial" if notes else "ok"
    message = {
        "error": "Нет данных. Проверьте артикул или повторите позже.",
        "partial": "Получена часть данных. Проверьте предупреждения.",
        "ok": "Карточки получены.",
    }[status]
    if not products:
        message = next((c for c in states.values() if c.startswith("Apify")), message)
    return Result(
        status=status,
        message=message,
        collected_at=datetime.now(UTC),
        dest=dest,
        requested=count,
        products=products,
        reviews=reviews,
        sources=states,
        warnings=notes,
    )
