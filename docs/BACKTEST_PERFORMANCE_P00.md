# P00: Toplam backtest süresini azaltma

3 Aralık 2026. İlk hedef mevcut kapsamla toplam süreyi azaltmaktır. Veri kapsamı
gereksinimleri [çalışma planında](BACKTEST_DATA_UPGRADE_PLAN.md) korunur.

## Uygulanan değişiklikler

| Commit | Değişiklik | Korunan sözleşme |
| --- | --- | --- |
| `9ae91e9` | Payload günlüğündeki gereksiz derin kopyaları kaldırma | Günlük doğrulama, yazıcı kilidi ve dışarı verilen snapshot'ların bağımsızlığı |
| `126a089` | Kota özetinde aynı grubu tekrar hesaplamama, kullanım pencerelerinde gereken alanları hesaplama | Tam pencere çıktıları, stage/endpoint sayıları, retry ve canlı kota zaman aşımı |
| `b7185fd` | Stage 4 materialize envanterini toplama sonunda bir kez yazma | Her grup için kalıcı günlük checkpoint'i, yazım sonrası ACK ve kesintiden devam |
| `e752385` | Batch taramalarında sembol/zaman dilimi başına UTC günlük 15m/1h ham mum paylaşımı | API'nin ham limit penceresi ve kapanış filtresi, aynı ham değerler ve cutoff |
| `75c83c5`, `ef8eaf8` | Timeline append'inde doğrulanmış sıkıştırılmış içeriğe bağlı önbellek ve kullanılmayan nesne kopyasını kaldırma | Her referansta dosya okuma/hash kontrolü, tam journal zinciri, fsync, envanter onarımı ve public replay doğrulaması |

Günlük mum önbelleği batch içinde otomatik kullanılır. Her sembol/zaman dilimi
için bir gün ve ısınma aralığı bellekte tutulur. Desteklenmeyen sorgu, boşluk,
eksik listeleme geçmişi veya başarısız toplu indirmede mevcut doğrudan sorguya
dönülür. Kota acil durdurma ve kullanıcı kesmesi iletilir. Batch tamamlandığında
veya hata verdiğinde önceki önbellek bağlamı geri yüklenir. Resume yeni bir
bellek önbelleği kurar.

15m ve 1h kaynakları kendi zaman dilimlerinden indirilir. Mevcut endpoint
davranışında tam kapanış sınırındaki yeni oluşan mum ham `limit` içinde yer
tutar; sonra `closeTime < cutoff` filtresi uygulanır. Örneğin 30 ham 15m mum
29 kapalı mum verir. Önbellek aynı pencereyi seçer. Gelecek gün içi mumlar
depolama penceresinde bulunsa da önceki cutoff'un feature girdisine verilmez.

## Ölçümler

| İş yükü | Önce | Sonra | Doğrulama |
| --- | --- | --- | --- |
| Kayıtlı Stage 4 depolama/ACK akışı, 12 lifecycle ve 204 gözlem | 109,779 sn | 69,061 sn | Sekiz çıktı dosyasının SHA-256 değerleri eşit; %37,1 süre azalması |
| Gerçek Binance geçmişinden 12 adet 15m/1h pencere sorgusu | 12 HTTP, 3,8569 sn | 4 HTTP, 1,1962 sn | Ham mum listeleri birebir eşit |
| Normal scanner girişinden 13 zaman noktası, gerçek mumlar | 10 mum isteği | 2 mum isteği | Süre alanları hariç tüm tarama çıktıları eşit; bir eşleşen sinyal içeriyor |
| Sentetik iki gün boyunca her 15 dakikalık sınırda iki zaman dilimi | 384 ayrı pencere | 4 aralık indirmesi | Her pencere doğrudan sorgunun ham limit/kapanış filtresiyle eşit |

Stage 4 karşılaştırmasının başlangıcı `f7ef0ed` sürümüdür. Aynı yaklaşık
280 MB'lık arşiv deposunun ayrı kopyaları, aynı 17.949 blob envanteri ve aynı
kayıtlı gözlemler kullanıldı. Zamanlayıcı, durable yazım, ACK, tracker,
checkpoint ve kota özeti yolları çalıştırıldı. Ağ ve feature hesaplamaları
kayıtlı girdilerle sağlandı; kaynak kopyalama süreye dahil edilmedi. Profil aracı
kapalı tek eski/yeni ölçüm çifti raporlandı.

Eşleşen sekiz çıktı: feature JSONL, ham market-structure JSONL, tracker,
collection summary, collection progress, kota özeti, manifest ve manifest
günlüğü. Kaynak arşivin kontrol edilen metadata, tracker, manifest ve günlük
hash'leri de eşleşti.

