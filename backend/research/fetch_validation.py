"""Fetch an earlier validation period into a separate cache."""
import requests
import fetch_breakout as fetch
from audit_breakout import CACHE, START, SYMBOLS

WARM = 1609459200000  # January 2021
FIRST = 1614556800000  # March 2021
OLD = CACHE.parent / "trend-validation-2021"

if __name__ == "__main__":
    fetch.CACHE, fetch.END = OLD, START
    OLD.mkdir(exist_ok=True)
    with requests.Session() as session:
        for symbol in SYMBOLS:
            fetch.download(session, symbol, "klines", WARM, 1500)
            fetch.download(session, symbol, "fundingRate", FIRST, 1000)
            print(symbol, flush=True)
