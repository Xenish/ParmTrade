"""Make the sequencing ambiguity inspectable without modifying the original result."""
import csv
from collections import defaultdict
from analyze import read, field, clusterMeans, ci
from extract import csvout, BLOCKS, M
import numpy as np

def main():
    rows=[r for r in read('episodes.csv') if r['passed']]
    groups=defaultdict(list)
    for q in read('q10_episodes.csv'):
        if q['passed'] and q['fg']:
            k='front' if q['later'] else 'fg'
            groups[q['block'],q['id']].append((q[k+'Time'],q[k+'Best'],q['episode']))
    trace=[]
    for r in rows:
        legs=[]
        for side,sgn in [('L',1),('S',-1)]:
            for k in (2,3):legs.append((r[side+str(k)],r[side+str(k)+'age'],side+str(k)))
            for age in (15,30,60,120,180,240):legs.append((sgn*r['r'+str(age)],age,side+'hold'+str(age)))
        legs.append((0,0,'abstain'))
        v,age,name=max(legs,key=lambda x:x[0])
        end=r['t']+age*M
        hybrids=sorted(groups[r['block'],r['id']])
        for selector in ['filter_release_then_earliest','earliest_then_check_release']:
            eligible=hybrids if selector=='filter_release_then_earliest' else hybrids[:1]
            for strict in [False,True]:
                future=[h for h in eligible if name.startswith('L') and (h[0]>end if strict else h[0]>=end)]
                q=future[0] if future else (None,0,None)
                trace.append(dict(block=r['block'],id=r['id'],symbol=r['symbol'],selector=selector,strict=int(strict),initial=name,initialBps=v,initialExit=end,shortEntry=q[0],shortBps=q[1],episode=q[2],reuse=int(bool(future)),gross=v+q[1]))
    csvout('oracle_episode_trace.csv',trace)
    summary=[]
    for selector in sorted({r['selector'] for r in trace}):
        for strict in (0,1):
            for block in [*BLOCKS,'pooled']:
                sample=[r for r in trace if r['selector']==selector and r['strict']==strict and block in (r['block'],'pooled')]
                vals=field(sample,'gross')
                summary.append(dict(experiment='E03-F',dataset=block,cohort='Movement PASS',sample_size=len(sample),feature_time='hindsight choice, then time-eligible short',target='two-stage gross bps per PASS',baseline='published +718.83 pooled',evaluation=selector,strict=strict,reuses=sum(r['reuse'] for r in sample),metric='mean bps',value=vals.mean(),uncertainty='95% symbol percentile '+ci(clusterMeans(vals,[r['symbol'] for r in sample])),reproduce='bash research/q00_reassessment_v2/run.sh analyze'))
    csvout('oracle_reconciliation.csv',summary)
if __name__=='__main__':main()
