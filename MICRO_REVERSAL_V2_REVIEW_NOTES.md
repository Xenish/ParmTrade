# Micro Reversal V2 — Review Notes

Bu paket Aşama 1–2 frozen implementation'ını ve Aşama 3 analysis-only validation raporunu içerir.

## Değişen çekirdek davranış

- Watch, 15m `DECELERATION` episode'unda açılır.
- Runtime bridge watch registration'ı yalnız edge event olan `decelerationStarted=true` snapshot'ında yapar. Aynı episode'un sonraki `state=DECELERATION` level snapshot'ları değişen analysis price/peak ile yeniden register edilmez; yalnız state history ve mevcut watch servicing için kullanılır.
- Kimlik `watchId = lifecycleId + ":" + episodeTimeMs` biçimindedir.
- 15m running peak'in gerçek `runningPeakObservedAtMs` değeri watch'a taşınır; peak yaşı DECELERATION zamanından yapay olarak sıfırlanmaz.
- Kapalı 5m snapshot ancak `microPeakAgeMinutes >= 30` ve `microPeakProgress30mPctPoints <= 0.5` ise `microStalled=true` olur.
- İlk `microStalled` snapshot'ta frozen V0.2 giveback şartları (`>=1.5pp` ve `>=0.35`) sağlanırsa, aynı 5m kapanış fiyatından `MICRO_FAST_GIVEBACK` oluşur.
- GIVEBACK yalnız micro STALL ile aynı anda veya en fazla `+15m` içinde signal üretebilir; deadline snapshot'ı da uygun değilse watch expire edilir.
- Bir lifecycle içindeki farklı DECELERATION episode'ları ayrı watch, signal ve comparator identity'sine sahiptir.
- 15m comparator micro sinyalden önceyse işlem crash etmez; signed lead ile `MICRO_LAGS_15M` diagnostic sınıfına alınır.
- Outcome provider `Micro5mDataUnavailableError` üretirse cycle exception ile sonlanmaz.

## Runtime bağlantısı

`main.py`, `run_micro_reversal_research_pass()` çağrısına Binance Futures kapalı 5m mum provider'ını geçirir.

Production akışında frozen `CHARACTER_REVERSAL_ENTRY_V0.2-shadow` producer yalnız immutable `post_entry_feature_path.jsonl` artifact'ini replay eder. Scanner timeline/matched adayları producer kaynağı değildir. Producer additive sidecar yazar:

```text
post_entry_reversal_v02_path.jsonl
```

Her frozen V0.2 `FAST_GIVEBACK` event'i, micro signal bulunup bulunmamasından bağımsız olarak aynı 5m provider ve mevcut `build_short_outcome_5m()` motoruyla değerlendirilir. Resume-safe, `watchId` keyed ayrı artifact şudur:

```text
v02_reversal_5m_outcomes.jsonl
```

Bu artifact yalnız mevcut V0.2 event timestamp/entry price üzerinde directional outcome üretir; yeni state, threshold, signal veya entry üretmez.

Alternatif entry araştırmalarını yeniden API çağrısı yapmadan çalıştırmak için her DECELERATION episode'unda trigger/expiry'den bağımsız devam eden ayrı raw OHLC artifact'i yazılır:

```text
reversal_5m_research_path.jsonl
```

Sabit pencere DECELERATION sonrasındaki `+5m ... +240m` kapanışlarıdır. Her satır open/high/low/close, timestamp-aware V0.2 state, running peak ve frozen giveback ölçülerini taşır. Micro signal oluşması recorder'ı durdurmaz. Böylece +120 dakikaya kadar seçilecek alternatif close-entry'ler için +120 dakikalık SHORT MFE/MAE path'i korunur.

Her sidecar snapshot'ı `microReversalV02` bridge'ini taşır:

```json
{
  "ruleVersion": "0.2-shadow",
  "state": "DECELERATION",
  "stateEvents": ["DECELERATION"],
  "decelerationStarted": true,
  "episodeTimeMs": 0,
  "analysisPrice": 0,
  "originalLongEntryPrice": 0,
  "runningPeakPrice": 0,
  "runningPeakReturnPct": 0,
  "runningPeakObservedAtMs": 0,
  "fastGiveback": false,
  "fastGivebackTimeMs": null,
  "fastGivebackEntryPrice": null
}
```

