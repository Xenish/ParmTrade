# ParmTrade Q00 · Araştırma programının bağımsız yeniden değerlendirmesi

**Karar:** ParmTrade, tarayıcının seçtiği olaylarda fiyatın ne kadar hareket edebileceği hakkında tekrarlanabilir bilgi taşıyor. Bu bilgi, belirli bir anda LONG açmanın, SHORT açmanın, beklemenin veya pozisyonu kapatmanın alternatifine göre kaç baz puan kazandıracağını aynı güvenilirlikle göstermiyor. Denenen kurallar için sağlam pozitif birleşik getiri kanıtlanamadı. Mevcut veride başka hiçbir ekonomik bilgi bulunamayacağı sonucu ise bu üç dönemden çıkarılamaz.

## A. Beş araştırma sorusunun yanıtı

|Soru|Hüküm|Kararı taşıyan gözlem|
|---|---|---|
|R01 · Tarayıcı geç mi?|**PARTIALLY SUPPORTED**. Ekonomik başarısızlığın olası ikincil nedeni.|İlk tespit öncesindeki bir saatlik medyan yükseliş %3,86. Aynı uzama hem daha yüksek sonraki zirve hem daha derin dip ile ilişkili. Tarayıcının ekonomik olarak en iyi girişi kaç dakika kaçırdığı belirlenemiyor.|
|R02 · Temsil bilgi kaybediyor mu?|**Fiziksel bilgi kaybı gösterildi; ekonomik önem belirsiz.**|Yakın Movement skorları ters yönlü alıcı akışı değişimlerini örtebiliyor. Aynı dönem, hedef ve karar saatinde sıralı veriye geçmek imzalı getiri hatasını üç dönemde tutarlı biçimde düşürmedi.|
|R03 · Hedefler kararla uyumlu mu?|**Hedef-karar uyumsuzluğu güçlü biçimde destekleniyor.**|+%2 seviyesine ulaşan 346 Movement olayının 104'ü sabit LONG kuralıyla 200 baz puan kaybetti. Fiyat hedefe ulaşmadan önce stopa dokunabiliyor.|
|R04 · Dönemler arası kırılmanın ortak nedeni var mı?|**Ekonomik sonuç dağılımının değiştiği gösterildi; tek bir rejim nedeni saptanamadı.**|25–28 Temmuz bloğunda LONG iyileşti, erken SHORT zayıfladı. Aynı sembollerle ve benzer giriş momentumu bileşimiyle karşılaştırma bu farkı gidermedi. Bazı başarısızlıklar üç dönemde de görüldü.|
|R05 · Bilgi seti gerçekten yetersiz mi?|**INCONCLUSIVE.**|Dondurulmuş karar kurallarının kapanışları geçerli. Üç tüketilmiş dönem, aynı veriden öğrenilebilecek bütün fonksiyonlar veya gözlenmemiş likidite mekanizması hakkında kesin hükme yetmiyor.|

## B. Tarihsel sonuçların mutabakatı

Üç arşivde **690 yaşam döngüsü, 157 sembol ve 524 tam dondurulmuş Movement PASS** doğrulandı. Dönem sırası aşağıda 23–25 Temmuz, 25–28 Temmuz ve 14–18 Ağustos 2026. Tüm ekonomik değerler aksi belirtilmedikçe kaldıraçsız, masrafsız ve Movement adayı başına baz puandır.

|Ölçüm|Temmuz 23|Temmuz 25|Ağustos 14|Birleşik|
|---|---:|---:|---:|---:|
|Scanner / Movement PASS|146 / 113|183 / 127|361 / 284|690 / 524|
|Sabit LONG, TP ve SL %2|−31,55|+13,14|−12,39|**−10,34**|
|Aynı LONG + sonradan gerçekleşebilen FRONT_RUN SHORT|−29,34|+11,46|−3,17|**−5,27**|
|Geleceği bilerek LONG/SHORT/işlemsiz yön seçimi|+188,30|+191,52|+196,90|**+193,74**|
|Geleceği bilerek mevcut LONG çıkış ailelerinden seçim|+327,56|+457,97|+325,13|**+357,85**|
|Sermaye serbest kaldığında ikinci ayağı kullanabilen birleşik oracle|+654,18|+805,44|+705,83|**+718,83**|

