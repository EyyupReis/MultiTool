# Değişiklikler

## MultiTool 3.6.1 — 3 Aralık 2026

- **İzleme sayfası:** uzun "MT | Videoyu indir" düğmesi arama kutusunun solunda sürekli durur. Liste ayrıdır: kendi düğmesi liste
  panelindedir, panelin başlığını örtmez.
- **Mix listeleri:** "Mix'in tümünü indir" (ilk 200 video; Mix sonsuz olduğu için sınır vardır).
- **Her video kapağı:** üstüne gelince kendi uzun düğmesi (önizleme oynamasa da, küçük kapaklarda kısa hâli). Basınca indirme ekranı
  beklemeden hazırdır: ayarlardaki kalite seçilidir, kaliteler arkadan gelir.

## MultiTool 3.6.0 — 3 Aralık 2026

- **YouTube temposu:** belgelenen sınırın (oturumsuz ~300, hesapla ~2000 video/saat) altında kalır. İlk birkaç video beklemez; uzun
  listelerde videolar arası 5–10 sn. Doğrulama çıkarsa kaç videodan sonra çıktığını öğrenir, yavaşlar, temiz her saatte biraz açılır.
  Sarı uyarıda "YouTube’da doğrula": YouTube kendi tarayıcında açılır, soruyu sen yanıtlarsın. Doğrulamayı aşan bir bot yoktur.
- **Liste onay penceresi:** "tümünü indir" deyince kaç tane, veri tüketimi, inme süresi, saatte kaç GB, izleme süresi, kalite, kaç tane,
  klasör ve boş disk gösterilir; "İndir" demeden hiçbir şey inmez.
- **İndirmeler:** bölümler (İndiriliyor, Sırada, Duraklatıldı, Hata, İndirilenler, İptal). Duraklatılan sıranın altına, indirilenlerin
  üstüne iner. Satır seçme (Shift / Ctrl), toplu duraklat / sürdür / iptal / yeniden dene / sil (istenirse dosyalarıyla).
- **Kendi penceresi:** tarayıcı çerçevesi yerine MultiTool'un başlık çubuğu ve simgesi (PySide6 varsa); sarı "W" simgesi gitti
  (klasör penceresinde de). Yeni görünüm.
- **Uzantı:** MT düğmesi video çerçevesinin dışında, üst kenarında bir sekme; önizleme, mini oynatıcı, Shorts, sayfa ve tam ekran için
  ayrı ayrı sürüklenir (sağ tık: varsayılan). Kanal düğmesi arama kutusunun solunda; liste düğmeleri de taşınır. Menü açılınca altta
  kalır. Önizlemeden indirirken o videonun adresi kullanılır.

## MultiTool 3.5.0 — 2 Aralık 2026

- **Kaç tane, kaç GB:** kanal / Shorts / oynatma listesi indirilmeden önce sayı, toplam süre, kaliteye göre yaklaşık boyut,
  boş disk alanı ve "zaten inmiş" sayısı gösterilir (uzantı paneli, liste penceresi, mini pencere). "Kaç tane?": hepsi ya da en yeni 10–500.
- **İlerleme ekranı:** liste başlayınca küçük pencere açılır (yüzde, GB, hız, kalan süre, şu an inenler, hatalar). YouTube sayfasındaki
  MT simgesi ve paneli de ilerlemeyi gösterir; programa bakmak gerekmez. İndirmeler sayfasında liste başına şerit.
- **"Bot değilim":** doğrulama çıkınca liste toptan hata vermez; videolar sırada bekler (2, 5, 10, 20, 30 dk), sonra önce tek video denenir.
  "Şimdi dene", isteğe bağlı kendi YouTube oturumun (tarayıcı seçerek) ve videolar arası bekleme ayarı. "Hatalıları dene" düğmesi.
- **İnce ayarlar kartı:** YouTube oturumu, bekleme, daha önce indirilenleri atla, liste klasörü, sıra numarası, dosya adı biçimi,
  bilgileri / kapağı dosyaya yazma, SponsorBlock bölümleri.
