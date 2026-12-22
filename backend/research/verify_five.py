"""Independent cross-check against native 5m for one distinct month per pair."""
from fetch_minute import ROOT, SYMBOLS, np, request, io, zipfile, month_bounds, M

for i,s in enumerate(SYMBOLS,1):
    stamp = f'2025-{i:02}'
    a = np.load(ROOT/f'{s}-{stamp}.npy').reshape(-1,5,4)
    b = np.column_stack((a[:,0,0],a[:,:,1].max(1),a[:,:,2].min(1),a[:,-1,3]))
    url = f'https://data.binance.vision/data/futures/um/monthly/klines/{s}/5m/{s}-5m-{stamp}.zip'
    with zipfile.ZipFile(io.BytesIO(request(url).content)) as z:
        raw = z.read(z.namelist()[0])
    data = np.loadtxt(io.BytesIO(raw),delimiter=',',usecols=range(5),skiprows=int(not raw[:1].isdigit()))
    start,end = month_bounds(2025,i)
    assert np.array_equal(data[:,0],np.arange(start,end,5*M))
    before = int((b!=data[:,1:]).any(1).sum())
    for f in ROOT.glob(f'fix-{s}-*.npy'):
        ts = int(f.stem.split('-')[-1])
        if start <= ts < end:
            k = (ts-start)//(5*M)
            a[k:k+12] = np.load(f).reshape(-1,5,4)
    b = np.column_stack((a[:,0,0],a[:,:,1].max(1),a[:,:,2].min(1),a[:,-1,3]))
    print(s,stamp,len(b),before,int((b!=data[:,1:]).any(1).sum()))
