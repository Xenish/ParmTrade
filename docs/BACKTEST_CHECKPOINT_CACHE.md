# Timeline checkpoint doğrulama önbelleği

4 Aralık 2026. Değişiklik normal tarihsel backtest yazım yoluna uygulandı.
Veri formatı, sinyal/feature hesapları, checkpoint sıklığı ve kalıcı yazım
sınırları korunur. Yeni CLI seçeneği veya arşiv migrasyonu gerekmez.

## Uygulama

| Commit | Değişiklik |
| --- | --- |
| `75c83c5` | Blob okuma/doğrulamayı ortak yardımcıya ayırma; yalnız bütünlük kontrolünde kullanılmayan nesne kopyasını kaldırma |
| `ef8eaf8` | Timeline append sırasında içeriğe bağlı, sınırlı doğrulama önbelleğini etkinleştirme |
| `9f2356d`, `504a5d7` | Ağsız eski/yeni ölçüm aracı ve zaman noktasına uygun manifest geçmişinin hazırlanması |

Her timeline append'i geçmiş günlüğün tamamını okumaya ve schema, sequence,
retry ve hash zincirini doğrulamaya devam eder. Her blob referansında schema
kontrol edilir, dosya okunur ve sıkıştırılmış boyutu denetlenir. Okunan baytların
SHA-256'sı; ref sürümü, codec, payload türü, ham SHA ve iki boyut alanıyla birlikte
daha önce doğrulanmış içerikle eşleşirse açma, ham SHA ve canonical JSON
doğrulaması tekrarlanmaz. Dosyanın adı, mtime veya inode'u doğrulama kanıtı olarak
kullanılmaz. Aynı boyutta, mtime geri alınarak yapılan değişiklik de fark edilir.

İlk karşılaşma, içerik değişikliği veya LRU tahliyesinde aynı okunan baytlar
üzerinde tam doğrulama çalışır. Başarısız doğrulamalar kaydedilmez. Eşleşmede de
pending envanter onarımı, boyut uyuşmazlığı kontrolü ve payload türü birleştirmesi
çalışır. Önbellek her TimelineJournal nesnesi için en fazla 32.768 doğrulama
kimliği saklar; payload nesnesi veya dosya içeriği tutmaz.

Public `replay()` ve resume yeni önbelleği kullanmaz. Son artifact denetimlerinin
mevcut davranışı korunur. Yeni süreçte önbellek boştur. Fsync, dosya/yazıcı
kilitleri, yarım satır recovery ve veri → checkpoint → ACK sırası değiştirilmedi.
Manifest günlüğünün tam replay'i, Stage 4 tracker/progress/kota yazım sıklığı ve
feature kapsamı bu değişikliğin dışında kaldı.

## Ölçüm yöntemi

Kaynak `backtest_runs/14-18AgustosBacktestValpha`. Başlangıç sürümü
`c5514f1ce7c3d17273c2cf9ace7992243e963ab0`; ölçülen uygulama
`504a5d7bb071671181bc5f1fb3c858a7aacaf611`. Ölçüm başlangıcında çalışma ağacı
temizdi. Python 3.13.0, macOS ARM64; profiler kullanılmadı.

25., 100. ve 385. noktalar için geçici dizine önceki timeline kayıtları ve ilgili
noktanın checkpoint'inden **önceki manifest günlüğü** kondu. Sonraki taramaların
ve Stage 4'ün envanteri kullanılmadı. Kaynak dizinde store oluşturulmadı;
blob'lar yalnız okundu, yeni blob yazımı araçta engellendi.

Ölçülen süre, gerçek `TimelineJournal.append()` ve ardından timeline SHA'sına
bağlı, `materialize=False` kalıcı manifest checkpoint'inin toplamıdır. Hazırlık,
önbellek ısınması ve çıktı karşılaştırması için son manifest materialization'ı
süreye dahil değildir. Yeni sinyal/feature hesabı, HTTP, kota özeti ve main'in
diğer nokta işlemleri çalıştırılmaz. Bu nedenle main'deki daha geniş
`checkpointDurationSeconds` alanının veya tüm backtest'in ölçümü değildir.

Her noktada bir soğuk doğrulama önbelleği çifti ve üç sıcak çift çalıştı;
eski/yeni sıra dönüşümlüydü. Sıcak önbellek yalnız önceki timeline kayıtlarıyla
hazırlandı; yeni nokta önceden doğrulanmadı. Regresyon testleri ölçüm öncesinde
bitti. İşletim sistemi dosya önbelleği temizlenmedi; “soğuk” ifadesi sadece
doğrulama önbelleğini anlatır.