- Canlı yayınlar toplu indirmeden kaldırıldı. Sıradaki videolar "watch" yerine gerçek adıyla görünür.
- **Bellek:** transkript sesi 10 dakikalık parçalarla işlenir; yeterli bellek yoksa model yüklenmez, neden yazılır. Bellek biterse
  sistem önce transkript işçisini kapatır (terminal yerine).

## MultiTool 3.4.0 — 2 Aralık 2026

- **Kanal ve liste simgesi (uzantı):** YouTube kanalının başlığında, oynatma listesi sayfasında ve izleme sayfasındaki liste
  panelinde "MT … tümünü indir". Açık bölüme göre (Uzun videolar / Shorts / Canlı / Oynatma listeleri / Tümü) tek tıkla
  Video, Ses ya da Transkript; önce klasör sorulur. Sonsuz karışımlar (RD) ve özel listelerde (WL, LL) görünmez.
- Yeni API: `POST /api/collections`, `GET /api/collections/{id}`. Süren / başlamamış canlı yayınlar atlanır.
- **Transkript:** NVIDIA kitaplıkları kuruluysa ekran kartı kullanılır, yoksa ya da kart hata verirse işlemci.

## MultiTool 3.3.2 — 2 Aralık 2026

- **Doğru video:** YouTube'da sayfa yenilenmeden başka videoya geçilince MT ilk açılan videonun kalitelerini gösteriyor (ve onu
  indiriyor) olmaktan çıktı; video değişince açık menü kapanır.
- **Uzantı gerçekten güncellenir:** Brave, `--load-extension` uzantısında eski arka plan kodunu (3.0.0) çalıştırmayı sürdürüyordu.
  Arka plan dosyasının adı artık sürüm taşır (`sw-<sürüm>.js`; her sürümde manifest ile birlikte değişir, test denetler).
- Biçim sunmayan sayfa önbelleğe alınmaz ve nedeni yazılır (ör. YouTube bot doğrulaması).

## MultiTool 3.3.1 — 2 Aralık 2026

- **Uzantı:** videonun üstündeki MT düğmesine basınca hiçbir şey olmaması giderildi (sürükleme özelliği tıklamayı yutuyordu).
  Uzantı yenilenip sayfa açık kaldıysa "sayfayı yenileyin" yazar. Dikey videolarda kalite adı doğru.
- **Kanalın oynatma listeleri:** yeni sekme; seçilen her liste kendi klasörüne iner.
- **Mini pencere:** oynatma listesi / kanal doğrudan buradan (video, ses, transkript; kalite; klasör) indirilebilir.

## MultiTool 3.3.0 — 2 Aralık 2026

- **Kalite düzeltmeleri:** MP4 seçiliyken yalnız VP9 4K'sı olan video artık 1080p'ye düşmez (önce çözünürlük, sonra kap).
  Önbellekteki eski seçimin tek parça biçimin yerine geçmesi (360p isteyince 4K inmesi) giderildi. Kalite kısa kenardır:
  dikey 1080×1920 = 1080p. Sessiz videolar da iner.
- **Önce klasör:** toplu ekleme, uzantı toplayıcısı, içe aktarma ve kuyruğa ekleme de klasör sorar; toplu işte tek seçim
  hepsine uygulanır. Devam et / yeniden dene / adres yenile klasör seçimini atlayamaz.
- **Hız:** yt-dlp oturumu yeniden kullanılır, en çok 4 sayfa birlikte okunur, sıradaki videolar önceden incelenir,
  transkriptler ayrı şeritte (4) çalışır.
- **Altyazı** görüntü ve sesle aynı anda iner ve videoya gömülür (.srt + .txt ayrıca kalır); yt-dlp yedek yolunda da alınır.
- **429 ("çok sık istek"):** sayfa ve altyazı istekleri seyreltilir, beklenip yeniden denenir; Whisper'a boşuna iş gitmez.
- **Liste / kanal:** "Tümü" sekmesi (video + Shorts + canlı), yüklenmesi süren listede "indir" tamamını bekler, uzun liste
  parça parça çizilir, tüm listeyi duraklat / sürdür / iptal et.
