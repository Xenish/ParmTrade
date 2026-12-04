# Stage 4 ortak hazırlık optimizasyonu

4 Aralık 2026. Stage 4 içinde aynı gözlem için tekrarlanan summary, feature
tabanı ve causal history hazırlığı azaltıldı. Başlangıç sürümü `c573094`,
çalışma dalı `codex/stage4-shared-preparation`. Tam backtest veya canlı API
çağrısı yapılmadan eski kodla çıktı eşitliği ve çevrimdışı performans ölçüldü.

## Uygulanan değişiklikler

`post_entry_research/market_structure_snapshot.py`: Public builder imzaları
korundu. Raw kayıt hazırlanırken üretilen summary, persistence oluşturulurken
yeniden kullanılır. Compact ve legacy kayıt yolları korunur.

`post_entry_research/collector.py`: Aynı sembol, analysis time ve source
grubundaki lifecycle satırları ortak bir hazırlık kullanır. Acquisition veya
timeline projection tarafından zaten ayrıştırılmış observation gruba devredilir;
standalone hazırlık girdilerini kopyalar. Tek lifecycle için grup context'i
kurulmaz. Feature core bir kez başlangıç doğrulamasından geçer; her nihai satır
kendi doğrulamasından yine geçer. Core ve kullanılan derived alanları satıra
birlikte deep copy edilir. Target-aware, downside, eligibility ve lifecycle'a
bağlı hesaplar her satırda ayrı çalışır.

Telemetry içeren entry raw kaydı ile telemetry içermeyen diğer raw kayıtlar
ayrı hazırlanır. Yalnız bir kez kullanılacak varyantta gereksiz raw cache ve
kopyası oluşturulmaz. Her satırın dönen feature ve raw nesneleri bağımsızdır.
Context yalnız grup süresince yaşar; global veya checkpoint cache'i eklenmedi.

`main.py`: Bir point-in-time observation içinde 15m ve 1h causal geçmişleri
bir kez seçilip doğrulanır. Phase pencereleri ve full-history girdileri bu
hazırlıktan türetilir. Zaman kesimi hâlâ `closeTime < analysisTime` koşuludur.
Kesintisizlik ile coverage metadata yeterliliği ayrı tutulur: metadata yokken
fetch fallback'i ve daha sonraki full-history seçimi eski davranışı korur.
Research girdileri kullanılacağı noktada hazırlanır; eksik anahtarın fallback'i
ile açıkça `None` verilmesinin hata davranışı farklı kalır.

## Veri ve kalıcılık sınırları

- Alanlar, raw referansları, kalite etiketleri ve telemetry içeriği korunur.
- History boyutu kısaltılmaz; full ve rolling scope seçimi korunur.
- Research ve production yollarının ayrı market-structure algoritmaları,
  pivot/macro hesapları, historical registry cache boyutu, worker sayıları ve
  API politikaları değiştirilmedi.
- Her lifecycle için raw append çağrısı korunur; dedup sayaçları aynı kalır.
- Raw, feature, manifest, ACK, tracker state ve progress yazımlarının sırası
  ile çağrı sayıları değiştirilmez.
- Mevcut arşiv benchmark girdisi olarak açılmaz. Test artifact'ları geçici
  dizinlerde, ölçüm raporları `integration_backups/` altında üretilir.
- Kullanıcıya ait untracked Downside Lite dosyaları değiştirilmedi.

## Doğrulama yöntemi

Yeni testler `git show c573094:<dosya>` ile gerçek eski builder'ları yükleyip
yeni kodla karşılaştırır. Native, compact, legacy ve unavailable raw/persistence
örnekleri, telemetry açık/kapalı varyantları, farklı giriş fiyatları, grup
boyutları 1/2/3, input mutasyonu ve dönen nesnelerin bağımsızlığı kapsanır.
Desteklenmeyen SHORT satırının eski ve yeni kodda reddedilmesi korunur.

Referenced collector testi aynı native fixture ile iki collector'ı ayrı geçici
run dizinlerinde çalıştırır. Feature/raw kayıtları, blob'lar, inventory,
journal, manifest, tracker, summary, progress ve lock dosyalarının tamamı byte
olarak karşılaştırılır. Bu kontrol dedup sonuçlarını da kapsar.

History testleri gerçek native feature/market-structure hesaplarını çalıştırır;
yalnız ağdan acquisition fixture ile karşılanır. Geçerli, metadata eksik,
kesintili ve malformed girdilerde observation veya hata sonucu ve fallback
istek sırası karşılaştırılır. Dış provider coverage kontrolü korunur.

