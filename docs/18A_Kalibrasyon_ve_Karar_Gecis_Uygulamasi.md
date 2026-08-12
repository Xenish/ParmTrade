# Aşama 18 — Kalibrasyon ve Karar Geçiş Raporu Uygulaması (Contract 1.1)

## 1. Amaç ve sınır

Bu aşama dört shadow skorun bilgi taşıyıp taşımadığını ve rapor amaçlı V2 aday
politikasının kontrollü denemeye değer olup olmadığını ölçer. Production scanner,
WATCH/CONFIRMED, sıralama, lifecycle, outcome veya TP/SL davranışını değiştirmez.

Kalibrasyon yalnız bilimsel rapor üretir:

```text
productionConfigChanged = false
automaticThresholdChanges = false
decisionModeAfterReport = LEGACY
```

## 2. CLI

```bash
python3 backtest_lab.py --calibrate \
  backtest_runs/<run-1> \
  backtest_runs/<run-2> \
  --output /tmp/parmtrade-calibration \
  --split 60,20,20 \
  --horizon 1h \
  --correlation-warning-threshold 0.85
```

Desteklenen horizon'lar:

```text
15m
30m
1h
2h
4h
```

## 3. Kaynak run güvenliği

Her source run:

- `COMPLETED` ve eksiksiz olmalı,
- `decisionMode = LEGACY` taşımalı,
- aynı schema/model/score/config/snapshot/TP-SL contract'ını kullanmalı.

Aşağıdaki ortak sözleşme doğrulanır:

```text
schemaVersion
modelVersion
scoreVersion
configHash
snapshotOutcomeVersion
tpSlSimulationVersion
entryModelVersion
costModelVersion
decisionMode
```

Birden fazla run'daki aynı lifecycle aynı içerikteyse bir kez sayılır. Aynı ID
farklı içerikle gelirse işlem durur. Snapshot confidence kayıtlarında da aynı
conflict politikası uygulanır.

Kalibrasyon öncesi ve sonrası source artifact SHA-256 değerleri karşılaştırılır.
Çıktı klasörü source run'ın içine yerleştirilemez.

## 4. Bilimsel örnek birimi

Threshold ve outcome kalibrasyonunun örnek birimi unique lifecycle'dır. Kullanılan
alanlar ilk güvenilir sinyal durumuna aittir:

```text
initialSnapshot
initialScores
initialOpportunityType
initialSignalStatus
```

Final/latest ve look-ahead-sensitive durumlar threshold aramasında kullanılmaz.
Snapshot kayıtları yalnız confidence/data-quality ve lifecycle-içi confidence
kararlılığı teşhisinde kullanılır; örnek sayısını şişirmez.

## 5. Development / validation / holdout

Trading day'ler kronolojik ve gün bölünmeden ayrılır:

```text
DEVELOPMENT → threshold araması
VALIDATION  → frozen policy değerlendirmesi
HOLDOUT     → tek final değerlendirme
```

Varsayılan oran:

```text
60 / 20 / 20
```

Holdout policy:

```text
ONE_FINAL_EVALUATION_NOT_FOR_THRESHOLD_RETUNING
```

VALIDATION veya HOLDOUT verisi candidate threshold'larını hiçbir aşamada
etkilemez.

## 6. Candidate policy

Tek toplam skor yoktur:

```python
confirmed_v2 = (
    setupQuality >= X
    and confidence >= Y
    and risk <= Z
    and opportunityType in CONFIRMABLE_TYPES
    and not blockers
    and dataQuality == "COMPLETE"
)
```

Search yalnız DEVELOPMENT satırları üzerinde yapılır. Bir candidate policy'nin
seçilebilir olması için DEVELOPMENT içinde en az 30 **V2 tarafından seçilmiş ve
outcome'u değerlendirilmiş unique lifecycle** bulunmalıdır.

```text
candidateEligibilityPopulation = V2_SELECTED_EVALUATED_LIFECYCLES
minimum DEVELOPMENT = 30
```

Aynı DEVELOPMENT sonucu üreten birden fazla policy varsa deterministic sıralama:

```text
Objective:
1. MAX_MEDIAN_RETURN
2. MAX_POSITIVE_RATE
3. MAX_AVERAGE_RETURN
4. MIN_SYMBOL_CONCENTRATION
5. MAX_EVALUATED_COUNT

Tie-break:
1. HIGHER_SETUP_MINIMUM
2. HIGHER_CONFIDENCE_MINIMUM
3. LOWER_RISK_MAXIMUM
```

kullanılır.

Hiçbir candidate 30 evaluated lifecycle sınırına ulaşamazsa:

```text
candidatePolicySearch.selected = null
searchSampleWarning = NO_ELIGIBLE_POLICY_WITH_MINIMUM_DEVELOPMENT_SAMPLE
fallbackPolicyAllowed = false
```

