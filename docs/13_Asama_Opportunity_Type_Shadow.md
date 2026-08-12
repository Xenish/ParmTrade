# Aşama 13 — Opportunity Type Shadow Sınıflandırması

## Amaç

Her matched snapshot'a fırsatın davranışsal/işlemsel karakterini eklemek.

`opportunityType`, skor değerlerinden değil ham feature'lardan üretilmelidir.

## Kapsam dışı

- WATCH/CONFIRMED değişikliği
- Skor eşikleriyle type belirleme
- Market phase
- TP/SL
- Yeni filtre
- Cache

## 1. Setup type ayrımı

```text
setupType
→ fiyat yapısının teknik biçimi

opportunityType
→ fırsatın davranışsal/işlemsel karakteri
```

İkisi korunmalı.

## 2. Primary type listesi

```text
QUALITY_BREAKOUT
SPOT_LED_BREAKOUT
PRE_BREAKOUT_MOMENTUM
BREAKOUT_RETEST
SQUEEZE_SETUP
SPECULATIVE_ACCELERATION
UNCLASSIFIED
```

Şunlar primary type olmamalı:

```text
FAILED_SETUP
EXHAUSTION_RISK
```

Bunlar tag/blocker veya market phase bilgisidir.

## 3. Tags

Örnek:

```text
SPOT_LED
FUTURES_LED
NEGATIVE_FUNDING
OI_EXPANDING
OI_CONTRACTING
LONG_CROWDED
EARLY_STAGE
OVEREXTENDED
ABSORPTION_RISK
FAILED_LATEST_ATTEMPT
INITIAL_BREAKOUT_HOLDING
```

## 4. Pure classifier

```python
def classify_opportunity(features):
    return {
        "opportunityType": "...",
        "opportunityTags": [],
        "opportunityReasonCodes": [],
        "classificationQuality": "COMPLETE"
    }
```

Kurallar yalnız ham feature'lardan oluşmalı.

Dairesel mantık yasak:

```text
score → type → score/status
```

## 5. Priority

Birden fazla type koşulu doğruysa deterministik priority kullanılmalı.

Önerilen sıra:

```text
SQUEEZE_SETUP
SPOT_LED_BREAKOUT
BREAKOUT_RETEST
QUALITY_BREAKOUT
PRE_BREAKOUT_MOMENTUM
SPECULATIVE_ACCELERATION
UNCLASSIFIED
```

Priority açık constant olmalı ve test edilmelidir.

## 6. Lifecycle

```json
{
  "initialOpportunityType": "PRE_BREAKOUT_MOMENTUM",
  "latestOpportunityType": "BREAKOUT_RETEST",
  "opportunityTypeHistory": [
    {
      "type": "PRE_BREAKOUT_MOMENTUM",
      "enteredAt": "...",
      "reasonCodes": []
    }
  ]
}
```

Type değişimi bu aşamada legacy lifecycle `UPDATED` üretmemeli.

İstenirse additive:

```text
opportunityTypeChanged = true
```

alanı snapshot'a eklenebilir.

## 7. PARTIAL veri

- Raw snapshot `classificationQuality = PARTIAL` olabilir.
- Lifecycle latest type eksik veri nedeniyle değiştirilmemeli.
- Önceki type korunmalı.
- Ham değerlendirme ayrı saklanmalı.

## 8. Testler

En az:

1. Her primary type için pozitif fixture.
2. Priority collision testi.
3. Type skor kullanmadan üretilir.
4. FAILED_SETUP primary type değildir.
5. EXHAUSTION_RISK tag'dir.
6. Setup type korunur.
7. Initial/latest type doğru.
8. Type history duplicate üretmez.
9. Resume history'yi korur.
10. PARTIAL type değişimi yapmaz.
11. Legacy score/status/event/sort değişmez.
12. Tüm testler geçer.

## Kabul kriteri

Opportunity type açıklayıcı shadow alan olmalı; mevcut karar motorunu etkilememelidir.
