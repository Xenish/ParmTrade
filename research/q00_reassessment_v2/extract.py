"""Extract only named, previously consumed historical runs; no production imports."""
import ast
import csv
import hashlib
import io
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
import numpy as np
import subprocess

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BLOCKS = {'J23':'23-25temmuzabacktestaValpha', 'J25':'25-28 temmuzBacktestValpha','A14':'14-18AgustosBacktestValpha'}
M = 60000
FEATURES = 'priceChange1hPct atrPct1h relativeVolume15m normalizedMove1h futuresRvol15mNow takerBuyShare15mPct takerBuyShare1hPct openInterestChange1hPct oiAcceleration15 fundingRatePct quoteVolume24h spotRvol15m cvdDeltaRatio1hPct breakoutExtensionAtr barsSinceBreakout'.split()
INPUTS = {}
def data(path):
    if path not in INPUTS:
        INPUTS[path] = hashlib.sha256(path.read_bytes()).hexdigest()
    return path
def rows(p):
    with data(p).open('rb') as f:
        if p.suffix == '.zst':
            with subprocess.Popen(['zstd','-qdc'],stdin=f,stdout=subprocess.PIPE) as proc:
                for line in proc.stdout: yield json.loads(line)
                assert proc.wait()==0
        else:
            for line in f: yield json.loads(line)
def save(name,obj):
    (HERE/name).write_text(json.dumps(obj,allow_nan=False,indent=2)+'\n')
def csvout(name,rs):
    with (HERE/name).open('w',newline='') as f:
        w=csv.DictWriter(f,sorted(set().union(*(r.keys() for r in rs))))
        w.writeheader();w.writerows(rs)
def utc(t):
    return datetime.fromtimestamp(t/1000,timezone.utc).isoformat()
def num(x):
    return x is not None and np.isfinite(x)
def pct(x,y):
    return 100*(x/y-1) if num(x) and num(y) and y>0 else None
def subtract(x,y):
    return x-y if num(x) and num(y) else None
def freeze():
    src=data(ROOT/'live_operation.py')
    return {n.targets[0].id:ast.literal_eval(n.value) for n in ast.parse(src.read_text()).body if isinstance(n,ast.Assign) and isinstance(n.targets[0],ast.Name) and n.targets[0].id.startswith('MOVEMENT_')}
def barrier(bs,px,d,k):
    for i,b in enumerate(bs,1):
        win = b['high']>=px*(1+k) if d==1 else b['low']<=px*(1-k)
        lose = b['low']<=px*(1-k) if d==1 else b['high']>=px*(1+k)
        if win or lose: return (-1 if lose else 1)*k*10000, i*5, ('BOTH' if win and lose else 'SL' if lose else 'TP')
    return d*pct(bs[-1]['close'],px)*100,len(bs)*5,'TIME'
