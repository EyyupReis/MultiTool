# MultiTool 3.0 — mimari ve sözleşme

Bu belge v3 yeniden yapılanmasının **tek doğruluk kaynağıdır**. Arka uç, arayüz ve
uzantı bu sözleşmeye uyar. Sürüm: `3.0.0` (pyproject, FastAPI, manifest, launcher).

## Hedefler

1. **Anahtarsız uzantı.** Uzantı "Paketlenmemiş öğe yükle" ile eklenir ve hemen çalışır.
   Eşleştirme anahtarı / token / şifre YOK. Güven, tarayıcının sahte yazılamayan
   `Origin` başlığına dayanır: `chrome-extension://lebhcafakliahpambbkdkdeocmjiehlk`
   (manifest `key` ile sabit kimlik). Web sayfaları API'yi çağıramaz.
2. **Son ayarlar hatırlanır.** Uygulamada seçilen transkripsiyon ayarları (model, dil,
   profil, terimler) sunucuda saklanır. Uzantıdan "Yazıya dönüştür" denince **bu
   ayarlar** kullanılır (ör. en son Detaylı/Medium seçiliyse Medium).
3. **IDM benzeri indirme yöneticisi.** Doğrudan dosyalar çok bağlantılı (Range ile
   bölünmüş) paralel indirilir; duraklat/devam/iptal, uygulama kapanıp açılsa da devam.
   Sayfa/akış bağlantıları yt-dlp ile istenen tür/biçim/kalitede indirilir.
   Uzantı tarayıcı indirmelerini yakalayıp MT'ye devreder.
4. Temiz, modüler mimari ve yeni arayüz/simge.

## Dizin yapısı

```
app/
  __init__.py          VERSION = "3.0.0"
  main.py              FastAPI uygulaması: lifespan, middleware, router'ları bağlar, static
  security.py          yerel erişim + Origin denetimi middleware
  paths.py             veri/model/İndirilenler konumları (mevcut verileri korur)
  identity.py          HOST_NAME, EXTENSION_ID, EXTENSION_ORIGIN
  settings.py          kalıcı kullanıcı ayarları (settings.json, atomik yazma, doğrulama)
  store.py             transkripsiyon işleri deposu + tek işçi kuyruğu (eski Store)
  engine.py            transkripsiyon işçisi (mevcut, korunur)
  media.py             yt-dlp katalog / biçim seçici / ses dışa aktarma (mevcut)
  sources.py, transfer.py, model_download.py  (mevcut)
  downloads/
    __init__.py
    manager.py         DownloadManager: kalıcı kayıtlar, eşzamanlı yürütücü, durum geçişleri
    segmented.py       çok bağlantılı HTTP Range motoru (httpx), dinamik parça bölme, devam
    media_task.py      yt-dlp ile sayfa/akış indirme görevi
    categories.py      uzantı → kategori (video, audio, document, archive, program, image, other)
  api/
    __init__.py
    system.py          /api/health, /api/settings, /api/app/*, /api/extension/*
    jobs.py            /api/jobs*, /api/transcribe
    downloads.py       /api/downloads*, /api/media/probe
static/                arayüz (ES modülleri, derleme yok)
  index.html, css/app.css, js/*.js, icon.svg
browser-extension/     MV3 uzantı
native_host.py         yalnızca sunucuyu başlatır; token döndürmez
launch.py              başlatıcı (pencere açma: /?view=... veya /?job=...)
```

## Güvenlik (app/security.py)

- `Host` yalnızca `127.0.0.1`, `localhost`, `testserver` olabilir; aksi 403.
- `Origin` yoksa (aynı sayfa GET, curl) veya `http://127.0.0.1:8765` /
  `http://localhost:8765` ise izin verilir.
- `Origin == chrome-extension://lebhcafakliahpambbkdkdeocmjiehlk` ise tüm `/api/*`
  uç noktalarına izin; CORS yanıtı bu origin'e özel (`Access-Control-Allow-Origin`,
  `Allow-Methods: GET, POST, PUT, PATCH, DELETE`, `Allow-Headers: Content-Type`,
  `Allow-Private-Network: true`, `Vary: Origin`), OPTIONS → 204.
