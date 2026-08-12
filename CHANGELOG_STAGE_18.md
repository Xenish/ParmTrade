# Changelog — Aşama 18 Kalibrasyon ve Karar Geçiş Raporu

## Değiştirilen kaynaklar

Bu kapanış düzeltmesinde yalnız aşağıdaki dosyalar değiştirildi:

- `backtest_lab.py`
- `test_backtest_lab.py`
- `CHANGELOG_STAGE_18.md`
- `TEST_REPORT_STAGE_18.txt`
- `docs/18_Asama_Kalibrasyon_ve_Karar_Gecis_Raporu.md`
- `docs/18A_Kalibrasyon_ve_Karar_Gecis_Uygulamasi.md`
- `docs/18B_V2_Candidate_Sample_Gate_ve_No_Fallback.md`

`main.py`, `tp_sl.py` ve `test_main.py` değiştirilmedi. Scanner, outcome,
TP/SL ve production karar motorları onaylı Aşama 17/18 tabanıyla byte düzeyinde
aynıdır.

## Contract 1.1 — Üç ayrı evaluated nüfus

Kalibrasyon artık şu üç nüfusu ayrı raporlar:

```text
sourceEvaluatedBySplit
legacySelectedEvaluatedBySplit
v2CandidateEvaluatedBySplit
```

Tanımlar:

```text
source  = returnPct mevcut bütün lifecycle kayıtları
legacy  = legacyConfirmed ve returnPct mevcut kayıtlar
V2      = selected DEVELOPMENT policy tarafından seçilmiş ve returnPct mevcut kayıtlar
```

Source outcome coverage raporlanmaya devam eder fakat V2 migration sample gate'i
olarak kullanılmaz.

## V2 sample gate

Versioned minimumlar:

```text
DEVELOPMENT >= 30
VALIDATION  >= 10
HOLDOUT     >= 10
```

Migration sample gate nüfusu:

```text
V2_SELECTED_EVALUATED_LIFECYCLES
```

Minimum altındaki durumlar kötü performans olarak değil `COLLECT_MORE_DATA`
olarak sınıflandırılır. Açık reason code'lar:

```text
V2_DEVELOPMENT_EVALUATED_COUNT_BELOW_30
V2_VALIDATION_EVALUATED_COUNT_BELOW_10
V2_HOLDOUT_EVALUATED_COUNT_BELOW_10
```

## DEVELOPMENT policy eligibility

Candidate threshold search yalnız DEVELOPMENT üzerinde çalışmaya devam eder.
Bir policy'nin seçilebilir olması için DEVELOPMENT içinde en az 30 V2-selected,
evaluated unique lifecycle üretmesi gerekir.

Minimum altındaki policy'ler diagnostics içinde görülebilir fakat:

```text
eligible = false
selected = false
```

olur.

Hiçbir policy minimumu karşılamazsa:

```text
candidatePolicySearch.selected = null
searchSampleWarning = NO_ELIGIBLE_POLICY_WITH_MINIMUM_DEVELOPMENT_SAMPLE
```

## Fallback policy kaldırıldı

Hard-coded veya varsayılan `80/80/20` policy tamamen kaldırıldı.

No-candidate durumunda dört raporda tutarlı olarak:

```text
candidatePolicy = null
v2EvaluationStatus = NOT_EVALUATED_NO_DEVELOPMENT_POLICY
validationEvaluationPerformed = false
holdoutEvaluationPerformed = false
```

kullanılır. VALIDATION/HOLDOUT üzerinde V2 performans veya confusion matrix
hesaplanmaz.

## Comparison gate

`_comparison_gate()` artık minimum V2 evaluated sample parametresi alır.
VALIDATION veya HOLDOUT sample'ı minimum altındaysa performans kapısı bilimsel
karşılaştırma yapmaz; sample gate `COLLECT_MORE_DATA` üretir.

## Versioned calibration config

`calibrationConfigHash` kapsamına şunlar eklendi:

- objective order,
- tie-break order,
- split bazlı minimum V2 selected/evaluated sayıları,
- candidate eligibility population,
- no-candidate behavior,
- fallback policy yasağı,
- migration sample population basis.

Bu alanlardan herhangi biri değiştiğinde calibration config hash değişir.
Production decision mode değişmez:

```text
productionConfigChanged = false
automaticThresholdChanges = false
decisionModeAfterReport = LEGACY
```

## Korunan davranışlar

- DEVELOPMENT-only threshold search
- VALIDATION/HOLDOUT no-search politikası
- Lifecycle scientific sample unit
- Initial score/type/status kullanımı
- Score diagnostics ve correlation warning'leri
- Risk inverse interpretation
- Confidence data-reliability interpretation
- Legacy/V2 confusion matrix ve error kümeleri
- Multi-run version isolation
- Duplicate/conflict politikası
- Source artifact immutability
- Incomplete/non-LEGACY run rejection
- Dört calibration output artifact'i

## Testler

- `test_main.py`: 289 test
- `test_backtest_lab.py`: 76 test
- Toplam: 365 test
- Sonuç: 365/365 başarılı

Eklenen kapanış testleri:

- Source yeterli fakat V2 10/2/2 sample yetersizliği
- DEVELOPMENT 29/30 eligibility sınırı
- No-candidate null-policy ve no-fallback davranışı
- VALIDATION V2 n=9 sample gate
- HOLDOUT V2 n=9 sample gate
- Yeterli 30/10/10 sample ile READY erişilebilirliği
- Source/legacy/V2 nüfus sayaçlarının doğrudan ayrımı
- `_comparison_gate()` minimum V2 sample doğrulaması
- Candidate objective/tie-break/minimum/no-candidate/sample-basis hash kapsamı
