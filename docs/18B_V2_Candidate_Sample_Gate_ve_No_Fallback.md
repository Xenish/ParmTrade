# Aşama 18B — V2 Candidate Sample Gate ve No-Fallback Sözleşmesi

## Amaç

Source outcome kapsamasını, legacy-selected outcome kapsamasını ve gerçek V2
candidate örnek büyüklüğünü birbirinden ayırmak.

## Üç ayrı nüfus

```text
sourceEvaluatedBySplit
legacySelectedEvaluatedBySplit
v2CandidateEvaluatedBySplit
```

Tanımlar:

```python
source = returnPct != null
legacy = legacyConfirmed and returnPct != null
v2 = candidate_policy_confirms(row, selected_policy) and returnPct != null
```

Migration sample gate yalnız:

```text
V2_SELECTED_EVALUATED_LIFECYCLES
```

nüfusunu kullanır.

## Minimumlar

```text
DEVELOPMENT >= 30
VALIDATION  >= 10
HOLDOUT     >= 10
```

DEVELOPMENT search sırasında 30 selected/evaluated lifecycle üretmeyen policy
rapor amaçlı diagnostic olabilir ancak `eligible` veya `selected` olamaz.

## Policy bulunamazsa

```text
candidatePolicySearch.selected = null
legacy_vs_v2.candidatePolicy = null
migration_recommendation.candidatePolicy = null
v2EvaluationStatus = NOT_EVALUATED_NO_DEVELOPMENT_POLICY
```

Hard-coded fallback policy yoktur:

```text
fallbackPolicyAllowed = false
noEligibleDevelopmentPolicyBehavior =
NO_V2_VALIDATION_OR_HOLDOUT_EVALUATION
```

VALIDATION ve HOLDOUT yalnız DEVELOPMENT'ta gerçekten seçilmiş frozen policy
varsa değerlendirilir.

## Recommendation sınıflandırması

V2 örnek minimumu karşılanmıyorsa:

```text
migrationRecommendation = COLLECT_MORE_DATA
```

Bu, kötü V2 performansı olarak yorumlanmaz. Performans kapıları ancak yeterli V2
sample bulunduğunda bilimsel anlam taşır.

## Config ve hash

Aşağıdaki sözleşmeler `calibrationConfigHash` kapsamındadır:

```text
objectiveOrder
tieBreakOrder
minimumV2SelectedEvaluatedBySplit
candidateEligibilityPopulation
noEligibleDevelopmentPolicyBehavior
fallbackPolicyAllowed
sampleGatePopulation
```

Bunlardan birinin değişmesi yeni bir calibration contract üretir.

## Production etkisi

```text
productionConfigChanged = false
automaticThresholdChanges = false
decisionModeAfterReport = LEGACY
```

## Regression matrisi

```text
Source 60/20/20, V2 10/2/2  → COLLECT_MORE_DATA
DEVELOPMENT V2 n=29          → selected = null
DEVELOPMENT V2 n=30          → policy seçilebilir
VALIDATION V2 n=9            → COLLECT_MORE_DATA
HOLDOUT V2 n=9               → COLLECT_MORE_DATA
V2 30/10/10 + diğer kapılar  → READY mümkün
```

No-candidate fixture'ında bütün DEVELOPMENT opportunity type değerleri
`UNCLASSIFIED` yapılır. Beklenen dört-rapor sözleşmesi:

```text
calibration_report.candidatePolicy = null
legacy_vs_v2.candidatePolicy = null
migration_recommendation.candidatePolicy = null
v2EvaluationStatus = NOT_EVALUATED_NO_DEVELOPMENT_POLICY
```

## Karşılaştırma kapısı

`_comparison_gate()` performans farklarını ancak V2 sample minimumunu karşıladıktan
sonra değerlendirir. Minimum altındaki sample:

```text
V2_EVALUATED_COUNT_BELOW_<minimum>
```

ile işaretlenir ve migration katmanında split'e özel `COLLECT_MORE_DATA` reason
code'una dönüştürülür. Bu davranış düşük sample'ı yanlışlıkla kötü strateji sonucu
olarak etiketlemeyi önler.