Offline regresyon grubunda 250 test ve 138 alt test geçti; ağ isteği denemesi
0 oldu. Grup kota/cache, storage ve referenced release, paralel collector,
temporal prefetch, Stage 4 hardening ve market-structure entegrasyonunu kapsar.
İlk geniş turda mevcut quota resume testinin süre toleransı aşıldı
(123,082 yerine 123 ± 0,05); quota grubunun ayrı tekrarında ve ardından bütün
250 testlik turda kod değişmeden geçti. Bu zamanlama sapması gizlenmedi veya
test toleransı değiştirilmedi.

## Çevrimdışı performans yöntemi

`benchmark_stage4_preparation.py` monotonik ve dalgalı iki deterministik OHLC
örneğini kullanır. Projection ve 1/2/3 lifecycle feature satırları ayrı ölçülür.
Projection ölçümü native raw builder'ın varsayılan telemetry yoludur.
Native birleşik örnek, gerçek observation builder ile feature satırlarını
birlikte çalıştırır; yalnız I/O fixture ile karşılanır. Bu örnekler 15m ve 1h
başına 200 mum kullanır. 200/2.000/20.000 mumluk history ölçümü yalnız hazırlık
yardımcılarının maliyetidir; 20.000 mumda tüm native motorun ölçümü değildir.

Her senaryoda beş eski/yeni eşlenik tekrar yapılır. Üç baseline çağrısıyla
hedef iki saniyelik loop sayısı belirlenir; native örneklerde en az 32 çağrı
yapılır. Aynı loop sayısı iki sürümde de kullanılır. Her tekrar on kısa bloğa
bölünür (loop sayısı daha azsa o kadar blok); çalışma sırası bloklar arasında
değiştirilir. Kabul hesabı wall-clock
medyanlarına dayanır; CPU zamanı yalnız ek tanı alanıdır. Her iki sürüm
ısındıktan sonra ortak GC yapılır. Sonuç hash'leri ve kaynak girdilerin
değişmediği kontrol edilir. Herhangi bir ağ isteği denemesi hata verir.

Kabul eşikleri: projection süresinde en az %20, 2.000 ve 20.000 mum history
hazırlığında en az %10 azalma; feature satırları ve native birleşik örneklerde
en fazla %5 yavaşlama. Eşikler ölçüm boyunca değiştirilmedi.

İlk ardışık batch ölçümünde `monotonic-native-2` yaklaşık %8,3 yavaşladı ve
kabul edilmedi. Daha uzun batch ölçümünde bu senaryo geçti, fakat daha önce
geçen `monotonic-rows-1` yaklaşık %9,6 ve `wave-native-1` yaklaşık %7,8 yavaşladı.
Bu tutarsızlık üzerine bütün matris için dönüşümlü blok yöntemi uygulandı;
yalnız başarısız örnekleri yeniden seçen bir kabul yöntemi kullanılmadı.
İlk dönüşümlü turda `wave-native-3` %5,16 yavaşlayıp %5 sınırını aştı;
bu tur da kabul edilmedi. Bu örnekte tekrar başına yalnız sekiz çağrı vardı.
Son matriste bütün native örnekler için en az 32 çağrı zorunlu tutuldu ve
bütün senaryolarda hedef süre iki saniyeye yükseltildi. Profilli tanı koşusunun
zamanları kabul veya hızlanma hesabında kullanılmadı.

İlk uzun blok turunda 17 hız eşiği de geçti; ancak çalışma sırasında başka
Downside Lite değişiklikleri `main.py` dosyasına yazıldı ve bütün dosya hash'ini
denetleyen `codeUnchanged` kontrolü başarısız oldu. Bu tur kabul edilmedi.
Kaynak bütünlüğünü doğrulamak için `f926f5c` commit'inden ayrı, detached bir
worktree açıldı. Kullanıcının eşzamanlı değişiklikleri geri alınmadı veya bu
uygulama commit'lerine eklenmedi.

## Kabul edilen ölçümler

Sabit `f926f5c` commit'inin ayrı worktree koşusunda 17/17 hız eşiği geçti.
Python 3.13.0, beş eşlenik tekrar. Aşağıdaki süreler, tekrar medyanının loop
sayısına bölünmesiyle bulunan bir görev çağrısının milisaniye karşılığıdır.
Native görev bir observation ve belirtilen sayıdaki lifecycle satırını içerir.

