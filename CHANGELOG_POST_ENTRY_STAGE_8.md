# CHANGELOG — Post-Entry Stage 8

## Hardening update

- Frozen hypothesis `specHash` canonical payload ile doğrulanır; aynı revision altında threshold/spec mutation reddedilir.
- Holdout yalnız `UNTOUCHED_HOLDOUT` source knowledge status ile çalışır; `PREVIOUSLY_SEEN` yeniden holdout yapılamaz.
- Split manifest source lifecycle ve split spec'ten canonical olarak yeniden kurulur; assignment/count/hash mutation reddedilir.
- Primary split information footprint sabit 240 dakikadır.
- Binary bootstrap her lifecycle cluster resample'ında gerçek `riskDifference` metriğini yeniden hesaplar.
- Minimum lifecycle/positive/negative support gerçek experiment gate'tir.
- İki-feature hypothesis interaction motoru gelene kadar reddedilir; threshold candidate'ları farklı spec/result kimliği alır.
- Running-state ve MarketStructure/delta registry quality dependency'leri explicit hale getirildi.

## Final confirmatory hardening

- Canonical Stage4/5/6 SHA kombinasyonları append-only `analysis_source_registry.jsonl` içinde kalıcı knowledge state'e bağlandı; görülen kaynak tekrar untouched olarak etiketlenemez.
- İlk canonical holdout erişimi source key'i konservatif olarak `PREVIOUSLY_SEEN` durumuna tüketir.
- Confirmatory execution gerçek `sourceManifestHash`, `AnalysisConfig` hash'i ve `splitSpecHash` ile frozen hypothesis'i birebir bağlar.
- Holdout öncesinde aynı spec/source/config/split'e ait diskte kalıcı `COMPLETE` validation result kanıtı zorunludur.
- Public `execute_holdout` sonuç yazımı, result hash doğrulaması ve ledger fsync/append işlemini tek canonical akışta tamamlar.
- Continuous bootstrap her lifecycle resample'ında gerçek `continuous_metrics().meanDifference` değerini yeniden hesaplar.
- Binary positive/negative support snapshot değil unique lifecycle sayar.
- `ANY_TRIGGER_PER_LIFECYCLE` V1'de silent snapshot semantiğine düşmek yerine açıkça reddedilir.

## Confirmatory reconciliation closure

- `AnalysisConfig.confidence_level` binary ve continuous bootstrap CI quantile hesaplarına taşındı; sonuç artifact'i kullanılan `confidenceLevel` değerini kaydeder.
- Confirmatory sonuçlar `observedDirection`, `matchesExpectedDirection` ve `confirmatoryStatus` (`PASS`, `FAIL`, `INCONCLUSIVE`) alanlarını üretir.
- Teknik olarak `COMPLETE` olsa bile beklenen yönün tersindeki VALIDATION sonucu holdout kapısını açamaz; holdout yalnız `confirmatoryStatus=PASS` ile çalışır.
- Kaynak knowledge status'u run bazına taşındı: `AnalysisSourceSpec(run_dir, knowledge_status)` aynı analizde DEV/VALIDATION/HOLDOUT kaynaklarının doğru statüyle birleştirilmesini sağlar.
- CLI'ye tekrarlanabilir `--source-spec RUN_DIR=KNOWLEDGE_STATUS` girişi eklendi; legacy `--run` kullanımı geriye uyumludur ve iki modelin karıştırılması reddedilir.
- Stage 8 frozen fixture tam confirmatory DEV -> VALIDATION -> HOLDOUT akışını, source registry'yi, access ledger'ı, result bağlarını ve artifact SHA'larını kapsayacak şekilde genişletildi.
