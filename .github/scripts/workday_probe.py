import os,time,collections,requests,yaml
phases=[float(x) for x in os.environ['PROBE_PHASES'].split(',')]
cfg=yaml.safe_load(open('companies.yml'))['workday']
H={'User-Agent':'Mozilla/5.0 (compatible; job-scraper/1.0)','Content-Type':'application/json','Accept':'application/json'}
s=requests.Session()
for ph,interval in enumerate(phases):
    sample=cfg[ph*40:(ph+1)*40]
    seq=[];t0=time.time()
    for e in sample:
        board=e.get('board','')
        base=f"https://{e['tenant']}.{e['instance']}.myworkdayjobs.com"
        url=f"{base}/wday/cxs/{e['tenant']}/{board}/jobs" if board else f"{base}/wday/cxs/{e['tenant']}/jobs"
        try:
            r=s.post(url,json={'appliedFacets':{},'limit':20,'offset':0,'searchText':'intern'},headers=H,timeout=(8,20))
            seq.append('.' if r.status_code==200 else ('4' if r.status_code==429 else 'x'))
        except Exception:
            seq.append('x')
        time.sleep(interval)
    c=collections.Counter(seq)
    print('phase',ph,'interval',interval,'ok',c['.'],'429',c['4'],'other',c['x'],'elapsed',round(time.time()-t0),flush=True)
    print('sequence',''.join(seq),flush=True)
    time.sleep(60)
