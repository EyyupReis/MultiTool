# MultiTool — ilerleme kaydı (26 Kasım 2026, 22:40)

Yeni sohbette buradan devam edilir. Bağlayıcı sözleşme: `docs/ARCHITECTURE.md`
(v3.0 + sonundaki **v3.1** bölümleri 1–8). Doğrulama: `VERIFICATION.md`.

## Kullanıcının istekleri (özet)
- Uzantı anahtar/şifre istemeden çalışsın; Brave'e otomatik eklensin, olmazsa klasör yolu + adımlar yazsın.
- Uzantıdan "Transkripte gönder" → uygulamada **en son seçilen** model/ayar kullanılsın.
- IDM gibi: tarayıcı indirmelerini devralsın, bölerek hızlı indirsin, her videoyu istenen tür/biçim/kalitede indirsin.
- VPN / normal Wi-Fi / her internet türünde ayarsız çalışsın.
- **v3.1 (devam ediyor):** video kalitesi gerçek seçeneklerle 8K'ya kadar; ses için seçim yok (en iyi);
  indirme başlayınca IDM benzeri ama daha ayrıntılı **mini ilerleme penceresi**; IDM'in **bütün**
  özellikleri (zamanlayıcı, kuyruk, toplu indirme, pano izleme, adres yenileme, sağlama, virüs tarama,
  bitince kapat/uyku, dışa/içe aktarma, istatistik, sürükle-bırak…), "parayla satılandan çok daha iyi".
- Çalışma şekli: kullanıcı **alt ajan kullanılmasını** istiyor, ana oturum "patron" (iş böler, birleştirir, doğrular).

## Ortam bilgileri (önemli)
- Proje: `~/Desktop/MultiTool` (git deposu değil). Yedek (v2): scratchpad `MultiTool-before-v3.tar.gz` (geçici).
- Sunucu `127.0.0.1:8765`, veri `~/.local/share/transkript`, modeller `~/.cache/transkript/models` (small/medium/large-v3).
- Brave Origin (`/opt/brave-origin-bin`); uzantı elle "paketlenmemiş" yüklü ve kalıcı (id `lebhcafakliahpambbkdkdeocmjiehlk`).
- Ağ: doğrudan internet yok. Clash Verge sistem proxy'si `127.0.0.1:7897` (KDE kioslaverc + PAC).
  `app/network.py` yolu kendisi buluyor. Sunucuyu proxy ortam değişkenleri **olmadan** başlat:
  `env -u HTTP_PROXY -u HTTPS_PROXY -u http_proxy -u https_proxy -u NO_PROXY -u no_proxy .venv/bin/python launch.py --no-browser`
- Çalışan sunucu hâlâ **v3.0 kodunu** bellekte çalıştırıyor (v3.1 yarım; yeniden başlatılmadı).

## Tamamlananlar
### v3.0 (kuruldu, çalışıyor)
- Modüler arka uç (`app/api/*`, `app/downloads/*`, `security.py`, `settings.py`, `store.py`), token kaldırıldı (Origin güveni).
- Ayarlar sunucuda; uzantı transkripti son seçilen modelle gönderiyor (doğrulandı: medium).
- Bölümlü çok bağlantılı indirme (8 bağlantı ≈ 8× hız, bayt bayt doğru), duraklat/devam, yeniden başlatmada devam.
- Yeni arayüz (İndirmeler/Transkriptler/Yeni/Ayarlar), yeni simge, yeni uzantı (yakalama, sağ tık, medya üstü MT düğmesi, popup).
- Eski 2.0 paketleri masaüstünden silindi, `setup.sh` ile yeniden kuruldu.
### 26 Kasım düzeltmeleri (canlı)
- `app/network.py`: otomatik ağ yolu (sistem proxy'si → env → doğrudan → yerel VPN portları), ağ değişince yeniden algılama.
- YouTube: probe `format:best` hatası giderildi; yt-dlp 2026.11.23 + yt-dlp-ejs; aria2 YouTube'da kullanılmıyor;
  storyboard (27p/45p/90p) ayıklandı; MP4'te aynı çözünürlükte H.264/AAC tercihi. Gerçek 480p indirme tamamlandı.
- Bölümlü motor: ağ kopmalarında pes etmiyor (10 dk ilerleme yoksa durur), süresi dolan link mesajı, `target_dir`, `download.folder` ayarı.
- `launch.py`: TIME_WAIT yüzünden "port kullanımda" hatası (SO_REUSEADDR) giderildi.
- Brave otomatik ekleme: `app/browser_integration.py` + `GET /api/extension/status`, `POST /api/extension/install`,
  Ayarlar'da tek tık düğme + "Otomatik olmazsa elle kur" + açılış şeridi. (Gerçek sistemde `configure` çalıştırılmadı;
  uzantı zaten elle yüklü.)
