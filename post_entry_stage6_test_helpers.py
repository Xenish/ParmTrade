from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path

from post_entry_phase_adapter import MainMarketPhaseReplayAdapter
from post_entry_research.derived import build_post_entry_derived_rows

ROOT = Path(__file__).resolve().parent
STAGE4_FIX = ROOT / 'fixtures/post_entry_stage4_example_v1'
STAGE5_FIX = ROOT / 'fixtures/post_entry_stage5_derived_v1'


def load_jsonl(path: Path):
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]


def load_sources():
    features = load_jsonl(STAGE4_FIX / 'post_entry_feature_path.jsonl')
    derived = load_jsonl(STAGE5_FIX / 'post_entry_derived_path.jsonl')
    return features, derived


def copy_run_inputs(target: str | Path):
    target = Path(target)
    for name in ('post_entry_feature_path.jsonl', 'post_entry_market_structure_raw.jsonl'):
        shutil.copy2(STAGE4_FIX / name, target / name)
    for name in ('post_entry_derived_path.jsonl', 'post_entry_derived_summary.json'):
        shutil.copy2(STAGE5_FIX / name, target / name)


def remove_snapshot_and_rebuild_derived(minutes_since_entry: int):
    features, _ = load_sources()
    features = [copy.deepcopy(r) for r in features if r['minutesSinceEntry'] != minutes_since_entry]
    raw_rows = load_jsonl(STAGE4_FIX / 'post_entry_market_structure_raw.jsonl')
    raw = {r['marketStructureRef']: r for r in raw_rows}
    derived = build_post_entry_derived_rows(features, raw, phase_adapter=MainMarketPhaseReplayAdapter())
    return features, derived


def update_bar_consistently(row: dict, *, high=None, low=None, close=None):
    bar = row['latestClosed15mBar']
    features = row['features']
    if high is not None:
        bar['high'] = high; features['latestHigh'] = high
    if low is not None:
        bar['low'] = low; features['latestLow'] = low
    if close is not None:
        bar['close'] = close; features['latestClose'] = close; features['analysisPrice'] = close; features['currentPrice'] = close
    if all(features.get(k) is not None for k in ('latestHigh','latestLow','latestOpen','latestClose')):
        h=features['latestHigh']; l=features['latestLow']; o=features['latestOpen']; c=features['latestClose']
        rng=h-l
        features['candleRange']=rng
        if rng > 0:
            features['upperWickRatio']=(h-max(o,c))/rng
            features['lowerWickRatio']=(min(o,c)-l)/rng
            features['closeLocation']=(c-l)/rng
