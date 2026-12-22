"""Download public USDT-M data for audit_breakout.py. No API key required."""
import json
import time

import requests

from audit_breakout import CACHE, END, START, SYMBOLS


def download(session, symbol, kind, cursor, limit):
    while cursor < END:
        path = CACHE / f"{symbol}-{kind}-{cursor}.json"
        if not path.exists():
            params = dict(symbol=symbol, startTime=cursor, endTime=END - 1, limit=limit)
            if kind == "klines":
                params["interval"] = "1h"
            for attempt in range(4):
                response = session.get(f"https://fapi.binance.com/fapi/v1/{kind}", params=params, timeout=30)
                if response.status_code != 429 or attempt == 3:
                    response.raise_for_status()
                    break
                time.sleep(max(60, int(response.headers.get("Retry-After", "60"))))
            rows = response.json()
            if not rows:
                raise ValueError(f"Empty page for {symbol} {kind} {cursor}")
            path.write_text(json.dumps(rows))
            time.sleep(0.5)
        else:
            rows = json.loads(path.read_text())
        if len(rows) < limit:
            break
        cursor = rows[-1][6] + 1 if kind == "klines" else rows[-1]["fundingTime"] + 1


if __name__ == "__main__":
    CACHE.mkdir(exist_ok=True)
    with requests.Session() as session:
        for symbol in SYMBOLS:
            download(session, symbol, "klines", 1669852800000, 1500)
            download(session, symbol, "fundingRate", START, 1000)
            print(symbol, "cached")