| Senaryo | Eski ms/çağrı | Yeni ms/çağrı | Hız oranı | Süre azalması |
| --- | ---: | ---: | ---: | ---: |
| `monotonic-projection` | 0.0970 | 0.0596 | 1.626× | %38.48 |
| `monotonic-rows-1` | 2.2883 | 2.2704 | 1.008× | %0.78 |
| `monotonic-native-1` | 6.7843 | 6.6037 | 1.027× | %2.66 |
| `monotonic-rows-2` | 4.5038 | 4.1669 | 1.081× | %7.48 |
| `monotonic-native-2` | 9.0485 | 8.5477 | 1.059× | %5.53 |
| `monotonic-rows-3` | 6.8195 | 6.1456 | 1.110× | %9.88 |
| `monotonic-native-3` | 11.5584 | 10.6824 | 1.082× | %7.58 |
| `wave-projection` | 1.0547 | 0.6464 | 1.632× | %38.71 |
| `wave-rows-1` | 19.5529 | 15.0159 | 1.302× | %23.20 |
| `wave-native-1` | 158.1623 | 149.9819 | 1.055× | %5.17 |
| `wave-rows-2` | 30.9803 | 29.8674 | 1.037× | %3.59 |
| `wave-native-2` | 154.1290 | 151.6754 | 1.016× | %1.59 |
| `wave-rows-3` | 42.4944 | 38.2468 | 1.111× | %10.00 |
| `wave-native-3` | 181.7431 | 174.0227 | 1.044× | %4.25 |
| `history-200` | 0.2918 | 0.0883 | 3.306× | %69.76 |
| `history-2000` | 2.1144 | 0.8452 | 2.502× | %60.03 |
| `history-20000` | 21.6127 | 9.0468 | 2.389× | %58.14 |

Bütün output hash'leri eşleşti. `inputChanges=[]`, `codeUnchanged=true`,
`networkRequestAttempts=0`, `groupContextReleased=true` ve
`acceptancePassed=true`. Bellek kontrolü, satır ve raw çıktılar yaşamaya devam
ederken context'in weakref üzerinden serbest kaldığını doğrular; peak RSS
ölçümü değildir.

Bu koşuda native birleşik örneklerin süresi %1,59–7,58 azaldı. Projection
yaklaşık 1,63 kat, 2.000/20.000 mum history hazırlığı 2,50/2,39 kat hızlandı.
Bunlar iki sentetik örneğin parça ölçümleridir; gerçek 14–18 Ağustos backtest
toplam süresine doğrudan uygulanacak oranlar değildir. Tam backtest
çalıştırılmadı.

Kabul edilen ham sonuç:
`integration_backups/stage4-preparation-2026-12-04/isolated/benchmark.json`.
Önceki `paired`, `calibrated`, `interleaved` ve `interleaved-long` koşuları da
yerelde saklanır; bunlar kabul edilen sonuç yerine kullanılmaz.
Eşzamanlı Downside Lite değişiklikleri bu sabit commit doğrulamasının kapsamına
dahil değildir.

## Tekrar çalıştırma

Depo kökünde, henüz bulunmayan bir çıktı diziniyle:

```sh
python3.13 -u benchmark_stage4_preparation.py --output-dir integration_backups/stage4-preparation-local
```

Beş tekrar varsayılandır. Ham ölçümler ve eşitlik/güvenlik kontrolleri
`benchmark.json` içinde saklanır. Başarısız bir eşik process'i hata ile bitirir.

## GitHub ve geri dönüş

Başlangıç yedeği GitHub'a gönderildi:
`backup/pre-stage4-preparation-20261204T182324Z` → `c573094`.

Uygulama adımları ayrı commit'lerdir:

| Commit | Kapsam |
| --- | --- |
| `b639547` | Projection summary tekrarının kaldırılması |
| `20e2afd` | Grup hazırlığı ve telemetry ayrımı |
| `4856630` | Observation içi causal history hazırlığı |
| `595ab2a` | Artifact byte ve dedup eşitliği testi |
| `e7c4a8e` | Native çevrimdışı kabul aracı |
| `c40c7e0` | Kısa ölçümlerin loop kalibrasyonu |
| `f58dcab` | Dönüşümlü bloklarla eşlenik ölçüm |
| `f926f5c` | Bütün native örneklerde en az 32 çağrı |

Kod, test ve benchmark eklemelerini birlikte geri almak için, çalışma ağacı
temizken uygulama commit'leri en yeniden eskiye revert edilir:

```sh
git revert f926f5c f58dcab c40c7e0 e7c4a8e 595ab2a 4856630 20e2afd b639547
```

Bu sıra, kabul ölçümü tamamlandıktan sonra ayrı worktree'de `--no-commit` ile
denendi. `git diff --cached --exit-code c573094` ve `git diff --exit-code`
başarılı oldu: geri alınmış indeks ve çalışma ağacındaki bütün takip edilen
dosyalar başlangıç sürümüyle birebir eşleşti. Ana çalışma alanı etkilenmedi.

Yedek sürümün bağımsız çalışma kopyası, mevcut dosyaları etkilemeden açılabilir:

```sh
git worktree add --detach ../ParmTrade-before-stage4 backup/pre-stage4-preparation-20261204T182324Z
```
