# CHANGELOG — MFE Stage 2A Daily Robustness Matrix Fix

## Scope

Stage 2 ana uygulaması kabul edilmiştir. Bu düzeltme yalnız `movement_viability` analiz çıktısını tamamlar; scanner, candidate threshold, lifecycle, score, opportunity type, market phase ve TP/SL davranışını değiştirmez.

## Değişiklikler

- `daily_robustness.csv` artık tüm local trading day × candidate variant kombinasyonlarını üretir.
- Bir day/variant kombinasyonunda completed 4h lifecycle yoksa satır atlanmaz:
  - `N = 0`
  - `hasCandidates = false`
  - oran/ortalama alanları `null`/CSV'de boş
  - baseline comparison flag'leri `null`/CSV'de boş
- Baseline comparator ancak aynı günde baseline ve ilgili shadow variant için completed lifecycle varsa çalışır.
- `variant_summary.json` içine additive alanlar eklendi:
  - `completedUniqueSymbolCount`
  - `completedUniqueLocalTradingDayCount`
- Backward compatibility alanları korunmuştur:
  - `uniqueSymbolCount`
  - `uniqueLocalTradingDayCount`
  - `uniqueSymbol`
  - `uniqueLocalTradingDay`
  - `uniqueDayCount`
- Pending lifecycle'lar mevcut unique sayaçlarda görünmeye devam eder; completed-only sayaçlara girmez.

## Test

- Önceki Stage-2 movement viability testleri: 27/27 PASS.
- Yeni Stage-2A regression testleri: 8/8 PASS.
- Movement viability toplamı: 35/35 PASS.
- Tüm proje suite'i: 508/508 PASS.