- Diğer tüm origin'ler ve `Sec-Fetch-Site: cross-site` (uzantı hariç) → 403.
- Token yok: `/api/browser/key`, `browser-token` dosyası, `X-MultiTool-Token` kaldırılır.
  (Eski `browser-token` dosyası varsa dokunulmaz/yoksayılır.)
- CSP ve güvenlik başlıkları korunur.

## Ayarlar — `GET /api/settings`, `PUT /api/settings`

`PUT` kısmi günceller (derin birleştirme), doğrular, tamamını döndürür.

```json
{
  "transcribe": {"model": "small", "language": "tr", "transcription_profile": "lecture", "hotwords": ""},
  "download": {
    "connections": 8,            // 1..16, dosya başına bağlantı
    "max_concurrent": 3,         // 1..8, aynı anda çalışan indirme
    "media_kind": "video",       // audio|video  (sayfa/akış indirmede varsayılan)
    "audio_format": "auto",      // auto|opus|m4a|mp3|flac|wav|ogg
    "video_format": "mp4",       // auto|mp4|mkv|webm
    "video_height": 0,           // 0 = en iyi
    "speed_limit_kbps": 0,       // 0 = sınırsız (toplam)
    "sort_into_folders": false,  // true: İndirilenler/MultiTool/<Kategori>/
    "folder": ""                 // boş = sistem İndirilenler klasörü
  },
  "capture": {
    "enabled": true,             // tarayıcı indirmelerini MT devralsın
    "min_size_mb": 1,            // bilinen boyut bundan küçükse tarayıcıya bırak
    "skip_extensions": ["html", "htm", "php", "json", "xml", "txt"]
  },
  "ui": {"theme": "dark", "last_view": "downloads"}
}
```

Model etiketleri (UI ve uzantı aynı): `tiny` "Deneme", `turbo` "Hızlı", `small` "Dengeli",
`medium` "Detaylı", `large-v3` "En detaylı".

Uygulama, transkripsiyon seçeneklerinden biri değişince `PUT /api/settings
{"transcribe": {...}}` gönderir (debounce). Böylece "en son seçilen" sunucudadır.

## Transkripsiyon işleri

Mevcut uç noktalar korunur: `GET /api/jobs`, `GET/PATCH/DELETE /api/jobs/{id}`,
`POST /api/jobs/file`, `POST /api/jobs/url`, `/cancel`, `/retry`, `/media`, `/export`,
`/download`. `POST /api/jobs/url` ve `/api/jobs/file` içinde `options` alanları
verilmezse **settings.transcribe** değerleri kullanılır.

Yeni: `POST /api/transcribe` (uzantı için)
```json
{"url": "...", "page_url": "...", "title": "...", "open_app": true,
 "headers": {"cookie": "...", "user_agent": "...", "referer": "..."}}
```
→ settings.transcribe ile iş oluşturur, `{job, settings_used: {model, language, ...}}`
döner; `open_app` ise uygulama penceresini `/?job=<id>` ile açar/öne getirir.

İş nesnesinden `source_path`, `url`, `media_path`, `headers` gibi iç alanlar dışarı
verilmez (public_job).

## İndirme yöneticisi

### Kayıt nesnesi (API'nin döndürdüğü)
```json
{
  "id": "uuid", "url": "https://…", "page_url": "", "filename": "video.mp4",
  "kind": "file" | "media", "category": "video|audio|document|archive|program|image|other",
  "status": "queued|probing|downloading|paused|merging|completed|failed|cancelled",
  "total_bytes": 123 | null, "downloaded_bytes": 0, "speed_bps": 0, "eta_seconds": null,
  "connections": 8, "active_connections": 0, "resumable": true,
  "segments": [{"start": 0, "end": 1048575, "done": 524288}],   // IDM tarzı çubuk; en çok 32
  "media": {"kind": "video", "audio_format": "auto", "video_format": "mp4", "video_height": 1080, "format_id": ""} | null,
  "error": null, "message": "", "target_dir": "/home/u/Downloads", "saved_path": "/home/u/Downloads/video.mp4" | null,
  "created_at": "iso", "updated_at": "iso", "finished_at": "iso" | null,
  "source": "app" | "extension" | "capture"
}
```
Çerez/başlıklar ASLA döndürülmez; diskte 0600 izinli dosyada tutulur (devam için).