Frozen progression, recovery/reset, FAST_GIVEBACK, normal/fast BREAKDOWN ve REVERSAL_IMPULSE sözleşmesi `post_entry_research/v02_reversal.py` içinde deterministic olarak uygulanır. Source `dataQuality=PARTIAL` ise numeric inputların tamamı mevcut olsa bile producer snapshot'ı PARTIAL tutar ve transition üretmez. PARTIAL snapshot running peak'i/running peak zamanını, mevcut state'i, breakdown confirmation count ve recovery count değerlerini değiştirmez. Audit history kaydı `complete=false` olarak tutulur; temporal delta ve peak-progress hesapları yalnız `complete=true` referans kullanır. Böylece PARTIAL feature değerleri sonraki COMPLETE snapshot'ta DECELERATION/STALL ürettiremez. Full Feature Path bulunuyorsa timeline fallback kesinlikle kullanılmaz.

`v02StateAtTrigger`, micro signal timestamp'inde bilinen son 15m state'ten çözülür. RECOVERY/BREAKDOWN boundary'si uygulanmadan önce o boundary'ye kadar kapanmış 5m mumlar işlenir. State-only değişiklikler yeni path satırı olmasa da durable watch store'a yazılır.

## Aşama 3 validation raporu

Mevcut `micro_reversal_signals.jsonl` artifact'i değiştirilmeden iki deterministic reporting artifact'i üretilir:

```text
micro_reversal_comparison.json
micro_reversal_comparison.csv
```

Rapor `micro_reversal_signals.jsonl`, `post_entry_reversal_v02_path.jsonl` ve `v02_reversal_5m_outcomes.jsonl` arasında episode/watch identity üzerinden full outer join yapar. Sınıflar `MICRO_ONLY`, `V02_ONLY`, `MICRO_LEADS_15M`, `MICRO_SAME_TIME_15M` ve `MICRO_LAGS_15M`'dir.

JSON; iki yönlü coverage, 15m STALL episode/lifecycle kapsamı, benzersiz lifecycle/symbol/trading-day sayıları, 5m/10m/15m erken giriş bucket'ları, short entry improvement, 15/30/60/120m SHORT MFE/MAE, MFE >=1/2/3/5 hit oranları, MAE median/P75/P90, ayrı `MICRO_ONLY` ve `V02_ONLY` outcome grupları, aynı-cohort micro-vs-V0.2 deltaları ve episode detaylarını içerir. `outcomesByHorizon` altında üç ayrı deney görünümü vardır: `microAllSignals`, `v02AllSignals` ve `pairedSameCohort` (`v02AllPairedSignals` compatibility görünümü de korunur). CSV aynı full-outer episode karşılaştırmalarını wide satır formatında verir.

## Doğrulama

Hedeflenen micro, frozen V0.2 producer, bağımsız V0.2 outcome artifact'i, raw 5m research recorder, Aşama 3 full-outer reporting ve entegrasyon paketinden 62 test çalıştırıldı ve tamamı geçti. Resume/idempotency, exact symbol/episode raw-window cache, undefined relative-giveback'in trigger vermeden atlanması, loader seviyesinde watch metadata ve contiguous-timeline corruption kontrolü, geriye giden as-of boundary'de provider çağrılmaması, overlapping watch'larda market-candle OHLC identity, ortadaki eksik mumda yalnız güvenli contiguous-prefix persist edilmesi, gap tamamlanınca conflict üretmeden resume, atomic flush rollback, partial-resume tamamlama, durable identity conflict'in yutulmaması, trigger sonrası +240m kayıt, close-price entry doğrulaması, arbitrary-entry outcome, tekrarlanan DECELERATION level-state, provider data-unavailable, quota/runtime exception propagation, durable finalization failure, V02_ONLY runtime flow ve 15/30/60/120m rapor join'i bu suite içindedir.

Production failure audit'inde `QuotaEmergencyError` sınıfının `RuntimeError` türevi olduğu doğrulandı. Raw recorder artık yalnız beklenen `Micro5mDataUnavailableError` durumunu recoverable sayar; generic `RuntimeError`/quota emergency üst katmana taşınır ve batch finalization `FAILED` olarak durable biçimde resume edilebilir kalır. +240m provider boundary testi tam 48 kapalı 5m mum döndüğünü ve range sonundaki açık mumu almadığını doğruladı.

