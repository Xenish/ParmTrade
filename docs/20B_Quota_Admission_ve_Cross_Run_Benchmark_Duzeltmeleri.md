# Aşama 20B — Quota Admission ve Cross-Run Benchmark Düzeltmeleri

## Problem 1: Eşzamanlı admission yarışı

Eski akışta thread'ler yalnız tamamlanmış response header'larını görüyordu. Henüz response üretmemiş eşzamanlı isteklerin tahmini maliyeti admission hesabına girmiyordu.

Çözüm: atomik reservation ledger.

```text
Futures:
reported + inflight reserved + new estimate

Funding/OI:
rolling sent + pending reservations + new request
```

## Problem 2: Tek run'dan profil önerisi

Adaptive run içindeki farklı tarih point'leri aynı workload gözlemleri değildir. Bu nedenle tek run artık güvenilir `recommendedProfile` üretmez.

Ayrı fixed-profile run karşılaştırması:

```python
compare_profile_runs([p0_run, p1_run, p2_run])
```

kullanılır.

## Problem 3: Eksik point süresi

Eski `pointDurationSeconds` yalnız scan bölümünü temsil ediyordu. Lifecycle, snapshot, TP/SL ve checkpoint süreleri ayrı ölçülüp gerçek `pointWallDurationSeconds` üretildi.

## Problem 4: Spot/Futures attribution

Spot header'ları Futures quota state'ini ve Spot endpoint aggregate'inde Futures utilization değerini artık etkileyemez.

## Problem 5: TP/SL paralel eşdeğerliği

Aynı kaynak lifecycle ve snapshot simülasyonları:

```text
max_workers = 1
max_workers = 4
```

ile çalıştırılıp ID, entry, seviyeler, raw/resolved exit, return, holding ve unavailable reason alanlarında birebir eşit olduğu doğrulandı.