### Uç noktalar
- `GET /api/downloads` → liste (yeni → eski).
- `GET /api/downloads/{id}`
- `POST /api/downloads` (201)
  ```json
  {"url": "...", "page_url": "", "filename": "", "mode": "auto|file|media",
   "headers": {"cookie": "", "user_agent": "", "referer": ""},
   "connections": null,
   "media": {"kind": "video", "audio_format": "auto", "video_format": "mp4", "video_height": 0, "format_id": ""} | null,
   "source": "app|extension|capture", "open_app": false}
  ```
  `mode=auto`: URL uzantısı/HEAD `Content-Type` doğrudan dosyaysa (html değilse,
  ya da `Content-Disposition: attachment`) → `file`; değilse → `media` (yt-dlp).
  `media` alanı yoksa settings.download varsayılanları kullanılır.
- `POST /api/downloads/{id}/pause` · `/resume` · `/cancel` · `/retry`
- `DELETE /api/downloads/{id}?delete_file=false`
- `POST /api/downloads/{id}/open` (dosyayı aç) · `/reveal` (klasörü göster) — xdg-open / os.startfile.
- `POST /api/downloads/clear` → tamamlanmış/iptal kayıtları listeden kaldırır (dosyalar kalır).
- `POST /api/media/probe` `{"url","page_url","headers"}` → senkron (iş parçacığında,
  ≤45 sn) katalog:
  ```json
  {"title": "...", "duration": 123, "direct": false, "filename": null, "filesize": null,
   "video": [{"id","ext","height","width","fps","codec","filesize","has_audio"}],
   "audio": [{"id","ext","abr","codec","filesize","contains_video"}],
   "source_note": ""}
  ```
  Doğrudan dosyada `direct: true`, `filename`, `filesize`, boş listeler.

### Bölümlü motor (downloads/segmented.py)
- HEAD/GET `Range: bytes=0-0` ile boyut, `Accept-Ranges`, ETag/Last-Modified, dosya adı
  (Content-Disposition, RFC 5987) belirlenir. Range yoksa tek bağlantı.
- Dosya önceden ayrılır (`.mtpart`), N parçaya bölünür; her işçi kendi aralığını
  `pwrite`/seek ile yazar. Biten işçi en büyük kalan aralığı ikiye böler (dinamik bölme, IDM gibi).
- Durum `.mtstate` (JSON, 0600) dosyasına ~1 sn'de bir yazılır → kapanıp açılınca devam.
  ETag/boyut değiştiyse baştan başlanır.