- Arayüz: satırda "Kaydedilecek yer", Ayarlar'da indirme klasörü, kenar çubuğunda internet durumu.
- Kullanıcı MediaFire 4,6 GB kaydını ve eski başarısız kayıtları arayüzden sildi (log'da DELETE).

## v3.1 — YARIM (4 alt ajan kullanım limitine takıldı, ~19:20'de sıfırlandı)
Sözleşme: `docs/ARCHITECTURE.md` sonu, bölüm 1–8. Ajanların son adımları:

| Ekip | Dosyalar | Son durum |
|---|---|---|
| Arka uç | `app/api/{downloads,scheduler,system}.py`, `app/clipboard.py`, `app/scheduler.py`, `app/downloads/{batch,stats,manager,media_task,segmented}.py`, `app/settings.py`, `app/desktop.py`, `app/main.py`, `app/__init__.py`, `launch.py`, `pyproject.toml`, `uv.lock`, `tests/*` | "manager düzenlemeleri adım adım" aşamasında kaldı |
| Mini pencere | `static/mini.html`, `static/css/mini.css`, `static/js/mini/{main,progress,add,graph,segbar,logic,shared}.js` | Kod yazıldı; ekran görüntüsü betiği aşamasında kaldı; `tests/test_mini.cjs` henüz yok |
| Ana arayüz | `static/index.html`, `static/js/views/{downloads,downloads-actions,downloads-tools,settings}.js`, `static/js/components/{batch-dialog,checksum-dialog,scheduler-dialog,power-banner,download-dialog,dialogs}.js`, `static/js/logic/{batch,scheduler,downloads,settings}.js`, `static/js/scheduler.js` | "Ayarlar görünümü güncellemeleri" aşamasında kaldı |
| Uzantı | `browser-extension/{content,core,capture,menus,background,api,popup*,grab.js,grabber.*,manifest.json}`, testler | "background test eklemeleri" aşamasında kaldı |

### Şu anki test durumu (yarım ağaçta)
- Python: 175 test, **5 başarısız** (manager/ayar varsayılanları ile ilgili — arka uç işi bitmediği için):
  `test_api.SettingsTests.test_defaults_match_contract`, `test_downloads.DownloadAPITests.test_media_request_uses_settings_defaults`,
  `test_downloads.ManagerTests.{test_auto_mode_routes_pages_to_media_task, test_file_download_completes_with_collision_safe_name, test_max_concurrent_is_respected}`
- Arayüz (`node tests/test_ui_transfer.cjs`): 15 geçti, **2 başarısız**.
- Uzantı (`node --test browser-extension/tests/*.test.js`): 88 geçti, 0 başarısız.

## Sonraki adımlar
1. Dört ajanı kaldıkları yerden sürdür (yeni sohbette aynı görev tanımlarıyla, bu dosya + sözleşme verilerek;
   her biri yalnız kendi dosyalarında çalışsın).
2. Hepsi bitince: tüm testler (`.venv/bin/python -m unittest discover -s tests`, `node tests/test_ui_transfer.cjs`,
   `node tests/test_mini.cjs`, `node --test browser-extension/tests/*.test.js`) yeşil olmalı.
3. Uçtan uca deneme: geçici veri dizini + 8799 portunda gerçek YouTube (8K/4K listesi), mini pencere, kuyruk, toplu ekleme,
   zamanlayıcı (kapat/uyku **gerçekten çalıştırılmadan**), pano izleme.
4. Gerçek sunucuyu proxy env'siz yeniden başlat (yukarıdaki komut), Brave'de uzantıyı ↻ yenile, `VERIFICATION.md` ve
   `CHANGELOG.md`'ye 3.1.0 girdisi ekle.

## v3.2 — 30 Kasım–1 Aralık 2026 (tamamlandı, canlı sunucu 3.2.0)
- Hızlı YouTube/medya yolu `app/downloads/fast_media.py`: görüntü + ses aynı anda, çok bağlantı (10 MB istekler), ffmpeg -c copy. Gerçek 8K (AV1 7680×4320, 1,7 GB) indirildi; hat sınırına (~9–10 MB/sn) dayandı, tek bağlantı 5 MB/sn.
- `ytinfo.py`: bilgi önbelleği (inceleme sonrası indirme anında başlar), bilinen sitelerde HEAD atlanır; inceleme 4 sn → ikinci kez 0 sn. Liste/kanal (`POST /api/media/list`): 182'lik liste 2,9 sn; kanal UULF/UUSH/UULV ile hızlandırıldı (gerçekte yeniden ölçülmedi).
- `captions.py`: altyazıdan .srt + .txt; yoksa Whisper'a gönderme (`transcriber`).
- Klasör: `awaiting_folder`, `POST /api/downloads/{id}/folder`, `POST /api/system/pick-folder` (kdialog/zenity/Windows/macOS), ayar `ask_folder`. Uzantı `onDeterminingFilename` ile tarayıcının "Farklı kaydet"ini bekletir.
- `POST /api/downloads/collection`: liste/kanal → video/ses/transkript, alt klasör + sıra no.
- Arayüz: indirme penceresi (Transkript türü, ek çıktılar, klasör satırı, ön-inceleme), `list-dialog.js`, ayarlar, satır rozetleri, mini "Nereye kaydedilsin?" ekranı.
- Testler: Python 191, arayüz 26, uzantı 97 — geçti.
### Kalanlar
1. Gerçek sunucuyu proxy env'siz yeniden başlat, Brave'de uzantıyı ↻ yenile.
2. Arayüzü gerçek tarayıcıda gözle kontrol et (yeni pencere/liste düzeni), mini klasör ekranını ve kdialog'u elle dene.
3. Kanal listelemeyi (UULF) gerçek kanalda yeniden ölç; CHANGELOG/VERIFICATION'a 3.2.0 yaz; ARCHITECTURE'a v3.2 bölümü.

### 1 Aralık ek doğrulamalar
- Hız karşılaştırması, kanal listesinin aşamalı yüklenmesi (3,3 sn'de görünür), kdialog ve uzantının gerçek
  tarayıcıda "Farklı kaydet"i bekletmesi doğrulandı (ayrıntı VERIFICATION.md). Klasör beklerken dosyanın gerçek
  adı/boyutu başlıklarla okunur.
- Kullanıcının yapması gereken tek şey: Brave → Uzantılar → MultiTool ↻ (yeni uzantı kodu için).
- Windows betikleri/klasör seçici hâlâ denenmedi.

## v3.3 — 2 Aralık 2026
- Ayrıntı: CHANGELOG 3.3.0 ve VERIFICATION 3.3.0. Yedek: `~/.local/share/multitool-yedek/` ve gizli GitHub deposu.
- 3.3.1: MT düğmesi, kanal oynatma listeleri, mini pencerede liste. Kalan: 429 kalkınca gerçek altyazı gömme denemesi; Windows.

## v3.4 — kanal/liste simgesi (`browser-extension/lists.js`), `app/api/collections.py`, isteğe bağlı GPU (`engine.speech_device`).
- Kalan: NVIDIA kitaplıkları (kullanıcı kuracak), gerçek YouTube'da simge yerleşimi, altyazı gömmenin canlı denemesi, Windows.

## v3.5 — 2 Aralık 2026 (ayrıntı: CHANGELOG / VERIFICATION 3.5.0)
- Kalan: gerçek YouTube'da toplu indirme ve boyut tahmini denemesi (bot doğrulaması kalkınca), Windows.

## v3.6 — 3 Aralık 2026 (ayrıntı: CHANGELOG / VERIFICATION 3.6.0)
