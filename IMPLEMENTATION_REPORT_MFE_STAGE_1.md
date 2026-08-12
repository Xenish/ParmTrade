# ParmTrade MFE Stage 1 — Uygulama Raporu

## Kaynak

- Kod tabanı: `ParmTrade_stage20_quota_admission_cross_run_fixed(4).zip`
- Görev planı: `docs/MFE_01_Asama_Candidate_Variant_Engine.md`

## Uygulanan mimari

Stage 1, LIVE/legacy scanner kararına dokunmadan yalnız batch historical akışına additive
Candidate Variant Engine ekler.

### Varyantlar

```text
PRICE_1H_MIN_1_0 → priceChange1hPct >= 1.0
PRICE_1H_MIN_1_5 → priceChange1hPct >= 1.5
PRICE_1H_MIN_2_0 → priceChange1hPct >= 2.0
```

`MIN_NORMALIZED_MOVE_ATR`, RVOL, max 1h hareket ve diğer mevcut filtreler değiştirilmedi.

### Ayrı lifecycle

Her varyant kendi:

```text
signalId
firstSeenAt
signalTimeMs
signalPrice
outcomes
excursions
```

değerlerini taşır.

Örneğin baseline 12:00'da başlarken `%1.5` eşiği 12:15'te ilk kez geçilirse
`PRICE_1H_MIN_1_5` lifecycle 12:15 fiyatından başlar.

### Lineage

Shadow lifecycle'larda:

```text
parentBaselineVariantLifecycleId
entryDelayFromBaselineMinutes
baselineLineageStatus
```

saklanır.

### PARTIAL

- PARTIAL snapshot yeni variant lifecycle başlatmaz.
- Aktif variant lifecycle varsa state korunur.
- PARTIAL yüzünden yanlış EXPIRED oluşmaz.

### Network

`candidate_variants.py` HTTP isteği yapmaz.

Raw market data ve matched result mevcut scanner pipeline'ından gelir. Variant outcome
değerlendirmesi final evaluation sırasında legacy/snapshot evaluation ile aynı
`evaluation_candle_cache_scope()` içinde çalışır. Snapshot cache variant giriş penceresini
kapsadığında ek outcome fetch oluşmaz; bunun için regression testi vardır.

## Değiştirilen dosyalar

```text
main.py
test_main.py
README.md
SHA256SUMS.txt
```

## Yeni dosyalar

```text
candidate_variants.py
test_candidate_variants.py
CHANGELOG_MFE_STAGE_1.md
TEST_REPORT_MFE_STAGE_1.txt
IMPLEMENTATION_REPORT_MFE_STAGE_1.md
docs/MFE_01_Asama_Candidate_Variant_Engine.md
```

## Artifact sözleşmesi

Yeni batch run:

```text
candidate_variants/
├── manifest.json
├── timeline.jsonl
├── summary.json
├── PRICE_1H_MIN_1_0/
│   ├── lifecycle_history.json
│   └── summary.json
├── PRICE_1H_MIN_1_5/
│   ├── lifecycle_history.json
│   └── summary.json
└── PRICE_1H_MIN_2_0/
    ├── lifecycle_history.json
    └── summary.json
```

Main timeline matched result'larında additive:

```text
candidateVariantEligibility
candidateVariantEvaluation
candidateVariantEngineVersion
```

`backtest_summary.json`:

```text
candidateVariantSummary
```

`run_metadata.json`:

```text
candidateVariantEngine
```

## Legacy regression

Değişmeyen alanlar:

- LIVE minimum fiyat değişimi `%1.0`.
- Legacy matched listesi.
- Legacy score.
- WATCH / CONFIRMED.
- Opportunity type.
- Market phase.
- Legacy lifecycle.
- Snapshot outcome.
- TP/SL.
- Stage 20 quota/admission ve parallel profiles.

`apply_lifecycle_step()` yalnız default davranışı değiştirmeyen opsiyonel
`signal_id_prefix` parametresi aldı. Legacy çağrılar prefix vermediği için eski ID formatı
aynen korunur.

## Test sonucu

Başlangıç baseline:

```text
444 / 444 PASS
```

Stage 1 sonrası:

```text
465 / 465 PASS
```

Yeni test sayısı:

```text
21
```

Ayrıca batch integration testinde:

```text
%1.0 → signalPrice 100
%1.5 → signalPrice 110
%2.0 → signalPrice 120
```

olarak gecikmeli gerçek giriş semantiği doğrulandı.

## Hızlı smoke komutu

Gerçek uzun testten önce kısa bir historical batch kullanılabilir:

```bash
python3 main.py \
  --from "2026-08-05T19:30:00+03:00" \
  --to "2026-08-05T21:30:00+03:00" \
  --step 15m \
  --timezone Europe/Istanbul \
  --benchmark-scope SCAN_ONLY
```

Bu smoke run'da `candidate_variants/` klasörü, üç lifecycle history ve main timeline'daki
eligibility alanları kontrol edilmelidir.

## Bilerek yapılmayanlar

- Threshold winner seçilmedi.
- Production minimum hareket değiştirilmedi.
- EMA/OI/RVOL/spot hard filter eklenmedi.
- MFE viability analizi eklenmedi; bu Aşama 2'dir.
- timeToMFE/giveback eklenmedi; bu Aşama 3'tür.
- Dynamic TP veya trailing eklenmedi.
