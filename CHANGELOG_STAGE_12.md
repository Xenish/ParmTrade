# ParmTrade — Aşama 12 Değişiklik Raporu

## Eklenenler

- Pure `calculate_shadow_scores(features)` fonksiyonu.
- Dört shadow skor: `opportunity`, `setupQuality`, `risk`, `confidence`.
- Açık component weight ve feature-usage sözleşmeleri.
- Ownership/feature usage doğrulama raporu.
- Snapshot JSON alanları: `legacyScore`, `scores`, `scoreDetails`, `scoreVersion`, `decisionScoreVersion`.
- Veri uygunluğu alanları: OI, funding, spot ve zaman hizalaması.
- Lifecycle alanları: `initialScores`, `latestScores`, `scoreExtremes`, `shadowScoreVersion`.
- LIVE ve batch result için `lifecycleShadowScores` görünümü.
- PARTIAL snapshot raw shadow score koruması.
- Terminale LEGACY/OPP/SETUPQ/RISK/CONF kolonları.
- Model config/hash içine shadow score weights ve feature usage sözleşmesi.

## Korunan legacy davranış

- `calculate_breakout()` tuple sonucu
- Legacy `score` ve `scoreBreakdown`
- WATCH/CONFIRMED
- Result sıralaması
- UPDATED/UPGRADED/DOWNGRADED kuralları
- Outcome hesapları
- Stage 9 request sayıları
- Stage 10 metadata/config-hash altyapısı
- Stage 11 breakout observation tracking

## Kapsam dışı bırakılanlar

- Opportunity type
- Market phase
- V2 decision policy
- Eşik optimizasyonu
- Persistent cache

## Aşama 12 kapanış düzeltmeleri

- TIME_MISMATCH için time alignment false yapıldı.
- excess volatility, buyer absorption ve leverage-only derived risk feature'ları eklendi.
- Shadow transform mapping/threshold'ları versioned constant altında toplandı.
- Feature usage exact score-set doğrulaması eklendi.
- 192 test ve 20.000-case breakout differential başarıyla tamamlandı.

## Aşama kapanış düzeltmeleri

- `TIME_MISMATCH` artık `timeAlignmentAvailable = false` üretir.
- `NO_SPOT_PAIR` veri veya zaman hizalama hatası sayılmaz.
- Risk shadow modeline üç legacy-aligned derived feature eklendi:
  - `excessVolatilityRisk`
  - `buyerAbsorptionRisk`
  - `leverageOnlyMove`
- Derived risk koşulları legacy label/blocker üretimiyle aynı boolean değişkenlerden beslenir.
- Bütün shadow mapping ve threshold değerleri `SHADOW_SCORE_TRANSFORMS` altında versiyonlandı.
- Transform sözleşmesi model config ve `configHash` kapsamına alındı.
- Shadow feature-usage doğrulaması score-name setlerini ve component sözleşmelerini tam olarak denetler.
- Risk component ağırlıkları yeni feature'larla birlikte açık biçimde toplam 100'dür.
