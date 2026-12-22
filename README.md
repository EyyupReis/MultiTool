<div align="center">

<img src="assets/multitool.svg" width="112" alt="MultiTool simgesi">

# MultiTool

**İndirme yöneticisi ve çevrimdışı transkripsiyon, tek uygulamada.**

[Kurulum](#kurulum) · [Tarayıcı uzantısı](#tarayıcı-uzantısı--3-adım) · [Kullanım](#kullanım) · [Sorun giderme](#sorun-giderme) · [Değişiklikler](CHANGELOG.md)

<img src="docs/ekran.png" width="860" alt="MultiTool indirmeler ekranı: 8 bağlantıyla süren indirmeler">

</div>

**MultiTool (MT)**, bilgisayarında çalışan iki araç bir arada:

- **İndirme yöneticisi** — IDM benzeri, çok bağlantılı ve hızlı indirme.
- **Transkripsiyon** — ders ve toplantı kayıtlarını internete göndermeden yazıya dönüştürme.

Uygulama yalnızca bu bilgisayarda (`127.0.0.1:8765`) çalışır ve kendi penceresinde açılır.
Hesap, API anahtarı veya abonelik gerekmez.

## Neler yapabilir?

- **Çok bağlantılı, bölümlü indirme:** dosya parçalara bölünür (varsayılan 8, en çok
  16 bağlantı) ve parçalar aynı anda indirilir; biten bağlantı kalan en büyük parçayı devralır.
- **Duraklat / devam et:** indirmeler uygulama kapanıp açılsa bile kaldığı yerden sürer.
- **Tarayıcı indirmelerini devralma:** uzantı, tarayıcıda başlayan indirmeyi MultiTool'a
  aktarır (çerez ve oturum bilgisiyle). Bir şey ters giderse indirme tarayıcıda devam eder;
  hiçbir indirme kaybolmaz. Alt tuşuyla tıklarsan indirme tarayıcıda kalır.
- **Her videoyu istediğin biçimde indir:** sayfadaki video/ses için gerçek kalite listesi
  gösterilir; tür (video/ses), biçim (MP4, MKV, WebM, M4A, Opus, MP3, FLAC…) ve kaliteyi seç.
- **Yerel transkripsiyon:** faster-whisper ile; dosya sürükle bırak veya bağlantı yapıştır.
  Zaman damgalı düzenleyici, arama, TXT/SRT/VTT/JSON dışa aktarma.
- **Uzantı son ayarlarını kullanır:** uygulamada en son hangi modeli/dili seçtiysen
  (ör. Detaylı/Medium), uzantıdaki **Yazıya dönüştür** de onu kullanır.
- İndirmeleri isteğe bağlı olarak türlerine göre klasörlere ayırma, hız sınırı, eşzamanlı
  indirme sayısı.

## Kurulum

### Arch Linux

Gerekenler: `git`, `uv`, `ffmpeg` ve Chromium tabanlı bir tarayıcı (Chrome, Brave, Chromium, Edge).

```bash
sudo pacman -S --needed git uv ffmpeg
git clone https://github.com/EyyupReis/MultiTool.git
cd MultiTool
bash setup.sh
```

Kurucu; Python paketlerini kurar, testleri çalıştırır, uygulama menüsüne ve masaüstüne
**MultiTool** kısayolunu ekler, tarayıcı köprüsünü kurar ve uygulamayı açar.

| Seçenek | Ne yapar |
| --- | --- |
| `bash setup.sh --reinstall` | Python ortamını sıfırdan kurar (veriler korunur) |
| `bash setup.sh --offline` | Paketleri yalnızca önbellekten kurar |
| `bash setup.sh --no-browser` | Pencere açmadan sunucuyu başlatır |

**Vekil sunucu (proxy):** İnternete vekil sunucu üzerinden çıkıyorsan kurucu
`HTTPS_PROXY` / `HTTP_PROXY` değişkenlerine uyar:

```bash
HTTPS_PROXY=http://adres:port HTTP_PROXY=http://adres:port bash setup.sh
```

Paketler indirilemezse ama mevcut ortam zaten çalışıyorsa kurucu uyarı verip devam eder.

### Windows

1. Depoyu indir (**Code → Download ZIP**) ve bir klasöre çıkar.
2. [uv](https://docs.astral.sh/uv/getting-started/installation/) ve
   [FFmpeg](https://ffmpeg.org/download.html) kurulu ve PATH üzerinde olsun.
3. `setup.cmd` dosyasını çalıştır. Sonraki açılışlarda masaüstündeki **MultiTool**
   kısayolunu veya `start.cmd` dosyasını kullan.

> Windows betikleri hazırdır ancak gerçek bir Windows makinesinde denenmemiştir.

## Tarayıcı uzantısı — 3 adım

**Anahtar, şifre veya eşleştirme gerekmez.** Uzantı yüklendiği anda çalışır.

1. Tarayıcıda uzantılar sayfasını aç (`chrome://extensions` ya da `brave://extensions`)
   ve sağ üstten **Geliştirici modu**nu aç.
2. **Paketlenmemiş öğe yükle** düğmesine bas ve `MultiTool/browser-extension` klasörünü seç.
3. Bitti. Araç çubuğundaki MT simgesinden durumu görebilir, indirme yakalamayı
   açıp kapatabilirsin.

Uygulamadaki **Uzantıyı ekle** düğmesi bu adımları gösterir ve uzantılar sayfasını açabilir.
Eski bir MT/Transkript uzantısı yüklüyse önce onu kaldır.

## Kullanım

- **Uygulamada:** *İndirmeler* sekmesinde bağlantıyı yapıştır → MultiTool doğrudan dosya mı
  yoksa video sayfası mı olduğunu anlar. Video sayfasında tür/biçim/kalite seçtikten sonra
  indirme başlar. *Transkriptler* sekmesinde dosya bırak veya bağlantı yapıştır.
- **Tarayıcıda:** videonun üstündeki MT düğmesinden **İndir** veya **Yazıya dönüştür**;
  sağ tık menüsünden **MultiTool ile indir**. Normal dosya indirmeleri otomatik olarak
  MultiTool'a geçer.
- Biten dosyalar **İndirilenler** klasörüne kaydedilir.

## Sorun giderme

- **Uygulama açılmıyor:** `bash setup.sh` komutunu terminalde çalıştırıp hatayı oku.
  Çalışan sunucuyu durdurmak için: `.venv/bin/python launch.py --stop`.
- **Paketler inmiyor:** internet bağlantını ya da `HTTPS_PROXY` ayarını kontrol et.
- **Uzantı "MultiTool çalışmıyor" diyor:** uygulamayı bir kez masaüstü simgesinden aç
  ya da `bash setup.sh` ile tarayıcı köprüsünü yeniden kur; sonra uzantıyı yenile.
- **İndirme tarayıcıda kaldı:** dosya ayarlardaki en küçük boyuttan küçükse, uzantısı
  atlananlar listesindeyse ya da Alt ile tıklandıysa bu beklenen davranıştır.
- **Bazı siteler hızlanmıyor:** sunucu parçalı indirmeyi (Range) desteklemiyorsa tek
  bağlantı kullanılır. DRM korumalı içerik indirilemez.
- **Simge eski görünüyor:** oturumu kapatıp aç ya da `bash install.sh` çalıştır.

## Veriler nerede?

| Ne | Konum (Arch Linux) |
| --- | --- |
| Ders geçmişi, ayarlar, indirme kayıtları | `~/.local/share/transkript` (varsa) veya `~/.local/share/multitool` |
| Konuşma tanıma modelleri | `~/.cache/transkript/models` (varsa) veya `~/.cache/multitool/models` |
| İndirilen dosyalar | İndirilenler klasörü (`xdg-user-dir DOWNLOAD`) |

Windows'ta veriler `%LOCALAPPDATA%\MultiTool` altındadır. Konumlar `MULTITOOL_DATA_DIR`
ve `MULTITOOL_DOWNLOAD_DIR` ile değiştirilebilir. Güncelleme ve temiz kurulum bu verileri
**silmez**.

## Testler

```bash
.venv/bin/python -m unittest discover -s tests -v
node --test browser-extension/tests/*.test.js
```

Sürüm paketleri: `python tools/build_release.py` · Mimari: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) ·
Sürüm geçmişi: [CHANGELOG.md](CHANGELOG.md)

MultiTool; [faster-whisper](https://github.com/SYSTRAN/faster-whisper),
[yt-dlp](https://github.com/yt-dlp/yt-dlp), FFmpeg, FastAPI ve httpx ile çalışır.
