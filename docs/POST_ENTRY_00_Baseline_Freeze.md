# Post-Entry Research — Aşama 0: Baseline Freeze v1.1

## Amaç

Full Post-Entry Feature Path geliştirmesine başlamadan önce mevcut ParmTrade davranışını semantic regression fixture ile dondurmak.

Bu aşama production/scanner karar davranışını değiştirmez. `main.py`, candidate decision, lifecycle kararları, MFE/MAE matematiği, TP/SL motoru ve MarketStructureEngine matematiği değiştirilmemiştir.

## Aktif baseline

Fixture:

```text
fixtures/post_entry_stage0_baseline_v1_1.json
```

Fixture additive JSON genişlemelerini genel olarak yasaklamaz; bunun yerine Post-Entry roadmap sırasında değişmemesi gereken semantic değerleri doğrudan dondurur.

### Scanner / karar contract

- matched symbol ve rejection davranışı,
- legacy score / WATCH-CONFIRMED,
- dört shadow score,
- setup/opportunity/market phase,
- breakout lifecycle özeti,
- MarketStructure integration/version/config sözleşmesi.

### Raw feature contract — Stage 2 regression koruması

Stage 2'de `main.py` içindeki feature hesapları ortak `build_feature_snapshot()` katmanına taşınacağı için, refactor sırasında bozulma riski yüksek ham alanlar **hash yerine doğrudan değerleriyle** freeze edilir.

Kapsam en az şunları içerir:

```text
signalDirection / signalTime / signal candle times
priceChange1hPct / priceChange24hPct / quoteVolume24h
normalizedMove1h / ATR / EMA / emaDistance / trend
RVOL / breakout-candle RVOL / RVOL basis
Taker / CVD
OI window / cutoff / availability
Funding / availability
Spot RVOL / confirmation / quality / availability
Breakout raw state / initial-latest levels / attempt-retest counts
dataQuality / timeAlignmentAvailable
```

Regression olduğunda verifier alan bazında örneğin:

```text
$.scanner.featureContract.priceChange1hPct
expected=...
actual=...
```

şeklinde hata verir.

## Future-leakage guard

Future/post-entry research alanları yalnız filtrelenmiş baseline payload üzerinde değil, **gerçek runtime contract'ları** üzerinde taranır:

1. actual scanner matched result,
2. lifecycle `initialSnapshot`,
3. snapshot outcome record,
4. candidate-variant copied `initialSnapshot`.

Forbidden future/research alanlarından biri bu contract'lardan herhangi birine sızarsa test kırılır.

Guard'ın vacuous olmadığını doğrulayan ayrı mutation testi, actual scanner result'a `futureLabels` enjekte edip leakage detector'ın bunu yakaladığını kontrol eder.

## Lifecycle transition freeze

Stage 3 tracker entegrasyonu `NEW` çevresinde çalışacağı için yalnız basit lifecycle değil tüm event ailesi deterministic contract olarak dondurulur:

```text
NEW
UNCHANGED
UPDATED
DOWNGRADED
UPGRADED
PARTIAL -> UNCHANGED
first missing within grace -> no event
missing beyond grace -> EXPIRED
```

Batch summary'de ayrıca:

```text
updatedCount
upgradedCount
downgradedCount
```

alanları da freeze edilir.

## Outcome / research benchmark contract

- 15m/30m/1h/2h/4h outcome,
- 1h/4h MFE ve MAE,
- snapshot outcome contract,
- `%1 / %1.5 / %2` candidate-variant eligibility,
- 4h MFE-path / giveback / retention primitives,
- sabit TP/SL benchmark,
- batch summary.

## Semantic hash

Fixture canonical JSON üzerinden SHA-256 taşır.

```text
fixtureVersion = post-entry-stage0-v1.1
semanticHash   = dab74b13257417193539ae7ad296bbc3d0f25f2d9e8baffe701310c9f388843d
```

Dictionary insertion order hash'i değiştirmez.

## Güvenlik politikası

`stage0_baseline.py` scanner tarafından import edilmez. Verification fixture'ı hiçbir zaman otomatik yeniden yazmaz.

Bir sonraki aşamada baseline testi kırılırsa:

1. İstenmeyen regression oluşmuştur -> kod düzeltilir.
2. Bilinçli semantic değişiklik vardır -> önce değişiklik incelenir/onaylanır, sonra fixture açıkça güncellenir.

Fixture'ın test geçsin diye otomatik güncellenmesi yasaktır.

## Stage 3 notu

Stage-0 synthetic fixture'daki eski küçük epoch timestamp'leri scheduler testi için kullanılmamalıdır. `entryTime`, `T+15`, `T+240` planlaması için Stage 3'te ayrıca gerçekçi, 15m-aligned temporal fixture oluşturulacaktır.

## Test

```bash
python3 -m unittest -v test_post_entry_stage0
python3 -m unittest discover -v
```

Aşama 0 v1.1 tamamlandığında mevcut suite + yeni regression testlerinin tamamı geçmelidir.
