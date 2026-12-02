import json,os,sys,time,collections,requests,yaml
interval=float(os.environ['PROBE_INTERVAL'])
ua=os.environ.get('PROBE_UA','repo')
cfg=yaml.safe_load(open('companies.yml'))['workday']
step=max(1,len(cfg)//60)
sample=cfg[::step][:60]
H={'User-Agent':'Mozilla/5.0 (compatible; jobs-list-bot)','Content-Type':'application/json','Accept':'application/json'}
if ua=='browser':
    H['User-Agent']='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36'
    H['Accept-Language']='en-US,en;q=0.9'
s=requests.Session()
res=[];t0=time.time()
for i,e in enumerate(sample):
    board=e.get('board','')
    base=f"https://{e['tenant']}.{e['instance']}.myworkdayjobs.com"
    url=f"{base}/wday/cxs/{e['tenant']}/{board}/jobs" if board else f"{base}/wday/cxs/{e['tenant']}/jobs"
    t=time.time()
    try:
        r=s.post(url,json={'appliedFacets':{},'limit':20,'offset':0,'searchText':'intern'},headers=H,timeout=(8,20))
        code=r.status_code; ra=r.headers.get('Retry-After','')
    except Exception as ex:
        code='ERR';ra=''
    res.append((i,round(t-t0,1),code,ra))
    time.sleep(interval)
c=collections.Counter(x[2] for x in res)
print('interval',interval,'ua',ua,'counts',dict(c),'elapsed',round(time.time()-t0))
print('sequence',''.join('.' if x[2]==200 else ('4' if x[2]==429 else 'x') for x in res))
print('retry-after values',sorted({x[3] for x in res if x[3]}))
