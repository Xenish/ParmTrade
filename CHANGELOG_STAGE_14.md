# Aşama 14 — Market Phase State Machine

## Eklenenler

- Signal lifecycle'dan bağımsız market phase state machine.
- Fazlar: `IGNITION`, `EXPANSION`, `ACCEPTANCE`, `DECAY`, `EXHAUSTION`, `FAILED`.
- Açık ve versioned transition haritası.
- Transition bazlı hysteresis/confirmation sözleşmesi.
- Pure `infer_market_phase_candidate(current_snapshot, previous_snapshot, lifecycle)` fonksiyonu.
- Raw-feature tabanlı expansion, acceptance, decay, exhaustion ve failure çıkarımı.
- Snapshot alanları:
  - `marketPhaseCandidate`
  - `marketPhase`
  - `marketPhaseReasonCodes`
  - `phaseConfirmationCount`
  - `marketPhaseVersion`
  - `marketPhaseChanged`
- Lifecycle alanları:
  - `initialMarketPhase`
  - `latestMarketPhase`
  - `phaseHistory`
  - `pendingPhaseCandidate`
  - `pendingPhaseCount`
  - `latestPhaseFeatureSnapshot`
- PARTIAL snapshot koruması: phase, pending counter ve baseline snapshot değişmez.
- Resume/rebuild idempotence ve timeline immutability.
- Model metadata/config hash'e `marketPhaseVersion` ve state-machine sözleşmesi eklendi.

## Korunan davranışlar

- Legacy score ve score breakdown.
- WATCH/CONFIRMED.
- Setup type.
- Result sıralaması.
- Legacy lifecycle event kuralları.
- Outcome hesapları.
- Stage 9 request benchmark.
- Stage 10 metadata/config hash altyapısı.
- Stage 11 breakout tracking.
- Stage 12 dört skor shadow mode.
- Stage 13 opportunity type shadow sınıflandırması.

## Doğrulama

- 225/225 unit ve regression testi geçti.
- 20.000-case `calculate_breakout()` diferansiyeli birebir eşleşti.
- Aşama 13 ile legacy snapshot diferansiyeli birebir eşleşti.
- Aşama 13 ile legacy lifecycle event/state diferansiyeli birebir eşleşti.
