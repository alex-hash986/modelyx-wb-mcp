import os
import re
import secrets
import time
from pathlib import Path

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

TTL = 86400
TOKEN = r"[a-f0-9]{48}"


def directory():
    path = Path(
        os.getenv("DATA_DIR")
        or ("/data" if os.getenv("RAILWAY_ENVIRONMENT_ID") else ".data")
    )
    if os.getenv("RAILWAY_ENVIRONMENT_ID") and not path.is_dir():
        raise OSError
    path.mkdir(exist_ok=True, parents=True)
    return path


def cleanup():
    for f in directory().glob("*.xlsx"):
        if re.fullmatch(TOKEN, f.stem) and time.time() - f.stat().st_mtime >= TTL:
            f.unlink(missing_ok=True)


def row(sheet, *values):
    sheet.append(
        [
            "нет данных"
            if v is None
            else ILLEGAL_CHARACTERS_RE.sub("", v)
            if isinstance(v, str)
            else v
            for v in values
        ]
    )
    for cell in sheet[sheet.max_row]:
        if isinstance(cell.value, str):
            cell.data_type = "s"


def export(report):
    base = (
        os.getenv("PUBLIC_BASE_URL")
        or "https://" + os.getenv("RAILWAY_PUBLIC_DOMAIN", "")
    ).rstrip("/")
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+(:\d+)?", base):
        raise ValueError
    book = Workbook()
    s = book.active
    s.title = "Сводка"
    m = report.metrics
    row(s, "Запрос WB", report.query)
    row(s, "Сбор UTC", report.collected_at.isoformat(), "Регион", report.dest)
    row(
        s,
        "Карточек из 50",
        report.received,
        "Цен",
        m.prices,
        "Продавец и отзывы",
        m.seller_pairs,
    )
    row(s, "Минимум ₽", "Медиана ₽", "Максимум ₽")
    row(s, m.min_rub, m.median_rub, m.max_rub)
    row(
        s,
        "ID продавца",
        "Продавец",
        "Сумма отзывов карточек (варианты могут пересекаться)",
    )
    for seller in m.sellers or []:
        row(s, seller.id, seller.name, seller.feedbacks)
    row(
        s, "Первые уникальные артикулы в порядке выдачи источника. Цены только по известным значениям."
    )
    row(s, report.message)
    for warning in report.warnings:
        row(s, warning)
    for url, state in report.sources.items():
        row(s, url, state)
    cards = book.create_sheet("Карточки")
    row(
        cards,
        "Место",
        "Артикул",
        "Название",
        "Бренд",
        "ID продавца",
        "Продавец",
        "Цена ₽",
        "Рейтинг",
        "Отзывы",
        "Ссылка WB",
    )
    for i, p in enumerate(report.products or [], 1):
        url = f"https://www.wildberries.ru/catalog/{p.article}/detail.aspx"
        row(
            cards,
            i,
            p.article,
            p.name,
            p.brand,
            p.seller_id,
            p.seller,
            p.price_kopecks / 100 if p.price_kopecks else None,
            p.rating,
            p.feedbacks,
            url,
        )
        link = cards.cell(i + 1, 10)
        link.hyperlink = url
        link.style = "Hyperlink"
    if d := report.diff:
        changes = book.create_sheet("Изменения")
        row(
            changes,
            "Текущее минус предыдущее",
            d.previous.isoformat(),
            report.collected_at.isoformat(),
        )
        for k, v in d.model_dump(exclude={"common", "previous"}).items():
            row(changes, k, str(v) if v is not None else None)
        row(changes, "Артикул", "Место Δ", "Цена Δ (коп.)", "Рейтинг Δ", "Отзывы Δ")
        for article, x in d.common.items():
            row(changes, article, x.position, x.price_kopecks, x.rating, x.feedbacks)
    for sheet in book:
        sheet.freeze_panes = "A2"
        for col in sheet.columns:
            sheet.column_dimensions[col[0].column_letter].width = min(
                75, max(len(str(c.value)) for c in col) + 4
            )
    token = secrets.token_hex(24)
    book.save(directory() / f"{token}.xlsx")
    return base + "/reports/" + token
