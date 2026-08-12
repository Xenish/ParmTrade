# Micro STALL Gate Counterfactual — 5–6 Ağustos

## Soru

`microStalled == true` kapısı olmasaydı, frozen giveback eşikleri ilk hangi kapalı 5m mumda sağlanırdı?

## Değişmeyen sözleşme

- Activation: aynı 15m DECELERATION episode'u
- `givebackPctPoints >= 1.50`
- `givebackFraction >= 0.35`
- Entry: ilk uygun kapalı 5m mumun close fiyatı
- Episode/lifecycle gözlem sınırı
- 15m V0.2 ve mevcut micro artifact'leri

Yalnız `microStalled == true` trigger kapısı kaldırılmıştır. Yeni threshold, state veya trading rule üretilmemiştir.

## Veri kaynağı ve coverage

- Watch episode: 44
- Persisted `micro_reversal_5m_path.jsonl`: 175 satır / 42 episode
- Raw `reversal_5m_research_path.jsonl`: 2112 satır / 44 episode
- Her episode: DECELERATION sonrasındaki +5m ... +240m arasında 48 kapalı OHLC mum
- Gerçek micro signal: 31
- STALL-gate olmadan ilk giveback bulunan episode: 33
- Mevcut micro signal'dan daha erken bulunan: 12
- Mevcut micro signal ile aynı: 19
- Yeni counterfactual signal: 2
- Observed path içinde threshold sağlamayan: 9
- 5m path içermeyen: 2

İki `NO_PATH` episode veri kaybı değildir: DECELERATION ile aynı 15m snapshot'ta BREAKDOWN oluşmuş ve ilk +5m kapanıştan önce watch expire edilmiştir. Diğer dokuz episode expiry'ye kadar gözlenmiş, fakat giveback eşikleri sağlanmamıştır.

Raw research recorder micro trigger/expiry durumundan bağımsızdır ve trigger sonrasında durmaz. 44 episode'un tamamında `open/high/low/close` eksiksizdir; unavailable episode yoktur. Bu path bir kez oluşturulduktan sonra alternatif entry outcome'ları için yeniden API isteği gerekmez.

## Sonuç

- Entry advance mean: 6.61 dakika
- Entry advance median: 0 dakika
- Maximum advance: 25 dakika
- Advance dağılımı: 0m=19, 5m=2, 10m=2, 15m=1, 20m=3, 25m=4

Gerçek signal classification'dan counterfactual classification'a geçiş:

- 9 `MICRO_SAME_TIME_15M` → `MICRO_LEADS_15M`
- 5 `MICRO_LEADS_15M` → `MICRO_LEADS_15M`
- 16 `MICRO_LAGS_15M` → `MICRO_LAGS_15M`
- 1 `MICRO_ONLY` → `MICRO_ONLY`

Tüm 44 episode için diagnostic satırlar `micro_no_stall_counterfactual.json` ve `.csv` içindedir. Artifact gözlem sınırının ötesinde mum veya trigger varsaymaz.

## Alternatif entry outcome'ları

İlk uygun no-STALL giveback close'u entry kabul edilerek `reversal_5m_research_path.jsonl` üzerindeki gerçek future LOW/HIGH mumlarından direction-aware SHORT outcome hesaplandı:

- Counterfactual entry: 33
- 15m outcome COMPLETE: 33
- 30m outcome COMPLETE: 33
- 60m outcome COMPLETE: 33
- 120m outcome COMPLETE: 33
- 60m MFE >= %3: 16/33
- 120m MFE >= %3: 19/33

Entry için candidate mumun close'u, MFE için yalnız entry sonrasındaki low'lar, MAE için yalnız entry sonrasındaki high'lar kullanılır. `micro_reversal_signals.jsonl` ve frozen 15m V0.2 artifact'leri değiştirilmez.
