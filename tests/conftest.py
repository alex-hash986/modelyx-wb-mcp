"""Isolate all tests before any module-level Settings.load()."""

import os

os.environ["PYTHON_DOTENV_DISABLED"] = "1"
for key in (
    "APIFY_TOKEN",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
    "WB_PROXY_URL",
    "MCP_TOKEN",
):
    os.environ[key] = ""
os.environ["WB_PROVIDER"] = "direct"
os.environ["APIFY_TIMEOUT_S"] = "60"
os.environ["APIFY_MAX_CHARGE_USD"] = "0.15"
