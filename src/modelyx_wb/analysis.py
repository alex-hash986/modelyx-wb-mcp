import re
from collections import Counter
from statistics import median
from typing import Literal

from pydantic import AwareDatetime, Field, PositiveInt

from .models import Article, Product, Strict


class Topics(Strict):
    sample: int | None
    praise: dict[str, PositiveInt] | None
    criticism: dict[str, PositiveInt] | None
    excerpts: list[str]


class Seller(Strict):
    id: PositiveInt | None
    name: str | None
    feedbacks: int = Field(ge=0)


class Metrics(Strict):
    prices: int = Field(ge=0, le=50)
    seller_pairs: int = Field(ge=0, le=50)
    min_rub: float | None = Field(gt=0)
    median_rub: float | None = Field(gt=0)
    max_rub: float | None = Field(gt=0)
    sellers: list[Seller] | None


class Delta(Strict):
    price_kopecks: int | None
    rating: float | None
    feedbacks: int | None
    position: int | None = None


class Changes(Strict):
    previous: AwareDatetime
    prices_rub: dict[str, float] | None
    seller_ids_before: list[int] | None
    seller_ids_after: list[int] | None
    entered: list[Article]
    exited: list[Article] | None
    common: dict[Article, Delta]


class Answer(Strict):
    status: Literal["ok", "partial", "error"]
    message: str
    collected_at: AwareDatetime
    dest: int
    currency: Literal["RUB"] = "RUB"
    requested: int = Field(ge=1, le=50)
    received: int = Field(ge=0, le=50)
    sources: dict[str, str]
    warnings: list[str]
    products: list[Product] | None
    query: str | None = None


class Comparison(Answer):
    mine: Product | None
    competitor: Product | None
    reviews: dict[Article, Topics]
    mine_minus_competitor: Delta | None


class Analysis(Answer):
    card: Product | None
    reviews: Topics


class Report(Answer):
    metrics: Metrics
    diff: Changes | None = None
    excel: str | None = None
    next_run: AwareDatetime | None = None
    enabled: bool | None = None
    saved: bool = False


def subtract(a, b):
    return round(a - b, 4) if a is not None and b is not None else None


def delta(a, b, position=None):
    return Delta(
        position=position,
        **{
            k: subtract(getattr(a, k), getattr(b, k))
            for k in ("price_kopecks", "rating", "feedbacks")
        },
    )


def metrics(items):
    prices = [p.price_kopecks for p in items if p.price_kopecks is not None]
    totals = Counter()
    names = {}
    pairs = 0
    for p in items:
        key = p.seller_id or " ".join((p.seller or "").casefold().split())
        if key and p.feedbacks is not None:
            pairs += 1
            totals[key] += p.feedbacks
            if p.seller:
                names[key] = p.seller
    top = sorted(totals, key=lambda i: (-totals[i], isinstance(i, str), i))[:5]
    return Metrics(
        prices=len(prices),
        seller_pairs=pairs,
        sellers=[
            Seller(
                id=i if isinstance(i, int) else None,
                name=names.get(i),
                feedbacks=totals[i],
            )
            for i in top
        ]
        or None,
        **{
            k: fn(prices) / 100 if prices else None
            for k, fn in (("min_rub", min), ("median_rub", median), ("max_rub", max))
        },
    )


def compare_reports(now, old):
    a, b = now.metrics, old.metrics

    def index(report):
        return {p.article: (i, p) for i, p in enumerate(report.products, 1)}

    new, base = index(now), index(old)
    sellers = a.seller_pairs == b.seller_pairs == 50 and all(
        s.id is not None for m in (a, b) for s in m.sellers or []
    )
    return Changes(
        previous=old.collected_at,
        prices_rub={
            k: subtract(getattr(a, k), getattr(b, k))
            for k in ("min_rub", "median_rub", "max_rub")
        }
        if a.prices == b.prices == 50
        else None,
        seller_ids_before=[s.id for s in b.sellers] if sellers else None,
        seller_ids_after=[s.id for s in a.sellers] if sellers else None,
        entered=[k for k in new if k not in base],
        exited=[k for k in base if k not in new] if len(new) == 50 else None,
        common={
            k: delta(p, base[k][1], i - base[k][0])
            for k, (i, p) in new.items()
            if k in base
        },
    )


THEMES = {
    "качество": "качеств|брак|сборк",
    "упаковка": "упаков|упакован",
    "доставка": "достав|приш[её]л",
    "внешний вид": "красив|дизайн|цвет",
    "удобство": "удоб",
    "цена": "цен[аыуе]|дорог",
    "температура": "тепл|горяч|остыва|холод",
    "герметичность": "протек|теч[её]т|герметич",
    "подсветка": "свет|ярк",
    "размер": "размер|объ[её]м",
    "прочность": "прочн|разби|слом|хруп",
}


def topics(rows):
    quotes = []

    def count(field, label):
        counts = Counter()
        for r in rows or []:
            text = getattr(r, field)
            if not text:
                continue
            fragment = re.sub(r"\S*(?:@|https?://|\d)\S*", "…", text)
            fragment = re.sub(
                r"\b[А-ЯЁ][а-яё]+", lambda m: m[0] if m.start() == 0 else "…", fragment
            )
            fragment = " ".join(fragment.split())[:110]
            matches = [
                key
                for key, pattern in THEMES.items()
                if re.search(pattern, text.lower())
            ]
            counts.update(matches)
            if (
                fragment.strip(" …")
                and len(quotes) < 12
                and sum(q.startswith(label) for q in quotes) < 4
            ):
                quotes.append(label + " " + fragment)
        return dict(counts.most_common(6)) or None

    pros = count("pros", "Плюсы")
    cons = count("cons", "Минусы")
    count("text", "Текст")
    return Topics(
        sample=len(rows) if rows is not None else None,
        praise=pros,
        criticism=cons,
        excerpts=quotes,
    )


def phrase(p):
    if not p or not p.name:
        return None
    name = (
        re.sub(re.escape(p.brand), " ", p.name, flags=re.IGNORECASE)
        if p.brand
        else p.name
    )
    name = re.sub(r"^\s*\d{5,}\s+", "", name)
    parts = [part.strip() for part in name.split(",") if part.strip()]
    if len(parts) > 1 and re.search(r"\d", parts[1]):
        return " ".join(parts[:2])[:150]
    return " ".join(name.split()[:8])[:150] or None
