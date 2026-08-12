# Research Market Context v2

`market_breadth.py`, candidate filtrelerinden önce kurulan point-in-time piyasa
panelidir. Scanner karar yolunu değiştirmez; mevcut backtest run'ını araştırma
artifact'larıyla zenginleştirir.

## Universe sözleşmesi

- `ACTIVE_UNIVERSE`: `effectiveTimeMs` anında onboard edilmiş, delivery zamanı
  gelmemiş USDT perpetual kontratlar.
- `LIQUID_UNIVERSE`: active ve son 96 kapalı 15m candle quote volume toplamı en
  az 10M USDT olan kontratlar.
- Price breadth active universe üzerinden; RVOL/OI/taker cross-section liquid
  universe üzerinden hesaplanır.
- Percentile universe'ü price/RVOL/OI candidate eşiklerinden önce kurulur.

## Çıktılar

Tam çalışma:

```bash
python3 market_breadth.py \
  --run-dir backtest_runs/<run> \
  --universe-registry historical_universe_registry.json \
  --shared-cache-dir historical_series_cache \
  --workers 6
```

`<run>/research_market_context/` altında:

- `market_panel.jsonl`: her `effectiveTimeMs × symbol` için ham ve türetilmiş
  fiyat, volume, OI, taker ve spot alanları.
- `market_context_summary.jsonl`: BTC/ETH, active/liquid breadth ve 30m breadth
  delta'ları. Common-universe delta ayrıca tutulur.
- `candidate_context_features.jsonl`: percentile/rank/coverage, excess return,
  momentum ve non-overlapping acceleration feature'ları.
- `manifest.json`: universe, cutoff, coverage, başarısız fetch ve lineage.

Yalnızca mevcut snapshot candle'larından momentum üretmek için:

```bash
python3 market_breadth.py --run-dir backtest_runs/<run> --momentum-only
```

Bu mod API çağrısı ve yeni backtest yapmaz. Yalnızca
`closeTime < signalTimeMs` candle'larını kullanır.

## API maliyeti

Futures 15m fiyat/taker geçmişi sembol başına tüm aralık için sayfalı olarak
alınır ve cache'lenir. Cache kaydı sembol, API sembolü, veri ailesi ve istenen
başlangıç/bitiş sınırlarına bağlıdır; eski veya farklı aralığa ait kayıt sessizce
kullanılmaz. 24h likidite bu veriyle belirlendikten sonra OI ve spot yalnızca run
boyunca en az bir kez liquid olan semboller için alınır. Scan point başına ayrı
historical request yapılmaz.

`--shared-cache-dir`, scanner veya başka bir araştırma süreci aynı v2 cache
sözleşmesini kullanıyorsa ikinci network indirmesini engeller. Bu seçenek
verilmezse cache run'ın `research_market_context/cache` dizisinde tutulur.

Her point'te fiyat candle'ının `closeTime == effectiveTimeMs - 1` olması ve OI
örneğinin tam `effectiveTimeMs` timestamp'inde bulunması gerekir. Gap/stale değer
ileri taşınmaz; alan null ve kalite `PARTIAL` olur.

## Survivorship sınırı

Registry merge işlemi bugünkü catalog'da bulunmayan eski kayıtları silmez. Ancak
ilk registry yalnızca bugünkü `exchangeInfo` ile oluşturulursa geçmişte delist
olmuş kontratlar kendiliğinden keşfedilemez. Eksiksiz uzun dönem breadth için
kalıcı registry aynı `--universe-registry` dosyasıyla sürdürülmeli veya tarihsel
catalog kaynağından önceden doldurulmalıdır.

Registry aynı sembolün farklı onboard dönemlerini ayrı contract kayıtları olarak
korur ve gözlemlenen status değişimlerini `statusIntervals` içinde biriktirir.
Status gözlemi geçmişe doğru tahmin edilmez; registry oluşturulmadan önceki tam
status geçmişi için yine harici tarihsel catalog gerekir.

## Commit ve resume güvenliği

Çalışma başında manifest `RUNNING` olarak atomic yazılır. JSON/JSONL/CSV ve
registry dosyaları temp-file + fsync + atomic replace ile commit edilir. Başarılı
çalışmada hash ve row count içeren `COMPLETE`/`PARTIAL` manifest en son yazılır;
eski tamamlanmış manifest ile yeni yarım artifact'ların karışması engellenir.