- Ağ hatalarında üstel bekleme ile yeniden deneme (parça bazında). 4xx (408/429 hariç) kalıcı hata.
- Tamamlanınca dosya İndirilenler'e (çakışmada ` (1)` ekiyle) taşınır.
- Toplam hız sınırı (token bucket) isteğe bağlı.
- Ağ yolu `app/network.py` ile otomatik seçilir (sistem proxy'si → ortam → doğrudan → yerel VPN portları), değişince yeniden algılanır; `GET /api/network`, `POST /api/network/refresh`. Yerel adresler hep doğrudan.

### Medya görevi (downloads/media_task.py)
yt-dlp + mevcut `media.format_selector`/`downloader_options`; `concurrent_fragment_downloads`
= connections; aria2c varsa HTTP için kullanılabilir. Uzantıdan gelen çerez/UA/Referer
`http_headers` olarak geçirilir. İlerleme aynı kayıt alanlarına yazılır; `merging` evresi.

## Uygulama penceresi

- `POST /api/app/open` `{"job": "<id>"?, "view": "downloads|transcripts|new|settings"?}`
  → uygulama penceresini açar (launch.open_window). Uzantı ve native host kullanır.
- `GET /api/extension/info` → `{"version","folder","download_url"}`
- `GET /api/extension/download` → ZIP
- `POST /api/extension/open-browser` `{"browser": "brave-origin|brave|chrome|chromium|edge"?}`
  → ilgili tarayıcıda `…://extensions` sayfasını açar (yüklü olan ilk tarayıcı), klasör yolunu döndürür.
- `GET /api/events` (isteğe bağlı) yoksa arayüz 1 sn aralıkla `GET /api/downloads` yoklar.

## Uzantı

- İzinler: `storage, scripting, webRequest, downloads, cookies, contextMenus,
  notifications, nativeMessaging`; host: `http://*/*`, `https://*/*`.
- Token/eşleştirme UI'si yok. API çağrısı başarısızsa (bağlantı reddi) native host ile
  `{"command":"launch"}` gönderip sunucuyu başlatır, sonra tekrar dener.
- **İndirme yakalama:** `chrome.downloads.onCreated` → capture açık ve MT ayarlarına
  uygunsa indirmeyi `pause` eder, `chrome.cookies.getAll({url})` ile çerezleri,
  `navigator.userAgent`, referrer ile `POST /api/downloads {source:"capture"}` gönderir;
  başarılıysa tarayıcı indirmesini `cancel` + `erase` eder ve bildirim gösterir;
  başarısızsa `resume` eder (kullanıcı hiçbir indirmeyi kaybetmez). blob:/data:/file:
  ve 127.0.0.1 adresleri yakalanmaz. Kısayol: Alt tuşu ile tıklanan bağlantılar
  (ya da yakalama kapalıysa) tarayıcıya bırakılır.
- **Medya üstü MT düğmesi:** "Yazıya dönüştür (Detaylı)" — modeli settings'ten okuyup
  gösterir, `POST /api/transcribe`; "İndir" — `POST /api/media/probe` ile gerçek kalite
  listesi, tür (Video/Ses), biçim, kalite seçimi → `POST /api/downloads`.
- **Sağ tık menüsü:** "MultiTool ile indir" (bağlantı/video/ses), "MultiTool ile yazıya dönüştür".
- **Açılır pencere:** bağlantı durumu (MT çalışıyor / başlat), medya simgeleri anahtarı,
  indirme yakalama anahtarı, son 5 indirme ve ilerleme, "Uygulamayı aç".

## Veri

Mevcut veriler korunur: `~/.local/share/transkript` (varsa) veya `…/multitool`, modeller
`~/.cache/transkript/models` (varsa). Yeni: `<data>/settings.json`, `<data>/downloads/<id>/`.

## Tarayıcıya otomatik ekleme

`app/browser_integration.py`: tarayıcının kullanıcı düzeyindeki masaüstü girdisine ve
`~/.local/bin` sarmalayıcısına `--load-extension=<klasör>` ekler (root gerekmez, izin
sorusu yok). `GET /api/extension/status`, `POST /api/extension/install {restart}`.

---

# v3.1 — IDM düzeyi özellikler (sözleşme)

Sürüm `3.1.0`. Aşağıdakiler v3.0 sözleşmesine EKLENİR; mevcut alanlar/uç noktalar korunur.

## 1. Kalite seçimi (8K'ya kadar) ve sade ses
- `POST /api/media/probe` video girdileri (mevcut): `height, width, fps, codec, ext, filesize`.
  İstemciler kaliteleri **yüksekliğe göre tekilleştirip** büyükten küçüğe listeler; fps ≥ 50 ise
  `1080p60` gibi gösterir. Etiketler (UI ve uzantı aynı):
  `4320 → "4320p · 8K"`, `2160 → "2160p · 4K"`, `1440 → "1440p · 2K"`, `1080 → "1080p · Full HD"`,
  `720 → "720p · HD"`, diğerleri `"480p"` vb. İlk seçenek `"En iyi (<en yüksek etiket>)"` → `video_height: 0`.
  Boyut biliniyorsa `~1,2 GB` eklenir (o yüksekliğin en büyük video + en iyi ses tahmini).
- Seçilen kalite `media.video_height` ile gönderilir (≤ 8640). Format (mp4/mkv/webm/auto) seçimi kalır.
- **Ses:** tür/kalite/biçim seçimi YOK. Tek seçenek "En iyi ses" → `media: {kind:"audio", audio_format:"auto", format_id:""}`
  (özgün en iyi akış, yeniden kodlama yok).

## 2. Kayıt alanları (eklenenler)
```json
{
  "segments": [{"start":0,"end":1048575,"done":524288,"active":true,"speed_bps":123456}],
  "speed_limit_kbps": 0,
  "in_queue": false,
  "queue_position": 3,
  "route_label": "Sistem proxy'si (127.0.0.1:7897)",
  "started_at": "iso"|null, "elapsed_seconds": 12.5, "average_speed_bps": 1234567,
  "fragments": {"done": 12, "total": 340} | null,
  "checksum": {"algo":"sha256","status":"running|done|error","value":"hex"|null} | null,
  "scan": {"status":"running|clean|infected|error","detail":""} | null
}
```
Medya (yt-dlp) indirmelerinde `segments` boş olabilir; `fragments` doldurulur.

## 3. Yeni / değişen uç noktalar
- `POST /api/downloads` ek alanlar: `start` (bool, varsayılan true; false → `status:"paused"`, `in_queue:true`,
  mesaj "Kuyrukta bekliyor"), `auth: {"username","password"}` (asla döndürülmez), `speed_limit_kbps`.
  **Yinelenen:** aynı URL için `queued|probing|downloading|paused|merging` kayıt varsa yenisi oluşturulmaz;
  200 ile mevcut kayıt + `"duplicate": true` döner. Yeni kayıtta 201.
- `POST /api/downloads/bulk` `{"items":[{"url","filename"?,"page_url"?,"headers"?}], "start":true, "mode":"auto", "source":"app|extension"}`
  → `{"created":[kayıt...], "duplicates": n}` (≤ 500 öğe).
- `POST /api/downloads/batch-preview` `{"pattern":"https://x/img[001-120].jpg"}` → `{"urls":[...], "count":n}`.
  Desen: `[1-20]`, `[01-20]` (sıfır dolgulu), `[a-z]`, birden çok küme; en çok 1000 URL; aksi 422.
- `POST /api/downloads/{id}/refresh` `{"url","headers"?}` → süresi dolan bağlantıyı yeniler: yeni adresin
  boyutu `total_bytes` ile aynı olmalı (biliniyorsa), sonra kaldığı yerden devam. Uyuşmazsa 409.
- `POST /api/downloads/{id}/limit` `{"speed_limit_kbps": 0..10000000}` (indirme başına, anında etkili).
- `POST /api/downloads/{id}/move` `{"to":"up|down|top|bottom"}` (kuyruk sırası).
- `POST /api/downloads/{id}/checksum` `{"algo":"md5|sha1|sha256"}` → 202, kayıt `checksum` alanında ilerler.
- `POST /api/downloads/{id}/window` → bu indirmenin mini penceresini açar/öne getirir.
- `POST /api/downloads/start-queue` / `stop-queue` → `in_queue` kayıtları başlatır / durdurur.

## 4. Mini indirme penceresi (IDM ilerleme penceresi, daha ayrıntılı)
- Sayfa: `GET /mini?id=<id>` → `static/mini.html` (+ `static/js/mini/*.js`, `static/css/mini.css`).
- Sunucu, yeni bir indirme oluşturulduğunda (kaynak app/extension/capture; bulk ve `start:false` hariç)
  `settings.ui.show_progress_window` true ise pencereyi açar: aynı MT profilinde `--app=http://127.0.0.1:8765/mini?id=<id>`,
  `--window-size=560,460`. Pencere kapatılabilir; indirme sürer.
- Pencere 500 ms'de bir `GET /api/downloads/{id}` ve 10 sn'de bir `GET /api/network` yoklar; hız grafiğini
  kendisi tutar. Tamamlanınca "İndirme tamamlandı" görünümü (Aç / Klasörü aç / Sağlama / Kapat);
  `settings.ui.close_window_on_complete` true ise 4 sn sonra kendini kapatır (`window.close()`).

## 5. Zamanlayıcı ve "bitince" eylemi
- `settings.scheduler`: `{"enabled":false,"start_time":"","stop_time":"","days":[0,1,2,3,4,5,6],"after_done":"none|notify|sleep|shutdown"}`
  (`HH:MM`, gün 0 = Pazartesi). Başlama saatinde `start-queue`, bitiş saatinde `stop-queue`.
- `GET /api/scheduler` → `{"queue_running":bool,"next_start":"iso"|null,"next_stop":"iso"|null,
  "pending_action":{"action":"sleep|shutdown","deadline":"iso"}|null}`.
- Bütün etkin indirmeler bitince `after_done` uygulanır: `notify` → masaüstü bildirimi; `sleep`/`shutdown` →
  60 sn geri sayım (`pending_action`), `POST /api/scheduler/cancel-action` iptal eder; süre dolunca
  `systemctl suspend|poweroff` (Windows: `shutdown /h` / `shutdown /s /t 0`).
- Bu eylem yalnızca kullanıcı ayarladıysa çalışır; varsayılan `none`.

## 6. Diğer ayarlar (eklenenler)
```json
"ui": {"show_progress_window": true, "close_window_on_complete": false},
"download": {"notify_on_complete": true, "scan_with_clamav": false}
```
`scan_with_clamav` yalnızca `clamscan` kuruluysa etkilidir (`/api/health` → `"clamav": bool`).
Tamamlanınca `notify_on_complete` → `notify-send` (Linux) bildirimi.

## 7. Uzantı (eklenenler)
- Sağ tık / açılır pencere: **"Sayfadaki tüm bağlantıları indir"** → uzantı sayfası `grabber.html`:
  bağlantılar türe göre (Video, Ses, Belge, Arşiv, Program, Resim, Diğer) gruplanır, filtrelenir,
  seçilenler `POST /api/downloads/bulk` ile eklenir ("Hemen başlat" / "Kuyruğa ekle").
- **Adres yenileme:** yakalanan bir indirmenin dosya adı (veya bilinen boyutu), durumu `failed|paused` olan
  bir kaydınkiyle eşleşirse yeni kayıt yerine `POST /api/downloads/{id}/refresh` gönderilir.
- `duplicate: true` yanıtında bildirim: "Bu dosya zaten indiriliyor".

## 8. IDM'in diğer özellikleri (eklenenler)
- **Pano izleme:** `settings.download.monitor_clipboard` (varsayılan true). Sunucu ~1,5 sn'de bir panoyu okur
  (Wayland `wl-paste -n`, X11 `xclip -o -selection clipboard`/`xsel -bo`, Windows `ctypes` ile); yeni bir
  http(s) URL'si **bilinen indirilebilir uzantıyla** bitiyorsa (video/ses/arşiv/program/belge/iso…) veya
  desteklenen bir video sayfasıysa (youtube.com/watch, youtu.be, vimeo…), mini pencereyi
  `/mini?add=<url-encoded>` ile **ekleme modunda** açar (IDM'in "bağlantı yakalandı" penceresi:
  dosya adı, boyut/kalite seçenekleri, klasör, "Şimdi indir" / "Kuyruğa ekle" / "Vazgeç").
  Aynı URL bir kez gösterilir; araçlar yoksa sessizce devre dışı. `GET /api/health` → `"clipboard": bool`.
- **Liste dışa/içe aktarma:** `GET /api/downloads/export` → JSON (`[{url,filename,page_url}]`, başlık/çerez YOK);
  `POST /api/downloads/import` `{"items":[...] , "start":false}` → bulk ile aynı yanıt.
- **İstatistik:** `GET /api/stats` → `{"today_bytes","week_bytes","total_bytes","completed_count","average_speed_bps"}`
  (tamamlanan kayıtlardan; kalıcı).
- **Sürükle-bırak:** ana pencereye URL/bağlantı bırakılırsa ekleme penceresi açılır (yalnızca UI).
- **Dosya adı değiştir:** `PATCH /api/downloads/{id}` `{"filename"}` (tamamlanmadan önce; tamamlandıysa diskte de yeniden adlandırır, çakışmayı önler).


# v3.2 — hızlı medya, klasör seçimi, liste/kanal (sözleşme)

- **Kayıt alanları (eklenen):** `awaiting_folder` (bool), `extra_files` ([{path,name,size}]),
  `group` ({id,title,index,total} | null), `transcript_job` (Whisper iş kimliği | null).
  `media` ek alanlar: `subtitles`, `also_audio`, `whisper_fallback`; `kind` artık `video|audio|transcript`.
- **Ayarlar (download):** `ask_folder` (true), `last_folder` (''), `save_transcript` (false),
  `save_audio_too` (false), `whisper_fallback` (true).
- `POST /api/downloads` ek: `target_dir`, `ask_folder`. Kaynak `extension|capture` ve `ask_folder` açıksa kayıt
  `paused` + `awaiting_folder:true` oluşturulur, mini pencere açılır; hiçbir bayt indirilmez.
- `POST /api/downloads/{id}/folder` `{target_dir, start}` → klasörü ayarlar ve başlatır (`last_folder` kaydedilir).
- `POST /api/system/pick-folder` `{initial,title}` → `{path|null, available}` (kdialog/zenity/yad, PowerShell, osascript).
- `POST /api/media/probe` ek alanlar: `is_list`, `list_kind`, `list_url`, `playlist_url`, `has_captions`,
  `captions`, `thumbnail`, `uploader`. Bilinen sitelerde HEAD atlanır; bilgi 25 dk önbellekte (`ytinfo`).
- `POST /api/media/list` `{url, tab: videos|shorts, limit}` → `{kind,title,uploader,url,count,entries}`;
  kanallar UULF/UUSH yükleme listesinden okunur.
- `POST /api/downloads/collection` → listedeki her öğe için kayıt (alt klasör, `NNN - ` öneki, `group`).
- **Hızlı yol** (`downloads/fast_media.py`): önbellekteki bilgiden çevrimdışı biçim seçimi, `available_at`
  beklemesi, akışlar paralel `SegmentedDownloader` (`max_request` 10 MB, `state_key` = video:biçim:boyut),
  ffmpeg `-c copy`; HLS/DRM/çerezli biçimlerde yt-dlp alt sürecine düşer.
- `/static` dosyaları `Cache-Control: no-cache` ile sunulur.

# v3.3 — sözleşme eki

- `POST /api/downloads/bulk|import` ek: `target_dir`, `ask_folder` (null = ayar). Klasör bilinmiyorsa kayıtlar
  `awaiting_folder` olur; biri için `POST /{id}/folder` hepsine uygulanır. `start:false` olanlar kuyrukta kalır.
- `POST /api/downloads/{id}/resume` klasör bekleyen kayıtta 409 döner.
- `POST /api/downloads/groups/{group_id}/{pause|resume|cancel}` → `{changed,total}`.
- `POST /api/media/list` `tab`: `all|videos|shorts|playlists` (canlı yayınlar 3.5'te kaldırıldı).
- Biçim: `media.format_sort()` (`res:N`, kısa kenar); seçicide yükseklik süzgeci yoktur.

# v3.5 — sözleşme eki

- `POST /api/collections/preview {url,tab,limit}` → iş; `ready` olunca `count, estimate, have, free_bytes`. `limit` 0 = hepsi, N = en yeni N.
- `GET /api/collections/{id}` ek: `groups, skipped, progress` (grupların birleşik özeti).
- `GET /api/downloads/groups`, `GET …/groups/{id}`, `POST …/groups/{id}/{pause|resume|cancel|retry|window|reveal}`,
  `POST /api/downloads/retry-failed`, `GET /api/youtube`, `POST /api/youtube/retry`.
- `POST /api/media/list` ek: `rates`, `free_bytes`. `POST /api/downloads/collection` ek: öğe `duration, short`; `skip_downloaded`; yanıt `skipped, group_id`.
- Kayıt ek alanı `waiting_for` (`'bot'` | `''`). Pencere: `/mini?group=`, `/mini?collection=`.
- Modüller: `downloads/estimate.py` (boyut), `downloads/archive.py` (inenler), `downloads/enrich.py` (etiket, kapak, SponsorBlock),
  `app/memory.py` (bellek koruması); bot doğrulaması beklemesi `ytinfo.py` + `manager._bot_blocked`.

# v3.6 — sözleşme eki

- `downloads/pace.py` (`<veri>/pace.json`), ayar `download.youtube_auto_pace`; `GET /api/youtube` ek: `pace`. `POST /api/youtube/verify`.
- `POST /api/collections` ek: `confirm` → durum `confirm`; `POST /api/collections/{id}/confirm|cancel`.
- `POST /api/downloads/bulk-action {ids, action, delete_file}`. `pause` kaydı "sonra indir" kuyruğundan çıkarır.
- `app/window.py`: sistem Python'undaki PySide6 ile tek süreçli pencere; yoksa `--class=multitool` tarayıcı penceresi
  (`MULTITOOL_BROWSER_WINDOW=1` zorlar). Masaüstü dosyası adı `multitool`.

# v3.6.1 — sözleşme eki

- `POST /api/collections[/preview]` Mix kabul eder (`watch?v=…&list=RD…`, `ytinfo.mix_of`, en çok `MIX_LIMIT` = 200).
- content.js: yer türü `watch` (pencereye göre), kapak düğmesi `cover` (yer türü `preview`).
