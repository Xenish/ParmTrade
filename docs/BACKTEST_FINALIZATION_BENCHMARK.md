# P00: Çevrimdışı finalization ölçümü

## Kullanım

Kaynak arşiv ve çıktı dizinleri birbirinden ayrı olmalıdır. Her denemede yeni
bir çıktı dizini kullanılır. Python 3.13 ve projenin mevcut bağımlılıkları yeterlidir.

```sh
python3.13 -m benchmark_finalization \
  --source-run backtest_runs/14-18AgustosBacktestValpha \
  --output-dir integration_backups/finalization-baseline

python3.13 -m benchmark_finalization \
  --source-run backtest_runs/14-18AgustosBacktestValpha \
  --output-dir integration_backups/finalization-profile \
  --profile
```

Komut önce tüm fiziksel kaynak dosyalarının SHA-256 envanterini çıkarır ve arşivi
bağımsız bir çalışma dizinine kopyalar. Kopyadaki provenance/kalite JSONL ve özet
dosyaları ile bu dört çıktının katalog kayıtları kaldırılır. Diğer sealed kaynaklar
mevcut resolver üzerinden okunur. Kalıcı kaynaklarda symlink kabul edilmez.

Ardından gerçek `GENESIS_SR_PROVENANCE` ve
`QUALITY_MISSINGNESS_ATTESTATION` üreticileri sırayla çalışır. Üreticilerin kendi
bağımsız yeniden okuma/doğrulama adımları da süreye dahildir. Dosya envanteri,
kopyalama ve benchmark'ın son çıktı karşılaştırmaları süreye dahil değildir.
HTTP ve socket bağlantıları engellenir. Kaynak sağlayıcıları veya doğrulayıcılar
kayıtlı sonuçlarla değiştirilmez.

## Çıktılar ve yorumlama

- `benchmark.json`: kod commit'i, çalışma ağacının durumu, Python sürümü,
  dataset kimliği, aşama süreleri, süreç tepe RSS belleği, çıktı eşitliği ve durum.
- `source_inventory_before.json` / `source_inventory_after.json`: bütün fiziksel
  kaynak dosyalarının bayt uzunluğu ve SHA-256 değerleri. Dosya ekleme/silme de
  değişiklik kabul edilir.
- `work_inventory_before.json`: hedef çıktılar kaldırıldıktan sonraki çalışma
  girdileri. Bu girdiler de çalışma sonunda aynı kalmalıdır.
- `run/`: bağımsız çalışma kopyası ve yeniden üretilen çıktılar.
- Profil seçeneğiyle her aşama için `*_sampling.json`: çağrı yığınları ve
  fonksiyonların örneklem sayıları ile tahmini süre dağılımı.

Gerçek süre için profil kapalı çalışma kullanılır. Profil çalışmasında varsayılan
yöntem 20 ms aralıklı Python stack örneklemesidir. Fonksiyon sayıları örneklem
sayısıdır; çağrı sayısı değildir. GIL'i uzun süre tutan C işlemleri örnekleri
geciktirebilir; `maxObservedIntervalSeconds` bu gecikmeyi görünür kılar.
Fonksiyon istatistikleri tüm örnekleri kapsar. Ayrıntılı yığınlar en fazla
4.096 farklı yığınla sınırlıdır; `unretainedStackSamples` saklanmayan yığın
örneklerini gösterir. Yığınların `frameIds` alanı ortak `frameTable` içindeki
kayıtlara referans verir. Böylece uzun çalışmada aynı dosya/fonksiyon metinleri
her örnek için tekrar saklanmaz.

Profil çalışmasının `diagnosticCounters` alanı ayrıca seçili kaynak loader ve
projection fonksiyonlarının **gerçek çağrı sayılarını ve iç içe dahil sürelerini**,
payload çözümleme isteklerini ve sürelerini, cache hit'lerini, JSON encode/decode
çağrılarını ve sürelerini, `Path.read_bytes` üzerinden dönen toplam baytı kaydeder.
JSON sayaçları uzun C işlemlerinde örneklemenin gecikmesine ek kanıt sağlar.
Payload istenen ham bayt toplamı cache hit'lerini de
içerir; fiziksel disk okuması değildir. `Path.read_bytes` sayacı streaming
okumalarını kapsamaz. Loader süreleri iç içedir ve toplanarak toplam süre
hesaplanamaz. Bu sayaçlar yalnızca profil çalışmasında etkinleşir.

