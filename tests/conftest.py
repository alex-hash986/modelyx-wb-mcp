"""Isolate all tests before any module-level Settings.load()."""
import os

os.environ["APIFY_TOKEN"] = ""
os.environ["WB_PROVIDER"] = "direct"
os.environ["APIFY_TIMEOUT_S"] = "60"
os.environ["APIFY_MAX_CHARGE_USD"] = "0.15"