Gerçek API sorgu denemesi BTCUSDT için 15 Ağustos 2026 UTC gününde ve ertesi
gün sınırında altı cutoff kullandı. İki yöntem aynı kapanmış mum sayılarını
verdi. Ağ süreleri tek denemedir ve bağlantı koşullarından etkilenir.

Normal scanner karşılaştırması 1000RATSUSDT için sinyal çevresindeki 13 noktada
çalıştırıldı. Mevcut saatlik ticker önbelleği her iki tarafta da kullanıldı.
Funding, OI, spot evreni ve market-structure çıktıları kontrollü tutuldu.
Bu karşılaştırma mum indirme değişikliğinin scanner çıktısına etkisini sınar.

Bu ölçümler tüm backtest süresindeki kazanım değildir. Arşivdeki yaklaşık
20 saatlik çalışmanın ağ, tam feature hesaplaması ve finalization maliyetlerini
içeren yeni bir uçtan uca süre henüz ölçülmedi.

Sonraki finalization ölçüm adımı tamamlandı: mevcut arşivde provenance ve kalite
üreticileri profil kapalı toplam 127,46 dakika sürdü. Ayrı profil, aynı Stage-4
girdilerinin tekrar doğrulanması ile alan adı işlemlerinin maliyetini gösterdi.
İlk aday normalizasyon/tokenizasyon helper'larının sınırlı önbelleğidir; bu
fonksiyonların mikrodenemesinde aynı sonuçlarla 3,53 kat hız görüldü. Her iki
tam koşuda çıktılar eşleşti ve bütün kaynak dosyaları aynı kaldı.
[Tam rapor ve ilk optimizasyonun uygulama tarifi](BACKTEST_FINALIZATION_BENCHMARK.md)
ayrı belgede kayıtlıdır. Bu yeni ölçüm adımında motor davranışı değiştirilmedi.

Ardından normalizasyon/tokenizasyon önbelleği `b1b8f72` ile motora uygulandı.
Gerçek eski/yeni kodun kontrollü anahtar mikroölçümünde aynı sonuçlarla 3,31 kat
hız görüldü. Yeni motorla aynı arşivde provenance ve kalite toplamı 61,01 dakika
oldu; önceki kayıtlı değer 127,46 dakikaydı. Bu iki farklı zamandaki tek koşunun
gözlenen farkıdır; sistem/cache koşulları tamamen sabitlenmedi ve toplam
backtest hızlanması anlamına gelmez. Çıktılar ve bütün kaynak dosyaları eşleşti.
226 test ve 148 alt test geçti. Ayrıntılar aynı raporun uygulama bölümündedir.

4 Aralık checkpoint uygulaması tamamlandı. Aynı kayıtlı girdilerle timeline
append + kalıcı manifest checkpoint'i, 385. noktada üç sıcak denemenin
ortancasında 31,7966 → 1,4847 saniye oldu (21,42 kat). 25. ve 100. noktalarda
11,93 ve 22,49 kat ölçüldü. Üç çıktı dosyası birebir eşleşti, bütün 18.475 kaynak
dosya aynı kaldı ve ağ isteği olmadı. İlgili toplam 157 test ve 98 alt test geçti.
Bu, toplam backtest veya main'in tüm checkpoint işleri için hızlanma oranı
değildir. [Yöntem, güvenlik sınırları ve geri dönüş](BACKTEST_CHECKPOINT_CACHE.md).

Yerel ölçüm ayrıntıları `integration_backups/performance-p00/` altında tutulur
ve ham arşivlerle birlikte Git dışında bırakılır.

## Kontroller ve geri dönüş

269 hedefli test geçti. Kapsam: kota, depolama, paralel toplama, Stage 4,
kesintiden devam, 1m First-TP/SL, market-structure entegrasyonu ve yeni mum
önbelleği. Testlerde gerçek ağ erişimi engellendi.

Ana test grubunda 321 test çalıştı; 317 geçti. Başlangıç sürümünde de bulunan
aynı dört test, sıkıştırılmamış JSONL yolunu doğrudan okumaya çalışırken hata
verdi. Yeni hata veya assertion başarısızlığı gözlenmedi. Eski/yeni logları
`integration_backups/performance-stage1-checks/` altındadır.

Çalışma dalı `codex/performance-2026-12-03`. Başlangıç yedeği
`backup/pre-performance-2026-12-03` (`ced2e40`), bu P00 paketinin öncesindeki
1m özellikli sürüm `backup/pre-p00-2026-12-03` (`f7ef0ed`) etiketindedir.
Değişiklikler GitHub'da ayrı commit'ler olarak saklanır. İstenilen performans
adımı kendi commit'i üzerinden `git revert <commit>` ile geri alınabilir.
Tam paketi geri almak için performans commit'leri en yeniden eskiye
`e752385`, `b7185fd`, `126a089`, `9ae91e9` sırasıyla revert edilir.

