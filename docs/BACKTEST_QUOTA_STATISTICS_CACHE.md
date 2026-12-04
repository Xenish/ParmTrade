# Kota istatistikleri önbelleği — 4 Aralık 2026

Geçmiş istek istatistiklerinin tekrar hesaplanması azaltıldı. İyileştirme mevcut
özet yolunda varsayılan çalışır; yeni CLI, veri formatı veya migrasyon yoktur.

## Değişiklikler ve korunan kurallar

- `992686f`: Gecikmeler bir kez sıralanır; median, p95 ve p99 bu sıralamayı
  paylaşır. Percentile interpolasyonu ve `statistics.mean` korunur.
- `49a0be8`: Toplam, stage, endpoint ve pencere hesapları içerik imzalarıyla
  yeniden kullanılır. Geçmiş event değişikliği, yeniden sıralama, kısaltma ve
  liste değişimi fark edilir. Değişmeyen gruplar/pencereler tekrar hesaplanmaz.
- `7d78d3b`: Çevrimdışı eşleştirilmiş kabul ölçümü aracı.

İmzalar hesapların kullandığı 16 alanın değişmez scalar projeksiyonundan oluşur.
Bellek içi pickle serileştirmesi yalnız byte karşılaştırması içindir; hiçbir
veri unpickle edilmez veya diske cache olarak yazılmaz. Scalar tipleri ve
float'ın işaretli sıfırı korunur. Sonlu olmayan sayılar ve beklenmeyen nesne
tipleri önbelleksiz hesaplanır. Event dönüşlerinin mevcut paylaşım davranışı
değiştirilmedi; yalnız event sayısına/nesne kimliğine güvenilmez.

Son toplam durum ve mevcut grupların son hesapları saklanır. Pencereler en fazla
dört farklı süre için LRU ile tutulur. Tam ve utilization-only görünümler ayrıdır.
Önceki oturumun pencereleri her çağrıda yeniden birleştirilir; güncel pencerenin
aynı anahtardaki eski pencereyi değiştirme davranışı korunur. Naive timestamp
pencereleri, host timezone değişimini kaçırmamak için önbelleksiz hesaplanır.

Canlı kullanım, limitler, rezervasyonlar, inflight ağırlık, retry/pause/drop
sayaçları, safety snapshot, generatedAtUtc ve resume state her çağrıda güncellenir.
Restore/attach işlemleri önbelleği geçersiz kılar. Restore percentile birleştirme
politikası değiştirilmedi. Ağ admission kilidinde sıralama yapılmaz; önbellek
ayrı kilitle korunur. Checkpoint sıklığı, writer kuyruğunun boşaltılması, mevcut
dosya yazım yöntemi ve ACK sırası değişmez.

## Testler

API kota, yeni cache karşılaştırmaları, temporal prefetch, paralel Stage 4,
hardening, payload store, checkpoint ve release testlerinde **231 test ve
121 alt test geçti**. Ağ engellendi; girişim sayısı 0.

Yeni karşılaştırmalar başlangıç sürümünün gerçek kodunu Git'ten yükler. Sabit
saatle; boş/tek/çift/eksik değerler, geçmiş düzenleme, stage/endpoint değişikliği,
liste kısaltma/sıralama, 60 saniye ve 5 dakika expiry, retry/reservation/limit,
restore/overlap/geç gelen event ve paralel append/summary kontrol edilir.
İşaretli sıfır, nonfinite fallback ve dışarı verilen özet/pencerenin değiştirilmesi
de kapsanır. Aggregate'ın okuduğu alanların imzada bulunması AST testiyle denetlenir.

## Çevrimdışı performans ölçümü

Başlangıç `f3cb45fbe64e91393af76667f63cc5990f15012c`; ölçülen uygulama
`7d78d3b8e03399ecd92038386bf346d535abbbc6`. Kaynak, mevcut arşivin
`api_quota_telemetry.jsonl` dosyasındaki kayıtlı event'lerdir. 5.500 ve 14.000
event birer ölçek örneğidir; gerçek yeni safe backtest yeniden çalıştırılmadı.