Son satırdaki hesap sırası önemlidir. Önce her yaşam döngüsünün en erken geçerli Q10 bölümü seçilir. Sonra ilk LONG'un sermayeyi o ana kadar serbest bırakıp bırakmadığına bakılır. Böylece 101 ikinci işlem ve yayımlanan değer elde edilir. Önce sermayesi serbest adayları süzüp ardından en erken bölümü seçmek 110 ikinci işleme ve +726,91'e yol açar. Fark, birden fazla Q10 bölümü olan yaşam döngülerinden doğar. Dönemler ve her iki sıra için seçilen işlemler denetlenebilir. [Oracle mutabakatı](oracle_reconciliation.csv) · [İşlem bazlı iz](oracle_episode_trace.csv)

**Geçerliliğini koruyan tarihsel sonuçlar.** Movement'ın yukarı hareket kapasitesi, Genesis'in bağlam sınıfları, Tail'in dağılım ve uç zarar bilgisi, üst direnç koridoru ve alt taban bağlamı, koruma sonrasındaki toparlanma biçimi ve geç D8 uyarısı farklı sorulara yanıt verir. Bunların arasında Movement ve ekonomik kıyasları bu çalışmada satır düzeyinde yeniden hesapladık. Diğerleri için hangi sonucun özgün rapordan geldiği sicilde belirtiliyor. Q07 zamanlama, Q08'in mevcut getiri/mesafeyi aşan sıralama katmanı, Q09 koruma, Q04 relapse, yön, LONG/SHORT kâr gerçekleştirme ve Q10 ekonomik dönüşümünün başarısız dondurulmuş sürümleri kapalı kalıyor. D8'in sonraki uyarısını önceki FRONT_RUN girişine uygulamak zaman sırasını ihlal eder. [Tarihsel iddia sicili](HISTORICAL_CLAIMS_REGISTRY.csv)

**Düzeltilmesi gereken iki yorum.** Önceki tek dönemli pre-T0 çalışması Ağustos'un 361 temel tarayıcı kaydını operasyonel Movement kohortu olarak adlandırıyor. Tam dondurulmuş skor yalnızca 284'ünü geçiriyor. Eski AUC sonucu farklı kohort ve hedefe aittir. Ayrıca +718,83'lük fırsat tavanının büyüklüğü, o çıkışların karar anında seçilebildiğine ilişkin tahmin başarısı ölçmez.

## C. Bu denetimde yeni elde edilen bulgular

