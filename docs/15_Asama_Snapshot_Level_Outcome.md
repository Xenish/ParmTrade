# Aşama 15 — Snapshot-Level Outcome

## Amaç

Bir lifecycle içindeki her değerlendirme anının tahmin gücünü ayrı ölçmek.

Lifecycle outcome korunur:

```text
Bir fırsat bir kez sayılır.
```

Snapshot outcome eklenir:

```text
Her değerlendirme anı ayrı ölçülür.
```

Bu iki evren aynı sayaçlarda karıştırılmamalıdır.

## Kapsam dışı

- WATCH/CONFIRMED değişikliği
- TP/SL
- Ücret/slippage
- Persistent cache
- Otomatik eşik optimizasyonu

## 1. Snapshot ID

```text
snapshotId =
modelVersion
+ symbol
+ effectiveTimeMs
```

Örnek:

```text
v1.3.0-MMTUSDT-1785948300000
```

Resume ve rebuild aynı ID'yi üretmeli.

## 2. Snapshot contract

```json
{
  "snapshotId": "...",
  "lifecycleId": "...",
  "symbol": "MMTUSDT",
  "effectiveTimeMs": 1785948300000,
  "signalEvent": "UPDATED",
  "marketPhase": "EXPANSION",
  "opportunityType": "SPOT_LED_BREAKOUT",
  "legacyScore": 57,
  "scores": {},
  "referencePrice": 0.1603,
  "referencePriceBasis": "SNAPSHOT_ANALYSIS_PRICE",
  "features": {},
  "outcomes": {},
  "excursions": {},
  "outcomeTrackingStatus": "PENDING"
}
```

## 3. Artifact

Yeni ayrı artifact:

```text
snapshot_outcomes.jsonl
```

veya JSON liste.

Timeline ham matchedResults içine outcome mutasyonu yapma.

Her completed point sonrası pending snapshot records checkpoint edilmelidir.

## 4. Outcome horizonları

Mevcut lifecycle horizonlarıyla aynı:

```text
15m
30m
1h
2h
4h
```

Ayrıca:

```text
1h MFE/MAE
4h MFE/MAE
```

## 5. Reference price

Snapshot'ın kendi giriş referansı:

```text
analysisPrice
```

olmalı.

Lifecycle'ın initial `signalPrice` alanı snapshot outcome'a taşınmamalı.

Açık alan:

```text
referencePriceBasis = SNAPSHOT_ANALYSIS_PRICE
```

## 6. Veri erişimi

Persistent cache ekleme.

Aynı outcome değerlendirme çağrısı içinde bir sembolün mumları bir kez çekilip birden fazla snapshot için bellekte kullanılabilir. Bu yalnız run-local evaluation reuse'dur ve disk cache değildir.

Look-ahead korunmalı.

## 7. İstatistiksel bağımlılık alanları

Her snapshot şunları taşımalı:

```text
lifecycleId
symbol
tradingDay
snapshotSequenceInLifecycle
lifecycleSnapshotCount
```

`lifecycleSnapshotCount` run sonunda finalize edilebilir.

Laboratuvar daha sonra:

```text
snapshotWeight = 1 / lifecycleSnapshotCount
```

hesaplayacaktır.

## 8. Resume/idempotence

- Aynı snapshotId iki kez yazılmamalı.
- Completed point resume'da yeniden outcome record üretmemeli.
- Failed point retry edildiğinde bir kez üretmeli.
- Interrupted run tamamlandığında kesintisiz run ile eşdeğer olmalı.

## 9. Testler

En az:

1. Aynı lifecycle içindeki üç point üç snapshot üretir.
2. Lifecycle count bir kalır.
3. Snapshot ID deterministiktir.
4. Resume duplicate snapshot üretmez.
5. Reference price snapshot analysisPrice'dır.
6. Lifecycle signalPrice değişmez.
7. Exact horizon candle kullanılır.
8. LONG ve SHORT yön hesabı doğru.
9. MFE/MAE doğru.
10. Future data score/phase/type'ı değiştirmez.
11. Timeline matchedResults immutable kalır.
12. Lifecycle ve snapshot summary ayrı sayaçlar kullanır.
13. Local outcome reuse request sayısını azaltır fakat sonucu değiştirmez.
14. Tüm testler geçer.

## Kabul kriteri

Snapshot tahmin gücü ayrı ve idempotent biçimde ölçülebilmelidir.
