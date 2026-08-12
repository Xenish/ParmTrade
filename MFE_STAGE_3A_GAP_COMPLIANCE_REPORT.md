# MFE Stage 3A Gap Compliance Report

| Requirement | Result |
|---|---|
| LONG no future favorable high -> MFE entry anchor | PASS |
| SHORT no future favorable low -> MFE entry anchor | PASS |
| LONG no future adverse low -> MAE entry anchor | PASS |
| SHORT no future adverse high -> MAE entry anchor | PASS |
| Equal future touch preserves earliest entry-anchor zero MFE | PASS |
| Entry-anchor MFE time = 0 | PASS |
| Entry-anchor MAE time = 0 | PASS |
| MFE anchor + later MAE order | PASS |
| MAE anchor + later MFE order | PASS |
| Both anchors -> before flags null | PASS |
| `sameEntryAnchorMfeMaeExtreme` additive field | PASS |
| `sameCandleMfeMaeExtreme` restricted to real candle | PASS |
| MFE anchor -> preMfeMaePct=0 / preMfeWorstPrice=entry | PASS |
| `preMfeIncludesMfeCandleIntrabarUnknown` clarity field | PASS |
| MFE<=0 -> giveback unavailable | PASS |
| MFE<=0 -> giveback values null | PASS |
| Giveback aggregate availability counts | PASS |
| Giveback aggregate excludes unavailable rows from stats | PASS |
| NO_FAVORABLE_EXCURSION bucket | PASS |
| Positive-MFE giveback regression unchanged | PASS |
| Legacy numeric MFE/MAE regression unchanged | PASS |
| Scanner/candidate/lifecycle/Stage2/TP-SL untouched | PASS |
| 18 requested targeted tests | PASS |
| Existing Stage-3 tests continue to pass | PASS |
| Full project suite | 563/563 PASS |