1. **Ekonomik ayrışma sayılabiliyor.** Movement PASS grubunda +%1'e ulaşma oranı %80,3, FAIL grubunda yaklaşık %61. Buna karşılık +%2'ye ulaşan PASS yollarının %30,1'i sabit LONG'u kaybetti. T+15'ten sonra ilave en az 200 baz puan yukarı fırsat sunan 342 yolun 140'ında T+240'a kadar tutmak, T+15'te kapanmaktan daha kötüydü. Gelecekte iyi bir çıkışın bulunması, o anda tutmanın üstün olduğunu göstermiyor.
2. **Yönü bilmenin değerini oynaklık mekanik olarak büyütüyor.** Her yolun işaretini bağımsız ve eşit olasılıkla ters çeviren kontrolde yön oracle'ı yine **+193,74**. LONG çıkış ailesinin ortalama oracle değeri +368,52, gözlenen +357,85'e yakın. Kontrol fiyat aralıklarını ve yol içi bağımlılığı koruyor. Gerçek bir piyasada bütün koşullu ilişkileri yok eden bir benzetim olarak yorumlanamaz.
3. **Zaman dizisinin katkısı hedefe bağlı.** T+15 statik modelinin kalan olumlu hareketle sıra korelasyonu üç dönemde +0,36/+0,26/+0,14; aynı modelin tutmanın imzalı değeriyle ilişkisi −0,08/+0,13/−0,06. Sıralı 5m modelinin sabit sıfır kararında hemen çıkmaya göre katkısı −7/+28/−36 baz puan. Üç dönemde de statik kararın üzerinde nokta tahmini verdi; üç eşleşmiş farkın sembol-küme aralığı da sıfırı içeriyor. Ağustos yön testinde olumlu sonuçlar mevcut. İleri yönde yalnız erken Temmuz'dan öğrenilen geniş T0 dizisinin geç Temmuz'da sabit LONG'a katkısı ise −34 baz puan. [Bütün tahminler](fold_predictions.csv)
4. **“Erken” ile “avantajlı” ayrı ayrı ölçülebiliyor.** Yerel iki saatlik pencerede ilk gözlenmiş göreli hacim eşiği geçişi medyanda 45 dakika önce. Tüm likit sembollerde gözlenebilir 7.626 yukarı geçişin bir sonraki 15m ortalaması her dönemde hafif negatif. Bunlardan yalnız 417'si aynı anda yeni tarayıcı olayına denk geldi. Önce gelecekte taranacak olayları seçmek, erken alarmın kullanım değerini ölçmeyi engeller.
5. **Temmuz farkı basit düzeltmelerden sonra kalıyor.** Üç dönemdeki ortak 20 PASS sembolüne eşit ağırlık verildiğinde sabit LONG −38,24/+43,37/−15,19 baz puan. Önceki bir saatlik getiri dağılımını geç Temmuz'a eşitlemek de işaretleri değiştirmedi. İki Temmuz arşivi aynı veri seti kimliğini ve bir tarayıcı anlık görüntü kimliğini paylaşıyor. Dört saatlik sonuç pencereleri dönemler arasında 71 çiftte örtüşüyor. Yalnız veri seti kimliğiyle birleştirme veya rastgele satır bölme güvenilir bir değerlendirme sağlamaz.

## D. Kanıt gücü

|Derece|Sonuç|
|---|---|
|STRONG EVIDENCE|Arşiv kohortu, beş tarihsel ekonomik referans, ilk temas sırası, seçim için gerekli önceki yükseliş ve fırsat/eylem ayrışması.|
|MODERATE EVIDENCE|Bazı ekonomik eşlemelerin dönem değişiminde zayıflaması; masraf ve sermaye kısıtının küçük ortalamalar üzerindeki önemi.|
|WEAK EVIDENCE|Gerçekleşmeyen likidite yenilenmesi ya da emir defteri tükenmesinin başarısızlıkların ortak nedeni olması. Uygulanabilir, henüz doğrudan sınanmamış bir açıklama.|
|CONTRADICTORY EVIDENCE|Daha zengin temsiller bazı alt deneylerde yararlı, bazılarında zararlı. Geç Temmuz tarihsel FLOW ve Recovery testlerini bozarken yeni T+15 HOLD tanısının en iyi dönemi oldu.|
|INCONCLUSIVE|Mevcut bilgi setinin mutlak yetersizliği, ekonomik olarak ideal başlangıç ve tek bir rejim nedeni.|
|DATA BLOCKED|Tüm olaylarda kesintisiz pre-T0 1m/5m geçmişi, tarihsel emir sırası, dolum, iptal ve yeniden doluş. T−20 fiyatı 690 olayın yalnızca 189'unda zaman damgalı bardan elde edildi.|

## E. Kök nedenler ve birbirleriyle ilişkisi