İstenirse `--profile --profile-method cprofile` ile deterministik profiler
kullanılır. Bu durumda `*.prof` ve `*_profile.json` dosyalarında tam fonksiyon
çağrıları ve caller bilgileri bulunur. Yoğun recursive kopyalama yapan bu iş
yükünde ek maliyeti daha yüksektir.

RSS değeri işletim sisteminin süreç boyunca gördüğü tepe yerleşik bellektir.
İkinci aşamadaki değer yalnızca ikinci aşamanın bağımsız tepe belleği değildir.
Başarısız ve kesilmiş çalışmalarda hata bilgisi ile kaynak hash kontrolü rapora
yazılır. Mevcut çıktı dizinine tekrar çalıştırma reddedilir.

## Kabul ölçütü

İki JSONL çıktısının sıkıştırılmamış mantıksal SHA-256 değerleri ve iki özetin
JSON içerikleri arşivle eşleşmelidir. Kaynak arşivin tamamı ve çalışma kopyasının
hedef dışındaki girdileri byte düzeyinde aynı kalmalıdır. Bu benchmark toplam
backtest süresini veya veri indirme hızını ölçmez.

Bu iş yükü tamamlanmış arşivin sealed kaynaklarını okur. İlk batch çalışmasında
bu iki üretici, son `PHASE_0_ARTIFACT_SEAL` adımından önce çalışır ve kaynakları
henüz sıkıştırılmamış olabilir. Bu nedenle yeni süreleri eski metadata'daki
finalization süreleriyle doğrudan hızlanma/yavaşlama karşılaştırmasına çevirmek
doğru değildir. Sonraki optimizasyonun karşılaştırması aynı arşiv, aynı resolver
ve aynı kopyalama koşullarında yapılmalıdır.

Performans öncesi motor referansı `406acea` sürümüdür. Benchmark ve testleri
ayrı commit'lerde tutulur; üretim motorunun hesaplama, doğrulama ve önbellek
davranışı bu adımda değiştirilmez.

## Tam arşiv başlangıç ölçümü

Kaynak: `14-18AgustosBacktestValpha`, dataset kimliği
`SEEN_LONG_ALL_FLAGS_20260814_2100_20260818_2100_V1`. Kaynakta 18.475 fiziksel
dosya ve 531.460.400 byte bulunur; 18.346 dosya payload blob'udur.

Profil kapalı koşu `4aa5404` benchmark sürümüyle tamamlandı. Bu sürüm ile motor
referansı `406acea` arasındaki değişiklikler yalnızca ölçüm aracı ve testleridir.

| Aşama | Süre | Üretilen kayıt | Arşivle eşitlik |
| --- | --- | --- | --- |
| GENESIS_SR_PROVENANCE | 1.742,570 sn / 29,04 dk | 30.500 | JSONL mantıksal SHA-256 ve özet içeriği eşit |
| QUALITY_MISSINGNESS_ATTESTATION | 5.905,028 sn / 98,42 dk | 69.945 | JSONL mantıksal SHA-256 ve özet içeriği eşit |
| Toplam | 7.647,597 sn / 127,46 dk | | |

Süreler üreticilerin kendi bağımsız yeniden okuma/doğrulamasını içerir. Süreç
tepe RSS belleği 4.325.343.232 byte, yaklaşık 4,33 GB / 4,03 GiB oldu.
Kaynak arşivin başlangıç/bitiş envanterleri eşleşti. Çalışma kopyasında hedef
dışındaki girdilerde değişiklik bulunmadı.

Mantıksal JSONL SHA-256 değerleri:

```text
provenance: 057a3fa6b758266daa6b357e980af7c5676692cfc90031475bd09a1f8a2aff76
quality:    7da1ccf79e36b356be177764385217287ed80470fb3ca545914ad3111ac43e20
```