- Aynı videonun görüntüsü, sesi ve transkripti ayrı indirme sayılır; `youtu.be` ile `watch?v=` aynı videodur.
- İndirmeden önce disk alanı denetlenir.

## MultiTool 3.2.0 — 1 Aralık 2026

- **YouTube 8K'ya kadar, çok daha hızlı:** görüntü ve ses akışları aynı anda, her biri çok
  bağlantıyla (10 MB'lık parçalar) indirilip yeniden kodlamadan birleştirilir. Ölçüm: tek
  bağlantı ~5 MB/sn → paralel 25–47 MB/sn (hattın izin verdiği kadar). Gerçek 8K (AV1
  7680×4320 60fps, 1,7 GB) indirildi.
- **Kalite algılama hızlandı ve donmuyor:** bilinen sitelerde gereksiz kontrol atlanır,
  sayfa bilgisi önbelleğe alınır (ikinci açılış anında), bağlantı yapıştırılır yapıştırılmaz
  arka planda okunmaya başlar, beklerken saniye sayacı görünür.
- **Önce klasör, sonra indirme:** klasör seçilene kadar hiçbir şey indirilmez. Tarayıcıdan
  gelen indirmelerde tarayıcının "Farklı kaydet" penceresi açılmaz; MultiTool yerel klasör
  seçiciyi (KDE/GNOME/Windows/macOS) açar, seçtiğin an indirme başlar. Ayarlardan kapatılabilir.
- **Transkript ve ses:** her video için kaynağın altyazısından .srt + .txt (saniyeler içinde);
  altyazı yoksa isteğe bağlı Whisper. Sesi ayrıca kaydetme. Yalnızca transkript alma.
- **Oynatma listesi ve kanal:** tüm videolar seçilen kalitede video / ses / transkript olarak;
  liste adıyla alt klasör ve sıra numarası. 182 videoluk liste 2,9 sn'de, 455 videoluk kanal
  4,5 sn'de listelenir.
- Arayüz: yeni indirme penceresi (küçük resim, Video/Ses/Transkript, ek çıktılar, klasör
  satırı), liste/kanal penceresi, mini pencerede "Nereye kaydedilsin?", satırlarda liste ve
  ek dosya rozetleri; v3.1'den kalan stilsiz bileşenler (toplu ekle, zamanlayıcı, sağlama,
  güç bandı, sürükle-bırak, rozetler) tamamlandı; arayüz dosyaları önbellekte bayatlamaz.
- Uzantı: videonun üstündeki MT düğmesi basılı tutup sürüklenebilir; bırakılan yer o sitede hatırlanır
  (sağ tık: varsayılan yer). YouTube önizlemelerinde düğme sol üstte durur, ses/altyazı düğmeleri açık kalır.
- Büyük kanallarda liste ilk 300 videoyla ~3 sn'de açılır, gerisi arkada yüklenir.
- Düzeltmeler: silmede klasörün geride kalması, "1.000 MB" biçimi, MP4'te HLS yerine
  doğrudan akış tercihi.

# Sürüm geçmişi

## MultiTool 3.0.0 — 25 Kasım 2026

- **Anahtarsız uzantı:** eşleştirme anahtarı, token veya şifre yok. Uzantı
  "Paketlenmemiş öğe yükle" ile eklenir ve hemen çalışır; güven, uzantının sabit kimliğine
  dayanır, web sayfaları uygulamaya erişemez.
- **Son ayarlar uzantıda:** uygulamada en son seçilen model, dil, profil ve terimler
  saklanır; uzantıdaki "Yazıya dönüştür" bu ayarları kullanır.
- **IDM benzeri indirme yöneticisi:** çok bağlantılı bölümlü indirme, dinamik parça bölme,
  duraklat/devam/iptal, uygulama yeniden açılınca kaldığı yerden devam, hız sınırı.
