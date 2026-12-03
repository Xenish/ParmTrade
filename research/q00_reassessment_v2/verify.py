"""Validate keys, report artifacts and published reconciliation after independent replay."""
import csv
import json
import re
from pathlib import Path
from statistics import mean

root=Path(__file__).resolve().parent
def records(name):
    with (root/name).open() as f:return list(csv.DictReader(f))
episodes=records('episodes.csv')
assert len(episodes)==len({(r['block'],r['id']) for r in episodes})==690
passed=[r for r in episodes if r['passed']=='1']
assert len(passed)==524
for field,value in [('L2',-10.34),('combined',-5.27),('dirOracle',193.74),('longOracle',357.85)]:
    assert round(mean(float(r[field]) for r in passed),2)==value,field
canonical=[r for r in records('oracle_reconciliation.csv') if r['evaluation']=='earliest_then_check_release' and r['strict']=='0']
assert {r['dataset']:round(float(r['value']),2) for r in canonical}=={'J23':654.18,'J25':805.44,'A14':705.83,'pooled':718.83}
assert int(next(r for r in canonical if r['dataset']=='pooled')['reuses'])==101
assert all(not v['canonicalMismatches'] for v in json.loads((root/'dependence_and_coverage.json').read_text()).values())
assert len(records('EXPERIMENT_REGISTRY.csv'))==18
assert {f'Q{i:02d}' for i in range(1,13)}<={r['id'] for r in records('HISTORICAL_CLAIMS_REGISTRY.csv')}
pred=records('fold_predictions.csv')
for r in pred:assert r['block'] in ('A14','J25','J23') and r['target'] in ('direction','remainingMfe','hold')
for p in root.glob('*.md'):
    for link in re.findall(r'\]\(([^()]+)\)',p.read_text()):
        assert (p.parent/link).is_file(),(p,link)
folders={'23-25temmuzabacktestaValpha','25-28 temmuzBacktestValpha','14-18AgustosBacktestValpha'}
paths=json.loads((root/'input_hashes.json').read_text())
assert all(k=='live_operation.py' or (Path(k).parts[0]=='backtest_runs' and Path(k).parts[1] in folders) for k in paths)
print('Verified 690 lifecycles, 524 PASS, five historical benchmarks, three oracle periods, 101 reuses, source scope, registries and report links.')
