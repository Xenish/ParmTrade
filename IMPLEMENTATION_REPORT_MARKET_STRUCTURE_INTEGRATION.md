# MarketStructureEngine V1.3.4 — ParmTrade Entegrasyon Raporu

## Sonuç

MarketStructureEngine V1.3.4, ParmTrade'e `SHADOW_ONLY` olarak entegre edildi.
Mevcut aday eleme, WATCH/CONFIRMED, skor, opportunity type, market phase ve işlem
kararları değiştirilmedi.

Entegre sözleşme:

- Engine: `1.3.4`
- Native schema: `1.6`
- Engine config hash: `ec482ba7fd3a4e55d7a147bc0b50439fd6ba43bda5d7e74d90001729a70d2208`
- ParmTrade projection: `2.0-shadow`
- Live history scope: `ROLLING_WINDOW` (`15m=192`, `1h=168`)
- Batch/backtest history scope: `FIXED_WARMUP_FULL_HISTORY` (30 günlük sabit warm-up)
- Post-entry history end: son scan noktası + `240` dakika
- Persistent research projection: `POST_ENTRY_RESEARCH_COMPACT_V1`
- Decision impact: `SHADOW_ONLY`

## Kaynak ve geri dönüş

Entegre edilen arşiv:

```text
/Users/ilkercem/Downloads/MarketStructureEngine_V1_3_4_Structural_Relevance (2).zip
SHA-256: e42c5db5d20fde8abe8ebc0a2b9b867fc15eee701adc6a11d6ced5a57a67bffd
```

Entegrasyon öncesi geri dönüş paketi:

```text
integration_backups/market_structure_v1_1_pre_v1_3_4_20260810.zip
```

Arşiv bütünlüğü `unzip -tq` ile doğrulandı.

## Uygulanan değişiklikler

### Native engine

V1.3.4 paketindeki engine kaynakları ve yeni V1.2/V1.3 semantik testleri projeye
alındı. Yeni sürüm; structural relevance, directional state, reaction lifecycle,
semantic FVG/imbalance ayrımı ve zaman nedenselliği alanlarını taşır.

### ParmTrade projection

Native çıktı değişmeden engine sınırında korunur; kalıcı snapshot için
`market_structure_projection.py` ile deterministik bir projection oluşturulur.

Projection:

- yinelenen üst seviye `marketStructure` alias'ını saklamaz,
- zone/FVG/imbalance varlıklarını yalnızca canonical listelerde tutar,
- selector sonuçlarını tam nesne kopyası yerine ID referansı olarak saklar,
- bütün selector ID'lerinin canonical varlıklara çözülebildiğini doğrular,
- history kapsamını ve bar sayılarını payload içinde açıkça belirtir.

Bu yaklaşım KOMA kabul örneğinde payload boyutunu `6,949,046` bayttan
`790,545` bayta indirdi: `%88.62` azalma ve `<1 MiB` kabul sınırı.

### Post-entry ve nedensellik

Post-entry snapshot/transition katmanı hem eski inline entity nesnelerini hem de
yeni projection ID referanslarını okuyabilir. Legacy compact summary sözleşmesi
eski artefaktlar için okunabilir kalır; V1.3.4-native kayıtlar
`2.0-semantic` özeti üretir. Bu özet directional support/resistance,
structural relevance, actionable FVG, liquidity void, dormant imbalance ve
remaining-distance alanlarını doğrudan taşır. Stage-5 delta/transition ve
Stage-8 Analysis Lab registry yolları bu semantic namespace'i kullanır.

### Backtest geçmiş semantiği

Batch çalışması sembol başına tek bir sabit warm-up aralığını sayfalı olarak
indirir, open-time ile tekilleştirir ve her analiz noktasında yalnız o noktadan
önce kapanmış mumlara nedensel olarak dilimler. Engine her noktada bu tam geçmiş
üzerinde stateless çalışır; canlı yolun `192/168` rolling bütçesi backteste
uygulanmaz. Scope ve kullanılan bar sayıları projection metadata'sında kalıcıdır.

