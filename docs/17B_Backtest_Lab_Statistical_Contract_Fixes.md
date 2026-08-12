# Aşama 17B — İstatistik ve Sözleşme Düzeltmeleri

## Düzeltilen sorunlar

1. Weighted snapshot raporundaki bütün ana metrikler lifecycle ağırlıklarını kullanır.
2. TP/SL exact strateji kombinasyonları karışık aggregate'den ayrılır.
3. Bütün kayıt nüfusu ile evaluated nüfus ayrı sayaçlarla raporlanır.
4. Record version'ları run metadata contract'ına bağlanır.
5. Raw prediction ve effective lifecycle state ayrı gruplama boyutlarıdır.
6. Konsantrasyon pozitif net katkı üzerinden hesaplanır.
7. Custom split oranları largest-remainder yöntemiyle birebir uygulanır.
8. Incomplete source run varsayılan olarak reddedilir.
9. Look-ahead-sensitive dimension manifestte açıklanır.

## Değiştirilmeyen dosyalar

```text
main.py
tp_sl.py
```

Bu dosyalar Aşama 16 tabanı ile byte-identical kalmıştır.