Bağımsız geniş regresyon incelemesinde `post_entry_research/__init__.py` dosyasının frozen Stage-1 byte sözleşmesine dahil olduğu doğrulandı. Yeni research yardımcılarının top-level public export'u kaldırıldı ve dosya beklenen frozen SHA-256 değerine (`2ddb9c...c9c5ea2`) geri döndürüldü. İki immutable-contract testi tekrar geçti. Research modülleri runtime tarafından doğrudan internal import edilir.

Gerçek 5–6 Ağustos Full Feature Path'in network-free structural replay'i `44/44` DECELERATION watch ve `35/35` V0.2 FAST_GIVEBACK outcome identity'sini tamamlayarak comparison artifact'ine ulaştı.

Aynı run için targeted raw 5m recorder `44/44` episode, episode başına `48` mum ve toplam `2112/2112` COMPLETE OHLC satırı üretti. Trigger sonrası kaydı bulunan gerçek micro signal sayısı `31/31`, unavailable episode sayısı `0` oldu. No-STALL counterfactual'taki `33/33` alternatif entry için 15/30/60/120m outcome COMPLETE üretildi.

İkinci bağımsız artifact audit'inde uygulama outcome fonksiyonları kullanılmadan 44 episode/2112 satırın running peak, running-peak return, current return, giveback pp ve giveback fraction değerleri doğrudan formülle yeniden hesaplandı; hata sayısı `0` oldu. Aynı şekilde 33 alternatif entry x 4 horizon = 132 SHORT MFE/MAE kontrolü raw future LOW/HIGH üzerinden bağımsız hesaplandı; hata sayısı `0` oldu.

Çapraz-episode market identity audit'inde 1497 benzersiz symbol/5m candle ve birden fazla watch tarafından paylaşılan 306 candle bulundu. Mevcut artifact'te farklı OHLC taşıyan shared candle sayısı `0` oldu. Store artık `(symbol, analysisTimeMs)` identity'sinde farklı OHLC'yi transaction öncesinde reddeder; böylece overlapping reversal episode'ları aynı market path üzerinde kalır.

Durable loader audit'inde aynı watch içindeki `lifecycleId/symbol/episodeTimeMs` metadata'sı immutable hale getirildi. Her watch path'i episode `+5m` noktasında başlamalı ve son persisted zamana kadar kesintisiz 5m prefix olmalıdır; eski/elle taşınmış gappy JSONL artık corruption olarak açıkça reddedilir. Gerçek 5–6 Ağustos artifact'i bu kontrollerden `44/44` watch ve her watch'ta `48` contiguous row ile geçti.

Uzun-run complexity audit'inde contiguous validation'ın her watch için tüm staged batch'i yeniden taradığı ve watch sayısıyla karesel büyüyebildiği tespit edildi. Ayrı `watchId -> staged analysis times` indeksiyle validation doğrusal hale getirildi. Sentetik 500 watch / 24.000 row transactional insert testi `0.26s` içinde tamamlandı; semantic suite değişmeden geçti.

Counterfactual edge-case audit'inde `givebackPctPoints >= 1.5` olup `givebackFraction=null` olan bir snapshot'ın `float(None)` nedeniyle raporu durdurabildiği görüldü. Frozen relative-giveback şartı null olduğunda sağlanmış sayılamayacağı için predicate null-safe hale getirildi; bu snapshot trigger üretmeden atlanır. Mevcut 5–6 Ağustos path'inde bu edge case yoktur ve 33/33 sonuç değişmemiştir.

API/window audit'inde farklı lifecycle watch'larının aynı symbol ve episode timestamp'ini paylaşabildiği görüldü. Başarılı raw provider sonucu yalnız recorder pass'i içinde exact `(symbol, episode, end, asOf)` key'iyle paylaşılır; derived running peak/giveback her watch için ayrı üretilmeye devam eder. Gerçek 44-watch topolojisinin network-free fresh replay'i provider isteğini `44 -> 37` düşürürken `2112/2112` row ve `44/44` complete episode üretti.

Gerçek 2–4 Ağustos Full Feature Path kalite paritesi:

```text
source:   COMPLETE=3682, PARTIAL=585
producer: COMPLETE=3682, PARTIAL=585
```