Ayrı örneklemeli profil koşusu `bc8629e` sürümüyle başladı. İki koşunun kaynak
başlangıç envanteri ve hazırlanmış çalışma girdileri tamamen aynı. İki profil
aşaması da bağımsız yeniden doğrulama ve çıktı eşitliğiyle tamamlandı.
Bu başlangıç ölçümü bir hızlanma sonucu değildir.

## Provenance profili: ilk maliyet dökümü

Örneklemeli koşunun provenance aşaması 2.347,546 saniye sürdü. Bu süre profiler
ek maliyetini içerir ve performans karşılaştırmasında kullanılmaz. 71.365 stack
örneği alındı; saklama sınırı nedeniyle kaybedilen ayrıntılı yığın örneği yok.
En uzun örnekleme aralığı 25,971 saniyedir. GIL'i tutan uzun C işlemleri nedeniyle
örneklem payları yaklaşık konumlandırma içindir; saniyelere kesin çevrilmez.

| Maliyet | Ölçüm | Sözleşme |
| --- | --- | --- |
| Aynı Stage-4 girdilerinin tekrar yüklenmesi/doğrulanması | 6 çağrı; 1.434,054 sn iç içe dahil süre | Schema, duplicate kimlik, referans bütünlüğü ve feature/raw eşitliği |
| Tekrarlanan payload çözümleme | 275.730 çağrı; 500,857 sn; istenen ham boyut toplamı 11.295.226.342 byte | Boyut, canonical SHA, JSON ve cache snapshot bağımsızlığı |
| Tekrarlanan alan adı sınıflandırması | Future-key guard %31,415 örneklem payı; tokenizasyon %14,167 ve normalizasyon %8,396 | Recursive look-ahead taraması ve sınırlı causal alan istisnaları |

Bu satırlar iç içedir; süre/payları toplanamaz. Payload çözümlemede 95.478
cache dışı bütünlük kontrolü, 115.446 cache miss ve 64.806 cache hit gözlendi.
Cache'e ekleme işlemi tek başına 90,345 saniye tuttu. İlk aday, aynı doğrulama
zincirindeki tekrarlanan alan adı işlemlerini hızlandırır.

Temel çağrı yolları şunlardır:

- Provenance üretimi ve bağımsız yeniden okuma → `_authoritative_projection`
  → doğrudan veya micro/V1/Q10 loader'ları üzerinden Stage-4 girdileri.
- Stage-4 artifact açma → `storage_aware_validator` → referans doğrulaması,
  hydration ve semantic validator → recursive future-key guard.
- Lazy feature/raw erişimi → `resolve` / `validate_ref_integrity` → `_decode_ref`
  → dosya okuma, JSON çözme, canonical doğrulama ve kopyalama.

## İlk adayın izole mikrodenemesi

Mevcut compact Stage-4 dosyasının ilk 100 kaydındaki dictionary anahtarları
recursive sırayla alındı: 180.241 kullanım, 438 farklı anahtar. Normalizasyon ve
tokenizasyon helper'larına ayrı süreçte geçici, 8.192 kapasiteli iki LRU
önbelleği uygulandı. Motor dosyaları değiştirilmedi; bütün predicate sonuçları
180.241 kullanımda da eşleşti. Üç eski/yeni çiftinde önbellek her denemeden önce
temizlendi.

| Yalnızca anahtar sınıflandırması | Medyan süre |
| --- | --- |
| Mevcut helper'lar | 0,712200 sn |
| Önbellekli helper'lar | 0,201495 sn |

Bu küçük iş yükünde yaklaşık 3,53 kat hız ve her helper için 179.803 hit / 438
miss görüldü. Compact kayıt anahtarları kullanıldı; tam hydrated validator veya
finalization süresindeki kazanım bu deneyden hesaplanamaz. Yerel ham sonuçlar
`integration_backups/performance-finalization-2026-12-03/key_guard_micro.json`
dosyasındadır.

## İlk optimizasyonun uygulama tarifi

