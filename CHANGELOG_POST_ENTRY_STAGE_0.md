# CHANGELOG — Post-Entry Research Stage 0 v1.1

## İlk Stage-0 baseline

- `stage0_baseline.py`
  - canonical JSON semantic hash
  - fixture validation
  - alan bazlı regression diff
  - fixture corruption kontrolü
- `test_post_entry_stage0.py`
- `docs/POST_ENTRY_00_Baseline_Freeze.md`
- `.gitignore`: `.DS_Store` ve `__MACOSX/` paketleme artıklarını dışlar.

## Review sonrası zorunlu düzeltmeler

### 1. Future-field leakage testi gerçek runtime contract'ına taşındı

Eski test yalnız `_FROZEN_RESULT_FIELDS` ile önceden filtrelenmiş payload'ı kontrol ettiği için vacuous olabiliyordu.

Yeni guard doğrudan:

- scanner matched result,
- lifecycle initialSnapshot,
- snapshot outcome,
- candidate-variant initialSnapshot

üzerinde recursive forbidden-key taraması yapar.

Ayrıca actual scanner result'a `futureLabels` enjekte eden non-vacuous mutation testi eklendi.

### 2. Raw feature contract doğrudan değerlerle freeze edildi

Yeni `scanner.featureContract`, Stage-2 refactor riskindeki 53 raw/temporal feature'ı doğrudan fixture'a yazar. Örnek:

```text
priceChange1hPct
ATR / EMA
RVOL
OI / funding
Taker / CVD
Spot
Breakout raw state
dataQuality / timeAlignment
signalDirection / signal times
```

Feature mutation testi artık alan bazında regression path'i gösterir.

### 3. Lifecycle transition ailesi tamamlandı

Deterministic transition contract:

```text
NEW
UNCHANGED
UPDATED
DOWNGRADED
UPGRADED
PARTIAL -> UNCHANGED
continuity grace
EXPIRED
```

Batch freeze'e ayrıca:

```text
updatedCount
upgradedCount
downgradedCount
```

eklendi.

### 4. Fixture corruption explicit test edildi

Bozuk `semanticHash` artık ayrı unit test ile reddediliyor.

## Aktif fixture

```text
fixtures/post_entry_stage0_baseline_v1_1.json
fixtureVersion = post-entry-stage0-v1.1
semanticHash = dab74b13257417193539ae7ad296bbc3d0f25f2d9e8baffe701310c9f388843d
```

## Bilinçli olarak değiştirilmedi

- `main.py`
- `candidate_variants.py`
- `mfe_path.py`
- `tp_sl.py`
- `backtest_lab.py`
- `test_main.py`
- `fixtures/legacy_baseline_v1.json`
- WATCH/CONFIRMED ve legacy karar motoru
- MarketStructureEngine matematiği
- TP/SL matematiği

## Test sonucu

```text
Stage-0 tests: 9/9 PASS
Full suite:    580/580 PASS
```
