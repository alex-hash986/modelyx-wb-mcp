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
        output = {"status": "error", "error": "Ошибка инструмента или параметров"}
        try:
            response = await call_next(context)
            if response.structured_content and not response.is_error:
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
                        value={"ok": 1.0, "partial": 0.5}.get(
                            output.get("status"), 0.0
                        ),
                    )
                except Exception:  # noqa: BLE001 - never expose transport errors
                    log.warning("Langfuse не обновил наблюдение или оценку")
                try:
                    span.end()
                    self.schedule_flush()
                except Exception:  # noqa: BLE001 - never expose transport errors
                    log.warning("Langfuse не завершил наблюдение")
