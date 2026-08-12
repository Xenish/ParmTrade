# Binance Futures Momentum Scanner

## Gereksinimler

```text
Python 3.11+
İnternet bağlantısı
```

## Kurulum

macOS/Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Windows PowerShell:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Çalıştırma

macOS/Linux:

```bash
python3 main.py
```

Windows:

```powershell
python main.py
```

Tek nokta tarihsel analiz için:

```bash
python3 main.py --at "2026-08-01 14:37" --timezone "Europe/Istanbul"
```

Batch historical backtest için:

```bash
python3 main.py --from "2026-08-05T19:30:00" --to "2026-08-05T20:45:00" --step 15m --timezone Europe/Istanbul
```

Batch point'leri kronolojik çalışır; her point içindeki sembol aşamaları kontrollü
worker pool'larıyla yürütülür. Varsayılan `ticker/funding/analysis` worker değerleri
`8/4/8`'dir. Gerektiğinde 1–16 aralığında değiştirilebilir:

```bash
python3 main.py --from "2026-08-05T19:30:00" --to "2026-08-05T20:45:00" --step 15m \
  --timezone Europe/Istanbul --ticker-workers 8 --funding-workers 4 --analysis-workers 8
```

Batch analizinde futures 15m ve hazır hourly mumlarla çalışan yerel Phase 1 filtreleri
önce uygulanır. Funding, open interest ve spot kline istekleri yalnız Phase 1'i geçen
semboller için yapılır. Bu bir cache/prefetch mekanizması değildir. Endpoint çağrı
sayaçları run metadata, progress, timeline point summary ve backtest summary içinde
`requestCounts` alanında raporlanır.

Batch metadata içindeki `localRejectionPolicy` değeri
`DEFINITIVE_BEFORE_EXTERNAL_OI`'dır. Eşleşen sinyallerin skor ve outcome sonuçları
değişmez; ucuz yerel filtrelerde kesin biçimde elenen semboller artık dış veri
hatası nedeniyle `uncertain` yapılmaz. Pahalı istek benchmark'ı yalnız tamamlanan
point'leri karşılaştırır: funding tabanı hacim adaylarından, OI tabanı ise 15m veri,
fiyat hareketi ve RVOL kontrollerini geçen `preOiEligibleSymbols` sayısından oluşur.

Artifact şeması `2.0`, karar modeli `1.4.0` ve aktif karar modu `LEGACY` olarak
versiyonlanır. `modelMetadata.configHash` yalnız sinyal matematiğini etkileyen filtre,
skor, teyit, kırılım, outcome ve lifecycle ayarlarından üretilir; worker/concurrency
gibi operasyonel ayarlar hash'e girmez. Eski metadata'sız artifact'ler diske yeniden
yazılmadan bellekte `1.x-legacy / UNKNOWN_LEGACY` olarak okunabilir. Gelecekteki skor
ayrımı için feature sahipliği `FEATURE_DEFINITIONS` sözleşmesinde makine tarafından
okunabilir ve doğrulanabilir biçimde tutulur.

Kesilen veya kısmi kalan bir batch'i aynı run klasöründe sürdürmek için:

```bash
python3 main.py --resume "/path/to/backtest_runs/<run-id>"
```

Batch sırasında terminalde point/aşama ilerlemesi ve ETA görünür. Her point sonrasında
`timeline.jsonl`, `lifecycle_history.json`, `backtest_summary.json` ve `progress.json`
atomik olarak güncellenir. `Ctrl+C` tamamlanan point'leri korur. Aynı anda yalnız bir
batch çalışabilir; LIVE ve tek nokta tarihsel mod bu lock'tan etkilenmez.

## Çıktılar

