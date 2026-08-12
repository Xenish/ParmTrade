# Liquidity Engine Stage 4 — Replay Validation + Backtest Readiness

## Eklenenler

- Full-dataset cutoff ile fiziksel truncation çıktısını karşılaştıran no-lookahead audit'i.
- UP, DOWN ve FLAT rejimlerinde 20 snapshot'lık hash kanıtı.
- Aynı cutoff'u üç kez üreten byte-determinism audit'i.
- Native liquidity pool/event değişimlerini temporal replay event stream'ine ekleme.
- KOMAUSDT için sekiz zorunlu vakanın event-level golden fixture'ı.
- SR01-benzeri geçici 15m acceptance ve 1h sweep/reclaim kabul testi.
- S/R ile overlap eden ve etmeyen pool'ların ayrı ayrı doğrulanması.
- Model A/B/C/D, altı ayrı hedef ve nested GroupKFold araştırma protokolü.
- H1–H4 pre-registration; bütün hipotezler `productionRule=false`.
- Causal `buySideTaken` / `sellSideTaken` Analysis Lab feature kayıtları.
- Mevcut backtest artifact'leri için Model D veri-hazırlık hard gate'i.
- Readiness gate için lifecycle/T0 observation unit, dört-filter cohort, A–D feature,
  altı target/class-support ve nested-fold feasibility kontrolleri.
- Dependency-free executable nested OOF Model A–D runner; train-fold preprocessing,
  inner-fold hyperparameter/threshold selection ve outer-test-only evaluation.
- Historical pool/S/R overlap ve SR01 resistance kanıtı için event-time snapshot.

## Davranış sınırı

- Liquidity pool/sweep/reclaim algoritma threshold'ları değiştirilmedi.
- S/R ve FVG algoritmaları değiştirilmedi.
- Scanner, candidate eligibility veya trade kararı değiştirilmedi.
- Model D production filtresi yapılmadı.

## Readiness sonucu

- Teknik engine/replay kapısı: `PASS`.
- KOMA OHLC/event golden doğrulaması: `PASS`.
- Harici TradingView trader sign-off: `PENDING_HUMAN_CONFIRMATION`.
- Model D vs C out-of-fold istatistiksel kapısı: `PENDING_DATA`.
- Production readiness: `NOT_READY`.
