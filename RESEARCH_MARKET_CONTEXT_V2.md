# Research Market Context v2

`market_breadth.py`, candidate filtrelerinden önce kurulan point-in-time piyasa
panelidir. Scanner karar yolunu değiştirmez; mevcut backtest run'ını araştırma
artifact'larıyla zenginleştirir.

## Universe sözleşmesi

- `ACTIVE_UNIVERSE`: `effectiveTimeMs` anında onboard edilmiş, delivery zamanı
  gelmemiş USDT perpetual kontratlar.
- `LIQUID_UNIVERSE`: active ve son 96 kapalı 15m candle quote volume toplamı en
  az 10M USDT olan kontratlar.
- Price breadth active universe üzerinden; RVOL/OI/taker cross-section liquid
  universe üzerinden hesaplanır.
- Percentile universe'ü price/RVOL/OI candidate eşiklerinden önce kurulur.

## Çıktılar

Tam çalışma:

```bash
python3 market_breadth.py \
  --run-dir backtest_runs/<run> \
  --universe-registry historical_universe_registry.json \
  --shared-cache-dir historical_series_cache \
  --workers 6
```

`<run>/research_market_context/` altında:

- `market_panel.jsonl`: her `effectiveTimeMs × symbol` için ham ve türetilmiş
  fiyat, volume, OI, taker ve spot alanları.
- `market_context_summary.jsonl`: BTC/ETH, active/liquid breadth ve 30m breadth
  delta'ları. Common-universe delta ayrıca tutulur.
- `candidate_context_features.jsonl`: percentile/rank/coverage, excess return,
  momentum ve non-overlapping acceleration feature'ları.
- `manifest.json`: universe, cutoff, coverage, başarısız fetch ve lineage.

Yalnızca mevcut snapshot candle'larından momentum üretmek için:

```bash
python3 market_breadth.py --run-dir backtest_runs/<run> --momentum-only
```

Bu mod API çağrısı ve yeni backtest yapmaz. Yalnızca
`closeTime < signalTimeMs` candle'larını kullanır.

## API maliyeti

Futures 15m fiyat/taker geçmişi sembol başına tüm aralık için sayfalı olarak
alınır ve cache'lenir. Cache kaydı sembol, API sembolü, veri ailesi ve istenen
başlangıç/bitiş sınırlarına bağlıdır; eski veya farklı aralığa ait kayıt sessizce
kullanılmaz. 24h likidite bu veriyle belirlendikten sonra OI ve spot yalnızca run
boyunca en az bir kez liquid olan semboller için alınır. Scan point başına ayrı
historical request yapılmaz.

`--shared-cache-dir`, scanner veya başka bir araştırma süreci aynı v2 cache
sözleşmesini kullanıyorsa ikinci network indirmesini engeller. Bu seçenek
verilmezse cache run'ın `research_market_context/cache` dizisinde tutulur.

Her point'te fiyat candle'ının `closeTime == effectiveTimeMs - 1` olması ve OI
örneğinin tam `effectiveTimeMs` timestamp'inde bulunması gerekir. Gap/stale değer
ileri taşınmaz; alan null ve kalite `PARTIAL` olur.

## Survivorship sınırı

Registry merge işlemi bugünkü catalog'da bulunmayan eski kayıtları silmez. Ancak
ilk registry yalnızca bugünkü `exchangeInfo` ile oluşturulursa geçmişte delist
olmuş kontratlar kendiliğinden keşfedilemez. Eksiksiz uzun dönem breadth için
kalıcı registry aynı `--universe-registry` dosyasıyla sürdürülmeli veya tarihsel
catalog kaynağından önceden doldurulmalıdır.

Registry aynı sembolün farklı onboard dönemlerini ayrı contract kayıtları olarak
korur ve gözlemlenen status değişimlerini `statusIntervals` içinde biriktirir.
Status gözlemi geçmişe doğru tahmin edilmez; registry oluşturulmadan önceki tam
status geçmişi için yine harici tarihsel catalog gerekir.

## Commit ve resume güvenliği

Çalışma başında manifest `RUNNING` olarak atomic yazılır. JSON/JSONL/CSV ve
registry dosyaları temp-file + fsync + atomic replace ile commit edilir. Başarılı
çalışmada hash ve row count içeren `COMPLETE`/`PARTIAL` manifest en son yazılır;
eski tamamlanmış manifest ile yeni yarım artifact'ların karışması engellenir.

---

## PHASE 2 canonicalization — v2.5

The existing market-breadth implementation remains the single authority.
`research_market_context/market_context_summary.jsonl` is the canonical 15m
market-context artifact.

Canonical row identity and cutoff:

```text
schemaVersion = 1.0
engineVersion = 1.0-causal-15m
datasetId
analysisTimeMs
marketContextRowId = SHA256(datasetId + "|" + analysisTimeMs)
featureCutoffTimeMs = analysisTimeMs
```

Scanner counts are copied from the authoritative scanner timeline and are never
recomputed by market breadth:

```text
0 <= phase1PassedSymbols <= volumeCandidateSymbols <= activeSymbols
candidateCrowdingRatePct = 100 * phase1PassedSymbols / activeSymbols
```

Missing scanner values remain null with `scannerCounts=UNAVAILABLE`.

`latest_market_context_at_or_before(...)` selects only rows with
`source.analysisTimeMs <= decisionTimeMs` and reports source time plus age.
Nearest-future interpolation is forbidden.

Build observability reuses the existing `BinanceReader` and cache lookups:
`marketContextRequestCount`, `cacheHitCount`, `cacheMissCount`, and endpoint/cache
breakdowns are written to the manifest/quality report. No parallel quota engine
was added.

## PHASE 2 audit-fix canonical gates

Patch versions: `ANALYSIS_VERSION=2.5.1`, `engineVersion=1.0.1-causal-15m`, schema remains
`CANONICAL_MARKET_CONTEXT_SCHEMA_VERSION=1.0`.

Canonical completed-run coverage is fail-closed:

```text
run_metadata.pointCount
== derived 15m analysis-point count
== scanner timeline point count
== market_context_summary row count
```

The exact `analysisTimeMs` sets must also be equal. Missing/duplicate scanner points, missing
scanner funnel counts, missing/non-empty `datasetId` violations, malformed deterministic row
identity, or malformed canonical lookup pools are hard failures.

Core telemetry generation and Genesis/pre-entry binding are separate responsibilities inside the
existing `PRE_ENTRY_MARKET_CONTEXT` finalization stage. Core market context may be generated for
telemetry-only roles; Genesis/pre-entry candidate artifacts, lifecycle sidecars, and canonical
lifecycle promotion remain gated by `PRE_ENTRY_CONTEXT_DATASET_ROLES`.

Canonical root quality includes `activeUniverseOi`. BTC/ETH partial/unavailable benchmark context
adds explicit reason codes, and both active/liquid aggregate contracts persist
`price15mCoveragePct`.