**Birinci sırada hedef farkı var.** Tarayıcı ve Movement geniş hareket üretebilecek olayları yoğunlaştırıyor. Bu, hem olumlu hem olumsuz uçları ve geleceğe bakan seçicinin getirisini büyütüyor. Stopun önce gelmesi veya doğru çıkışın zamanında seçilememesi aynı olayı ekonomik kayba dönüştürebiliyor. Karşı kanıt, son araştırmaların doğrudan imzalı hedeflere geçmelerine rağmen başarısız olmaları. Hedefi düzeltmek gerekli ama tek başına yeterli görünmüyor.

**İkinci sırada dar takvim kapsamı ve değişen sonuç bileşimi var.** Sekiz günlük toplam tarama süresi, 157 sembol ve çok sayıda örtüşen dört saatlik yol içeriyor. Sabit LONG için dönemsel yön ve ilk-sembol duyarlılığı değişiyor. Bunun gerçek koşullu ilişki değişimi mi, örneklem gürültüsü mü olduğu ayrıştırılamıyor.

**Üçüncü sırada eksik mekanizma ve temsil var.** Aynı agresif alış akışı, ince bir satış defterini tüketebilir veya yenilenen satış emirleri tarafından karşılanabilir. Her ikisi de benzer bar özeti üretebilir. Bu çalışmada gösterilen, gözlem farkının varlığı ve bu mekanizmaları ayıracak tarihsel verinin eksikliği. Hangi mekanizmanın getiriyi açıkladığı açık.

**Daha alt sırada tarama gecikmesi ve simülasyon var.** Gecikme ölçülebilir; getirinin asıl kaynağı olduğuna dair kanıt zayıf. Sonraki bar açılışını kullanmak sabit LONG'u −10,34'ten −10,32'ye, 5m çift dokunuşları topluca iyimser çözmek −4,99'a getirdi. İşlem başına 10/20/30 baz puan toplam maliyetle birleşik kıyas −18,21/−31,15/−44,09. Gerçekleşen spread, kayma ve fonlama için eşleşmiş gözlem yok. [Neden grafiği ve karşı kanıtlar](06_CROSS_RESEARCH_SYNTHESIS.md)

## F. Çelişkiler ve sınırlar

- Koşulsuz uygulanabilir FRONT_RUN, 154 PASS girişinde işlem başına **+17,25** baz puan brüt verdi. Aynı fırsatlarda onayı beklemekle eşleşmiş fark **−4,09**. İlk sayı pozitif olduğu halde tercihin yönü değişiyor. Koşullu ileride onay alan 128 olayın ortalaması +52,00, diğer 26'nınki −153,85. Gelecekteki onay etiketi girişte bilinmiyor.
- Her sembolün ilk PASS olayı alındığında sabit LONG +8,86 baz puan (130 olay). Tek sermaye yuvasıyla zaman sırasına göre kabul edilen 191 işlemde −2,45. İki sonuçta da belirsizlik aralığı sıfırı içeriyor. Aday başına kıyasın bir hesap getirisine doğrudan çevrilemeyeceği görülüyor.
- Sembol veya dört saatlik zaman kümelerine göre örneklenen sabit LONG ortalamasının yaklaşık %95 aralığı sıfırı içeriyor. %80 güç ve iki yönlü %5 hata için bu örnekte algılanabilir ortalama fark yaklaşık **24–25 baz puan**. 10 baz puanlık fark için aynı varyansla yaklaşık **3.061 bağımsız olay eşdeğeri** gerekir. Üç dönem dışındaki rejim belirsizliği ve model seçimi bu hesaba dahil değil. Küçük bir gerçek avantaj dışlanamıyor.
- Kayda alınmış işlemlerde 5m sıra ve ekstrem değerler doğrulandı. Emir defteri, gerçek işlem miktarı, kısmi dolum ve marj paylaşımı için bu kanıt geçerli değil. Aynı kapanış fiyatından tam dolum varsayımı idealize. Ayrıca kod, tarama evrenini arşiv oluşturulurken alınan borsa kataloğundan türetiyor. Kapanış zamanı doğruluğu, geçmişte mevcut olup sonradan katalogdan kaybolan sembolleri geri getirmiyor. İstatistiksel karşılaştırmalar gözlemsel; zaman damgası uygunluğu nedensel etkiyi kanıtlamıyor.

