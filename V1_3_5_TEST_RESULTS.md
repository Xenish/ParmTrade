# V1.3.5 Targeted Test Results

Final targeted gates:

- Market Structure / integration / semantic / V1.3.5 research: **124 passed**
- Stage-4 compact persistence/hardening (slow E2E hariç): **67 passed, 1 deselected, 81 subtests passed**
- Stage-5 + Stage-8 + parallel profiles: **99 passed, 21 subtests passed**
- Stage-7 policy simulator/integrity/hardening: **63 passed, 3 subtests passed**
- Additional classifier/origin semantic focused gate after metadata/performance cleanup: **101 passed**
- `compileall`: PASS

Real KOMA parity check:

- V1.3.4 vs V1.3.5 15m S/R: exact same
- V1.3.4 vs V1.3.5 1h S/R: exact same
- actionable FVG identities: same
- liquidity void identities: same
- micro/dormant imbalance identities: same
- all imbalance core payload fields: same after removing V1.3.5 origin-cleanliness evidence

Legacy artifact compatibility:

- One-day V1.3.4 run feature rows validated: **1,513**
- One-day V1.3.4 raw MarketStructure records validated: **1,281**
- Legacy semantic version: `2.0-semantic`
- Legacy projection version: `2.0-shadow`

## ParmTrade integration acceptance — 2026-08-11

- Source patch SHA-256: `5f6e26183e43462eec069ff0e740623f0ecc490ef310952c02b8adb4b2a92cd1`
- Market Structure + integration + semantic + research: **124 / 124 PASS**
- Stage-5 + Stage-8 + parallel profiles: **100 / 100 PASS**
- Stage-4 + frozen contracts: **59 / 59 PASS**
- Stage-9 clean-room/release: **6 / 6 PASS** (`196.970s`)
- Full project regression: **1282 / 1282 PASS** (`473.087s`)
- Full-suite process exit code: **0**
- SHA whitelist and clean-room compile/import/exact-file-set: **PASS**

Patch, son doğrulanmış V1.3.4 paketi ortak taban alınarak üç yönlü merge ile
uygulandı. Mevcut paralel collection/enrichment kodu, compact summary/envelope
provenance guard'ı ve unbounded raw-state injection reddi korundu.

Ortamda `pytest` kurulu olmadığı için aynı test dosyaları Python `unittest`
runner ile yürütüldü.

## Post-liquidity sweep/reclaim revalidation — 2026-08-11

Birleşik runtime sözleşmesi:

- Market Structure engine: `1.5.0`
- Market Structure schema: `1.9`
- Compact projection: `POST_ENTRY_RESEARCH_COMPACT_V2`
- Semantic summary: `3.0-semantic-liquidity`

V1.3.5 research sözleşmeleri birleşik ağaçta korunmuştur:

- FVG `originCleanliness` evidence ve `NONE_RESEARCH_ONLY` decision impact
- causal frozen-entry `StructureInteraction`
- legacy `2.0-semantic` / `2.1-semantic` okuma uyumluluğu
- coverage, summary/envelope provenance ve future-leakage guard'ları

Doğrulama sonuçları:

- Native Market Structure: **94 / 94 PASS**
- Liquidity + V1.3.5 integration/semantic: **87 / 87 PASS**
- Stage-4/5/8 + parallel + frozen contracts: **184 / 184 PASS**
- Full project regression: **1346 / 1346 PASS** (`334.949s`)
- Full-suite process exit code: **0**

İki stale native regression beklentisi `engineVersion=1.5.0` ve
`schemaVersion=1.9` ile güncellendi; runtime algoritmasında ek değişiklik
yapılmadı.
