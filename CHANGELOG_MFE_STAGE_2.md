# MFE Stage 2 — Movement Viability Analytics

## Amaç

Stage 1/1A candidate variant lifecycle'larını değiştirmeden `%1.0/%1.5/%2.0`
minimum mutlak 1h hareket varyantlarını 4h MFE odaklı karşılaştıran read-only analiz
katmanı eklendi.

## Yeni modül

`movement_viability.py`

- `4h MFE >= %1` primary movement-viability hedefidir.
- Secondary hedefler `%2/%3/%5` MFE'dir.
- Pending 4h excursion kayıtları ana oranların denominator'ına girmez.
- Variant MFE/MAE değerleri kendi candidate lifecycle artifact'inden okunur.
- Baseline lineage `RETAINED_SAME_TIME / RETAINED_DELAYED / FULLY_EXCLUDED`
  olarak raporlanır.
- Delayed entry failure capture veya success sacrifice sayılmaz.
- Failure capture, success sacrifice ve candidate efficiency raporlanır.
- MAE tail-risk, MFE/MAE denge, local-day robustness ve sembol yoğunlaşması raporlanır.
- OI yalnız subgroup analizi olarak kalır; hard filter oluşturmaz.
- EMA/RVOL/taker/spot/setup/opportunity/legacy+shadow score/signal sequence yalnız
  diagnostic bucket olarak raporlanır.
- Otomatik `BEST_VARIANT` veya production threshold seçimi yoktur.

## Yeni artifact ağacı

```text
movement_viability/
├── manifest.json
├── variant_summary.json
├── variant_comparison.csv
├── baseline_lineage.csv
├── entry_delay_report.json
├── failure_capture_report.json
├── success_sacrifice_report.json
├── tail_risk_report.json
├── daily_robustness.csv
├── symbol_concentration.csv
├── oi_subgroups.csv
└── diagnostic_buckets/
    ├── ema.csv
    ├── rvol.csv
    ├── taker.csv
    ├── spot.csv
    ├── setup.csv
    └── scores.csv
```

## Entegrasyon

- Batch historical run sonunda candidate artifact'ler yazıldıktan sonra analiz otomatik üretilir.
- SCAN_ONLY run'da pending candidate'lar sayılır fakat MFE oranlarına katılmaz.
- EVALUATION_ONLY source candidate içeriyorsa evaluated candidate artifact'lerinden aynı
  analiz output run içine üretilir.
- Candidate artifact'i olmayan eski EVALUATION_ONLY source run davranışı değişmez.
- Standalone kullanım: `python3 movement_viability.py --run <run-dir>`.

## Değişmeyenler

- `MIN_PRICE_CHANGE_1H_PCT = 1.0`
- `MAX_PRICE_CHANGE_1H_PCT = 10.0`
- `MIN_RELATIVE_VOLUME_15M = 1.5`
- `MIN_NORMALIZED_MOVE_ATR = 1.0`
- WATCH/CONFIRMED
- Legacy ve shadow score formülleri
- Opportunity type
- Market phase
- TP/SL motoru
- Stage 20 quota/admission/parallel davranışı

## Test sonucu

```text
Stage 2 specific: 27 / 27 PASS
Full project suite: 500 / 500 PASS
```
