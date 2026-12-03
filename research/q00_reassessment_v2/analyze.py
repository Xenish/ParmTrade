"""Fixed retrospective diagnostics. Run after extract.py. One row per lifecycle."""
import csv
from collections import Counter,defaultdict
import numpy as np
from extract import HERE, BLOCKS, M, csvout, save

CMD='bash research/q00_reassessment_v2/run.sh'
rng=np.random.default_rng(20261202)
def read(name):
    def cast(v):
        if v=='':return None
        try:return float(v)
        except ValueError:return v
    with (HERE/name).open() as f:return [{k:cast(v) for k,v in r.items()} for r in csv.DictReader(f)]
def field(rows,k):
    return np.array([r.get(k) for r in rows],float)
def rank(v):
    _,inv,n=np.unique(v,return_inverse=True,return_counts=True)
    return (np.cumsum(n)-(n-1)/2)[inv]
def rho(x,y):
    ok=np.isfinite(x)&np.isfinite(y);x=x[ok];y=y[ok]
    if len(x)<3 or len(set(x))<2 or len(set(y))<2:return None
    return float(np.corrcoef(rank(x),rank(y))[0,1])
def fmt(v):
    return None if v is None or not np.isfinite(v) else float(v)
def clusterMeans(v,labels):
    _,indices=np.unique(labels,return_inverse=True)
    count=np.bincount(indices);total=np.bincount(indices,weights=v)
    picks=rng.integers(0,len(count),(1200,len(count)))
    return total[picks].sum(axis=1)/count[picks].sum(axis=1)
def ci(v):
    return '/'.join(f'{x:.4f}' for x in np.quantile(v,[.025,.975]))
metrics=[]
def result(exp,b,c,n,when,target,baseline,protocol,metric,value,unc):
    metrics.append(dict(experiment=exp,dataset=b,cohort=c,sample_size=n,feature_time=when,target=target,baseline=baseline,evaluation=protocol,metric=metric,value=fmt(value),uncertainty=unc,reproduce=CMD))
def meanresult(exp,b,c,rows,key,when='T0',base='zero',evaluation='episode mean',target=None):
    ok=[r for r in rows if r.get(key) is not None]
    if not ok:return
    v=field(ok,key);dist=clusterMeans(v,[r['symbol'] for r in ok])
    result(exp,b,c,len(ok),when,target or key,base,evaluation,'mean',v.mean(),'95% symbol percentile '+ci(dist))
def first(rows):
    ret={}
    for r in sorted(rows,key=lambda r:r['t']):ret.setdefault(r['symbol'],r)
    return list(ret.values())