olur. Hard-coded veya varsayılan bir 80/80/20 policy kullanılmaz. DEVELOPMENT'ta
policy seçilemezse VALIDATION ve HOLDOUT üzerinde V2 değerlendirmesi yapılmaz.

## 7. Score diagnostics

Her skor için:

- distribution ve percentile,
- missing rate,
- 0/100 saturation,
- collapsed-distribution guard,
- outcome bucket'ları,
- Spearman rank correlation,
- monotonicity,
- trading-day stability,
- symbol stability

üretilir.

Risk için beklenen yön ters korelasyondur. Confidence:

```text
DATA_RELIABILITY_NOT_WIN_PROBABILITY
```

olarak raporlanır. Snapshot confidence için COMPLETE oranı ve aynı lifecycle
boyunca confidence standart sapması/aralığı ayrıca hesaplanır.

## 8. Overlap ve double counting

Ayrı raporlanan ilişkiler:

```text
opportunity vs setupQuality
setupQuality vs risk
confidence vs dataQuality
```

Korelasyon threshold'u versioned kalibrasyon config'inin parçasıdır. Uyarı skor
veya feature'ı otomatik kaldırmaz.

## 9. Legacy / V2 karşılaştırması

Genel ve her split için üç farklı evaluated nüfus ayrı raporlanır:

```text
sourceEvaluatedBySplit
legacySelectedEvaluatedBySplit
v2CandidateEvaluatedBySplit
```

`sourceEvaluatedBySplit`, outcome bulunan bütün lifecycle'ları gösterir; V2 policy
örnek yeterliliği yerine kullanılamaz.

Ayrıca genel ve her split için:

- signal count,
- evaluated signal count,
- unique lifecycle count,
- positive rate,
- average/median return,
- MFE/MAE,
- net symbol concentration,
- trading-day stability,
- confusion matrix,
- missed legacy winners,
- removed legacy losers,
- new V2 signals

raporlanır.

## 10. Migration recommendation

```text
COLLECT_MORE_DATA
DO_NOT_MIGRATE
READY_FOR_CONTROLLED_TRIAL
```

Minimum kapılar:

- en az 100 unique lifecycle,
- en az beş trading day,
- DEVELOPMENT/VALIDATION/HOLDOUT bulunması,
- V2 candidate selected/evaluated lifecycle sayıları:
  - DEVELOPMENT >= 30,
  - VALIDATION >= 10,
  - HOLDOUT >= 10,
- kabul edilebilir missing/saturation/distribution,
- validation ve holdout'un legacy'den belirgin kötü olmaması,
- kabul edilebilir symbol/day concentration,
- source immutability,
- LEGACY decision mode.

V2 candidate örnek sayısı bu limitlerden düşükse performans kötü olarak
sınıflandırılmaz; öncelikle:

```text
COLLECT_MORE_DATA
```

üretilir. Örnek reason code'lar:

```text
V2_DEVELOPMENT_EVALUATED_COUNT_BELOW_30
V2_VALIDATION_EVALUATED_COUNT_BELOW_10
V2_HOLDOUT_EVALUATED_COUNT_BELOW_10
```

`READY_FOR_CONTROLLED_TRIAL`, Aşama 19 için yalnız adaylık anlamına gelir;
otomatik production geçişi değildir.

## 11. Çıktılar

```text
calibration_report.json
migration_recommendation.json
score_diagnostics.json
legacy_vs_v2.json
```

Dört dosya aynı:

```text
calibrationConfigHash
sourceRunVersionContract
```

değerini taşır. Böylece raporlar ayrı taşındığında da hangi source ve kalibrasyon
politikasına ait oldukları doğrulanabilir.

## 12. Bilinen sınırlamalar

- Historical outcome verisi hatalıysa kalibrasyon da hatalı olur.
- Confidence kazanma ihtimali değildir.
- Korelasyon nedensellik değildir.
- DEVELOPMENT threshold search overfit olabilir; validation ve untouched holdout zorunludur.
- Directional outcome ücret, slippage ve funding cost içermez.
- 100 lifecycle yalnız başlangıç kapısıdır; alt grup kararları daha fazla veri ister.

## 13. Raporlar arası policy tutarlılığı

Development search sonucu tek source of truth'tür. Policy seçilebildiyse aynı
frozen policy bütün raporlara taşınır. Seçilemediyse aşağıdaki üç alan birlikte
`null` olmak zorundadır:

```text
calibration_report.candidatePolicy
legacy_vs_v2.candidatePolicy
migration_recommendation.candidatePolicy
```

No-policy durumunda:

```text
v2EvaluationStatus = NOT_EVALUATED_NO_DEVELOPMENT_POLICY
validationEvaluationPerformed = false
holdoutEvaluationPerformed = false
```

olur. Böylece source outcome coverage'ın yüksek olması, gerçek V2 candidate
sample'ı yokken READY veya performans karşılaştırması üretmez.
