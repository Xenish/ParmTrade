# MFE Stage 2 — Plan Uyumluluk Kontrolü

Kaynak: `02_Asama_Movement_Viability_Analytics.md`

## Plan test maddeleri

| # | Plan maddesi | Sonuç | Test / kontrol |
|---|---|---|---|
| 1 | MFE 0.99 failure | PASS | `test_099_is_failure` |
| 2 | MFE 1.00 success | PASS | `test_100_is_success` |
| 3 | MFE 2.99, MFE3 false | PASS | `test_299_is_not_mfe3` |
| 4 | MFE 3.00, MFE3 true | PASS | `test_300_is_mfe3` |
| 5 | Pending denominator dışı | PASS | `test_pending_does_not_enter_denominator` |
| 6 | Same-time child | PASS | `test_same_time_child` |
| 7 | 15m delayed | PASS | `test_15m_delayed_child` |
| 8 | Child yok → FULLY_EXCLUDED | PASS | `test_no_child_is_fully_excluded` |
| 9 | Delayed failure capture değil | PASS | `test_delayed_failure_is_not_captured` |
| 10 | Delayed success sacrifice değil | PASS | `test_delayed_success_is_not_sacrificed` |
| 11 | Failure capture formülü | PASS | `test_failure_capture_formula` |
| 12 | Success sacrifice formülü | PASS | `test_success_sacrifice_formula` |
| 13 | Candidate efficiency | PASS | `test_candidate_efficiency_formula` |
| 14 | Variant kendi MFE'sini kullanır | PASS | `test_variant_uses_own_mfe` |
| 15 | Baseline MFE child performansı değildir | PASS | Aynı testte child ve baseline mean MFE ayrışması |
| 16 | MAE rate hesapları | PASS | `test_mae_rates` |
| 17 | Zero MAE ratio güvenli | PASS | `test_mfe_mae_ratio_zero_mae` |
| 18 | Europe/Istanbul local day | PASS | `test_europe_istanbul_local_day` |
| 19 | Unique symbol | PASS | `test_unique_symbol_count` |
| 20 | Symbol concentration | PASS | `test_symbol_concentration` |
| 21 | Aynı gün tek sayılır | PASS | `test_same_day_is_counted_once` |
| 22 | Kaynak artifact değişmez | PASS | `test_analysis_does_not_mutate_candidate_artifacts` + SHA-256 pre/post |
| 23 | Variant lifecycle değişmez | PASS | Candidate tree SHA-256 pre/post birebir |
| 24 | Legacy scanner değişmez | PASS | Stage 1A→Stage 2 code diff + tüm legacy regression suite |
| 25 | Tüm testler geçer | PASS | 500 / 500 |

## Artifact kontrolü

Planın zorunlu `movement_viability/` ağacındaki bütün dosyalar fixture run'da üretildi.
`diagnostic_buckets/setup.csv` içinde hem `setupType` hem `opportunityType` ayrı dimension'dır.
`scores.csv` legacy score, dört shadow score ve signal sequence diagnostic'lerini içerir.

## Acceptance kriterleri

1. Üç variant gerçek lifecycle performansı karşılaştırılıyor — PASS.
2. MFE>=1/2/3/5 — PASS.
3. Failure capture/success sacrifice lineage-aware — PASS.
4. Delayed entry ayrı — PASS.
5. MAE/tail risk — PASS.
6. OI subgroup, filter değil — PASS.
7. Gün/sembol robustness — PASS.
8. Otomatik threshold seçimi yok — PASS.
9. Bütün testler — PASS (500/500).

## Değişmezlik kontrolü

Stage 1A ile `main.py` diff'i yalnız:

```text
movement_viability import
batch final artifact sonrası analiz çağrısı
candidate içeren EVALUATION_ONLY output sonrası analiz çağrısı
```

şeklindedir.

Scanner eşikleri final kodda hâlâ:

```text
MIN_PRICE_CHANGE_1H_PCT = 1.0
MAX_PRICE_CHANGE_1H_PCT = 10.0
MIN_RELATIVE_VOLUME_15M = 1.5
MIN_NORMALIZED_MOVE_ATR = 1.0
```

olarak korunmaktadır.

## Sonuç

Aşama 2 plan sözleşmesi uygulanmış ve plan bazlı yeniden kontrolden geçmiştir.
Bu rapor herhangi bir candidate threshold'u production için seçmez.
