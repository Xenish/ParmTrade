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
başlangıç envanteri ve hazırlanmış çalışma girdileri tamamen aynı. Profil
tamamlandığında maliyet sıralaması ve ilk optimizasyonun uygulama tarifi bu
rapora eklenecek. Bu başlangıç ölçümü bir hızlanma sonucu değildir.
