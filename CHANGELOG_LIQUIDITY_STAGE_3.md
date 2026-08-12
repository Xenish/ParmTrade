# Liquidity Engine Stage 3 — Compact Persistence + Analysis Lab

## Eklenenler

- Durable `marketStructureSummary.semantic.{15m,1h}.liquidity` namespace'i.
- Bounded nearest-pool ve latest sweep/reclaim/taken event nesneleri.
- Active pool, sweep/reclaim count, bars-since ve current-bar event alanları.
- Compact artifact projection `POST_ENTRY_RESEARCH_COMPACT_V2`.
- Semantic summary `3.0-semantic-liquidity`.
- `marketStructureRef` içine Market Structure `schemaVersion` provenance'i.
- Analysis Lab için 26 causal liquidity feature kaydı.
- 15m ve 1h liquidity distance/count numeric delta kaynakları.
- Yaklaşma, sweep, reclaim ve taken transition eventleri.
- Full-history post-entry snapshot'ları için coverage guard'ı.
- INT-LIQ-01–12 kabul test paketi.

## Geriye uyumluluk

- `POST_ENTRY_RESEARCH_COMPACT_V1` okunmaya devam eder.
- `2.0-semantic` ve `2.1-semantic` summary sözleşmeleri doğrulanmaya devam eder.
- Eski ref formatı eski artifact'ler için korunur; yeni `3.0` kayıtlar schema sürümünü ref'e bağlar.

## Semantic ayrım

- Liquidity özeti S/R zone ID veya state'lerini kullanmaz; kendi pool/event kimliklerini taşır.
- Raw pool/event history yalnız ephemeral engine state'tedir.
- Transition ve Analysis Lab alanları trade kararı üretmez; yalnız causal research evidence taşır.

## Bilerek yapılmayanlar

- Pool quality/ranking skoru eklenmedi.
- Sweep strength threshold'u veya valid/invalid sınıflaması eklenmedi.
- LONG/SHORT, entry/exit veya reversal kararı eklenmedi.
- Stage 4 replay/backtest tuning yapılmadı.
