from fetch_minute import *
for s in SYMBOLS:
    fetch((s,2026,12))
    print(s,flush=True)
