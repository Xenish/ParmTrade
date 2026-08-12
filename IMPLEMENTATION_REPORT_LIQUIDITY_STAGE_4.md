# ParmTrade Liquidity Engine — Stage 4 Uygulama Raporu

## Sonuç

Stage 4 replay/validation altyapısı tamamlandı. Engine'in native liquidity çıktısı
no-lookahead, determinism, temporal event replay ve KOMA golden vakalarıyla doğrulandı.
Araştırma tasarımı donduruldu; production trading davranışı değiştirilmedi.

## Teknik kabul matrisi

| Kapı | Sonuç | Kanıt |
|---|---|---|
| No lookahead | PASS | 20/20 cutoff, 0 mismatch, UP/DOWN/FLAT |
| Deterministic replay | PASS | 3 cutoff × 3 tekrar, aynı hash |
| Existing engine regression | PASS | Full suite 1.346/1.346 |
| Compact persistence | PASS | Stage 3 + Stage 4 regresyonları |
| Full-history backtest contract | PASS | `FIXED_WARMUP_FULL_HISTORY` |
| T+240 coverage | PASS | Horizon ve coverage guard testi |

Container'a ait `inputCandleCount` ve `droppedByCutoffOrDuplicateCount` diagnostics
alanları fiziksel truncation karşılaştırma hash'inden çıkarılır. Bu iki sayaç full input'ta
gelecekteki satırların cutoff ile atıldığını, truncated input'ta ise satırların fiziksel
olarak bulunmadığını tarif eder; market state/semantic çıktı değildir.

## Replay ve golden validation

- Replay diff stream'i `LIQUIDITY_POOL_CREATED`, `LIQUIDITY_POOL_STATUS_CHANGED` ve
  `LIQUIDITY_EVENT` kayıtlarını üretir.
- KOMA golden katalog sekiz zorunlu kategorinin tamamını içerir.
- SR01-benzeri vakada event-time snapshot'taki gerçek 1h resistance, geçici 15m
  close-above, sonraki rejection ve 1h close-below aynı event evidence zincirinde
  `BUY_SIDE_SWEEP_RECLAIM` olarak doğrulanır.
- Pool + S/R overlap ve pool-without-S/R-overlap vakalarının ikisi de event-time
  snapshot ile doğrulanır; final analysis snapshot historical event'e uygulanmaz.

## Araştırma protokolü

Model aileleri strict nested olarak donduruldu:

- Model A: dört mevcut filtre feature'ı.
- Model B: A + 15m/1h S/R.
- Model C: B + FVG.
- Model D: C + 15m/1h native liquidity distance/sweep/reclaim/taken/bars-since.

Altı hedef ayrı tutulur: `MFE_GE_1`, `MFE_GE_3`, `TP3_BEFORE_SL3`,
`SL3_BEFORE_TP3`, `MAE_LE_NEG_5`, `MAE_LE_NEG_10`. Aynı 15m bar içinde TP3 ve
SL3'e birlikte temas eden örnekler first-hit hedeflerinden çıkarılır.

Split sözleşmesi nested GroupKFold, `group=symbol` kullanır. Feature ve threshold
seçimi yalnız inner-train fold'larında; model değerlendirmesi yalnız outer-test fold'unda
yapılır. H1–H4 pre-register edilmiştir ve hiçbiri production rule değildir.

`post_entry_research.analysis_lab.liquidity_oof.run_nested_oof_model_comparison`
Model A–D karşılaştırmasını dependency-free ridge logistic estimator ile gerçekten
çalıştırır. Median imputation/scaling yalnız train fold'da öğrenilir, hyperparameter ve
classification threshold inner GroupKFold'da seçilir, skorlar outer-test OOF tahminlerden
üretilir. Runner strict readiness `READY` değilse çalışmayı reddeder.

## Readiness kararı

Mevcut dört backtest source'unda 17.629 snapshot vardır. Strict lifecycle/T0 seçimi
952 lifecycle bulur; bunların yalnız 4'ünde dört cohort predicate'i materialize'dır ve
bu dar kohort yalnız 4 symbol içerir. Artifact'lerde altı future target yoktur ve Model
D'ye eklenen 20 liquidity feature'ın tamamı materialize edilmemiştir.

- Statistical gate: `PENDING_DATA`.
- Model D vs Model C evaluation: `NOT_ALLOWED`.
- Production promotion: `NOT_ALLOWED`.
- In-sample sonuç tek başına kabul edilmez.

Yeni feature'lar varsayılan sıfırla doldurulmadı ve eski snapshot'lara sentetik liquidity
atanmadı. İstatistiksel kabul için Stage 3 projection ile yeni multi-symbol lifecycle
dataset'i üretilmeli ve dondurulmuş protokol out-of-fold çalıştırılmalıdır.

## Semantic kabul sınırı

OHLC/event-level KOMA golden validation `PASS` durumundadır. Trader gözünde anlamlılık
için hazırlanmış sekiz TradingView koordinatının harici manuel sign-off'u ayrıca
`PENDING_HUMAN_CONFIRMATION` olarak tutulur. Bu nedenle Stage 4 teknik olarak tamam,
liquidity engine ise henüz production-ready değildir.

## Değişen dosyalar (audit envanteri)

- `market_structure/replay.py`
- `market_structure/replay_validation.py`
- `post_entry_research/analysis_lab/registry.py`
- `post_entry_research/analysis_lab/liquidity_protocol.py`
- `post_entry_research/analysis_lab/liquidity_oof.py`
- `post_entry_research/analysis_lab/__init__.py`
- `test_market_structure_liquidity_stage4.py`
- `validation_data/KOMAUSDT_2026-07-27_2026-08-10/liquidity_stage4_golden.json`
- `LIQUIDITY_STAGE4_REPLAY_AUDIT.json`
- `LIQUIDITY_STAGE4_RESEARCH_PROTOCOL.json`
- `LIQUIDITY_STAGE4_READINESS_REPORT.json`
- `KOMA_LIQUIDITY_STAGE4_MANUAL_REPLAY.md`
- `CHANGELOG_LIQUIDITY_STAGE_4.md`
- `IMPLEMENTATION_REPORT_LIQUIDITY_STAGE_4.md`
- `TEST_REPORT_LIQUIDITY_STAGE_4.txt`
- `SHA256SUMS.txt`