1. `feature_snapshot.py` içindeki `_normalized_contract_key` ve
   `_contract_key_tokens` helper'larının mevcut hesaplarını private, cache dışı
   uygulamalar olarak koru. Exact `str` girdiler için her helper'a ayrı
   `lru_cache(maxsize=8192)` ekle; diğer tipleri mevcut yoldan işle.
2. Cache anahtarı tam orijinal string olsun. Büyük/küçük harf veya noktalama
   farklarını cache anahtarında birleştirme. Sonuçlar immutable string/tuple
   olarak saklansın; cache ömrü süreçle sınırlı olsun.
3. Future-key predicate'ini, yasak alan kümelerini, recursive taramayı ve
   collector'ın path tabanlı causal istisnalarını aynen çalıştır. Kayıtları,
   doğrulama sonuçlarını veya izin verilen path kararlarını önbellekleme.
4. Cold/warm cache, 8.192 girdiyi aşan eviction, Unicode/camelCase/ayraçlar,
   non-string ve string subclass girdileri için eski/yeni eşitliğini kontrol et.
   Cache ısındıktan sonra nested future/MFE/MAE/TP-SL alanı eklenince aynı path ve
   hata ile reddedildiğini; causal istisnaların aynı kaldığını doğrula.
5. Aynı arşivde profil kapalı eski/yeni producer koşularını ve tüm dört çıktı
   eşitliğini karşılaştır. Bütün kaynak dosyaları değişmeden kalmalı. Bu adım
   ayrı bir performans commit'i olmalı; yeni feature alanları eklememeli.

Bu tarif ölçüm adımının çıktısıdır; motor değişikliği bu benchmark çalışmasına
dahil değildir.

Aynı helper'lar scanner'ın `build_feature_snapshot_core` üretiminde ve Stage-4
feature doğrulamalarında da kullanılır. Böylece adayın kullanım alanı bu iki
finalization aşamasından geniştir. Diğer aşamalara ve toplam backtest süresine
etkisi uygulama sonrasında ayrıca ölçülmelidir.

## Kalite profili ve birleşik maliyet sırası

Kalite profili 3.860,503 saniyede, iki profil callback'i toplam 6.208,050
saniyede tamamlandı. Bu tanısal süreler profil kapalı başlangıç ölçümünün yerine
geçmez. Bu çalışmada kalite profili başlangıç koşusundan daha kısa sürmüş,
provenance profili daha uzun sürmüştür. Motor dosyalarında değişiklik olmadan
görülen bu değişkenlik hızlanma/yavaşlama kanıtı değildir; gelecekteki performans
iddiası aynı koşullarda profil kapalı eski/yeni karşılaştırmasını gerektirir.

| Maliyet / katman | Provenance | Kalite | Birleşik kanıt |
| --- | --- | --- | --- |
| 1. Tekrarlanan Stage-4 kaynak yükleme ve doğrulama | 6 çağrı; 1.434,054 sn | 20 çağrı; 2.779,327 sn | 26 çağrı; 4.213,381 sn iç içe dahil süre |
| 2. Payload dosya okuma, çözümleme ve kopyalama | 275.730 decode; 500,857 sn | 729.172 decode; 759,827 sn | 1.004.902 decode; 1.260,684 sn; 41,53 GB istenen ham boyut |
| 3. Tekrarlanan future-key sınıflandırması | %31,415 fonksiyon örneklem payı | %19,985 fonksiyon örneklem payı | Her iki aşamada da ortak CPU adayı; helper mikrodenemesi aynı sonuçlarla 3,53 kat |

Bu bir çağrı zincirinin farklı katmanlarını gösterir; süreler ve paylar
toplanamaz. İlk sıradaki tekrar, kendisi gerekli bütünlük kontrollerini içerir.
İlk uygulama adımı bu kontrollerin kullandığı saf metin hesaplarını paylaşır.
Kayıt doğrulamasını veya bağımsız yeniden okumayı kaldırmaz.

