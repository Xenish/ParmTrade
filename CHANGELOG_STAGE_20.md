# CHANGELOG — Aşama 20

## Durum

Aşama 20'nin kota-duyarlı admission sözleşmesi 1.1; benchmark artifact sözleşmesi
1.3 ve cross-run comparator sözleşmesi 1.2 sürümündedir.

```text
STAGE20_VERSION = 1.1
API_QUOTA_TELEMETRY_VERSION = 1.1
QUOTA_BENCHMARK_VERSION = 1.3
PROFILE_COMPARISON_VERSION = 1.2
```

Scanner karar matematiği, Stage 10–18 model katmanları, outcome matematiği ve TP/SL matematiği değiştirilmedi.

## Eklenen veya güçlendirilen davranışlar

1. Futures request-weight için thread-safe inflight reservation ledger.
2. Funding ve OI için thread-safe pending reservation sayaçları.
3. Admission projection:
   - `reportedUsedWeight + inflightReservedWeight + newEstimatedWeight`
   - `rollingSentCount + pendingReservations + 1`
4. Reservation yaşam döngüsü:
   - atomik acquire,
   - network çağrısından hemen önce sent'e dönüşüm,
   - unsent cancellation release,
   - response/429/418/error sonrasında general reservation release,
   - sent special-quota maliyetinin rolling pencerede korunması.
5. Spot ve Futures quota-domain attribution ayrımı.
6. Eski/restored `SPOT_*` aggregate'lerinden yanlış Futures utilization değerlerinin temizlenmesi.
7. Gerçek point zamanları:
   - `scanDurationSeconds`
   - `lifecycleRebuildDurationSeconds`
   - `snapshotRebuildDurationSeconds`
   - `tpSlRebuildDurationSeconds`
   - `checkpointDurationSeconds`
   - `postPointProcessingDurationSeconds`
   - `pointWallDurationSeconds`
8. ETA ve benchmark için `pointWallDurationSeconds` kullanımı.
9. Tek-run profil gözlemi ile güvenilir profil önerisinin ayrılması.
10. Yalnız aynı workload/config/result sözleşmesine sahip `FIXED_PROFILE` run'ları karşılaştıran cross-run benchmark.
11. Performans kapıları:
    - önceki profile göre minimum `%5` ek hızlanma,
    - 6-point kalibrasyonda minimum `%15`,
    - 97-point final doğrulamada minimum `%10` baseline hızlanması.
12. Unsafe bir önceki profil üzerinden daha yüksek profile sıçramayı engelleyen güvenlik zinciri.
13. TP/SL `max_workers=1` ve paralel worker sonuç eşdeğerliği regression testi.
14. `PARALLEL_PROFILE_VERSION = 1.2` ile ilk rollout boyunca P0/P1/P2/P3 için
    `3/3/3/3` post-entry worker alanı ve `--post-entry-workers 1..4` operational
    override. Worker `4` yalnız explicit ölçüm seçeneğidir.
15. Scanner quota aggregate'lerini mutate etmeyen, fakat canlı funding/OI rolling
    penceresini devralan ayrı Stage-4 research limiter.
16. Research-only quota/latency/safety telemetrisini scanner summary'sinden ayrı
    `post_entry_api_quota_summary.json` artifact'ına yazan Stage-4 raporu.
17. HTTP 418/interrupt sonrasında yeni endpoint çağrılarını kesen cooperative
    cancellation kontrolü.
18. Stage-4 research telemetry ve request-family sayaçlarının kesinti sonrasında
    `post_entry_api_quota_summary.json` içinden kümülatif restore edilmesi; canlı
    general/funding/OI kota state'inin `resumeState` ile korunması.
19. Scanner telemetry `OFF` olsa da catalog `exchangeInfo` içinden keşfedilen
    Futures request-weight limitinin fixed research limiter'a aktarılması.
20. `postEntryWorkersSource` runtime metadata alanı; kaynağı doğrulanamayan legacy
    worker `4` resume değerinin profil üst sınırı `3`e indirilmesi.
21. Research quota artifact'ının collector başlangıcı, tamamlanmış fetch ve her
    durable commit noktasında `IN_PROGRESS` checkpoint olarak yazılması; scope
    kapanışında `FINAL` durumuna geçirilmesi.
22. Resume telemetry üst-seviye latency, queue, parallelism, utilization ve hata
    sınıflandırmasının önceki session aggregate'leriyle birleştirilmesi.
23. Resume metadata worker değerlerinde string, float ve bool coercion'ın
    kaldırılması; yalnız gerçek `int` değerlerin kabul edilmesi.
24. Finalization stage'lerine `durationSeconds` eklenmesi ve Stage-4 ölçümünün
    `parallel_benchmark.json.postEntryCollectionDurationSeconds` alanına taşınması.
25. Aynı scanner profili altında workers `1/3/4` run'larını karşılaştıran,
    `CROSS_POST_ENTRY_WORKER_VALIDATED` üreten Stage-4-only comparator; `%40`
    worker-3 ve `%5` worker-4 incremental hız kapıları.
26. Worker comparator'da beş post-entry artifact için byte/SHA parity, request-family
    parity ve `post_entry_api_quota_summary.json` güvenlik kapıları.
27. Resume research artifact mevcutken scanner funding/OI seed'inin yeniden
    uygulanmaması ve `KeyboardInterrupt` için non-waiting executor shutdown.

## Cross-run CLI

```bash
python3 quota_benchmark.py \
  --compare-runs \
    backtest_runs/<P0-run> \
    backtest_runs/<P1-run> \
    backtest_runs/<P2-run> \
  --comparison-kind AUTO \
  --output profile_comparison.json
```

Güvenilir öneri yalnız bu karşılaştırmadan çıkar:

```text
recommendationQuality = CROSS_PROFILE_VALIDATED
```

Tek run içinde:

```text
recommendedProfile = null
recommendationQuality = SINGLE_RUN_NOT_CROSS_PROFILE_VALIDATED
```

## Korunan davranışlar

- Legacy score ve `scoreBreakdown`
- WATCH/CONFIRMED
- Setup type ve sıralama
- Opportunity type ve shadow skorlar
- Market phase
- Lifecycle event kuralları
- Snapshot/lifecycle outcome matematiği
- TP/SL matematiği
- Point'lerin sequential çalışması
- Deterministik result ordering
- Thread-safe run-local candle reuse
- Resume continuity
- LIVE dosya izolasyonu
- SCAN_ONLY / EVALUATION_ONLY / FULL_RUN
- P0/P1/P2/P3 profil değerleri
- Adaptive modun production varsayılanı olmaması

## Değiştirilen Stage 20 dosyaları

- `main.py`
- `api_quota.py`
- `quota_benchmark.py`
- `test_api_quota.py`
- `test_quota_benchmark.py`
- `test_stage20_integration.py`
- `README.md`
- Stage 20 dokümantasyonu ve test raporu

## Not

Canlı Binance fixed-profile benchmark çalıştırılmadı. Paket güvenli ölçüm ve cross-run karşılaştırma altyapısını sağlar; nihai profil seçimi aynı makine, ağ, IP, tarih aralığı ve workload ile oluşturulmuş gerçek P0/P1/P2 run'larından yapılmalıdır.
