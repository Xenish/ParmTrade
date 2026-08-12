# ParmTrade Post-Entry Research — Stage 2
## Shared Feature Snapshot Core

## Amaç

Stage 2, mevcut LONG scanner'ın market feature hesaplamasını candidate/WATCH/CONFIRMED kararlarından ayırır. Production karar semantiği değişmez. Yeni `feature_snapshot.py` yalnız current/past market observation üretir; HTTP, filesystem, lifecycle, outcome, MFE/MAE, TP/SL veya future label sorumluluğu taşımaz.

Akış:

```text
Market data
  -> filter-neutral pure calculations
  -> legacy staged gates
  -> shared current-time feature core
  -> legacy result adapter
  -> mevcut shadow/type/phase/MarketStructure enrichment
```

## Pre-refactor parity freeze

`fixtures/post_entry_stage2_scanner_parity_v1.json`, Stage-1.1 `main.py` refactor edilmeden önce üretildi.

Freeze edilen vakalar:

- matched COMPLETE candidate
- priceChangeTooLow
- priceChangeTooHigh
- rvolTooLow
- hourlyDataInsufficient
- normalizedMoveTooLow
- oiWindowMisaligned
- partial funding + spot unavailable

Fixture ayrıca logical request contract'larını tutar. Nondeterministic duration alanları fixture semantiğine dahil edilmez; normalize edilen alanlar fixture metadata'sında açıkça listelenmiştir.

Pre-refactor `main.py` SHA-256:

```text
495be4fdaf5b677f81d15edbd1fd8cc9a0fa1423472cec9f42fa9f594d0f6930
```

Parity fixture semantic hash:

```text
da0526e43f75192e8b312d7dfc52205b8410164c1d9d117531b57ad759ad0a2f
```

## Pure feature module

Yeni dosya:

```text
feature_snapshot.py
```

Public current-time helpers:

```text
build_15m_base_feature_context
build_candle_shape_feature_context
build_breakout_rvol_feature_context
build_hourly_feature_context
build_oi_feature_context
build_feature_snapshot_core
validate_feature_snapshot_core
feature_snapshot_json_contract
feature_snapshot_canonical_hash
find_forbidden_feature_paths
```

Module yalnız standard library kullanır ve `main`, `requests`, `api_quota`, `candidate_variants`, `market_structure`, `mfe_path`, `tp_sl`, `backtest_lab` veya `post_entry_research` import etmez.

## Filter-neutral semantics

Feature calculator candidate threshold bilmez. Örneğin:

```text
priceChange1hPct = 0.4
relativeVolume15m = 0.7
```

geçerli observation'dır. Core bunu temsil eder; `REJECTED`, `WATCH` veya `CONFIRMED` üretmez.

Legacy scanner gate'leri `main.py` tarafında aynı threshold ve aynı short-circuit sırasıyla çalışmaya devam eder.

## Phase-1 ayrımı

`main.py` içindeki staged flow şu sınırlarla ayrıldı:

```text
_build_phase1_15m_feature_context
_evaluate_legacy_price_gate
_extend_phase1_breakout_rvol_features
_evaluate_legacy_rvol_gate
_extend_phase1_hourly_features
_evaluate_legacy_hourly_gate
```

Request sırası değişmedi:

```text
15m
 -> price gate
 -> breakout/RVOL
 -> RVOL gate
 -> 1h
 -> normalized gate
 -> funding/OI
 -> spot
 -> MarketStructure yalnız matched candidate
```

Dolayısıyla erken rejection artık da ekstra 1h/OI/spot/MarketStructure request üretmez.


## Error-order ve phase-1 compatibility hardening

Candle shape (`open/high/low`, wick ve close-location) cheap 15m base context'ten bilinçli olarak ayrıdır. Legacy scanner bu alanları price/RVOL/hourly gate'lerinden sonra kullandığı için `build_candle_shape_feature_context()` da aynı noktada çağrılır. Böylece malformed candle gibi sınır durumlarda refactor request/error sırasını öne çekmez.

Ayrıca `analyze_symbol()` için mevcut `phase_1` injection contract'ı korunur. Yeni staged path `baseFeatureContext` / `breakoutFeatures` taşır; eski test/caller bu additive alanları taşımıyorsa `_phase_context_base_features()` ve `_phase_context_breakout_features()` eski phase-1 alanlarından aynı core girdisini reconstruct eder.

## OI ayrımı

`build_oi_feature_context()` OI records'u cutoff'a göre filtreleyip current-time observation üretir. `OI_SAMPLE_COUNT`, 55-65 dakika alignment ve legacy `oiWindowMisaligned/oiUnavailable` kararı `main.py` evaluator'da kalır.

Bu ayrım gelecekte post-entry collector'ın eksik/misaligned OI'yi PARTIAL observation olarak tutabilmesini sağlar; Stage 2 production scanner davranışını değiştirmez.

## Shared feature core

Core flat current-time contract'tır. Gruplar:

- identity/current price
- 24h/1h price-volatility
- hourly ATR/EMA/trend
- 15m RVOL/order-flow/CVD
- OI/funding
- spot
- breakout current state
- candle shape
- positioning/risk current context
- quality/missing features

Lifecycle entry semantiği (`signalPrice`) core'a ait değildir. Scanner T0 adapter eski davranışı koruyarak:

```text
signalPrice = analysisPrice
```

üretir.

`scannedAt`, outcome, score/status/type ve MarketStructure raw output core'a ait değildir.

## Legacy result adapter

Yeni sınır:

```text
_build_legacy_candidate_result(feature_core, ...)
```

Legacy result'taki raw feature alanları core'dan taşınır. Aynı feature candle'lardan ikinci kez hesaplanmaz. Mutation testinde core içindeki kontrollü benzersiz değer result'a aynen taşınır.

Legacy scoring/classifier matematiği değiştirilmedi:

- `score_parts`
- `positioning_details`
- `funding_details`
- `calculate_shadow_scores`
- `classify_opportunity`
- `infer_market_phase_candidate`
- MarketStructure V1.1

## Future safety

Core aşağıdakileri recursive olarak reddeder:

- outcomes / excursions
- MFE/MAE
- future labels
- future short MFE/MAE
- future giveback
- time-to-peak
- post-entry research decision labels
- signalStatus/legacyScore/score/setupType gibi legacy decision alanları
- lifecycle `signalPrice`

NaN/Infinity ve bool-as-number numeric contract hatasıdır. Missing external data için `None` ve explicit `dataQuality/missingFeatures` kullanılır.

## Stage-1 test harness migration notu

Stage 1 sırasında `test_post_entry_stage1.py`, Stage-1 implementasyonu boyunca `main.py` byte identity'sini koruyordu. Stage 2'nin açık amacı `main.py -> feature_snapshot.py` refactor'ı olduğu için bu tek byte-hash assertion artık Stage-2 ile mantıksal olarak uyumsuzdu.

Bu nedenle Stage-1 testindeki yalnız `main.py` byte assertion kaldırıldı. Aşağıdakiler değişmeden korunur:

- Stage 0 semantic baseline
- Stage 0 protected files
- Stage-1 `post_entry_research` core SHA'ları
- Stage-1 contract fixture SHA
- production'ın `post_entry_research` import etmemesi

Eski `main.py` SHA'sı Stage-2 parity fixture içinde kalıcı pre-refactor reference olarak tutulur ve davranış exact parity ile doğrulanır.

## Scope dışı

Stage 2'de eklenmedi:

- tracker/scheduler
- T+15..T+240 runtime takip
- feature-path JSONL
- running MFE/MAE
- giveback/delta
- future labels
- reversal short
- dynamic TP/SL
- yeni threshold/score/SR/FVG matematiği

## Acceptance sonucu

Stage 2 sonunda doğru ifade:

> LONG scanner'ın kararları ve request short-circuit davranışı değişmedi; current-time raw/derived market feature'lar filter-neutral, deterministic ve future-safe shared feature core üzerinden legacy result'a akıyor.


## Review sonrası contract hardening

Stage-4 araştırma datasında `unknown` değerlerin sahte observation'a dönüşmemesi için shared core aşağıdaki ek garantileri taşır.

### OI availability ayrımı

```text
oiDataAvailable   = cutoff içinde en az bir raw OI sample var
oiChangeAvailable = en az iki sample var ve change matematiksel olarak hesaplanabilir
oiSampleCount     = cutoff içindeki raw sample sayısı
```

Tek sample için `openInterestChange1hPct = null`; `%0` uydurulmaz. Legacy scanner bu observation'ı yine kendi eski OI gate'i ile `oiWindowMisaligned` olarak ele alır.

### COMPLETE / PARTIAL

Core builder declared alanların tamamını output'ta taşır. Missing alanlar key'i kaybetmez, `null` olur.

`COMPLETE`:
- major price/ATR/EMA/RVOL/order-flow/OI/funding/spot-status/breakout/candle-shape/positioning observation aileleri mevcut olmalı,
- OI change mevcut olmalı,
- funding mevcut olmalı,
- time alignment geçerli olmalı,
- `missingFeatures` boş olmalı.

`PARTIAL`:
- en az bir explicit missing reason taşır,
- unavailable OI-change/funding/spot/time-alignment flag'leri ilgili reason ile tutarlı olmalıdır.

### Future-safe nested key guard

Guard key'i case/separator bağımsız normalize eder ve future/remaining/outcome/excursion, MFE/MAE ve TP/SL result ailelerini nested dict/list seviyesinde reddeder. Böylece yeni isimli bir future label'ın exact allow/deny listesine eklenmesi unutulsa bile semantic family tarafından yakalanması hedeflenir.

### Temporal invariant

```text
signalCandleOpenTime <= signalCandleCloseTime < analysisTimeMs
openInterestLatestTimestamp <= openInterestCutoffTime <= analysisTimeMs
```

Bu kurallar collector'ın yanlış cutoff ile future candle/OI bilgisini current-time observation olarak serialize etmesini engelleyen defense-in-depth katmanıdır.
