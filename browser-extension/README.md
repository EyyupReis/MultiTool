# MultiTool tarayıcı uzantısı

Chrome, Brave, Edge ve diğer Chromium tabanlı tarayıcılar için (Manifest V3).

## Kurulum

1. Tarayıcıda `chrome://extensions` (Brave: `brave://extensions`) sayfasını açın.
2. **Geliştirici modu**nu açın.
3. **Paketlenmemiş öğe yükle** → bu `browser-extension` klasörünü seçin.

Hepsi bu. Şifre, anahtar ya da eşlemeye gerek yoktur; uzantı hemen çalışır.
MultiTool kapalıysa uzantı gerektiğinde onu kendisi başlatır (MultiTool kurulumu
yerel köprüyü kaydeder).

## Neler yapar?

- **İndirmeleri devralır:** Tarayıcıda başlayan indirmeler MultiTool'a aktarılır ve
  çok bağlantıyla daha hızlı iner. Bir sorun olursa indirme tarayıcıda devam eder.
  Alt tuşuyla tıklanan bağlantılar tarayıcıyla iner. Açılır pencereden kapatılabilir.
- **Adres yenileme (IDM gibi):** Süresi dolan bir bağlantı yüzünden yarıda kalan
  (başarısız/duraklatılmış) bir indirmenin dosyasını tarayıcıda yeniden indirmeye
  başlatırsanız uzantı bunu tanır (aynı dosya adı ya da aynı boyut + aynı site) ve
  yeni kayıt açmak yerine eski indirmenin adresini yeniler; indirme kaldığı yerden
  sürer. Dosya farklıysa normal yeni indirme açılır.
- **Yinelenenler:** Zaten inen bir dosya tekrar gönderilirse "Bu dosya zaten
  indiriliyor" bildirimi çıkar, ikinci kopya açılmaz.
- **Medya üzerinde MT düğmesi:** Videonun (YouTube'da oynatıcının) sağ üst
  köşesindeki **MT** ile *Yazıya dönüştür* (uygulamada en son seçtiğiniz model) ya
  da *İndir*; yanındaki **⤓** düğmesi doğrudan indirme panelini açar. Tam ekranda
  da görünür. Video için kaliteler videonun gerçekten sunduğu çözünürlüklerden
  gelir (8K'ya kadar: "2160p60 · 4K · ~1,2 GB" gibi) ve kapsayıcı (MP4/MKV/WebM)
  seçilebilir. Ses her zaman özgün en iyi kalitede iner; seçim gerekmez.
- **Sayfadaki tüm bağlantılar:** Sayfada sağ tık → "Sayfadaki tüm bağlantıları
  indir" (ya da açılır penceredeki düğme). Bağlantılar türe göre
  (Video, Ses, Belge, Arşiv, Program, Resim, Diğer) listelenir; arama, uzantı
  filtresi, "Yalnızca bu alan adı" ve grup bazında seçim vardır. "Hemen başlat" ya
  da "Kuyruğa ekle" ile toplu eklenir.
- **Sağ tık menüsü:** "MultiTool ile indir" ve "MultiTool ile yazıya dönüştür".
- **Açılır pencere:** bağlantı durumu, iki anahtar, kuyruk durumu ve
  "Kuyruğu başlat/durdur", bugünkü indirme miktarı, son 5 indirme (her birinde
  ilerleme penceresini açan "Pencere" düğmesi) ve "Tüm bağlantıları indir".

Çerezler yalnızca ilgili indirme için yerel MultiTool'a (127.0.0.1) gönderilir.

## Testler

```
node --test browser-extension/tests/*.test.js
```
