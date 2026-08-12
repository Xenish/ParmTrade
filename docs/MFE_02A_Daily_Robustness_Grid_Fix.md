# MFE Aşama 2A — Daily Robustness Grid ve Completed Coverage Düzeltmesi

Bu düzeltme Stage 2 analiz katmanına aittir.

## Kontrat

- Day universe: bütün candidate variant lifecycle'larının `Europe/Istanbul` local day union'ı.
- Her local day için bütün `CANDIDATE_VARIANTS` satır üretir.
- `N`, yalnız completed 4h MFE/MAE lifecycle sayısıdır.
- `N == 0` ise `hasCandidates=false` ve rate/mean/median alanları null'dır.
- Comparison flag'leri yalnız hem baseline hem shadow `N>0` ise hesaplanır.
- Existing unique counts bütün lifecycle coverage'ını korur.
- `completedUniqueSymbolCount` ve `completedUniqueLocalTradingDayCount` yalnız completed 4h lifecycle coverage'ını ölçer.
