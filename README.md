# Binance Futures Momentum Scanner

## Gereksinimler

```text
Python 3.11+
İnternet bağlantısı
```

## Kurulum

macOS/Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Windows PowerShell:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Çalıştırma

macOS/Linux:

```bash
python3 main.py
```

Windows:

```powershell
python main.py
```

## Çıktılar

- Terminal tablosu
- `scan_results.json`

Skor ATR normalize momentum, RVOL, kırılım tazeliği, 1 saatlik trend, spot doğrulaması ve birleşik pozisyonlanma senaryosunu kullanır. `WATCH`, henüz tüm teyitleri tamamlamamış adaydır; `CONFIRMED`, teknik ve pozisyonlanma teyitlerini birlikte sağlayan adaydır. CVD değeri, trade-by-trade gerçek CVD değil, kline taker hacimlerinden hesaplanan bir proxy'dir. Skor başarı olasılığı değildir.

## Uyarı

Bu araç yatırım tavsiyesi üretmez ve otomatik işlem açmaz. Yalnızca public piyasa verileriyle teknik filtreleme yapar.
