# Changelog — Aşama 17 Final İstatistik ve Sözleşme Düzeltmeleri

## Değiştirilen kaynaklar

- `backtest_lab.py`
- `test_backtest_lab.py`
- `docs/17_Asama_Backtest_Analiz_Laboratuvari.md`
- `docs/17A_Backtest_Analysis_Lab_Implementation.md`
- `docs/17B_Backtest_Lab_Statistical_Contract_Fixes.md`

`main.py` ve `tp_sl.py` değiştirilmedi.

## Düzeltmeler

- Lifecycle-weighted snapshot raporunda average, median, trimmed mean, profit factor ve MFE/MAE gerçekten ağırlıklı hesaplanıyor.
- `weighted_median`, `weighted_trimmed_mean` ve `weighted_profit_factor` eklendi.
- Bütün kayıt nüfusu ile evaluated return nüfusu ayrı sayaçlarla raporlanıyor.
- MFE ve MAE için ayrı evaluated sayaçları eklendi.
- TP/SL kayıtlarına `tpSlStrategyKey = entryModel|scenarioId|ambiguityPolicy` eklendi.
- Lifecycle ve snapshot TP/SL evrenleri için exact strategy raporları eklendi.
- Karışık TP/SL overall aggregate `MIXED_STRATEGIES_DESCRIPTIVE_ONLY` olarak işaretlendi.
- Version isolation, kayıt sözleşmelerini run metadata ile karşılaştıracak şekilde güçlendirildi.
- Aşama 16 metadata'sındaki entry/cost version eksikleri için açık versioned fallback politikası eklendi.
- Snapshot prediction ve effective lifecycle state dört ayrı gruplama boyutuna ayrıldı.
- Sembol ve lifecycle konsantrasyonu pozitif net katkı üzerinden hesaplanıyor.
- Eski gross-positive konsantrasyon görünümü açık isimli alanlarda korunuyor.
- Custom split oranları deterministic largest-remainder day allocation ile uygulanıyor.
- Oranı sıfır olan split'e gün atanmıyor; gerçekleşen gün sayıları raporlanıyor.
- Incomplete run'lar varsayılan olarak reddediliyor; `--allow-incomplete` desteği eklendi.
- Manifest ve sample-quality raporuna source completion alanları ve incomplete warning eklendi.
- `latestBreakoutStatus` look-ahead-sensitive/descriptive-only olarak manifestte işaretlendi.

## Testler

- Aşama 16 tabanı: 289 test
- Aşama 17 laboratuvar testleri: 40 test
- Toplam: 329 test
- Sonuç: 329/329 başarılı
