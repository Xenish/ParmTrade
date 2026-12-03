# Backtest veri kapsamı ve performans çalışması

Başlangıç sürümü `ced2e40b6086a009a088a8dbc944bfe7cb316fd8`.
GitHub geri dönüş etiketi `backup/pre-performance-2026-12-03`.
Çalışma dalı `codex/performance-2026-12-03`.

Kullanıcının 3 Aralık 2026 tarihli gereksinimleri aşağıdadır. Tablodaki
uygulamalar plan durumundadır. İlk performans değişikliği ayrıca belirtilmiştir.

| Öncelik | Gereksinim | Mevcut durum | Yapılacak iş ve kabul ölçütü |
| --- | --- | --- | --- |
| P0 | Kesintisiz T−120 → T0 geçmişi | Universal 5m 65 dakikalık geçmiş indiriyor. Kalıcı Universal çıktısı T0'dan başlıyor. Market panelinde 15 dakikalık geçmiş var. | Her lifecycle için T−120 ve T0 dahil 25 kapanış sınırında 5 dakikalık barları saklamak. T−120'de kapanan bar için indirmeyi T−125'ten başlatmak. Gösterge ısınma verisini ayrıca kapsamak. Eksik barları açıkça işaretlemek ve kesintisiz kapsam oranını raporlamak. |
| P0 | 1m veya daha hassas First-TP/SL sırası | Mevcut 1m kaynak belirli V1 olaylarının 15 dakikalık çevresini kapsıyor. | Seçilen TP/SL senaryoları için T0 sonrasındaki işlem ufkunu 1m veriyle incelemek. TP, SL, ufuk içinde temas yok, aynı dakika içinde belirsiz temas ve eksik veri durumlarını ayrı saklamak. İlk temas öncesindeki veri boşluğu kesin sıralama üretmemeli. |
| P0 | Lifecycle benzersiz kimliği | Lifecycle ve path kimlikleri var. Ayrı bloklarda aynı lifecycle kimliğine rastlanmış. | Kaynak borsa, sözleşme, sembol, yön ve başlangıç zamanını içeren ekonomik olay kimliği ile dataset/run gözlem kimliğini saklamak. Bloklar arasında tekrarları bu kimliklerle tespit etmek. Eski kimlikleri ilişki alanı olarak korumak. |
| P0 | Feature cutoff ve availability zamanı | Birçok kaynakta cutoff var. Availability bütün feature ailelerinde ortak bir sözleşmeye bağlı değil. | Olay zamanı, son kaynak zamanı, feature cutoff, tarihsel erişilebilirlik zamanı ve fiili indirme zamanını açık alanlarla saklamak. Bar kapanışına dayalı erişilebilirlik varsayımını ölçülen yayım gecikmesinden ayıran bir dayanak alanı eklemek. Gelecekte erişilebilen kaynakların önceki karara bağlanmasını reddetmek. |
| P0 | Frozen Movement/Genesis/Tail çıktıları | Movement sabit katsayıları ve GENESIS_V1 var. Tail görünümü gelen alanları okuyor. Tam Tail model ve seed paketi repoda bulunamadı. | Girdiler, model kimliği, sürüm, manifest/hash, skor ve kalite durumunu kalıcı saklamak. Tail için yetkili model/kalibrasyon paketi gerekli. Rolling referansın seed, aday sırası ve güncelleme kuralını sürümlemek. |
| P0 | Uzun ve farklı takvim blokları | Motor tarih aralığıyla çalışıyor. Araştırma arşivi sınırlı sayıda blok içeriyor. | Kullanıcının belirleyeceği bloklarla çalışmak. Her blok için tarih, dataset kimliği, rol, kaynak kapsamı ve tamamlanma durumunu raporlamak. Bloklar arası örtüşme ve tekrarları ölçmek. |
| P1 | Scanner'a girmeyen sembollerin paneli | Market breadth altyapısı var ve scanner dışındaki sembolleri de ele alıyor. | Tarihsel sembol evrenini, hacim/uygunluk durumunu, scanner'a girme ve elenme nedenlerini aynı zaman ızgarasında bağlamak. Listeleme ve veri boşluğu kapsamını raporlamak. |
| P1 | Ham veriden feature'a provenance | Content-addressed payload store ve yapısal provenance mevcut. | Ham kaynak bar/kayıt kimliği ve hash'ini feature girdilerine bağlamak. Formül/sürüm, pencere, cutoff ve kalite bilgisiyle yeniden üretimi doğrulamak. |

Kullanıcının iletisindeki açıklaması boş P1 satırları için ek gereksinim tanımlanmadı.

Uygulama sırası aşağıdaki bağımlılıkları izler.

1. Checkpoint ve dosya envanteri maliyetlerini ayrı commit'lerde azaltmak.
2. Lifecycle kimliği, zaman sözleşmesi ve ham kaynak referanslarını eklemek.
3. T−120 ön geçmişini ve mevcut aralıklarda tekrar kullanılabilir ham veri deposunu eklemek.
4. Seçilen senaryoların 1m First-TP/SL etiketlerini eklemek.
5. Frozen çıktıları ve scanner dışı panel bağlantısını tamamlamak.
6. Kısa bir eşdeğerlik denemesinden sonra seçilmiş uzun takvim bloklarını çalıştırmak.

Performans değişikliklerinin kabulünde aynı ham girdiler için eski/yeni sinyal,
sütun değerleri, kalite, eksik veri ve etiket eşitliği ölçülecek. Yeni araştırma
çıktıları kendi sürüm ve kaynak bağlarını taşıyacak. Süreler aynı veri kapsamı ve
aynı soğuk/sıcak önbellek koşullarında karşılaştırılacak. Her adım için kesintiden
devam ve tekrar çalıştırma davranışı kontrol edilecek.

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

Uygulama için beklenen kullanıcı kararları Tail model ve referans paketinin
konumu, uzun testlerin tarih blokları ve First-TP/SL senaryolarıdır. Önerilen
etiket kapsamı simetrik yüzde 2 ve yüzde 3 bariyerleri ile dört saatlik ufuktur.