def overview(allrows):
    aud={}
    for b in [*BLOCKS,'pooled']:
        rs=[r for r in allrows if b=='pooled' or r['block']==b]
        rs.sort(key=lambda r:(r['t'],r['symbol']))
        mov=[r for r in rs if r['passed']==1]
        syms=Counter(r['symbol'] for r in rs)
        overlaps=Counter()
        for i,r in enumerate(rs):
            prev=[s for s in rs[:i] if s['t']+240*M>r['t']]
            overlaps['overlappingPairs']+=len(prev);overlaps['sameSymbolPairs']+=sum(s['symbol']==r['symbol'] for s in prev)
            overlaps['crossPeriodPairs']+=sum(s['block']!=r['block'] for s in prev)
            overlaps['sameSymbolCrossPeriodPairs']+=sum(s['block']!=r['block'] and s['symbol']==r['symbol'] for s in prev)
        coverage={str(ag):dict(Counter(r[f'pre{ag}Source'] or 'missing' for r in rs)) for ag in (120,60,30,20,15,10,5,0)}
        key='L2'
        v=field(mov,key);std=v.std(ddof=1);timeclusters=[int(r['t']//(240*M)) for r in mov]
        ts=clusterMeans(v,timeclusters);ss=clusterMeans(v,[r['symbol'] for r in mov])
        risk={'iidSE':std/np.sqrt(len(v)),'symbolSE':ss.std(ddof=1),'utc4hSE':ts.std(ddof=1),'symbolCI':ci(ss),'utc4hCI':ci(ts),'symbolMDE':2.8*ss.std(ddof=1),'utc4hMDE':2.8*ts.std(ddof=1),'iidMDE':2.8*std/np.sqrt(len(v)),'timeGroups':len(set(timeclusters)),'effNTime':(std/ts.std(ddof=1))**2,'effNSymbol':(std/ss.std(ddof=1))**2,'iidRequiredFor10bps':(2.8*std/10)**2}
        for k,val in risk.items():
            if isinstance(val,(int,float)):result('E05',b,'PASS',len(v),'T0','fixed TP2 gross mean','zero','iid or single-axis whole-cluster planning; see suffix',k,val,'conditional normal 80% power, 5% two-sided; only three blocks')
        one=[];end=0
        for r in mov:
            if r['t']>=end:
                one.append(r);end=r['t']+r['L2age']*M
        pairs=[(x['r240'],y['r240']) for i,x in enumerate(mov) for y in mov[i+1:] if x['t']==y['t'] and x['symbol']!=y['symbol']]
        aud[b]=dict(scanner=len(rs),movement=len(mov),symbols=len(syms),uniqueIds=len({r['id'] for r in rs}),repeatedSymbols=sum(n>1 for n in syms.values()),maxSymbol=syms.most_common(3),overlap=dict(overlaps),coverage=coverage,risk=risk,passSymbols=len({r['symbol'] for r in mov}),slotN=len(one),slotMean=np.mean(field(one,'L2')),firstSymbolMean=np.mean(field(first(mov),'L2')),sameTickPairs=len(pairs),sameTickSignAgreement=np.mean([np.sign(x)==np.sign(y) for x,y in pairs]),independentSignAgreement=np.mean(field(mov,'r240')>0)**2+np.mean(field(mov,'r240')<0)**2)
        for k in ['priceChange1hPct','pre5Ret','pre15Ret','pre30Ret','pre60Ret','pre120Ret','accel15','realizedVol1h','volumeChange','flowChange','volumeLead','accelerationLead','accelTurnLead','volTurnLead','buyLead','breakoutLead','btc1h','marketPositive','quoteVolume24h','atrPct1h','relativeVolume15m','openInterestChange1hPct','fundingRatePct','takerBuyShare1hPct','spotRvol15m','oiAcceleration15']:
            x=field(rs,k);ok=np.isfinite(x)
            result('E01' if k not in ['btc1h','marketPositive','fundingRatePct','quoteVolume24h'] else 'E04',b,'scanner',sum(ok),'T0',k,'event cross-section','finite observed values','median',np.nanmedian(x),'descriptive; IQR '+str(np.nanpercentile(x,[25,75]).round(4).tolist()))
            if k in ['spotRvol15m','oiAcceleration15','fundingRatePct','pre120Ret','pre20Ret']:
                aud[b].setdefault('missingness',{})[k]={'missing':int(sum(~ok)),'availableMeanAtr':fmt(np.mean(field(rs,'atrPct1h')[ok])),'missingMeanAtr':fmt(np.mean(field(rs,'atrPct1h')[~ok])) if (~ok).any() else None}
        for r in rs:
            r['tpFirst']=int(r['L2status']=='TP');r['slFirst']=int(r['L2status']=='SL')
            r['direction']=r['S2']-r['L2'];r['mfe100']=int(r['mfe']>=100);r['mfe200']=int(r['mfe']>=200);r['loss']=int(r['L2']<0)
            r['mirrorNull']=(r['longOracle']+r['mirrorLongOracle'])/2
            r['optimisticAmbig']=r['L2']+400*(r['L2status']=='BOTH')
            r['waitL2']=r['wait15']
            for cost in [10,20,30]:r['net'+str(cost)]=r['combined']-cost*(1+r['frontN'])
        for k in ['pre5Ret','pre15Ret','pre60Ret','pre120Ret','accel15','realizedVol1h','volumeChange','flowChange','preTakerSlope','volumeLead','breakoutLead','movement']:
            for y in ['r240','mfe','mae','L2','S2','tpFirst','slFirst','waitDiff']:
                x,v=field(rs,k),field(rs,y)
                result('E01',b,'scanner',int(np.sum(np.isfinite(x)&np.isfinite(v))),'T0',y,'no association','within-period marginal rank; pooled also shown','rho '+k,rho(x,v),'exploratory correlated endpoints; between-block dispersion in separate rows')
        for k in ['L2','S2','dirOracle','longOracle','mirrorNull','twoStageOracle','strictTwoStage','seqOracle','combined','combinedReleased','waitDiff','r240','mfe','mae','nextOpenL2','nextOpenGap','optimisticAmbig','net10','net20','net30','hold','remainingMfe','mfe100','mfe200','tpFirst','slFirst']:
            meanresult('E03',b,'PASS',mov,k,'T+15' if k in ['hold','remainingMfe'] else 'T0; Q10 at own later timestamp' if k.startswith('combined') or k.startswith('net') else 'T0 (oracle labels use future)')
        for subset,name in [(first(mov),'first PASS per symbol'),(one,'single capital slot, ticker ties'),([r for r in mov if r['mfe200']],'PASS and MFE >=200 bps'),([r for r in rs if not r['passed']],'Movement FAIL'),(mov,'PASS')]:
            for k in ['L2','loss','mfe100','mfe200']:meanresult('E03',b,name,subset,k)
        aud[b]['statuses']=dict(Counter(r['L2status'] for r in mov))
        aud[b]['both']=sum(r['mfe200'] and r['loss'] for r in mov)
        aud[b]['mfe200']=sum(r['mfe200'] for r in mov);aud[b]['reuse']=sum(r['twoStageReuse'] for r in mov)
        aud[b]['canonicalMismatches']=sum({'TP':'TP2_FIRST','SL':'SL2_FIRST','BOTH':'AMBIGUOUS_SAME_BAR','TIME':'NEITHER_WITHIN_HORIZON'}[r['L2status']]!=r['canonLabel'] or abs(r['canonMFE']*100-r['mfe'])>1e-6 or abs(r['canonMAE']*100-r['mae'])>1e-6 for r in rs)
    save('dependence_and_coverage.json',aud)
def collisions(rows):
    out=[]
    for b in BLOCKS:
        rs=[r for r in rows if r['block']==b and r['passed'] and r['flowChange'] is not None]
        a=np.array([[r[k] for k in ['priceChange1hPct','atrPct1h','relativeVolume15m']] for r in rs]);a=(a-a.mean(0))/a.std(0)
        pairs=[]
        for i,r in enumerate(rs):
            for j in range(i):
                s=rs[j]
                if r['symbol']!=s['symbol'] and np.sign(r['flowChange'])!=np.sign(s['flowChange']):
                    pairs.append((np.linalg.norm(a[i]-a[j]),i,j))
        used=set()
        for dist,i,j in sorted(pairs):
            if i in used or j in used:continue
            used.update([i,j]);x,y=rs[i],rs[j]
            out.append(dict(block=b,id1=x['id'],id2=y['id'],distance=dist,score1=x['movement'],score2=y['movement'],flowChange1=x['flowChange'],flowChange2=y['flowChange'],L2_1=x['L2'],L2_2=y['L2'],r240_1=x['r240'],r240_2=y['r240']))
    csvout('collision_pairs.csv',out)
def design(rs,cols):
    return np.array([[r.get(k) for k in cols] for r in rs],float)
def ridge(train,test,cols,key):
    x=design(train,cols);xt=design(test,cols)
    med=np.nan_to_num(np.nanmedian(x,axis=0))
    x=np.where(np.isfinite(x),x,med);xt=np.where(np.isfinite(xt),xt,med)
    mu=x.mean(0);sd=x.std(0);sd[sd<1e-10]=1
    x=(x-mu)/sd;xt=(xt-mu)/sd
    y=field(train,key)
    return y.mean()+xt@np.linalg.solve(x.T@x+10*np.eye(len(cols)),x.T@(y-y.mean()))
def models(rows):
    mov=[r for r in rows if r['passed']]
    fam=['retBar','flowBar','volumeBar']
    base=['r15','upper','lower','movement']
    state=['priceChange1hPct','atrPct1h','relativeVolume15m','takerBuyShare1hPct','openInterestChange1hPct','fundingRatePct','btc1h']
    static=base+['now_'+k for k in state if k!='btc1h']+['btc1h']+[f+'15' for f in fam]
    slope=[f+'diff' for f in fam];seq=[f+str(i) for f in fam for i in (0,5,10)]
    for r in mov:
        r['upper']=200-r['r15'];r['lower']=200+r['r15']
        for f in fam:r[f+'diff']=r[f+'15']-r[f+'0']
    pred=[]
    for b in BLOCKS:
        test=[r for r in mov if r['block']==b];start=min(r['t'] for r in test);end=max(r['t'] for r in test)+240*M
        for fold in ['LOPO','forward']:
            train=[r for r in mov if r['block']!=b and (r['t']+240*M < start-240*M or (fold=='LOPO' and r['t']>end+240*M))]
            if not train:continue
            for key in ['hold','remainingMfe','direction']:
                families={'baseline':base,'static':static,'delta':static+slope,'sequence':static+seq} if key!='direction' else {'baseline':['movement'],'static':['movement']+state,'sequence':['movement']+state+[f'panel{i}_{k}' for k in ('return15mPct','rvol15m','takerBuyShare15mPct','oiChange15mPct') for i in range(9)]}
                if key=='direction':
                    families['fine5m']=families['static']+['pre5Ret','pre10Ret','pre15Ret','preTaker15','preTaker10','preTaker5','preTaker0']
                y=field(test,key);refs={}
                for name,cols in families.items():
                    yhat=ridge(train,test,cols,key); refs[name]=yhat
                    for r,y_i,p_i in zip(test,y,yhat):pred.append(dict(block=b,fold=fold,model=name,target=key,id=r['id'],y=y_i,pred=p_i,trainN=len(train)))
                    when='T0' if key=='direction' else 'T+15'
                    v=np.abs(yhat-y);u=clusterMeans(v,[r['symbol'] for r in test]);s=refs.get('static',refs['baseline'])
                    for metric,val,unc in [('MAE',v.mean(),'95% symbol percentile '+ci(u)),('bias',np.mean(yhat-y),'average predicted minus observed bps'),('rho',rho(yhat,y),'period dispersion; dependent lifecycles'),('paired MAE delta vs static' if 'static' in refs else 'paired MAE delta vs baseline',np.mean(v-np.abs(s-y)),'95% symbol percentile '+ci(clusterMeans(v-np.abs(s-y),[r['symbol'] for r in test])))]:
                        result('E02',b,'Movement PASS',len(y),when,key,'nested baseline / static',fold+' embargo; train N='+str(len(train)),name+' '+metric,val,unc)
                    if key=='remainingMfe':continue
                    payoff=np.where(yhat>0,y,0)
                    # For direction, a positive score means replace fixed LONG with SHORT.
                    for tag,values in [('value vs fixed LONG' if key=='direction' else 'value vs EXIT',payoff),('value vs always switch/hold',payoff-y),('value vs static choice',payoff-np.where(s>0,y,0))]:
                        result('E02',b,'Movement PASS',len(y),when,key,tag,fold+' fixed zero; train N='+str(len(train)),name+' '+tag,values.mean(),'95% symbol percentile '+ci(clusterMeans(values,[r['symbol'] for r in test])))
    csvout('fold_predictions.csv',pred)
def q10diag(q,rows):
    symbols={(r['block'],r['id']):r['symbol'] for r in rows}
    for b in [*BLOCKS,'pooled']:
        a=[r for r in q if r['passed'] and (r['block']==b or b=='pooled')]
        for r in a:
            r['symbol']=symbols[r['block'],r['id']]
            if r['front']:r['frontMinusWait']=r['frontValue']-(r['fgValue'] if r['later'] else 0)
        hybrid=[r for r in a if r['fg']]
        for r in hybrid:
            leg='front' if r['later'] else 'fg'
            r['hybridFixed']=r[leg+'Value'];r['hybridBest']=r[leg+'Best']
        for k in ['hybridFixed','hybridBest']:
            meanresult('E03',b,'oracle-confirmed short hybrid',hybrid,k,'FR or FG; oracle survival uses future','wait for FG','short ±2% 120m or best future closed 5m mark')
        for sub,tag in [(a,'all'),([r for r in a if r['later']],'later confirmation'),([r for r in a if not r['later']],'no later confirmation')]:
            for k in ['frontValue','frontMinusWait']:
                meanresult('E03',b,tag+' executable FRONT_RUN',sub,k,'FR decision','wait for confirmation or abstain' if k=='frontMinusWait' else 'abstain','short ±2%, 120m terminal close')
def shift(rows):
    passed=[r for r in rows if r['passed']]
    shared=set.intersection(*[{r['symbol'] for r in passed if r['block']==b} for b in BLOCKS])
    # Prespecified exploratory accounting: four pooled maturity bins; descriptive only.
    edges=np.quantile(field(passed,'pre60Ret'),[.25,.5,.75])
    def binid(r):return np.searchsorted(edges,r['pre60Ret'])
    j25=[r for r in passed if r['block']=='J25'];w=np.bincount([binid(r) for r in j25],minlength=4)/len(j25)
    for b in BLOCKS:
        v=[r for r in passed if r['block']==b]
        common=[r for r in v if r['symbol'] in shared]
        for k in ['L2','mfe','r240','pre60Ret']:
            meanresult('E04',b,'symbols present in all three PASS blocks',common,k)
            binmeans=[np.mean([r[k] for r in v if binid(r)==i]) for i in range(4)]
            result('E04',b,'PASS',len(v),'T0',k,'unadjusted period mean','standardized to J25 pre60Ret quartile frequencies','weighted mean',w@binmeans,'descriptive; bins computed on pooled consumed cohort')
        for k in ['btc1h','marketPositive','pre60Ret','volumeLead','atrPct1h','quoteVolume24h','fundingRatePct']:
            x,y=field(v,k),field(v,'L2');result('E04',b,'PASS',int(np.sum(np.isfinite(x))),'T0','L2','no association','marginal by period','rho '+k,rho(x,y),'exploratory; unobserved confounding')
        for k in ['atrPct1h','quoteVolume24h','btc1h']:
            result('E01',b,'scanner with volume crossing',sum(r['volumeLead'] is not None for r in rows if r['block']==b),'T0, conditioned on eventual trigger','minutes since first RVOL crossing','no association','marginal by period','rho '+k,rho(field([r for r in rows if r['block']==b],k),field([r for r in rows if r['block']==b],'volumeLead')),'window-censored, measure of anchor age only')
        same=[]
        for sym in shared:
            values=[r['L2'] for r in common if r['symbol']==sym]
            same.append(np.mean(values))
        result('E04',b,'common PASS symbols, equal symbol weight',len(common),'T0','L2','event-weighted L2','direct standardization on identical names','mean',np.mean(same),'descriptive; '+str(len(shared))+' symbols')
    for b in [*BLOCKS,'pooled']:
        v=[r for r in passed if b in ('pooled',r['block'])]
        for k,fn in [('cross-resolution label disagreement',lambda r:r['label15']!=r['canonLabel']),('15m ambiguous',lambda r:r['label15']=='AMBIGUOUS_SAME_BAR'),('complete 1m full horizon',lambda r:r['label1Quality']=='COMPLETE')]:
            result('E00',b,'PASS',len(v),'T0 + 240m label only',k,'5m canonical','paired lifecycle census','count',sum(fn(r) for r in v),'exact archive count')
    return shared
if __name__=='__main__':
    rows=read('episodes.csv')
    overview(rows);collisions(rows);models(rows);shift(rows);q10diag(read('q10_episodes.csv'),rows)
    csvout('numerical_results.csv',metrics)