## G. Karar verdirici en küçük araştırma programı

|Deney / soru|Gerekli bilgi ve hipotez|Kıyas ve değerlendirme|Başarı, başarısızlık ve bilimsel değer|
|---|---|---|---|
|1 · Mevcut bilgi imzalı değere taşınıyor mu?|Rezerv dışında yeni, uzun ve kesintisiz tarama blokları. Aynı statik temsil ile önceden kilitlenmiş tek bir zamansal temsil. Hipotez, zaman sırasının aynı karar saatinde ekonomik farkı kestirmeye yardım etmesi.|Birincil hedefi, karar saatini, notionali, ücret/kayma sözleşmesini ve sıfır kararını veri açılmadan kilitle. En basit mevcut durum ve sabit eylemle eşleşmiş karşılaştır. Dönemleri ileri yönde aç, etiket penceresini dışla. Örnek büyüklüğünü eşleşmiş farkın varyansına göre belirle.|Başarı için yeni dönemlerde aynı yönde maliyet sonrası ek değer ve önceden belirlenmiş pozitif asgari farkın üzerinde alt güven sınırı gerekir. Yeterli güçte üst sınır asgari farkın altındaysa o temsil kapanır; aralık genişse sonuç belirsizdir. Taşınamayan model ile yetersiz örneklemi ayırır.|
|2 · Gecikme mi, yanlış olay seçimi mi?|Aynı ileri kayıtta hacim/ivme alarmı veren **bütün** semboller, tarayıcıya daha sonra hiç girmeyenler dahil. Gerçek karar zaman damgası ve kotasyon. Hipotez, uygulamada tanınabilen daha erken bir ölçüm saatinin sabit ufukta avantajlı olması.|Tek erken alarm tanımı ve aynı terminal saat önceden sabitlenir. Tüm alarm evreninde yanlış alarm, bekleme, kaçan fırsat, sermaye süresi ve maliyet birlikte değerlendirilir. Gelecekte T0 görülmesini giriş koşulu yapma.|Başarı, tüm alarm evreninde önceden belirlenmiş net avantaj ve kabul edilebilir alarm yüküdür. Üst güven sınırı ekonomik eşiğin altında kalırsa gecikme açıklaması o tanım için zayıflar. Başarılı olaylara geriye bakma yanlılığını sınar.|
|3 · Aynı akış karşısında likidite tepkisi ek bilgi taşıyor mu?|Aynı ileri olayların sınırlı, zaman eşleştirilmiş alt örneğinde bid/ask derinliği, ardışık defter güncellemeleri, agresif işlemler ve gerçekleşebilir kotasyon. Hipotez, tüketim ile yeniden doluşun eşit bar akışında farklı imzalı sonuçlara yol açması.|Önce eşzamanlılık, derinlik kapsamı ve veri kopukluğu ölçülür. Aynı olaylarda bar-tabanlı model ile tek önceden tanımlanmış akış/derinlik katkısı kıyaslanır. Karar anından sonraki defter görüntüsü geçmişe yazılmaz.|Başarı, yeni bloklarda kontrolün üzerinde tekrarlanan eşleşmiş imzalı ekonomik farktır. Yeterli kapsam ve güçle fark yoksa bu mekanizma için koleksiyon genişletilmez. Kapsam yetersizse teknik sonuç ayrı raporlanır. Veri eksikliği ile öğrenilebilirliği doğrudan ayırır.|

Üç sınama aynı ileri kayıt sistemini paylaşabilir. Ayrı R13 kaynak paketinde güncel defter, akış ve OI toplayıcı kodu var. Yetkili üç tarihsel koşuda bununla eşleşen sürekli L2 kaydı bulunamadı. Öncelik yeni bir kolektör yazmak değil, mevcut kodun gerekli veri kapsamını sağlayıp sağlamadığını ve hangi karar saatine bağlandığını ölçmektir. Likidasyon, daha sık OI ve spot-vadeli öncüllük ancak ilgili mekanizma ayrıca kilitlendiğinde eklenir.

