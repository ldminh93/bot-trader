"""Public Binance USD-M archive, UTC. Cache only OHLC, never credentials."""
import io
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, UTC
import numpy as np
import requests
from audit_breakout import CACHE, SYMBOLS, END

ROOT = CACHE.parent / "breakout-minute"
LOCAL = threading.local()
M = 60000


def month_bounds(year, month):
    start = int(datetime(year, month, 1, tzinfo=UTC).timestamp()*1000)
    end = int(datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=UTC).timestamp()*1000)
    return start, min(end, END)


def request(url, **kwargs):
    if not hasattr(LOCAL, "session"):
        LOCAL.session = requests.Session()
    for attempt in range(4):
        try:
            r = LOCAL.session.get(url, timeout=35, **kwargs)
            if r.status_code == 429:
                time.sleep(max(60, int(r.headers.get("Retry-After", "60"))))
            r.raise_for_status()
            return r
        except requests.RequestException:
            if attempt == 3:
                raise
            time.sleep(2**attempt)


def fetch(task, interval=1):
    symbol, year, month = task
    stamp = f"{year}-{month:02}"
    folder = ROOT if interval == 1 else ROOT / f"{interval}m"
    folder.mkdir(exist_ok=True)
    unit = interval*M
    path = folder / f"{symbol}-{stamp}.npy"
    if path.exists():
        return
    start, end = month_bounds(year, month)
    if stamp == "2026-12":
        rows = []
        for cursor in range(start, end, 1500*unit):
            rows.extend(request("https://fapi.binance.com/fapi/v1/klines", params=dict(
                symbol=symbol, interval=f"{interval}m", startTime=cursor, endTime=end-1, limit=1500)).json())
            time.sleep(0.45)
        data = np.array([r[:5] for r in rows], dtype=float)
    else:
        url = f"https://data.binance.vision/data/futures/um/monthly/klines/{symbol}/{interval}m/{symbol}-{interval}m-{stamp}.zip"
        with zipfile.ZipFile(io.BytesIO(request(url).content)) as z:
            raw = z.read(z.namelist()[0])
        data = np.loadtxt(io.BytesIO(raw), delimiter=",", usecols=range(5), skiprows=int(not raw[:1].isdigit()))
    missing = np.setdiff1d(np.arange(start,end,unit),data[:,0])
    if len(missing):
        chunks = np.split(missing,np.flatnonzero(np.diff(missing) != unit)+1)
        for chunk in chunks:
            for cursor in range(int(chunk[0]),int(chunk[-1])+1,1500*unit):
                page = request("https://fapi.binance.com/fapi/v1/klines",params=dict(
                    symbol=symbol,interval=f"{interval}m",startTime=cursor,endTime=int(chunk[-1])+unit-1,limit=1500)).json()
                data = np.vstack((data,np.array([r[:5] for r in page],dtype=float)))
        data = data[data[:,0].argsort()]
    if not np.array_equal(data[:,0], np.arange(start, end, unit)):
        raise ValueError(f"minute gap {stamp} {symbol}: {len(data)}")
    tmp = path.with_suffix(".part.npy")
    np.save(tmp, data[:,1:].copy())
    tmp.replace(path)


if __name__ == "__main__":
    ROOT.mkdir(exist_ok=True)
    tasks = [(s, y, m) for y in range(2026, 2020, -1) for m in range(1,13)
             if (y,m) >= (2021,3) and (y,m) != (2026,12) for s in SYMBOLS]
    with ThreadPoolExecutor(8) as pool:
        jobs = {pool.submit(fetch, task):task for task in tasks}
        for i, job in enumerate(as_completed(jobs)):
            if job.exception():
                print(jobs[job], job.exception(), flush=True)
            if i % 100 == 99:
                print(i+1, flush=True)