Kalite aşamasında normalizasyon %5,353, tokenizasyon %8,876 fonksiyon örneklem
payına sahipti. Cache ekleme işlemleri iki aşamada toplam 189,494 saniye tuttu.
Mantıksal artifact hash ve çıktı yazımı fonksiyonlarının örneklem payları her
iki aşamada %1'in altında kaldı. Bu nedenle ilk adımda hash veya durability
kontrollerini değiştirmek için ölçüme dayalı bir gerekçe bulunmadı.

Payload toplamlarında 413.738 cache dışı bütünlük çözümlemesi, 418.614 cache miss
ve 172.550 cache hit görüldü. `Path.read_bytes` üzerinden 832.378 çağrıda
3.470.310.374 byte döndü; bu sayı streaming okumalarını ve cihaz düzeyinde disk
trafiğini temsil etmez. JSON sayaçları 2.375.695 `loads` ve 6.432.797 `dumps`
çağrısı kaydetti; iç içe dahil süreleri sırasıyla 300,726 ve 580,766 saniyedir.
Bu süreler payload/validator süreleriyle örtüşür.

Kalite profilinde 109.864 örnek alındı. 4.096 farklı ayrıntılı yığın sınırı
nedeniyle 37.536 örneğin tam yolu saklanmadı; tüm fonksiyonların inclusive/self
örneklem istatistikleri bu örnekleri de içerir. Yalnızca saklanan yığınlardan
hesaplanan kategori dağılımı tüm koşunun dağılımı olarak sunulamaz. En uzun
örnekleme aralığı 6,862 saniyedir. Bu kısıtlarla fonksiyon payları yaklaşık
konumlandırma, sayaçlar ise kapsadıkları çağrıların doğrudan gözlemidir.

## Son kontrol ve teslim

- Her iki tam koşu `COMPLETED`. Provenance ve kalite üreticileri ile kendi
  resmi yeniden okuma doğrulayıcıları çalıştı. Profilde her üreticinin
  authoritative projection'ı iki kez çağrıldı; kalite aşaması ayrıca mevcut
  provenance'ı iki kez bağımsız doğruladı.
- İki JSONL mantıksal SHA-256 ve iki özet içeriği her iki koşuda arşivle eşit.
  18.475 kaynak dosyasının başlangıç/bitiş envanteri eşit; çalışma girdilerinde
  değişiklik yok. İki koşunun başlangıç kaynak ve çalışma envanterleri de eşit.
- Her iki koşuda ağ bağlantıları engellendi. Profil koşusunun girişim sayacı
  `networkRequestAttempts=0`; eski başlangıç aracı bu sayacı kaydetmiyordu.
- Profil koşusunun süreç tepe RSS belleği 5.454.364.672 byte, yaklaşık 5,45 GB /
  5,08 GiB. Tanısal araçların belleği de bu değere dahildir.
- 96 hedefli test ve 24 alt test geçti: benchmark, structural provenance,
  quality attestation ve artifact catalog. Gerçek HTTP erişimi testlerde de
  engellendi. Kod değişiklikleri yalnızca benchmark, testleri ve belgelerdedir.

Çalışma dalı `codex/performance-2026-12-03`. Ölçümden önceki motor referansı
`406acea`; benchmark ilk commit'i `4aa5404`, tam profil aracı `bc8629e`.
Kaynak/çalışma kopyaları, JSON raporları, profiller, mikrodeneme ve test logları
`integration_backups/performance-finalization-2026-12-03/` altında Git dışında
tutulur. Yukarıdaki ölçüm adımında motor için performans commit'i üretilmedi.

## 4 Aralık 2026: Önbellek motora uygulandı

Motor değişikliği `b1b8f72` commit'indedir. `feature_snapshot.py` içindeki iki
metin dönüşümü artık exact `str` girdilerde ayrı, 8.192 girişle sınırlı LRU
önbellekleri kullanır. Mevcut hesaplar cache dışı helper'larda korunur;
non-string girdiler ve string subclass'lar eski dönüşüm yolundan geçer.
Sonuçlar immutable string/tuple'dır. Orijinal harf ve ayraç farkları anahtarda
korunur. Cache yalnızca süreç belleğinde tutulur.