## H. Nihai bilimsel hüküm

1. **Şu an öngörülebilen:** Olay evreninde hareket kapasitesi ve bazı risk/dağılım özellikleri. Belirli koşullarda sonraki onay ve toparlanma biçimi de kısmen sıralanabiliyor.
2. **Şu an güvenilir biçimde öngörülemeyen:** Dönemler arasında taşınan LONG/SHORT/işlemsiz seçimi, belirli bir ufka kadar tutmanın işaretli ek değeri ve erken SHORT'un onayı beklemeye üstünlüğü.
3. **Gerçekten yanlışlanan:** İlgili tarihsel dondurulmuş sürümlerin kendi ilan ettikleri ekonomik taşıma veya fırsatı koruma kriterlerini karşıladığı iddiası. Hareketi bilme ile işlem yönünü bilmenin eşdeğerliği de gözlenen kayıp yollarıyla çelişiyor.
4. **Henüz gösterilmemiş:** Maliyetlerden sonra pozitif, portföy kısıtlarıyla uyumlu birleşik bir karar avantajı.
5. **Belirlenemeyen:** Ekonomik olarak gerçek başlangıç, bütün olası modellerin üst sınırı, örneklem etkisi ile kalıcı rejim değişiminin payları ve eksik mikroyapının nedensel katkısı.
6. **Yeni bilgi alımı:** Eşleşmiş likidite ve kotasyon pilotu gerekçeli. Kapsamlı veri satın alma veya bütün kaynakları açma kararı için kanıt yok.
7. **Mevcut bilgiyle ek araştırma:** Yeni, rezerv dışı dönemlerde tek bir kilitli karşılaştırma gerekçeli. Kapanmış kuralları aynı üç blok üzerinde yeniden ayarlamak yeni doğrulama üretmez.

## I. Bütünlük ve yeniden üretim

Üretim kaynaklarına ve orijinal verilere yapılan değişiklik **0**. Çalışmanın başlangıcında main.py yerel olarak değişmişti; live_operation.py ve test_live_operation.py çalışma alanındaki mevcut izlenmeyen dosyalardır. Commit, push, ağ üzerinden veri çekimi, canlı emir veya borsa emri simülasyonu yapılmadı. Yalnız üç tüketilmiş genişletilmiş Valpha paketi gözlem olarak kullanıldı. **20–30 Ağustos 2026 rezervine erişim 0.** Kapsamı belirsiz canlı durum, sembol önbellekleri ve diğer tarihsel örnekler değerlendirmeye alınmadı. Eski çalışmalar ve harici mikroyapı sürümü belge/kaynak kod kanıtı olarak incelendi.

Araştırma ürünleri bu dizindedir. Yedi konu raporu, bu ana rapor, üç sicil, önkayıt ve ilerleme dosyası, veri sözlüğü, yeniden üretim betikleri, olay/tahmin/oracle izleri, sayısal sonuçlar ve kaynak özetleri oluşturuldu. E00–E05 içindeki tüm denemeler ve sonradan eklenen mutabakat kontrolleri sicilde yer alıyor. Tam pre-T0 bant, gerçek dolum ve tarihsel L2 testleri veri nedeniyle tamamlanamadı. Bazı eski dal sonuçları doğrudan yeniden eğitilmeden kapanış belgelerinden izlendi. İlk çalıştırmadaki yerel Python mimari uyuşmazlığı giderildi. Sayısal deneyleri proje kökünde `bash research/q00_reassessment_v2/run.sh` ile tekrarlamak mümkün. [Deney sicili](EXPERIMENT_REGISTRY.csv) · [Kanıt matrisi](EVIDENCE_MATRIX.csv) · [Veri ve yeniden üretim sözlüğü](DATA_DICTIONARY.md)
