# MarketStructureEngine V1.1 — ParmTrade Shadow Entegrasyonu

## Amaç

Standalone `market_structure` paketini güncel ParmTrade Stage3A koduna, legacy karar motorunu değiştirmeden bağlamak.

## Değişiklikler

- `market_structure/` V1.1 paketi proje köküne eklendi.
- `main.py` MarketStructureEngine V1.1'i import ediyor.
- Market structure yalnız mevcut scanner tarafından matched aday üretildikten sonra hesaplanıyor.
- Her matched aday için ayrı shadow fetch:
  - 15m: en fazla 200 kline istenir, son 192 tamamlanmış mum engine'e verilir.
  - 1h: en fazla 200 kline istenir, son 168 tamamlanmış mum engine'e verilir.
- Engine çağrıları `MARKET_STRUCTURE` request stage altında izlenir.
- Yeni additive result alanları:
  - `marketStructure`
  - `marketStructureStatus`
  - `marketStructureQualityReasons`
  - `marketStructureError`
  - `marketStructureIntegrationVersion`
- `build_initial_snapshot()` bu alanları lifecycle ilk snapshot'ına taşır.
- Model metadata/ref içine engine/schema/integration/config-hash bilgileri eklendi.
- Model config hash, market-structure config'ini de içerir.
- Summary içine AVAILABLE/PARTIAL/UNAVAILABLE sayaçları eklendi.

## Failure policy

Market-structure fetch veya analiz hatası:

- adayı reject etmez,
- legacy score'u değiştirmez,
- WATCH/CONFIRMED'u değiştirmez,
- `dataQuality` alanını değiştirmez,
- lifecycle event üretimini değiştirmez,
- yalnız `marketStructureStatus = UNAVAILABLE` ve hata/reason alanı üretir.

`QuotaEmergencyError` ise global quota safety davranışını korumak için swallow edilmez.

## Tarihçe yetersizliği

Engine çalışabiliyor fakat 15m/1h required history eksikse sonuç korunur ve:

```text
marketStructureStatus = PARTIAL
```

olur. Yeni listelenen pariteler bu nedenle legacy scanner'dan elenmez.

## Karar etkisi

```text
SHADOW_ONLY
```

Bu entegrasyon market structure bilgisini henüz score, candidate filter, opportunityType, marketPhase, TP/SL veya lifecycle kararında kullanmaz.

## V1.3.4 backtest semantiği ve Analysis Lab düzeltmesi

- Canlı yol `ROLLING_WINDOW` 192/168 bütçesini korur.
- Batch/backtest yolu sembol başına 30 günlük sabit warm-up geçmişini sayfalı
  indirir ve her analiz noktasında nedensel olarak dilimler.
- Backtest engine çağrıları `FIXED_WARMUP_FULL_HISTORY` scope'unda, 192/168
  kırpması olmadan stateless çalışır.
- V1.3.4 post-entry compact summary `2.0-semantic` sürümüne çıkarıldı.
- Stage-5 delta ve transition setleri directional/relevant/actionable/liquidity/
  dormant semantiğini kullanır.
- Stage-8 Analysis Lab registry yolları semantic özete bağlandı.
- Eski V1 artefaktları okunabilir ve byte-stable kaldı.
- KOMA 15m/1h fixture'ları release dosya manifestine dahil edildi.

## V1.3.4 post-entry coverage ve bounded persistence blocker fix

- Batch MarketStructure history end, son scan noktasından post-entry horizon
  kadar (`240` dakika) ileri alındı.
- Cache için timeframe-bazlı coverage metadata ve monotonik extension eklendi.
- Eksik coverage `MARKET_STRUCTURE_HISTORY_STALE` ile `PARTIAL` işaretlenir.
- Full-history engine state kalıcı katmandan ayrıldı.
- Timeline, lifecycle initial snapshot ve post-entry raw JSONL artık
  `POST_ENTRY_RESEARCH_COMPACT_V1` yazar.
- Compact artefakt semantic summary ile transition için gerekli directional,
  relevant, actionable, liquidity ve dormant ID setlerini taşır.
- KOMA kalıcı raw record boyutu `4,012,138` bayttan `18,711` bayta indirildi.
- V1.3.4 `marketStructureRef`; engine version, projection version ve history
  scope'u identity'ye bağlar. Frozen V1 ref uyumluluğu korunur.

## V1.3.4 raw integrity regression fix

- Eski `data.timeframes` beklentisine bağlı yedi regression testi compact
  `summary.semantic` / `transitionSets` sözleşmesine taşındı.
- `historyCoverageThroughMs > analysisTimeMs` validator tarafından reddedilir.
- Compact summary ile dış status/quality/error envelope provenance eşitliği
  doğrulanır.
- Full-history aktarımı public `analyze_symbol` imzasını değiştirmeyen iç phase
  context'e alındı ve frozen Stage-0 config hash sözleşmesi korundu.
- Gerçek tam koşu: `1236/1236 PASS`, `399.295s`, exit code `0`.
