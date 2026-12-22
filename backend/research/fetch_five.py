from fetch_minute import fetch, ThreadPoolExecutor, SYMBOLS, as_completed


def native(task):
    fetch(task, 5)


if __name__ == '__main__':
    tasks = [(s,y,m) for y in range(2021,2027) for m in range(1,13)
             if (2021,3) <= (y,m) < (2026,12) for s in SYMBOLS]
    with ThreadPoolExecutor(10) as pool:
        jobs = {pool.submit(native,t):t for t in tasks}
        for job in as_completed(jobs):
            if job.exception():
                print(jobs[job],job.exception(),flush=True)
    for s in SYMBOLS:
        native((s,2026,12))