Post-entry horizon cache kapsamına dahildir: history end, son scan noktasından
`POST_ENTRY_CONFIG.horizon_minutes` kadar ileri alınır. Cache coverage her
timeframe için izlenir ve gerektiğinde monotonik olarak yeniden indirilir.
15m/1h closed-candle coverage analiz noktasına yetişmiyorsa sonuç sessizce
`AVAILABLE` olamaz; `MARKET_STRUCTURE_HISTORY_STALE` ile `PARTIAL` olur.

### Bounded persistence

Tam geçmiş engine girdisi ve tam V1.3.4 state yalnız hesaplama sırasında
ephemeral tutulur. Timeline, lifecycle initial snapshot ve
`post_entry_market_structure_raw.jsonl` şu bounded sözleşmeyi kalıcılaştırır:

- `2.0-semantic` compact summary,
- directional support/resistance ve relevant-key-level ID setleri,
- actionable bullish/bearish FVG ID setleri,
- liquidity-void ve dormant-imbalance ID setleri,
- engine/projection/history-scope provenance ve coverage metadata.

KOMA full-history engine projection'ı `4,012,138` bayt iken kalıcı raw record
`18,711` bayttır; yaklaşık `214.43x` küçülme sağlanır. Historical zone/FVG
nesne koleksiyonları kalıcı JSONL veya lifecycle snapshot'a kopyalanmaz.

`marketStructureRef` artık V1.3.4 kayıtlarında engine version, projection
version ve history scope'u da identity'ye bağlar. Frozen V1 kayıtlarının eski
ref biçimi okunabilir kalır.

Raw-record doğrulaması V1.3.4 zaman alanlarını kapsayacak şekilde genişletildi.
Source/touch/resolution/confirmation sıralaması, canonical-alias eşitliği ve
follow-through kullanılabilirlik zamanı doğrulanır. Sadece MarketStructure
namespace'indeki nedensel mesafe/remaining/excursion alanlarına dar bir allowlist
uygulanır; `futureLabels` ve cutoff sonrasındaki zamanlar reddedilmeye devam eder.

Bağımsız integrity incelemesinde eski `data.timeframes` yapısını bekleyen yedi
regression testi kompakt sözleşmeye taşındı. Validator ayrıca
`historyCoverageThroughMs > analysisTimeMs` kayıtlarını ve compact
`summary`/envelope provenance uyuşmazlıklarını reddeder. Full-history verisi
`analyze_symbol` public imzasını değiştirmeden iç phase context üzerinden taşınır;
frozen Stage-0 karar config hash'i korunur.

## Kabul kriterleri

- Native engine paket testleri: `48/48 PASS`
- Tüm `market_structure_tests`: `94/94 PASS`
- Stage 9 temiz-kurulum/release testleri: `6/6 PASS` (`215.562s`)
- V1.3.4 backtest/semantic/blocker kabul testleri: `9/9 PASS`
- Raw-schema/integrity regresyonu: `65/65 PASS` (`19.679s`)
- Frozen-contract regresyonu: `30/30 PASS` (`4.157s`)
- Tüm proje regresyonu: `1236/1236 PASS` (`399.295s`)
- SHA-256 dosya manifesti: `PASS`
- Python compile/import temiz-kurulum kontrolü: `PASS`
- KOMA live rolling-window projection: `790,545 bytes`, `<1 MiB PASS`
- KOMA full-history ephemeral projection: `4,012,138 bytes`, `1344/336` bar
- KOMA persistent raw record: `18,711 bytes`, `<50 KiB PASS`
- KOMA fixture dosyaları release manifestinde: `PASS`

## Operasyon notu

V1.3.4 şu anda karar verici değildir. Projection içindeki
`decisionImpact=SHADOW_ONLY`, `historyScope` ve `projectionVersion` provenance
alanlarında denetlenebilir biçimde saklanır. Canlı yol
192/168 barlık mevcut veri bütçesini korur; batch/backtest yolu sabit warm-up ve
tam geçmiş semantiğini kullanır.