def extract(block,folder,model):
    base=ROOT/'backtest_runs'/folder
    meta=json.loads(data(base/'run_metadata.json').read_bytes())
    hist=json.loads(data(base/'lifecycle_history.json').read_bytes())['signals']
    ids={r['signalId']:r for r in hist}
    assert len(ids)==len(hist)
    timestamps=[r['signalTimeMs'] for r in hist]
    wants=defaultdict(set)
    for r in hist:
        for age in range(-120,1,15): wants[r['signalTimeMs']+age*M].add(r['symbol'])
    panel={}; control=[]; last_panel={}; panel_counts=Counter()
    for tick in rows(base/'research_market_context/market_panel.jsonl'):
        t=tick['effectiveTimeMs'];ref=tick['marketPanelChunkRef']['sha256'];assert re.fullmatch('[a-f0-9]{64}',ref)
        fp=base/'research_payload_store/blobs'/ref[:2]/(ref+'.json.zst')
        with data(fp).open('rb') as f:
            raw=subprocess.check_output(['zstd','-qdc'],stdin=f)
        assert hashlib.sha256(raw).hexdigest()==ref
        for r in json.loads(raw):
            assert r['featureCutoffTimeMs']<=t and r['effectiveTimeMs']==t
            s=r['symbol']
            panel_counts['rows']+=1
            for key in ['openInterest','spotReturn15mPct']:
                if r.get(key) is None:panel_counts[key+'Missing']+=1
            if s in wants[t]: panel[s,t]=r
            # Prospective same-symbol panel control: first upward crossing of RVOL=1.5,
            # subject only to liquid membership. Assess 15m return on next available tick.
            old=last_panel.get(s)
            if old and old[0]==t-15*M and old[2] and num(r['return15mPct']):control.append((s,t-15*M,r['return15mPct']))
            curr=r.get('rvol15m')
            cross=bool(old and old[0]==t-15*M and num(old[1]) and num(curr) and old[1]<1.5<=curr and r['liquidUniverseEligible'])
            last_panel[s]=(t,curr,cross)
    contexts={r['analysisTimeMs']:r for r in rows(base/'research_market_context/market_context_summary.jsonl')}
    scan=list((r['effectiveTimeUtc'],r['status'],len(r['matchedResults']),len(r['uncertainSymbols'])) for r in rows(base/'timeline.jsonl.zst'))
    feature={}; at15={}; nstage=0
    for r in rows(base/'post_entry_feature_path.jsonl.zst'):
        nstage+=1
        if r['minutesSinceEntry']==15:
            assert r['analysisTimeMs']==r['entryTimeMs']+15*M
            at15[r['lifecycleId']]=r['features']
        if r['minutesSinceEntry']==0:
            assert r['analysisTimeMs']==r['entryTimeMs'] and r['lifecycleId'] not in feature
            feature[r['lifecycleId']]=r['features']
    path=defaultdict(dict); pool={}; tzeros={}
    def add(s,t,b):
        if b and b['close'] is not None:
            assert b['closeBoundaryMs']==t and b['rawCloseTimeMs']<t
            prev=pool.setdefault((s,t),b)
            assert all(prev[k]==b[k] for k in ('open','high','low','close'))
    for r in rows(base/'universal_5m/universal_5m_path.jsonl.zst'):
        id=r['lifecycleId']; age=r['minutesSinceEntry']; b=r['closed5mBar'];t=r['analysisTimeMs']
        assert t==r['entryTimeMs']+age*M and r['featureCutoffTimeMs']==t and age not in path[id]
        path[id][age]=b;add(r['symbol'],t,b)
        if age==0:tzeros[id]=r
    for r in rows(base/'reversal_native/q10_reversal_5m_tail.jsonl.zst'):add(r['symbol'],r['closeBoundaryMs'],r['closed5mBar'])
    # Earlier episodes can provide genuinely recorded fine-grained pre-event bars for repeat symbols.
    minute={}
    for r in rows(base/'micro_1m/v1_micro_1m_path.jsonl.zst'):
        b=r['closed1mBar']
        if b and b['close'] is not None:
            assert b['rawCloseTimeMs']<r['analysisTimeMs']
            minute[r['symbol'],r['analysisTimeMs']]=b['close']
    q10=defaultdict(list)
    for r in rows(base/'reversal_native/q10_reversal_causal.jsonl.zst'):q10[r['lifecycleId']].append(r)
    canon={r['lifecycleId']:r for r in rows(base/'canonical_lifecycle_outcomes.jsonl.zst') if r['outcomeHorizonMinutes']==240}
    snaps=[(r['snapshotId'],r['lifecycleId']) for r in rows(base/'snapshot_outcomes.jsonl.zst')]
    assert set(ids)==set(feature)==set(path)==set(canon)
    out=[];qout=[]
    for id,histrow in ids.items():
        s=histrow['symbol'];t=histrow['signalTimeMs'];p=histrow['signalPrice'];f=feature[id];u=tzeros[id];bars=path[id]
        assert t==u['entryTimeMs'] and p==u['entryPrice'] and f['analysisTimeMs']==t
        a=dict(block=block,id=id,symbol=s,t=t,entry=p,**{k:f.get(k) for k in FEATURES})
        a.update({'now_'+k:at15[id].get(k) for k in FEATURES})
        a['rvolBasis']=f['rvolBasis']
        a['marketPhase']=f.get('marketPhase')
        a['btc1h']=contexts[t]['btc']['return1hPct'];a['marketPositive']=contexts[t]['activeUniverse']['pctPositive15m']
        values=[f.get(k) for k in model['MOVEMENT_FEATURES']]
        if all(num(x) for x in values):
            v=(np.array(values)-model['MOVEMENT_SCALER_MEAN'])/model['MOVEMENT_SCALER_SCALE']
            a['movement']=1/(1+np.exp(-model['MOVEMENT_INTERCEPT']-v@model['MOVEMENT_COEFFICIENTS']))
            a['passed']=int(a['movement']>=model['MOVEMENT_DECISION_CUTOFF'])
        for ag in [0,5,10,15,20,30,60,120]:
            tt=t-ag*M;pr=panel.get((s,tt),{});bar=pool.get((s,tt),{})
            val=minute.get((s,tt)) or bar.get('close') or pr.get('close')
            source='1m' if (s,tt) in minute else '5m' if bar else '15m' if pr else None
            if not val and ag in [30,120]:
                base_lag=0 if ag==30 else 60
                anchor=panel.get((s,t-base_lag*M),{})
                ret=anchor.get('return30mPct' if ag==30 else 'return1hPct')
                if num(ret) and num(anchor.get('close')):
                    val=anchor['close']/(1+ret/100);source='implied15m'
            if not val and ag in [5,10,15,60]:
                ret=u.get('rollingReturn1hPct' if ag==60 else f'return{ag}mPct')
                if num(ret):val=bars[0]['close']/(1+ret/100);source='implied5m'
            a[f'pre{ag}Source']=source;a[f'pre{ag}Ret']=pct(p,val)
        history=[panel.get((s,t+j*M),{}) for j in range(-120,1,15)]
        prior=[v.get('return15mPct') for v in history[-4:]]
        a['accel15']=subtract(prior[-1],prior[-2])
        a['realizedVol1h']=float(np.linalg.norm(prior)) if all(num(x) for x in prior) else None
        a['flowChange']=subtract(history[-1].get('takerBuyShare15mPct'),history[-2].get('takerBuyShare15mPct'))
        a['volumeChange']=subtract(history[-1].get('rvol15m'),history[-2].get('rvol15m'))
        for key,col,level in [('volume','rvol15m',1.5),('acceleration','return15mPct',0),('buy','takerBuyShare15mPct',50)]:
            crossings=[(8-i)*15 for i in range(1,9) if num(history[i-1].get(col)) and num(history[i].get(col)) and history[i-1][col]<level<=history[i][col]]
            a[key+'Lead']=max(crossings,default=None)
        rates=[v.get('return15mPct') for v in history]
        changes=[None]+[subtract(rates[i],rates[i-1]) for i in range(1,9)]
        rv=[float(np.linalg.norm(rates[i-3:i+1])) if i>=3 and all(num(x) for x in rates[i-3:i+1]) else None for i in range(9)]
        rv_change=[None]+[subtract(rv[i],rv[i-1]) for i in range(1,9)]
        for name,series in [('accelTurn',changes),('volTurn',rv_change)]:
            a[name+'Lead']=max(((8-i)*15 for i in range(1,9) if num(series[i-1]) and num(series[i]) and series[i-1]<=0<series[i]),default=None)
        a['breakoutLead']=f.get('barsSinceBreakout')
        a['spotMissingReason']=f.get('spotUnavailableReason')
        a['spotAvailable']=int(f.get('spotRvol15m') is not None)
        for ago in (0,5,10,15):
            a['preTaker'+str(ago)]=u['takerBuyShare5mPct'] if ago==0 else subtract(u['takerBuyShare5mPct'],u.get(f'takerBuyShare5mDelta{ago}mPctPoints'))
        a['preTakerSlope']=subtract(a['preTaker0'],a['preTaker15'])
        for i,b in enumerate(history):
            for k in ('return15mPct','rvol15m','takerBuyShare15mPct','oiChange15mPct'):
                a[f'panel{i}_{k}']=b.get(k)
        assert sorted(bars)==list(range(0,241,5)) and all(b and b['close'] is not None for b in bars.values())
        bs=[bars[j] for j in range(5,241,5)]
        vals={};shorts={}
        for k in (2,3):
            for d,side in [(1,'L'),(-1,'S')]:
                val,age,status=barrier(bs,p,d,k/100)
                a[f'{side}{k}']=val;a[f'{side}{k}age']=age;a[f'{side}{k}status']=status
                (vals if d==1 else shorts)[str(k)]=(val,age)
        a['nextOpenGap']=pct(bs[0]['open'],p)*100
        a['nextOpenL2']=barrier(bs,bs[0]['open'],1,.02)[0]
        cr=canon[id]['outcome5m'];a['canonLabel']=cr['barriers']['TP2_SL2']['label'];a['canonQuality']=cr['coverageQuality']
        a['label15']=canon[id]['outcome15m']['barriers']['TP2_SL2']['label']
        a['label1Quality']=canon[id]['outcome1m']['coverageQuality']
        a['canonMFE']=cr['mfePct'];a['canonMAE']=cr['maePct']
        for age in (5,10,15,30,60,120,180,240):
            r=pct(bars[age]['close'],p)*100;a[f'r{age}']=r
            if age>=15:vals[f'h{age}']=(r,age);shorts[f'h{age}']=(-r,age)
        a['mfe']=max(0,pct(max(b['high'] for b in bs),p))*100
        a['mae']=min(0,pct(min(b['low'] for b in bs),p))*100
        a['wait15']=barrier(bs[3:],bars[15]['close'],1,.02)[0]
        a['waitDiff']=a['wait15']-a['L2']
        a['hold']=a['r240']-a['r15']
        a['remainingMfe']=max(0,100*pct(max(b['high'] for b in bs[3:]),p)-a['r15'])
        a['dirOracle']=max(a['L2'],a['S2'],0)
        a['longOracle']=max(v for v,age in vals.values())
        a['mirrorLongOracle']=max(v for v,age in shorts.values())
        a['seqOracle']=max([0]+[v for v,age in vals.values()]+[v for v,age in shorts.values()])
        a['frontSum']=0;a['frontN']=0
        hybrids=[]
        for q in q10[id]:
            front=q.get('frontRunEntry');fg=q.get('fastGivebackEntry')
            later=bool(front and fg and fg['entryTimeMs']>front['entryTimeMs'])
            qr=dict(block=block,id=id,episode=q['q10EpisodeId'],passed=a['passed'],front=int(bool(front)),fg=int(bool(fg)),later=int(later),frontStatus=q['frontRun']['status'])
            for name,e in [('front',front),('fg',fg)]:
                if not e:continue
                et=e['entryTimeMs'];ep=e['entryPrice'];sb=[pool[s,et+i*M] for i in range(5,121,5)]
                v,age,flag=barrier(sb,ep,-1,.02)
                qr[name+'Value']=v;qr[name+'Time']=et;qr[name+'Best']=max(-100*pct(b['close'],ep) for b in sb)
                if name=='front':a['frontSum']+=v;a['frontN']+=1
            if fg:
                k='front' if later else 'fg'
                hybrids.append((qr[k+'Time'],qr[k+'Best']))
            qout.append(qr)
        initial=max([(v,1,age) for v,age in vals.values()]+[(v,-1,age) for v,age in shorts.values()]+[(0,0,0)],key=lambda x:x[0])
        a['initialOracle']=initial[0]
        later=sorted(h for h in hybrids if h[0]>=t+initial[2]*M)
        a['twoStageReuse']=int(initial[1]==1 and bool(later))
        a['twoStageOracle']=initial[0]+(later[0][1] if a['twoStageReuse'] else 0)
        strict=sorted(h for h in hybrids if h[0]>t+initial[2]*M)
        a['strictReuse']=int(initial[1]==1 and bool(strict))
        a['strictTwoStage']=initial[0]+(strict[0][1] if a['strictReuse'] else 0)
        for v,age in vals.values():
            eligible=sorted(h for h in hybrids if h[0]>=t+age*M)
            if eligible:a['seqOracle']=max(a['seqOracle'],v+max(0,eligible[0][1]))
        a['combined']=a['L2']+a['frontSum']
        a['combinedReleased']=a['L2']+sum(r['frontValue'] for r in qout if r['id']==id and r['front'] and r['frontTime']>=t+a['L2age']*M)
        for age in (0,5,10,15):
            b=bars[age];a[f'retBar{age}']=pct(b['close'],b['open'])
            a[f'volumeBar{age}']=np.log1p(b['quoteVolume'])
            a[f'flowBar{age}']=100*b['takerBuyQuoteVolume']/b['quoteVolume'] if b['quoteVolume'] else None
        out.append(a)
    times=[datetime.fromisoformat(t).timestamp() for t,*_ in scan]
    report=dict(scanner=len(ids),symbols=len({r['symbol'] for r in hist}),scanFirst=utc(min(times)*1000),scanLast=utc(max(times)*1000),hours=(max(times)-min(times))/3600,ticks=len(scan),tickStatus=dict(Counter(r[1] for r in scan)),missingTicks=int((max(times)-min(times))/900+1)-len(set(times)),uncertainSymbolTicks=sum(r[3] for r in scan),firstEntry=utc(min(timestamps)),lastEntry=utc(max(timestamps)),labelEnd=utc(max(timestamps)+240*M),signalSnapshots=len(snaps),snapshotDuplicates=len(snaps)-len(set(s for s,i in snaps)),stage4Rows=nstage,universalRows=sum(map(len,path.values())),unique1mBars=len(minute),datasetIds=sorted({r['datasetId'] for r in canon.values()}),runId=meta['runId'],panel=dict(panel_counts),snapshotKeys=[s for s,i in snaps],controlCrossings=len(control),controlNext15Pct=np.mean([v for s,t,v in control]) )
    signals={(a['symbol'],a['t']) for a in out}
    report['controlScannerSameTick']=sum((s,t) in signals for s,t,v in control)
    return out,qout,report
if __name__=='__main__':
    allrows=[];allq=[];audit={}
    for b,d in BLOCKS.items():
        r,q,a=extract(b,d,freeze());allrows+=r;allq+=q;audit[b]=a;print(b,len(r),flush=True)
    csvout('episodes.csv',allrows);csvout('q10_episodes.csv',allq)
    snap={b:set(a.pop('snapshotKeys')) for b,a in audit.items()}
    for b,a in audit.items():a['snapshotIdsSharedWithOtherRuns']=sum(len(snap[b]&v) for k,v in snap.items() if k!=b)
    save('dataset_audit.json',audit)
    save('input_hashes.json',{str(k.relative_to(ROOT)):v for k,v in INPUTS.items()})