## Sonuçlar

Sıcak ölçümler üç denemenin ortancasıdır:

| Nokta | Önce | Sonra | Hızlanma |
| --- | --- | --- | --- |
| 25 | 1,679662 sn | 0,140803 sn | 11,93 kat |
| 100 | 8,276949 sn | 0,367975 sn | 22,49 kat |
| 385 | 31,796569 sn | 1,484650 sn | 21,42 kat |

385. noktada üç sıcak yeni süre 1,421047–1,532193 saniyeydi. Her denemede
2.622 dosya ve toplam 97.000.630 sıkıştırılmış bayt okundu; eski kod 2.622
geçmiş blob'u açıp tam doğrularken yeni kodda bu sayı **sıfırdı**. 25. ve 100.
noktalarda yeni noktanın sırasıyla 15 ve 3 blob'u yine tam doğrulandı; geçmiş
blob'ların tam doğrulaması üçer denemenin tamamında sıfırdı.

Soğuk doğrulama önbelleğiyle 385. nokta tek eski/yeni çiftinde
31,718425 → 15,452842 saniye oldu. Her iki sürüm de 2.622 blob'u tam
doğruladı; bu sonuç cache isabeti değildir ve kullanılmayan nesne kopyasının
kaldırılmasını da içerir. Soğuk ölçümler tek çifttir; oran genellenmez.

24 üretimin tamamında timeline, manifest günlüğü ve manifest hash'leri kontrol
edildi. Her noktanın sekiz eski/yeni/soğuk/sıcak üretimi üç dosya için de
birbirleriyle aynıydı. Timeline baytları ayrıca kaynak journal'ın ilgili
prefix'iyle eşleşti ve checkpoint bağlantıları birebirdi. Bütün **18.475 kaynak
dosyanın** önce/sonra hash'leri eşleşti. Ağ isteği girişimi **0**.

En büyük noktada en az dört kat hızlanma, sıcak geçmiş blob'larda sıfır tam
doğrulama ve çıktı eşitliği kabul koşulları geçti. Tam 14–18 Ağustos backtest'i
çalıştırılmadı; bu sonuç toplam backtest için 21,42 kat hızlanma anlamına gelmez.

## Testler ve tekrar üretim

Payload store, timeline, Stage 4 paralellik/hardening, resume ve storage release
kapsamında **155 test ve 98 alt test** geçti; gerçek ağ engellendi ve girişim
sayısı sıfırdı. Ölçüm aracının zaman noktasına uygun envanteri kullanması ve
tekrarlı checkpoint bağlarını reddetmesi için iki ek test geçti: toplam
**157 test ve 98 alt test**.

Kontroller; eksik/kesilmiş/değişmiş blob, mtime geri yükleme, yanlış ham SHA,
geçersiz/canonical olmayan JSON, geçerli yeniden sıkıştırma, LRU tahliyesi,
envanter onarımı/tür birleştirmesi, bağımsız yazıcı, fsync hatası, yarım journal
satırı, hash zinciri ve public snapshot bağımsızlığını kapsar.

```sh
python3.13 benchmark_checkpoints.py \
  --source-run backtest_runs/14-18AgustosBacktestValpha \
  --output-dir integration_backups/checkpoint-cache-yeni-olcum
```

Kabul raporu, tekil denemeler ve tüm kaynak hash listeleri
`integration_backups/checkpoint-cache-2026-12-04/native-paired/` altındadır.
Regresyon testi XML'i aynı üst dizindeki `tests.xml` dosyasıdır. Üretilen arşiv
ve ölçüm dosyaları Git'e eklenmez; araç ve bu rapor repoda tutulur.

## Geri dönüş

GitHub'a gönderilmiş başlangıç etiketi:
`backup/pre-checkpoint-cache-20261204T074738Z` → `c5514f1`.
Çalışma dalı `codex/checkpoint-validation-cache`.

Uygulama ve ölçüm aracı değişiklikleri aşağıdaki sırayla geri alınabilir:

```sh
git revert 504a5d7 9f2356d ef8eaf8 75c83c5
```

Bu işlem arşivleri değiştirmez. Kalıcı önbellek veya schema migrasyonu olmadığı
için eski motor aynı veri formatını okumaya devam eder.
