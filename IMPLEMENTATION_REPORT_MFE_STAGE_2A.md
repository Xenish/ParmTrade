# ParmTrade MFE Stage 2A — Implementation Report

## Amaç

`daily_robustness.csv` raporunda aday üretmeyen day/variant kombinasyonlarının kaybolmasını engellemek ve completed sample coverage'ı pending lifecycle'lardan ayırmak.

## Değiştirilen kod

### `movement_viability.py`

1. `summarize_variant_records()` artık completed-only coverage sayaçlarını üretir:
   - `completedUniqueSymbolCount`
   - `completedUniqueLocalTradingDayCount`

2. `_daily_rows()` tam grid üretir:
   - gün evreni bütün candidate variant lifecycle'larının local day union'ıdır,
   - her gün için üç variant mutlaka bir satır üretir,
   - completed lifecycle yoksa `N=0`, `hasCandidates=false` ve metrikler `None` olur,
   - baseline veya shadow completed örneklemi yoksa comparison flag'leri `None` olur.

### `test_movement_viability.py`

8 yeni regression testi eklendi:

1. Baseline iki gün, shadow tek gün → shadow ikinci gün `N=0` satırı.
2. 2 gün × 3 variant → 6 satır.
3. `N=0` satırında division-by-zero yok, metrik/comparison alanları null.
4. Baseline completed comparator yoksa flag'ler null.
5. `completedUniqueSymbolCount` pending sembolü saymaz.
6. `completedUniqueLocalTradingDayCount` pending-only günü saymaz.
7. CSV artifact tam grid ve boş/null alanları serialize eder.
8. `variant_summary.json` completed-only alanları serialize ederken eski sayaçları korur.

## Değişmeyen davranış

- `MIN_PRICE_CHANGE_1H_PCT`
- `MAX_PRICE_CHANGE_1H_PCT`
- `MIN_RELATIVE_VOLUME_15M`
- `MIN_NORMALIZED_MOVE_ATR`
- Candidate variant threshold'ları
- Candidate lifecycle engine
- Legacy WATCH/CONFIRMED
- Legacy ve shadow score'lar
- Opportunity type
- Market phase
- TP/SL
- FULL_RUN / SCAN_ONLY / EVALUATION_ONLY evaluation mantığı

## Test sonucu

```text
Movement viability tests: 35/35 PASS
  - Existing Stage-2: 27/27 PASS
  - New Stage-2A:      8/8 PASS

Full project suite: 508/508 PASS
```
