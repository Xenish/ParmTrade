# Market Structure Integration — Quota Emergency Propagation Fix

## Amaç

Market-structure entegrasyonu sonrası `QuotaEmergencyError`/`QuotaProbeStopped` durumunun sembol-bazlı normal hata gibi yutulmasını engellemek.

## Değişiklikler

### `analyze_symbol_phase_1()`

Genel `RuntimeError` handler'ından önce:

```python
except QuotaEmergencyError:
    raise
```

eklendi.

### `analyze_symbol()`

Genel `RuntimeError` handler'ından önce aynı explicit re-raise eklendi.

Böylece global quota emergency sembol-bazlı `UNCERTAIN`/`error` sonucuna dönüştürülmez; üst seviye quota-safety akışına çıkar.

## Regression testleri

- `test_phase1_quota_emergency_is_reraised`
- `test_market_structure_quota_emergency_escapes_analyze_symbol`

## Paketleme

Standalone MarketStructureEngine V1.1 testleri final entegre pakete `market_structure_tests/` altında eklendi.

Çalıştırma:

```bash
python3 -m unittest discover -s market_structure_tests -p 'test_*.py' -q
```

## Değişmeyenler

- MarketStructureEngine V1.1 Python kaynakları değiştirilmedi.
- Legacy candidate/score/WATCH-CONFIRMED davranışı değiştirilmedi.
- Market structure hâlâ `SHADOW_ONLY`.
- FVG/SR matematiği değiştirilmedi.
- `dataQuality` policy değiştirilmedi.
- Historical cutoff değiştirilmedi.

## Test sonucu

```text
ParmTrade:             571 / 571 PASS
MarketStructureEngine:  46 / 46 PASS
```
