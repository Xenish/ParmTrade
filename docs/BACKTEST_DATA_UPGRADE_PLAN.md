# Backtest veri kapsamı ve performans çalışması

Başlangıç sürümü `ced2e40b6086a009a088a8dbc944bfe7cb316fd8`.
GitHub geri dönüş etiketi `backup/pre-performance-2026-12-03`.
Çalışma dalı `codex/performance-2026-12-03`.

Kullanıcının 3 Aralık 2026 tarihli gereksinimleri ve uygulama durumları aşağıdadır.
Uzun tarih blokları kullanıcı isteğiyle kapsamdan çıkarıldı. Önceki arşivler
üzerinden ek çıktı üretimi desteklenir.

**İlk öncelik P00: mevcut veri ve sonuç eşitliğini koruyarak toplam backtest
süresini azaltmak.** Aşağıdaki veri kapsamı işleri planda kalır. Sonraki
uygulama adımları önce veri çekme, checkpoint, hesaplama ve finalization
maliyetlerine odaklanır. Ölçümler ve geri dönüş commit'leri
[P00 performans raporunda](BACKTEST_PERFORMANCE_P00.md) kayıtlıdır.

| Öncelik | Gereksinim | Mevcut durum | Yapılacak iş ve kabul ölçütü |
| --- | --- | --- | --- |
| P00 | Toplam backtest süresi | Günlük 15m/1h ham mum paylaşımı, daha az envanter kopyası, tek final manifest ihracı, daha ucuz kota özetleri ve sınırlı anahtar normalizasyon/tokenizasyon önbelleği uygulandı. | Aynı kapsamda sinyal/feature/ham veri eşitliğini doğrulamak; kısa gerçek iş yüklerinde süre ve istek sayısını ölçmek. Tam backtest süresi ayrıca ölçülecek. |
| P0 | Kesintisiz T−120 → T0 geçmişi | Universal 5m 65 dakikalık geçmiş indiriyor. Kalıcı Universal çıktısı T0'dan başlıyor. Market panelinde 15 dakikalık geçmiş var. | Her lifecycle için T−120 ve T0 dahil 25 kapanış sınırında 5 dakikalık barları saklamak. T−120'de kapanan bar için indirmeyi T−125'ten başlatmak. Gösterge ısınma verisini ayrıca kapsamak. Eksik barları açıkça işaretlemek ve kesintisiz kapsam oranını raporlamak. |
| P0 | 1m veya daha hassas First-TP/SL sırası | 1m, dört saat ve simetrik yüzde 1/2/3 çiftleri için kaynak, etiket ve özet eklendi. | Yeni batch için `--first-touch-1m`, eski arşiv için ayrı çıktı komutu kullanılabilir. Aynı dakikada çift temas belirsiz kalır. Temas öncesi veri boşluğu kesin sıralama üretmez. Canlı Binance API üzerinden bir lifecycle için 240 mum ve üç etiket doğrulandı. |
| P0 | Lifecycle benzersiz kimliği | Lifecycle ve path kimlikleri var. Yeni 1m çıktılarında ekonomik olay kimliği ve kaynak içeriğine bağlı kayıt kimliği eklendi. Eski ailelerde bloklar arası ortak bağlama işi sürüyor. | Kaynak borsa, sözleşme, sembol, yön ve başlangıç zamanını içeren ekonomik olay kimliği ile dataset/run gözlem kimliğini saklamak. Bloklar arasında tekrarları bu kimliklerle tespit etmek. Eski kimlikleri ilişki alanı olarak korumak. |
| P0 | Feature cutoff ve availability zamanı | Birçok kaynakta cutoff var. Yeni 1m etiketlerinde giriş cutoff'u, ispatlayan kapanışa dayalı availability ve fiili indirme zamanı var. Diğer ailelerde ortak zaman sözleşmesi gerekiyor. | Olay zamanı, son kaynak zamanı, feature cutoff, tarihsel erişilebilirlik zamanı ve fiili indirme zamanını açık alanlarla saklamak. Bar kapanışına dayalı erişilebilirlik varsayımını ölçülen yayım gecikmesinden ayıran bir dayanak alanı eklemek. Gelecekte erişilebilen kaynakların önceki karara bağlanmasını reddetmek. |
| P0 | Frozen Movement/Genesis/Tail çıktıları | Movement sabit katsayıları ve GENESIS_V1 var. Tail görünümü gelen alanları okuyor. Tam Tail model ve seed paketi repoda bulunamadı. | Girdiler, model kimliği, sürüm, manifest/hash, skor ve kalite durumunu kalıcı saklamak. Tail için yetkili model/kalibrasyon paketi gerekli. Rolling referansın seed, aday sırası ve güncelleme kuralını sürümlemek. |
| P1 | Scanner'a girmeyen sembollerin paneli | Market breadth altyapısı var ve scanner dışındaki sembolleri de ele alıyor. | Tarihsel sembol evrenini, hacim/uygunluk durumunu, scanner'a girme ve elenme nedenlerini aynı zaman ızgarasında bağlamak. Listeleme ve veri boşluğu kapsamını raporlamak. |
| P1 | Ham veriden feature'a provenance | Content-addressed payload store ve yapısal provenance mevcut. Yeni 1m etiketleri kalıcı ham mumlara sorgu kimliği ve SHA-256 ile bağlı. | Ham kaynak bar/kayıt kimliği ve hash'ini feature girdilerine bağlamak. Formül/sürüm, pencere, cutoff ve kalite bilgisiyle yeniden üretimi doğrulamak. |

