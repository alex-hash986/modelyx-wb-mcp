import os
from typing import Literal

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, SecretStr

APIFY_DEST = 1259570991  # Moscow, observed actor destination


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    port: int = Field(ge=1, le=65535)
    dest: int = Field(ge=-2147483648, le=2147483647)
    token: SecretStr
    proxy: SecretStr
    public: SecretStr
    secret: SecretStr
    host: str
    apify_token: SecretStr = SecretStr("")
    wb_provider: Literal["auto", "direct", "apify"] = "auto"
    apify_timeout_s: int = Field(default=60, ge=10, le=120)
    apify_max_charge_usd: float = Field(default=0.15, gt=0, le=0.15)

    @property
    def use_apify(self):
        return self.wb_provider == "apify" or (
            self.wb_provider == "auto" and bool(self.apify_token.get_secret_value())
        )

    @property
    def catalog_dest(self):
        return APIFY_DEST if self.use_apify else self.dest

    @classmethod
    def load(cls):
        load_dotenv(".env")

        def env(key):
            return os.getenv(key, "").strip()

        try:
            proxy = env("WB_PROXY_URL")
            if proxy:
                HttpUrl(proxy)
            return cls(
                apify_token=SecretStr(env("APIFY_TOKEN")),
                wb_provider=env("WB_PROVIDER") or "auto",
                apify_timeout_s=int(env("APIFY_TIMEOUT_S") or 60),
                apify_max_charge_usd=float(env("APIFY_MAX_CHARGE_USD") or 0.15),
                port=int(env("PORT") or 8000),
                dest=int(env("WB_DEST") or -1257786),
                token=SecretStr(env("MCP_TOKEN")),
                proxy=SecretStr(proxy),
                public=SecretStr(env("LANGFUSE_PUBLIC_KEY")),
                secret=SecretStr(env("LANGFUSE_SECRET_KEY")),
                host=(
                    env("LANGFUSE_BASE_URL")
                    or env("LANGFUSE_HOST")
                    or "https://cloud.langfuse.com"
                ).rstrip("/"),
            )
        except ValueError:
            raise ValueError("Проверьте PORT, настройки WB и Apify") from None