Her senaryo sekiz çağrıdan oluşur. “Karma” bir yeni event + bir değişmeyen
geçmiş çağrısını tekrarlar; “yeni” her çağrıdan önce bir event ekler.
Her senaryo beş eşleştirilmiş tekrarla, eski/yeni sıra dönüşümlü ve profiler
kapalı ölçüldü. Hazırlık, priming ve karşılaştırma ölçüm dışında tutuldu.
Summary yolu ile dosyaya özet/pencere yazan checkpoint yolu ayrı ölçüldü.

Aşağıdaki süreler **sekiz çağrının toplamı için beş tekrarın ortancasıdır**:

| Event | Yol | Akış | Eski sn | Yeni sn | Oran |
| --- | --- | --- | --- | --- | --- |
| 5.500 | Özet | Değişmeyen | 0,5940 | 0,1235 | 4,81 kat |
| 5.500 | Özet | Karma | 0,5019 | 0,2481 | 2,02 kat |
| 5.500 | Özet | Her çağrıda yeni | 0,3429 | 0,3526 | %2,81 yavaşlama |
| 5.500 | Checkpoint | Değişmeyen | 0,5213 | 0,1637 | 3,18 kat |
| 5.500 | Checkpoint | Karma | 0,6997 | 0,3177 | 2,20 kat |
| 5.500 | Checkpoint | Her çağrıda yeni | 0,6230 | 0,5151 | 1,21 kat |
| 14.000 | Özet | Değişmeyen | 1,5427 | 0,2443 | 6,32 kat |
| 14.000 | Özet | Karma | 1,5706 | 0,5996 | 2,62 kat |
| 14.000 | Özet | Her çağrıda yeni | 1,7390 | 1,0384 | 1,67 kat |
| 14.000 | Checkpoint | Değişmeyen | 2,2914 | 0,6480 | 3,54 kat |
| 14.000 | Checkpoint | Karma | 1,6823 | 0,8474 | 1,99 kat |
| 14.000 | Checkpoint | Her çağrıda yeni | 1,6944 | 1,3552 | 1,25 kat |

12 senaryo ve 120 tekil üretimde bütün çağrı dönüşlerinin mantıksal JSON
hash'leri eşleşti. Checkpoint senaryolarında son summary ve windows dosyalarının
SHA-256'ları da aynıydı. Kaynak dosyanın önce/sonra SHA-256'sı ve ölçülen kod
dosyalarının hash'leri değişmedi; ağ isteği girişimi 0.

Kabul koşulları: değişmeyen geçmişte en az 2 kat, karma akışta en az %20
iyileşme, her çağrıda yeni event akışında en fazla %10 yavaşlama. Bütün koşullar
geçti. Ölçümler aynı makinedeki bir seridir; dış sistem yükü tamamen kontrol
edilmedi. Oranlar toplam backtest veya tüm collector için hızlanma değildir.

Zamanlama dışında yapılan bellek kontrolünde summary + tam pencere cache'leri
5.500 event'te 5.164.853, 14.000 event'te 13.155.973 byte tuttu. Yirmi tekrar
çağrıda bu boyutlar değişmedi. Sekiz pencere süresi denendiğinde dört süre
tutuldu; boyutlar sırasıyla 8.277.464 ve 21.157.019 byte oldu. Bunlar cache'e
ulaşılabilir Python nesnelerinin `sys.getsizeof` toplamıdır; tüm süreç RSS'i değildir.

## Tekrar üretim ve geri dönüş

```sh
python3.13 benchmark_quota_statistics.py \
  --source-events backtest_runs/14-18AgustosBacktestValpha/api_quota_telemetry.jsonl \
  --output-dir integration_backups/quota-statistics-yeni-olcum
```

Kabul raporu ve bellek kontrolü
`integration_backups/quota-statistics-cache-2026-12-04/paired/` altındadır.
Ham ölçüm dosyaları Git'e dahil edilmedi. Mevcut Downside Lite dosyaları bu
çalışmaya eklenmedi veya değiştirilmedi.

Başlangıç etiketi: `backup/pre-quota-summary-cache-20261204T175055Z` → `f3cb45f`.
Çalışma dalı: `codex/quota-summary-cache`.

```sh
git revert 7d78d3b 49a0be8 992686f
```

Geri dönüş veri dosyalarını değiştirmez; kalıcı cache veya migrasyon yoktur.