Kullanıcının iletisindeki açıklaması boş P1 satırları için ek gereksinim tanımlanmadı.

Uygulama sırası aşağıdaki bağımlılıkları izler.

1. P00: checkpoint, envanter ve kota özeti maliyetlerini ayrı commit'lerde azaltmak.
2. P00: mevcut 15m/1h ham mum pencerelerini paylaşarak HTTP tekrarlarını azaltmak.
3. P00: sonuç eşitliği, kesintiden devam, istek sayısı ve süreyi karşılaştırmak.
4. P00: uygulanan normalizasyon/tokenizasyon önbelleğinin ardından kalan loader/decode tekrarlarını ve uçtan uca toplam süreyi ölçmek.
5. Lifecycle kimliği, zaman sözleşmesi ve ham kaynak referanslarını tamamlamak.
6. T−120 ön geçmişini eklemek; uygulanmış 1m First-TP/SL kapsamını korumak.
7. Frozen çıktıları ve scanner dışı panel bağlantısını tamamlamak.

Performans değişikliklerinin kabulünde aynı ham girdiler için eski/yeni sinyal,
sütun değerleri, kalite, eksik veri ve etiket eşitliği ölçülecek. Yeni araştırma
çıktıları kendi sürüm ve kaynak bağlarını taşıyacak. Süreler aynı veri kapsamı ve
aynı soğuk/sıcak önbellek koşullarında karşılaştırılacak. Her adım için kesintiden
devam ve tekrar çalıştırma davranışı kontrol edilecek.

4 Aralık 2026 ölçüm adımında mevcut arşivin tamamı iki ayrı kopyada işlendi.
Profil kapalı provenance ve kalite toplamı 127,46 dakika oldu; iki JSONL çıktısı,
iki özet ve bütün kaynak dosyaları için eşitlik doğrulandı. Ayrı profil 26 adet
Stage-4 kaynak yükleme/doğrulama çağrısı ve tekrarlanan alan adı işlemlerini
gösterdi. İlk aday, saf normalizasyon/tokenizasyon helper'larına sınırlı önbellek
eklemektir. İzole anahtar mikrodenemesinde aynı sonuçlarla 3,53 kat hız görüldü;
toplam backtest kazanımı henüz ölçülmedi. [Tam ölçüm ve uygulama tarifi](BACKTEST_FINALIZATION_BENCHMARK.md)
96 test ve 24 alt testle kontrol edildi. Veri kapsamı işleri yukarıdaki planda
kalır; ilk uygulama önceliği P00'dır.

Normalizasyon/tokenizasyon önbelleği daha sonra `b1b8f72` ile motora uygulandı.
Gerçek kod mikroölçümünde aynı sonuçlarla 3,31 kat hız, yeni tam arşiv koşusunda
provenance ve kalite için 61,01 dakika gözlendi. Önceki kayıtlı değer 127,46
dakikaydı; farklı zamandaki bu tek koşulardan kesin uçtan uca hızlanma oranı
çıkarılmaz. İki JSONL ve iki özet eşleşti, bütün kaynak dosyaları aynı kaldı.
226 test ve 148 alt test geçti. Geri dönüş noktası
`backup/pre-key-cache-2026-12-04` etiketidir. Veri kapsamı öncelikleri korunur.

İlk performans değişikliği `ResearchPayloadStore.checkpoint_manifest` içinde
aynı yazıcı kilidi altında yapılan ikinci tam günlük okumasını kaldırır. Mevcut
günlük tam doğrulanır, yeni ek diske yazılıp fsync ile kalıcı hale getirilir ve
aynı delta uygulama koduyla bellekteki envantere eklenir. Değişiklik commit'i
`a88eca3`.

Geçici dizinlerdeki ölçümde Ağustos arşivinden kopyalanmış 5.765 satırlık günlük
kullanıldı. Materyalize manifest yazımı kapalıyken beş denemenin medyanı eski
sürümde 0,3513 saniye, yeni sürümde 0,1892 saniye oldu. Bu checkpoint işlemi için
yaklaşık 1,86 kat hızdır. Toplam backtest süresine etkisi henüz ölçülmedi.
40 adımlı ayrı bir eski/yeni karşılaştırmasında üretilen 43 dosyanın tamamı
byte düzeyinde aynı çıktı.

