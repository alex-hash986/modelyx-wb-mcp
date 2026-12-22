import os

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, SecretStr


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    port: int = Field(ge=1, le=65535)
    dest: int = Field(ge=-2147483648, le=2147483647)
    token: SecretStr
    proxy: SecretStr
    public: SecretStr
    secret: SecretStr
    host: str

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
            raise ValueError("Проверьте PORT, WB_DEST и WB_PROXY_URL") from None
