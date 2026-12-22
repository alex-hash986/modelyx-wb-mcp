import asyncio
import logging
import re
import time
from contextlib import suppress

from fastmcp.server.middleware import Middleware

log = logging.getLogger("modelyx_wb")


def connect(settings):
    if not settings.public or not settings.secret:
        return None
    if settings.host not in {
        "https://cloud.langfuse.com",
        "https://us.cloud.langfuse.com",
    }:
        log.warning("Адрес Langfuse не разрешён")
        return None
    try:
        from langfuse import Langfuse

        return Langfuse(
            public_key=settings.public.get_secret_value(),
            secret_key=settings.secret.get_secret_value(),
            base_url=settings.host,
            timeout=15,
        )
    except Exception:  # noqa: BLE001 - optional SDK must not prevent startup
        log.warning("Трассировка недоступна")
        return None


def completeness(name, data, action=None):
    """Score structured fields locally. Never forward product rows to Langfuse."""
    if not data or data.get("status") == "error":
        return 0.0
    if name == "wb_weekly" and action == "disable":
        return float(data.get("enabled") is False)
    requested = data.get("requested") or 0
    if not requested:
        return 0.0
    products = (data.get("products") or [])[:requested]

    def coverage(fields):
        return sum(p.get(k) not in (None, "") for p in products for k in fields) / (
            requested * len(fields)
        )

    def texts(sample):
        return bool(sample and (sample.get("sample") or 0) > 0)

    if name == "wb_search":
        return coverage(
            ("name", "brand", "price_kopecks", "rating", "feedbacks", "seller")
        )
    if name == "wb_compare":
        reviews = data.get("reviews") or {}
        samples = (
            sum(texts(reviews.get(p.get("article"))) for p in products) / requested
        )
        return (3 * coverage(("price_kopecks", "rating", "feedbacks")) + samples) / 4
    if name == "wb_analyze":
        return (
            bool(data.get("card"))
            + texts(data.get("reviews"))
            + len(products) / requested
        ) / 3
    if name in {"wb_report", "wb_weekly"}:
        m = data.get("metrics") or {}
        stats = (
            sum(m.get(k) is not None for k in ("min_rub", "median_rub", "max_rub")) / 3
        )
        sellers = min(5, len(m.get("sellers") or [])) / 5
        parts = [
            len(products) / requested,
            coverage(("price_kopecks",)) * stats,
            min(1, (m.get("seller_pairs") or 0) / requested) * sellers,
            bool(data.get("excel")),
        ]
        if name == "wb_weekly":
            if action == "run":
                parts.extend([bool(data.get("saved")), data.get("diff") is not None])
            elif action in (None, "enable"):
                parts.append(bool(data.get("enabled") and data.get("next_run")))
        return sum(parts) / len(parts)
    if name == "wb_probe":
        parts = [bool(products), bool(data.get("review_sample"))]
        if data.get("search_query"):
            parts.extend(
                [bool(data.get("search_count")), bool(data.get("price_kopecks"))]
            )
        return sum(parts) / len(parts)
    return 0.0


class Trace(Middleware):
    def __init__(self, client):
        self.client = client
        self._pending = False
        self._worker = None

    def schedule_flush(self):
        self._pending = True
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._drain())

    async def _drain(self):
        while self._pending:
            self._pending = False
            try:
                await asyncio.to_thread(self.client.flush)
            except Exception:  # noqa: BLE001 - optional exporter
                log.warning("Ошибка отправки в Langfuse")

    async def finish(self):
        if self.client:
            self.schedule_flush()
            await self._worker

    async def on_call_tool(self, context, call_next):
        start = time.monotonic()
        args = context.message.arguments or {}
        article = args.get("article")
        inputs = (
            {"article": article}
            if isinstance(article, str) and re.fullmatch("[1-9][0-9]{0,9}", article)
            else {"invalid": True}
        )
        name = (
            context.message.name
            if context.message.name
            in {
                "wb_search",
                "wb_compare",
                "wb_analyze",
                "wb_report",
                "wb_weekly",
                "wb_probe",
            }
            else "unknown"
        )
        if name not in {"wb_probe", "wb_analyze"}:
            inputs = {"argument_count": len(args)}
        span = None
        if self.client:
            with suppress(Exception):
                span = self.client.start_observation(
                    name=name, as_type="tool", input=inputs
                )
        score = 0.0
        output = {"status": "error", "error": "Ошибка инструмента или параметров"}
        try:
            response = await call_next(context)
            if response.structured_content and not response.is_error:
                with suppress(TypeError, ValueError, AttributeError, KeyError):
                    score = completeness(
                        name, response.structured_content, args.get("action")
                    )
                output = {
                    k: v
                    for k, v in response.structured_content.items()
                    if k
                    in {
                        "status",
                        "sources",
                        "received",
                        "requested",
                        "cached",
                        "saved",
                        "enabled",
                    }
                }
            return response
        finally:
            meta = {
                "latency_ms": round((time.monotonic() - start) * 1000),
                "wb_status": output.get("sources", {}),
            }
            log.info(
                "%s input=%s status=%s cached=%s latency_ms=%s trace_id=%s",
                name,
                inputs,
                output.get("status"),
                output.get("cached"),
                meta["latency_ms"],
                getattr(span, "trace_id", None),
            )
            if span:
                try:
                    span.update(
                        output=output,
                        metadata=meta,
                        level={"error": "ERROR", "partial": "WARNING"}.get(
                            output.get("status"), "DEFAULT"
                        ),
                    )
                    span.update_trace(
                        name=name, input=inputs, output=output, metadata=meta
                    )
                    span.score_trace(
                        name="completeness",
                        value=score,
                    )
                except Exception:  # noqa: BLE001 - never expose transport errors
                    log.warning("Langfuse не обновил наблюдение или оценку")
                try:
                    span.end()
                    self.schedule_flush()
                except Exception:  # noqa: BLE001 - never expose transport errors
                    log.warning("Langfuse не завершил наблюдение")
