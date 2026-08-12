# Aşama 14 — Market Phase State Machine

## Amaç

Scanner lifecycle'ından ayrı olarak piyasa hareketinin davranış aşamasını izlemek.

## İki ayrı kavram

```text
Signal lifecycle:
NEW / UPDATED / UPGRADED / DOWNGRADED / UNCHANGED / EXPIRED

Market phase:
IGNITION / EXPANSION / ACCEPTANCE / DECAY / EXHAUSTION / FAILED
```

Signal event ile market phase birbirine dönüştürülmemeli.

## Kapsam dışı

- Legacy status değişikliği
- Yeni skor eşikleri
- Trade açma
- TP/SL
- Cache

## 1. State sözleşmesi

Snapshot:

```json
{
  "marketPhaseCandidate": "DECAY",
  "marketPhase": "EXPANSION",
  "marketPhaseReasonCodes": [],
  "phaseConfirmationCount": 1
}
```

Lifecycle:

```json
{
  "initialMarketPhase": "IGNITION",
  "latestMarketPhase": "EXPANSION",
  "phaseHistory": [
    {
      "phase": "IGNITION",
      "enteredAt": "...",
      "reasonCodes": []
    }
  ],
  "pendingPhaseCandidate": null,
  "pendingPhaseCount": 0
}
```

## 2. State machine

Açık transition haritası:

```text
IGNITION → EXPANSION
IGNITION → FAILED

EXPANSION → ACCEPTANCE
EXPANSION → DECAY
EXPANSION → EXHAUSTION
EXPANSION → FAILED

ACCEPTANCE → EXPANSION
ACCEPTANCE → DECAY
ACCEPTANCE → FAILED

DECAY → EXPANSION
DECAY → EXHAUSTION
DECAY → FAILED

EXHAUSTION → DECAY
EXHAUSTION → FAILED
```

Geçersiz transition reddedilmeli veya reason code ile korunmalıdır.

## 3. Candidate phase

Pure function:

```python
def infer_market_phase_candidate(current_snapshot, previous_snapshot, lifecycle):
    ...
```

Ham feature değişimleri kullanılmalı:

- Fiyat ivmesi
- RVOL değişimi
- Taker/CVD değişimi
- OI değişimi
- Initial breakout holding
- Latest attempt holding
- Retest davranışı
- EMA/breakout extension
- Absorption/crowding

Dört skor yalnız yardımcı rapor olabilir; phase doğrudan score threshold'una bağlanmamalı.

## 4. Hysteresis

Kritik olmayan değişimler için iki ardışık snapshot onayı:

```text
ACCEPTANCE
DECAY
EXHAUSTION
```

`FAILED` açık yapısal kırılımda anlık olabilir.

`EXPANSION`a yeniden dönüş de en az iki doğrulama isteyebilir.

Açık constants:

```python
PHASE_CONFIRMATION_STEPS = {...}
```

## 5. PARTIAL veri

`dataQuality = PARTIAL` olduğunda:

- Candidate hesaplanabilir ama lifecycle phase değiştirilmemeli.
- Pending confirmation counter artırılmamalı.
- Eksik veri `DECAY` veya `FAILED` sayılmamalı.
- Raw candidate ayrı saklanabilir.

## 6. Range sonu ve resume

- ACTIVE_AT_RANGE_END phase history'yi kapatmamalı.
- Resume aynı phase history'yi üretmeli.
- Rebuild idempotent olmalı.
- Timeline ham snapshot immutable kalmalı.

## 7. Testler

En az:

1. NEW lifecycle IGNITION başlar.
2. IGNITION → EXPANSION.
3. EXPANSION → ACCEPTANCE.
4. EXPANSION → DECAY.
5. DECAY → EXHAUSTION.
6. Yapısal kırılım → FAILED.
7. Geçersiz transition korunur.
8. Hysteresis tek snapshot'ta phase değiştirmez.
9. İkinci doğrulamada phase değişir.
10. PARTIAL counter artırmaz.
11. PARTIAL phase değiştirmez.
12. Resume/rebuild duplicate history üretmez.
13. Legacy signal event değişmez.
14. Opportunity type ve phase çelişkisi ayrı alanlarda kalır.
15. Tüm testler geçer.

## Kabul kriteri

Market phase kararlı, açıklanabilir ve signal lifecycle'dan bağımsız olmalıdır.