## Funding/spot cache modları — 4 Aralık 2026

Yeni tam backtest'lerde varsayılan `safe` oldu. Eski varsayılan davranış
`--post-entry-cache-mode shadow` ile açıkça seçilebilir.

| Mod | Davranış | PASSED kanıtı |
| --- | --- | --- |
| `safe` (varsayılan) | Uygun önbelleği kullanır; karşılanamayan noktada doğrudan sorguya döner | Gerekli |
| `shadow` | Doğrudan sorgu sonucunu kullanır, önbellekle eşleşmesini kaydeder | Üretir |
| `off` | Funding/spot veri önbelleği kullanmadan doğrudan sorgular | Gerekmez |

Yeni `safe` run için `--post-entry-cache-attestation /yol/parity.json` verilmelidir.
Dosyanın PASSED, schema ve policy kontrolleri taramadan önce yapılır; eksik veya
geçersiz kanıt başlangıçta açık hata verir. Sembol/zaman ve spot eşlemesi kapsamı
Stage 4 başlamadan doğrulanır; kapsamı karşılamayan kanıtla cache kullanılmaz.

Mod ve doğrulanmış kanıt, run oluşturulunca mevcut temporal manifest biçiminde
saklanır. Böylece tarama sırasında kesilen run da kayıtlı seçimiyle devam eder;
harici kanıt dosyasının tarama boyunca yerinde kalması gerekmez. Devam eden
run'ın modu sessizce değiştirilmez. Eski, manifestsiz run'larda Stage 4 başlamışsa
`off`, henüz başlamamışsa eski varsayılan `shadow` korunur.

Bu değişiklik cache seçim/cutoff kurallarını veya veri sütunlarını değiştirmez.
Geri dönüş etiketi: `backup/pre-default-safe-20261204T083450Z` (`97a4779`).
Varsayılan seçim, erken kanıt kontrolü, kayıtlı kanıtla devam, açık shadow/off
modları ve mevcut Stage 4/storage kontrollerinde 182 test ve 102 alt test geçti.
Testlerde ağ engellendi; ağ isteği girişimi 0. Gerçek backtest çalıştırılmadı.

## Kota istatistiklerinin yeniden kullanılması — 4 Aralık 2026

`992686f` ve `49a0be8` ile tekrar sıralamalar azaltıldı; geçmiş toplam/grup ve
pencere hesapları içerik kontrolüyle yeniden kullanılıyor. Canlı safety/resume
alanları her çağrıda tazeleniyor; yazım sınırları korunuyor. 231 test ve 121 alt
test geçti. Beş tekrarlı çevrimdışı ölçümde değişmeyen geçmişin özet hesabı
4,81–6,32 kat, karma akış 2,02–2,62 kat hızlandı. 5.500 event'te her çağrıda yeni
kayıt gelen özet yolunda %2,81 yavaşlama görüldü; planın %10 sınırının altındaydı.
Dosyalı checkpoint yolu ve çıktı eşitliği koşulları da geçti. Tam backtest
çalıştırılmadı. [Ölçümler, bellek davranışı ve geri dönüş](BACKTEST_QUOTA_STATISTICS_CACHE.md).

## Stage 4 ortak hazırlık — 4 Aralık 2026

Raw/persistence summary tekrarları kaldırıldı; aynı sembol/zaman grubunda
feature tabanı ve telemetry varyantları paylaşılırken lifecycle hesapları ayrı
tutuldu. Bir observation içinde causal history seçimi ve doğrulaması yeniden
kullanılıyor. Yazım/ACK sırası, dedup sayaçları ve cutoff kuralları korundu.

250 test ve 138 alt test geçti. Sabit commit'in ayrı çalışma kopyasında beş
eşlenik tekrarlı 17/17 performans kontrolü geçti: native raw projection yaklaşık
1,63 kat, 2.000/20.000 mum history hazırlığı 2,50/2,39 kat hızlandı. Birleşik
native örneklerin süresi %1,59–7,58 azaldı. Bunlar toplam backtest hızlanması
değildir. Çıktılar eşleşti, girdiler ve ölçülen kod değişmedi, ağ isteği olmadı,
grup context'i serbest kaldı. Tam backtest çalıştırılmadı.
[Kapsam, başarısız ölçüm turları, kabul tablosu ve geri dönüş](BACKTEST_STAGE4_PREPARATION.md).