- Terminal tablosu
- `scan_results.json`
- `scanner_state.json` (aktif sinyallerin kısa durumu)
- `signal_history.json` (sinyal yaşam döngüsü ve gözlemlenen getiri)
- `backtest_runs/<run-id>/` (batch metadata, progress, timeline, lifecycle ve özet artifact'leri)

Skor ATR normalize momentum, RVOL, kırılım tazeliği, 1 saatlik trend, spot doğrulaması ve birleşik pozisyonlanma senaryosunu kullanır. `WATCH`, henüz tüm teyitleri tamamlamamış adaydır; `CONFIRMED`, teknik ve pozisyonlanma teyitlerini birlikte sağlayan adaydır. Her aday ayrıca teknik `setupType` ve yaşam döngüsü olayı (`NEW`, `UPDATED`, `UPGRADED`, `DOWNGRADED`, `UNCHANGED`) taşır. CVD değeri, trade-by-trade gerçek CVD değil, kline taker hacimlerinden hesaplanan bir proxy'dir. Skor başarı olasılığı değildir.

## Uyarı

Bu araç yatırım tavsiyesi üretmez ve otomatik işlem açmaz. Yalnızca public piyasa verileriyle teknik filtreleme yapar.

## Aşama 12 — Dört Skor Shadow Mode

Scanner legacy karar motorunu korurken her matched snapshot için dört açıklayıcı skor üretir:

- opportunity
- setupQuality
- risk
- confidence

`score` hâlâ WATCH/CONFIRMED ve sıralama kararlarını verir. Yeni skorlar `scores` ve `scoreDetails` alanlarında shadow olarak saklanır.

## Aşama 16 — Candle-by-Candle TP/SL

Historical ve batch run'larda initial lifecycle girişleri ile snapshot girişleri ayrı TP/SL artifact'lerinde ölçülür:

- `lifecycle_tp_sl_simulations.jsonl`
- `snapshot_tp_sl_simulations.jsonl`
- `tp_sl_simulation_summary.json`

Motor `SIGNAL_CLOSE` ve `NEXT_CANDLE_OPEN` giriş modellerini; yüzdesel ve ATR tabanlı altı senaryoyu; conservative, optimistic ve exclude ambiguity politikalarını destekler. Sonuçlar yalnız `GROSS_PRICE_MOVEMENT` temelindedir; komisyon, slippage ve funding cost içermez. Bu katman ölçüm amaçlıdır ve aktif karar modu `LEGACY` olarak kalır.

## Aşama 17 — Backtest Analiz Laboratuvarı

Tamamlanmış historical veya batch run artifact'lerini değiştirmeden analiz etmek için:

```bash
python3 backtest_lab.py --run backtest_runs/<run-id>
```

Varsayılan çıktılar `<run>/analysis_lab/` altında üretilir:

- `manifest.json`
- `lifecycle_summary.json`
- `snapshot_summary.json`
- `snapshot_weighted_summary.json`
- `tp_sl_summary.json`
- `concentration_report.json`
- `sample_quality_report.json`

Laboratuvar lifecycle, snapshot ve TP/SL evrenlerini ayrı tutar. Snapshot ağırlıklı
raporda her snapshot `1 / lifecycleSnapshotCount` ağırlığı taşır. Development,
validation ve holdout ayrımı UTC trading day bazında varsayılan `60/20/20` oranıyla
yapılır; aynı gün iki split'e bölünmez. Laboratuvar hiçbir eşik veya scanner config'i
değiştirmez ve holdout verisini optimizasyon için kullanmaz.

Özel çıktı klasörü ve split oranı:

```bash
python3 backtest_lab.py --run backtest_runs/<run-id> \
  --output /tmp/parmtrade-analysis --split 60,20,20
```

## Aşama 18 — Kalibrasyon ve Karar Geçiş Raporu

Dört shadow skorun ve rapor amaçlı V2 aday politikasının yeterli veri üzerinde
incelenmesi için:

```bash
python3 backtest_lab.py --calibrate \
  backtest_runs/<run-1> \
  backtest_runs/<run-2> \
  --output /tmp/parmtrade-calibration \
  --split 60,20,20 \
  --horizon 1h \
  --correlation-warning-threshold 0.85
```

Kalibrasyon yalnız tamamlanmış, `decisionMode=LEGACY` olan ve aynı model/config
sözleşmesini kullanan run'ları kabul eder. Threshold araması yalnız DEVELOPMENT
günlerinde yapılır. VALIDATION yalnız değerlendirme, HOLDOUT ise tek final
değerlendirme için kullanılır ve yeniden threshold aramasına girmez.

Üretilen dosyalar:

- `calibration_report.json`
- `migration_recommendation.json`
- `score_diagnostics.json`
- `legacy_vs_v2.json`

Olası recommendation değerleri:

```text
COLLECT_MORE_DATA
DO_NOT_MIGRATE
READY_FOR_CONTROLLED_TRIAL
```

Bu rapor production karar motorunu veya scanner config'ini değiştirmez.
`READY_FOR_CONTROLLED_TRIAL`, otomatik V2 aktivasyonu anlamına gelmez.

Öneri kapısı en az 100 unique lifecycle, kronolojik development/validation/holdout
ayrımı, eksiksiz `decisionMode=LEGACY` run'ları ve sürüm/config uyumluluğu ister.
Aynı performansı üreten policy adaylarında daha yüksek setup/confidence ve daha düşük
risk eşiği tercih edilerek deterministik, daha muhafazakâr tie-break uygulanır.

## Aşama 20 — API Kota Telemetrisi ve Paralellik Profilleri

Varsayılan kota modu `OBSERVE_ONLY`, varsayılan telemetri modu `SUMMARY`'dir:

```bash
python3 main.py --from "2026-08-05T19:30:00" --to "2026-08-05T20:45:00" \
  --step 15m --timezone Europe/Istanbul \
  --quota-mode observe --telemetry-mode summary --parallel-profile P0
```

Kontrollü fixed profil:

```bash
python3 main.py --from "..." --to "..." --step 15m \
  --quota-mode fixed --parallel-profile P2 --telemetry-mode full-trace
```

Adaptif probe yalnız benchmark amacıyla kullanılmalıdır:

```bash
python3 main.py --from "..." --to "..." --step 15m \
  --quota-mode adaptive --parallel-profile P0 \
  --profile-transition-points 2 --telemetry-mode full-trace
```

Adaptif modda profil yalnız iki sağlıklı point sonrasında `P0 → P1 → P2 → P3`
şeklinde yükselir. Kota baskısı, 429/418, point failure, ağ hatası veya anlamlı latency
bozulmasında yalnız bir profil geri düşer. P3 doğrudan başlatılamaz.

Yeni artifact'ler:

- `api_quota_summary.json`
- `api_quota_windows.jsonl`
- `api_quota_telemetry.jsonl` (`FULL_TRACE`)
- `parallel_benchmark.json`

Aynı dış IP üzerinde başka Binance REST istemcisi çalışıyorsa özel funding/OI kota
sayaçlarının gerçek toplam kullanımı bilinemez. Kota probe sırasında başka istemci
çalıştırılmamalıdır. Adaptif mod production varsayılanı değildir.

Quota admission eşzamanlı istekleri atomik reservation ledger ile hesaba katar. Gerçek
profil önerisi tek adaptive run'dan üretilmez. Aynı workload ile alınmış ayrı fixed-profile
run'ları karşılaştır:

```bash
python3 quota_benchmark.py --compare-runs \
  backtest_runs/<P0-run> backtest_runs/<P1-run> backtest_runs/<P2-run> \
  --comparison-kind AUTO --output profile_comparison.json
```

Tek-run raporunda `recommendationQuality=SINGLE_RUN_NOT_CROSS_PROFILE_VALIDATED`,
cross-run raporunda ise başarılı doğrulama sonrasında
`recommendationQuality=CROSS_PROFILE_VALIDATED` bulunur. ETA ve performans karşılaştırması
scan süresi yerine lifecycle, snapshot, TP/SL ve checkpoint işlemlerini de kapsayan
`pointWallDurationSeconds` üzerinden yapılır.

Post-entry worker kalibrasyonu aynı scanner profiliyle üretilmiş
`--post-entry-workers 1`, `3`, `4` run'larını aynı `--compare-runs` komutuna verir.
Comparator bu durumda yalnız Stage-4 süresini, research quota artifact'ını ve beş
post-entry parity artifact'ını kullanır; çıktı
`recommendationQuality=CROSS_POST_ENTRY_WORKER_VALIDATED` taşır.

## MFE Candidate Variant Engine — Stage 1

Batch historical run'lar artık production davranışını değiştirmeden üç ayrı minimum
mutlak 1 saatlik hareket varyantı üretir:

```text
PRICE_1H_MIN_1_0 → >= %1.0  (BASELINE)
PRICE_1H_MIN_1_5 → >= %1.5  (SHADOW)
PRICE_1H_MIN_2_0 → >= %2.0  (SHADOW)
```

`MIN_NORMALIZED_MOVE_ATR`, RVOL ve diğer scanner filtreleri değişmez. Varyantlar mevcut
matched snapshot'ları in-memory kullanır; futures/spot/OI/funding analizi üç kez
çalıştırılmaz.

Her varyant kendi lifecycle giriş zamanını ve `signalPrice` değerini taşır. Örneğin
baseline 12:00'da `%1.2` ile başlarken `%1.5` varyantı ilk kez 12:15'te uygunsa, shadow
lifecycle 12:15 fiyatından başlar. Baseline fiyatı kopyalanmaz.

Artifact'ler:

```text
backtest_runs/<run>/candidate_variants/
├── manifest.json
├── timeline.jsonl
├── summary.json
├── PRICE_1H_MIN_1_0/
├── PRICE_1H_MIN_1_5/
└── PRICE_1H_MIN_2_0/
```

Main `timeline.jsonl` matched result'larında ayrıca `candidateVariantEligibility` ve
`candidateVariantEvaluation` alanları bulunur. `backtest_summary.json` içinde
`candidateVariantSummary` additive olarak yazılır.

Bu aşama threshold seçmez. `%1.0/%1.5/%2.0` hareket potansiyeli karşılaştırması MFE
Movement Viability aşamasında yapılacaktır.

## MFE Candidate Variant Engine — Stage 1A EVALUATION_ONLY

Stage 20 `EVALUATION_ONLY`, source SCAN_ONLY run içinde MFE Stage 1
`candidate_variants/` artifact'leri varsa artık `%1.0/%1.5/%2.0` variant lifecycle'larını
da outcome evaluation'a dahil eder.

- Candidate `signalId/signalPrice/signalTimeMs` ve baseline lineage korunur.
- 15m/30m/1h/2h/4h outcome ve 1h/4h MFE/MAE EVALUATION_ONLY output'ta değerlendirilir.
- Legacy lifecycle + snapshot + candidate aynı evaluation candle cache'i kullanır.
- Source `candidate_variants/**` dosyaları immutability hash kontrolüne dahildir.
- Candidate artifact olmayan eski source run'ların EVALUATION_ONLY davranışı değişmez.

Detay: `docs/MFE_01A_EVALUATION_ONLY_Candidate_Variant.md`

## MFE Movement Viability Analytics — Stage 2

Stage 1 candidate variant'ları artık read-only `movement_viability.py` laboratuvarıyla
4 saatlik hareket üretme kapasitesi açısından karşılaştırılır.

Primary hedef:

```text
4h MFE >= %1
```

Secondary hedefler `%2/%3/%5` MFE'dir. Pending 4h excursion'lar ana oranlara girmez.

Batch ve candidate içeren EVALUATION_ONLY output'larında otomatik olarak:

```text
movement_viability/
```

artifact ağacı üretilir. Standalone kullanım:

```bash
python3 movement_viability.py --run backtest_runs/<run>
```

Raporlar failure capture, success sacrifice, delayed entry, MAE/tail-risk, local-day
robustness, sembol yoğunlaşması, OI subgroup ve diagnostic feature bucket'larını içerir.
Bu aşama threshold seçmez, scanner kararını değiştirmez ve dynamic TP üretmez.

Detay: `docs/MFE_02_Asama_Movement_Viability_Analytics.md`

### MarketStructureEngine bağımsız testleri

Entegre repository, onaylı MarketStructureEngine V1.1 standalone testlerini `market_structure_tests/` altında da taşır:

```bash
python3 -m unittest discover -s market_structure_tests -p 'test_*.py' -q
```

Bu testler scanner test suite'inden ayrı çalıştırılır; `market_structure/*.py` kodunun standalone sözleşmesini doğrular.

## Post-Entry Research — Stage 7 Policy Simulator

Tamamlanmış batch run'larda post-entry finalizasyonu sırasıyla Stage 4 veri
toplama, Stage 5 causal derived replay, Stage 6 future-label üretimi ve micro
reversal replay adımlarını çalıştırır. Run bu zincir ve etkin Stage-20 artefaktları
başarıyla bitene kadar `FINALIZING` durumunda kalır. Bir aşama hata verirse
`FINALIZATION_FAILED` ve başarısız aşama `run_metadata.json` / `progress.json`
içinde saklanır; aynı run `--resume` ile idempotent biçimde sürdürülebilir.
Resume hazırlığı sırasında süreç kesilip üst durum `RUNNING` kalırsa aynı run
kilit denetiminden geçerek yeniden sürdürülebilir. Stage 4'te active/incomplete
tracker veya planlanan-yazılan snapshot farkı varsa Stage 5/6'ya geçilmez ve run
yanlışlıkla `COMPLETED` olarak işaretlenmez.

Ana post-entry artefaktları:

```text
post_entry_feature_path.jsonl
post_entry_market_structure_raw.jsonl
post_entry_derived_path.jsonl
post_entry_derived_summary.json
post_entry_future_labels.jsonl
post_entry_future_labels_summary.json
```

Timeline eşleşmeleri karar ve temporal phase gerçeğini korur; eksik OHLCV ve OI
sample-count alanları point-in-time tarihsel fetch ile tamamlanır.

Stage 7 is an explicit offline policy execution laboratory. Simulation consumes only Stage4
current-time feature rows plus Stage5 causal derived rows; Stage6 future labels are loaded only
by the separate evaluation pass. Normal `main.py` execution does not import or invoke Stage7.

Core artifacts:

```text
post_entry_policy_events.jsonl
post_entry_policy_simulations.jsonl
post_entry_policy_evaluations.jsonl
post_entry_policy_summary.json
```

Frozen baselines include `NO_OP_V1`, legacy `FIXED_TPSL_PARITY_V1`, and scripted execution
policies for next-bar-open exit, partial accounting, and LONG→FLAT→SHORT mechanics. No policy
optimization or production dynamic exit/short rule is introduced in this stage.

Detay: `docs/POST_ENTRY_07_Policy_Simulator_TPSL_Integration.md`

## Post-Entry Research — Stage 8 Analysis Lab

Stage 8, Stage 4/5/6 artifact'lerini yalnızca offline ve leakage-safe araştırma için
birleştirir. Normal scanner veya policy execution akışına bağlı değildir. Snapshot
random split yoktur; lifecycle bazlı kronolojik split, varsayılan 240 dakikalık
future-footprint embargo ve explicit feature/label registry uygulanır. Stage-7 policy
performansı ancak Stage 7B canonical reconciliation doğrulamasından sonra alınır.

CLI:

```bash
python3 -m post_entry_research.analysis_lab build-dataset \
  --run /path/to/historical-run \
  --split-spec split_spec.json \
  --output analysis_runs
```

Detay: `docs/POST_ENTRY_08_Post_Entry_Analysis_Lab.md`