Depolama, paralel toplama, kesintiden devam ve Stage 4 kapsamındaki 145 test
geçti. Ayrıca `test_main` içindeki 321 test eski checkpoint uygulamasıyla ve
yeni uygulamayla ayrı ayrı çalıştırıldı. İkisinde de aynı 317 test geçti ve aynı
dört test sıkıştırılmamış JSONL yollarını doğrudan okumaya çalışırken hata verdi.
Bu dört test için test kodu, artifact resolver ile güncellenmeyi bekliyor.
Geniş karşılaştırma ağ erişimi engellenmiş test ortamında yapıldı.

Frozen Tail aşamasında model ve referans paketinin konumu gerekecek. P00
çalışmaları bu girdiye bağlı değildir. Kullanıcı First-TP/SL etiketlerini
simetrik yüzde 1, yüzde 2 ve yüzde 3 bariyerleri ve dört saatlik ufuk olarak
belirledi.

4 Aralık'ta timeline checkpoint doğrulama önbelleği de motora uygulandı.
Dosya içeriği her referansta okunup hash'lenir; daha önce doğrulanmış aynı
içerikte açma ve JSON doğrulaması tekrarlanmaz. Kayıtlı 385. noktanın sıcak
timeline append + manifest checkpoint'i ortancası 31,80 → 1,48 saniye oldu.
Tam backtest çalıştırılmadı; kapsam ve kalıcı yazım güvenceleri korunur.
[Uygulama, kabul ölçümleri ve geri dönüş](BACKTEST_CHECKPOINT_CACHE.md).


1m First-TP/SL modülü `post_entry_research/first_touch_1m.py` içindedir. Yeni
batch komutuna `--first-touch-1m` eklenir. Kapsam `firstTouch1mEnabled` alanıyla
metadata'ya kaydedilir ve resume sırasında geri yüklenir. Mevcut arşivden yeni
bir çıktı üretmek için aşağıdaki komut kullanılır.

```sh
python3.13 -m post_entry_research.first_touch_1m \
  --source-run /tam/yol/mevcut-run \
  --output-dir /tam/yol/yeni-1m-cikti
```

Çıktılar `first_touch_1m/source_candles.jsonl`, `first_touch_1m/labels.jsonl` ve
`first_touch_1m/summary.json` dosyalarıdır. Her lifecycle için üç etiket üretilir.
Ham kaynak, sorgu kimliği, SHA-256 ve indirme zamanı ile saklanır. Her etikette
kaynağa referans, dataset kimliği, lifecycle kimliği, ekonomik olay kimliği,
giriş feature cutoff'u, ilk temasın mum sınırları ve kalite durumu bulunur.
`labelAvailableAtMs` ispatlayan mumun kapanış sınırını gösterir. Bu alanın
`availabilityBasis` değeri bar kapanışına dayalı varsayımı açıklar. Fiili kaynak
indirme zamanı ayrıca `acquiredAtUtc` alanındadır.

Aynı dakikada çift temas `AMBIGUOUS_SAME_BAR` olur. Veri boşluğu ilk ispatlayan
mumdan önceyse etiket `null` ve kalite `PARTIAL` olur. İlk temas ispatlandıktan
sonraki boşluklar ilk sıralamayı geçersiz kılmaz. Dört saatin tamamında temas
olmaması ancak eksiksiz yolda `NEITHER_WITHIN_HORIZON` üretir. Kesintide eksik
kalan son JSONL parçası kurtarma klasörüne kaydedilerek tamamlanmış kaynaklardan
devam edilir. Tamamlanmış ham kaynak tekrar HTTP isteği gerektirmez.


Sonraki V1 micro-1m aşaması kapsanan aralıkları aynı ham kaynaktan okur. Kapsam
boşluğu veya dört saatlik yolun dışına taşan bir aralık olduğunda mevcut sağlayıcı
kullanılır. Böylece üç bariyer çifti ve kapsanan micro pencereleri ortak 1m
kaynağı kullanır.

Bir arşiv lifecycle'ıyla yapılan son API denemesinde 240 mum ve üç etiket
1,1024 saniyede üretildi. Aynı girdinin HTTP erişimi engellenerek yeniden
işlenmesi 0,0176 saniye sürdü ve özetler eşleşti. Kaynak arşivin metadata ve
tracker dosyalarının SHA-256 değerleri eşleşti. Bu süreler tek lifecycle ölçümüdür.

API denemesindeki 1m mumlar 5m'ye birleştirilip aynı lifecycle'ın arşivdeki 48
adet gelecek 5m mumuyla karşılaştırıldı. OHLC uyuşmazlığı sıfırdı. Özellik,
depolama, toplama ve mevcut label/micro akışlarını kapsayan 244 hedefli test
geçti. Ana test grubunun 321 testinde daha önce kaydedilen dört dosya-yolu hatası
tekrar gözlendi.