- **Tarayıcı indirmelerini devralma:** uzantı indirmeleri çerez ve oturum bilgisiyle
  MultiTool'a aktarır; başarısız olursa indirme tarayıcıda sürer.
- Sayfa ve akışlarda gerçek kalite listesiyle tür/biçim/kalite seçerek indirme.
- **Yeni arayüz ve simge:** mor-camgöbeği degrade, indirme oku + ses dalgası.
- **Modüler mimari:** arka uç `app/api`, `app/downloads` gibi modüllere ayrıldı;
  sözleşme `docs/ARCHITECTURE.md` içinde.
- Kurucu: vekil sunucu (HTTPS_PROXY) desteği, ağ yoksa mevcut ortamla devam, isteğe bağlı
  uzantı testleri, PNG simge boyutları; eski 2.0.0 paketleri masaüstünden temizlenir.

## MultiTool 2.0.0 — 3 Kasım 2026

- MT adı, sade arayüz ve yeni MT simgesi.
- Varsayılan ses önceliği, özgün akışı koruma ve açık çıktı biçimleri.
- Kaynaktan gerçek kalite listesi, eşzamanlı parçalı indirme ve aria2 entegrasyonu.
- Varsayılan etkin otomatik medya uzantısı; medya üzerinde Gönder / İndir.
- Sabit kimlikli yerel köprüyle uygulamayı açma ve otomatik eşleştirme.
- İndirilenler klasörüne kaydetme, kaynak kopyasını koruma.
- Windows kurucu/başlatıcı ve Arch güncelleme; mevcut kayıt/model verileri korunur.

## 1.1.2 — 3 Kasım 2026

- PyAV 19 ile faster-whisper ses okuma API uyumsuzluğu giderildi: FFmpeg ile hazırlanan PCM ses doğrudan modele verilir.
- Gerçek Medium modeliyle kısa ders örneğinde işleme doğrulandı.
- Üst çubukta Chrome / Brave / Brave Origin eklenti kurulum yardımcısı ve eklenti ZIP indirme.
- Eklentide doğrudan medya için tarayıcıyla indirme; parçalı akışlar ve transkripsiyon için ana programa aktarma.

## 1.1.1 — 3 Kasım 2026

- Model indirmesinde görünmeyen %25 beklemesi yerine gerçek boyut/yüzde/hız/kalan süre paneli.
- Model dosyaları için doğrudan HTTPS, kaldığı bayttan devam ve bütünlük doğrulaması.
- Bağlantı kesilmesi ve geçici sunucu hatalarında açık durum ve otomatik yeniden deneme.
- Medya indirmelerinde hız/süre bilgisi ve desteklenen kaynaklarda devam.
- Kaydı yeniden indirmeden başarısız/iptal edilmiş işi tekrar başlatma.
- Kuyrukta iptal edilip tekrar başlatılan işin iki kez çalışması düzeltildi.

## 1.1.0 — 2 Kasım 2026

- Kalıcı tema tercihi ve varsayılan karanlık tasarım.
- Kütüphanede üç nokta menüsü, yeniden adlandırma ve silme.
- URL'den ses/video indirme; yalnızca indir veya transkripsiyonla birlikte indir.
- UBYS iç adres çözümleme ve BigBlueButton medya alternatifleri.
- Brave Origin dahil genişletilmiş tarayıcı/profil seçenekleri.
- Kullanıcı başlatmalı Chromium medya keşif eklentisi ve anahtarla yerel eşleştirme.
- Kilitli bağımlılıklarla güncelleme, temiz kurulum ve kurulum hatasında ortam geri alma.
- Eski sunucu sürümünü yeni sürüm çalışıyor diye kabul etmeyen başlatıcı.

## 1.0.0

İlk yerel transkripsiyon arayüzü, dosya/URL işleri, zaman damgalı düzenleyici, kütüphane ve dışa aktarma.