Future-key predicate'i, yasak alan kümeleri, recursive tarama, collector'ın
path istisnaları ve kayıt doğrulama sıklığı değişmedi. Feature/schema sürümü
aynıdır. Scanner'ın feature core üretimi ve Stage-4 doğrulamaları bu helper'ları
doğrudan kullanır; değişiklik normal motor akışında otomatik etkindir.

### Gerçek eski/yeni motor koduyla mikroölçüm

Eski `80a21e0` motor kodu ayrı module namespace'ine yüklenip yeni motorla aynı
süreçte karşılaştırıldı. İlk 100 compact kaydın 180.241 anahtar kullanımında
normalizasyon, tokenizasyon ve bütün future-key sonuçları eşleşti. Beş eski/yeni
çiftinde yeni önbellekler her ölçüm öncesinde temizlendi.

| Yalnızca anahtar sınıflandırması | Medyan |
| --- | --- |
| Eski motor | 0,467758 sn |
| Yeni motor | 0,141357 sn |

Bu iş yükünde 3,31 kat hız görüldü. Bu değer tam validator veya toplam backtest
hızlanması değildir; yukarıdaki eski 3,53 katlık prototype deneyinden ayrıdır.

### Motor değişikliği sonrası tam arşiv kontrolü

Profil kapalı yeni koşu, `b1b8f72` sürümü ve temiz çalışma ağacıyla tamamlandı.
Kaynak başlangıç envanteri ve hazırlanmış çalışma girdileri eski koşuyla aynı.

| Aşama | Önceki kayıtlı süre | Yeni motor | Gözlenen azalma |
| --- | --- | --- | --- |
| Provenance | 1.742,570 sn / 29,04 dk | 966,278 sn / 16,10 dk | %44,55 |
| Kalite | 5.905,028 sn / 98,42 dk | 2.694,306 sn / 44,91 dk | %54,37 |
| Toplam | 7.647,597 sn / 127,46 dk | 3.660,584 sn / 61,01 dk | %52,13 |

Bu tablo aynı arşivdeki tek eski ve tek yeni koşunun gözlenen sürelerini
gösterir. Koşular farklı zamanlarda alındı; sistem yükü ve işletim sistemi
cache koşulları tamamen sabitlenmedi. Bu yüzden %52,13 evrensel veya yalnızca
bu kod değişikliğinden kaynaklanan kesin bir oran olarak sunulmaz. Kontrollü
mikroölçüm helper hızlanmasını, bu koşu ise tam arşivde işleyen motoru ve çıktı
eşitliğini doğrular. Veri indirme ve tüm backtestin uçtan uca toplam süresi bu
karşılaştırmanın kapsamı dışındadır.

Yeni koşuda 30.500 provenance ve 69.945 kalite kaydının mantıksal SHA-256
değerleri ile iki özet arşivle eşleşti. Her iki üreticinin resmi bağımsız yeniden
doğrulaması da çalıştı. 18.475 kaynak dosyasında ve çalışma kopyasının hedef dışı
girdilerinde değişiklik yok; `networkRequestAttempts=0`. Süreç tepe RSS belleği
5.470.470.144 byte, yaklaşık 5,47 GB / 5,09 GiB oldu.

226 test ve 148 alt test geçti. Altı yeni regresyon testi cold/warm cache,
eviction/boyut sınırı, Unicode/casing/ayraçlar, unhashable ve mutable `__str__`
girdileri, string subclass'lar, değişen yasak alan kuralları, warm cache sonrası
nested leakage ve causal path istisnalarını kapsar. İlgili core, Stage-4,
Stage-5/6 ve provenance/quality kontrolleri de geçti; testlerde gerçek HTTP
engellendi.

Geri dönüş etiketi `backup/pre-key-cache-2026-12-04`, önceki motor `80a21e0`.
Yalnızca bu optimizasyon `git revert b1b8f72` ile geri alınabilir. Bu adımın ham
ölçüm ve test dosyaları `integration_backups/key-cache-2026-12-04/` altındadır.
