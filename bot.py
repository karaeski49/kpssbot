#!/usr/bin/env python3
"""KPSS / memur alımı haber kanalı botu.

Sadece Python standart kütüphanesini kullanır, kurulum gerekmez.
Aynı haberin farklı sitelerden gelen kopyalarını tek haber sayar.

Kullanım:
    export BOT_TOKEN="BotFather'dan aldığın token"
    export KANAL="@kanal_kullanici_adin"     # ya da -100... ile başlayan kanal id
    python3 bot.py            # sürekli çalışır, 15 dakikada bir kontrol eder
    python3 bot.py --once     # bir kez kontrol edip çıkar (cron için)
"""

import email.utils
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

KLASOR = Path(__file__).resolve().parent


def ayar_oku():
    """ayarlar.txt dosyasından BOT_TOKEN=... ve KANAL=... satırlarını okur."""
    sonuc = {}
    dosya = KLASOR / "ayarlar.txt"
    if dosya.exists():
        for satir in dosya.read_text(encoding="utf-8-sig").splitlines():
            satir = satir.strip()
            if not satir or satir.startswith("#") or "=" not in satir:
                continue
            anahtar, deger = satir.split("=", 1)
            sonuc[anahtar.strip()] = deger.strip().strip('"').strip("'")
    return sonuc


_AYAR = ayar_oku()
BOT_TOKEN = (os.environ.get("BOT_TOKEN") or _AYAR.get("BOT_TOKEN", "")).strip()
KANAL = (os.environ.get("KANAL") or _AYAR.get("KANAL", "")).strip()
KONTROL_ARALIGI = 15 * 60  # saniye
SEEN_FILE = Path(__file__).resolve().with_name("seen.json")
SON_LINK_SAYISI = 3000
SON_BASLIK_SAYISI = 800

SURUM = 2  # durum dosyası biçimi; değişirse bot ilk çalıştırma gibi davranır (kanalı doldurmaz)
MAX_GONDERIM = 10  # tek çalışmada en fazla bu kadar mesaj (kanal bir anda dolmasın)

# Alım/ilan ile ilgili sayılan kelimeler (resmî kaynaklarda alakasız duyuruları ayıklar).
ALIM_KELIMELERI = [
    "alım", "alacak", "alınacak", "ilan", "başvuru", "personel", "işçi", "memur", "kadro",
    "sınav", "atama", "kura", "sözleşmeli", "zabıta", "tercih", "kılavuz", "istihdam",
]

# Haberi sadece bu siteler yayımlarsa kanala gider. (.gov.tr ve .bel.tr uzantılı resmî
# siteler her zaman serbest.) Site eklemek/çıkarmak için bu listeyi düzenle.
IZINLI_SITELER = [
    "aa.com.tr", "trthaber.com", "memurlar.net", "cnnturk.com", "ntv.com.tr",
    "haberturk.com", "hurriyet.com.tr", "milliyet.com.tr", "sabah.com.tr", "yenisafak.com",
]
HER_ZAMAN_IZINLI_UZANTILAR = (".gov.tr", ".bel.tr", ".edu.tr")

# Başlıkta bunlardan biri geçerse haber atlanır (tıklama tuzağı, alakasız içerik).
YASAKLI_KELIMELER = [
    "?", "sorgulama", "burs ", "deneme sınav", "soru çöz", "çıkmış soru", "puan hesapla",
    "kaç net", "ders programı", "kaç puan", "magazin", "horoskop", "döviz", "altın fiyat",
    "maaş zammı", "zam oranı", "emekli", "bayram", "hava durumu", "ücretsiz kurs",
]

# Takip edilen kaynaklar. Sıra önemlidir: aynı haber birden fazla kaynakta varsa
# önce yazılan (resmî) kaynak tercih edilir. "sorgular" Google Haberler RSS aramasıdır.
# "filtre": başlıkta bu kelimelerden biri geçmeli (None = hepsini al).
KAYNAKLAR = [
    {
        "ad": "ÖSYM", "resmi_alan": ["osym.gov.tr"], "emoji": "🎓", "etiket": "ÖSYM DUYURUSU", "hashtag": "#ÖSYM #KPSS",
        "sorgular": ["site:osym.gov.tr when:7d", "ÖSYM duyuru KPSS when:3d"],
        "filtre": None,
    },
    {
        "ad": "Kariyer Kapısı", "resmi_alan": ["kariyerkapisi.gov.tr"], "emoji": "🏛", "etiket": "KARİYER KAPISI İLANI",
        "hashtag": "#KariyerKapısı #KamuPersoneli",
        "sorgular": ["site:kariyerkapisi.gov.tr when:7d", "Kariyer Kapısı personel alımı ilanı when:3d"],
        "filtre": ALIM_KELIMELERI,
    },
    {
        "ad": "İŞKUR", "resmi_alan": ["iskur.gov.tr"], "emoji": "💼", "etiket": "İŞKUR İLANI", "hashtag": "#İŞKUR #İşçiAlımı",
        "sorgular": ["site:iskur.gov.tr when:7d", "İŞKUR kamu personel alımı ilanı when:3d"],
        "filtre": ALIM_KELIMELERI,
    },
    {
        "ad": "Resmi Gazete", "resmi_alan": ["resmigazete.gov.tr"], "emoji": "📜", "etiket": "RESMÎ GAZETE", "hashtag": "#ResmiGazete",
        "sorgular": ["site:resmigazete.gov.tr when:7d", "Resmi Gazete kamu personel alımı ilanı when:3d"],
        "filtre": ALIM_KELIMELERI,
    },
    {
        "ad": "Kamu İlan", "resmi_alan": ["ilan.gov.tr"], "emoji": "📋", "etiket": "KAMU İLANI", "hashtag": "#Kamuİlanı",
        "sorgular": ["site:ilan.gov.tr personel when:7d", "kamu kurumu personel alım ilanı when:3d"],
        "filtre": ALIM_KELIMELERI,
    },
    {
        "ad": "Yerel Yönetim", "emoji": "🏙", "etiket": "YEREL YÖNETİM İLANI", "hashtag": "#Belediye #YerelYönetim",
        "sorgular": [
            "belediye personel alımı when:3d",
            "büyükşehir belediyesi işçi alımı when:3d",
            "valilik il özel idaresi personel alımı when:3d",
            "belediye memur alımı KPSS when:3d",
        ],
        "filtre": ALIM_KELIMELERI,
    },
    {
        "ad": "Haber", "emoji": "📰", "etiket": "GÜNCEL HABER", "hashtag": "#KPSS #MemurAlımı",
        "sorgular": [
            "KPSS memur alımı", "KPSS personel alımı kamu", "Kariyer Kapısı sürekli işçi memur alımı",
            "ÖSYM KPSS duyuru", "KPSS tercih kılavuzu",
        ],
        "filtre": ["alım", "alacak", "alınacak", "kılavuz", "başvuru", "ilan", "duyuru", "atama", "tercih"],
    },
]

# Yerel yönetimde sadece gerçek personel alımı haberleri (hepsi aranır, birinden biri yetmez).
YEREL_ZORUNLU_0 = ["belediye", "büyükşehir", "valilik", "il özel idare", "kaymakamlık", "bld"]
YEREL_ZORUNLU_1 = ["alım", "alacak", "alınacak", "alınıyor"]
YEREL_ZORUNLU_2 = ["personel", "işçi", "memur", "zabıta", "kadro", "sözleşmeli", "itfaiye"]

# Başlıkta alım/ilan geçiyorsa mesaja resmî başvuru portalının linkini ekler.
ILAN_KELIMELERI = ["alım", "alacak", "alınacak", "ilan", "başvuru", "kılavuz", "tercih"]
PORTALLAR = [
    # (başlıkta aranacak kelimeler, portal adı, link)
    (["işçi"], "İŞKUR", "https://www.iskur.gov.tr"),
    (["kpss", "tercih"], "ÖSYM AİS", "https://ais.osym.gov.tr"),
    (["memur", "sözleşmeli", "personel", "kadro", "atama"], "Kariyer Kapısı", "https://kariyerkapisi.gov.tr"),
]

# Alım sayısını başlıktan yakalamak için ("3000 personel", "36 bin 834 personel").
SAYI_DESENI = re.compile(
    r"(\d[\d\.]*(?:\s*bin(?:\s*\d+)?)?)\s*"
    r"(personel|işçi|memur|kişi|sözleşmeli|öğretmen|zabıta|kadro|polis|hemşire|sürekli işçi|engelli)",
)

# Başlıkta geçen kelimeye göre ek etiketler.
ETIKET_KURALLARI = [
    ("işçi", "#İşçiAlımı"), ("memur", "#MemurAlımı"), ("sözleşmeli", "#SözleşmeliPersonel"),
    ("zabıta", "#Zabıta"), ("belediye", "#Belediye"), ("öğretmen", "#Öğretmen"),
    ("sağlık", "#Sağlık"), ("polis", "#Polis"), ("sınav", "#Sınav"), ("kpss", "#KPSS"),
]

# Benzerlik kontrolünde yok sayılan sık kelimeler.
DURAK_KELIMELER = {
    "ve", "ile", "için", "bir", "bu", "mi", "mu", "mı", "mü", "de", "da", "ne",
    "nasıl", "zaman", "son", "dakika", "haber", "haberi", "işte", "peki", "tüm",
    "detaylar", "ayrıntılar", "açıklandı", "oldu", "belli", "merak", "edilenler",
}


def tr_kucuk(s: str) -> str:
    """Türkçe harflere uygun küçük harfe çevirme (İ→i, I→ı)."""
    return s.replace("İ", "i").replace("I", "ı").lower()


def rss_url(sorgu: str) -> str:
    q = urllib.parse.quote(sorgu)
    return f"https://news.google.com/rss/search?q={q}&hl=tr&gl=TR&ceid=TR:tr"


def http_get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (kpss-bot)"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def baslik_temizle(baslik: str) -> str:
    # Google Haberler başlıkları "Başlık - Site Adı" biçiminde gelir.
    if " - " in baslik:
        baslik = baslik.rsplit(" - ", 1)[0]
    return baslik


def kelimeler(baslik: str) -> frozenset:
    metin = tr_kucuk(baslik_temizle(baslik))
    metin = re.sub(r"[^0-9a-zçğıöşü]+", " ", metin)
    return frozenset(k for k in metin.split() if len(k) >= 3 and k not in DURAK_KELIMELER)


def benzer_mi(a, b) -> bool:
    """İki başlık aynı haberi anlatıyor mu?"""
    if not a or not b:
        return False
    ortak = len(a & b)
    if ortak == 0:
        return False
    jaccard = ortak / len(a | b)
    ortuşme = ortak / min(len(a), len(b))
    return jaccard >= 0.5 or (ortak >= 4 and ortuşme >= 0.75)


def site_izinli_mi(site: str) -> bool:
    if not site:
        return False
    if site.endswith(HER_ZAMAN_IZINLI_UZANTILAR):
        return True
    return any(site == s or site.endswith("." + s) for s in IZINLI_SITELER)


def portal_bul(kucuk_baslik: str, ad: str):
    """Alım/ilan haberi için başvuru yapılacak resmî portalı (ad, link) döndürür."""
    if not any(k in kucuk_baslik for k in ILAN_KELIMELERI):
        return None
    if ad == "İŞKUR":
        return PORTALLAR[0][1:]
    if ad == "ÖSYM":
        if any(k in kucuk_baslik for k in ["tercih", "başvuru", "kılavuz"]):
            return PORTALLAR[1][1:]
        return None
    for kelimeler_, portal_ad, link in PORTALLAR:
        if any(k in kucuk_baslik for k in kelimeler_):
            return portal_ad, link
    return None


def haberleri_cek():
    sonuc = {}
    for sira, kaynak_ayar in enumerate(KAYNAKLAR):
        for sorgu in kaynak_ayar["sorgular"]:
            try:
                kok = ET.fromstring(http_get(rss_url(sorgu)))
            except Exception as e:
                print(f"[uyari] {kaynak_ayar['ad']} / '{sorgu}' alınamadı: {e}", file=sys.stderr)
                continue
            time.sleep(0.5)
            for item in kok.iter("item"):
                baslik = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                yayinci = (item.findtext("source") or "").strip()
                if not baslik or not link or link in sonuc:
                    continue
                kucuk = tr_kucuk(baslik)
                kaynak_el = item.find("source")
                site = urllib.parse.urlparse(kaynak_el.get("url", "") if kaynak_el is not None else "").netloc.lower()
                site = site[4:] if site.startswith("www.") else site
                if not site_izinli_mi(site):
                    continue
                # Etiket haberin geldiği siteye göre belirlenir: ÖSYM, İŞKUR gibi resmî etiketler
                # sadece o resmî siteden gelen habere verilir. Resmî sorgularda çıkan haber
                # siteleri atlanır (Güncel Haber / Yerel sorguları onları zaten yakalar).
                ayar, ayar_sira = None, None
                for i, k in enumerate(KAYNAKLAR):
                    alanlar = k.get("resmi_alan")
                    if alanlar and any(site == d or site.endswith("." + d) for d in alanlar):
                        ayar, ayar_sira = k, i
                        break
                if ayar is None:
                    if kaynak_ayar.get("resmi_alan"):
                        continue
                    ayar, ayar_sira = kaynak_ayar, sira
                filtre = ayar["filtre"]
                if filtre and not any(k in kucuk for k in filtre):
                    continue
                if any(y in kucuk for y in YASAKLI_KELIMELER):
                    continue
                if ayar["ad"] == "Yerel Yönetim" and not (
                    (site.endswith(".bel.tr") or any(k in kucuk for k in YEREL_ZORUNLU_0))
                    and any(k in kucuk for k in YEREL_ZORUNLU_1)
                    and any(k in kucuk for k in YEREL_ZORUNLU_2)
                ):
                    continue
                sonuc[link] = {
                    "baslik": baslik,
                    "link": link,
                    "kaynak": yayinci,
                    "tarih": (item.findtext("pubDate") or "").strip(),
                    "sira": ayar_sira,
                    "ad": ayar["ad"],
                    "emoji": ayar["emoji"],
                    "etiket": ayar["etiket"],
                    "hashtag": ayar["hashtag"],
                }
    return list(sonuc.values())


def durum_yukle():
    """(linkler, basliklar) döndürür. İlk çalıştırmada ya da biçim değiştiyse None."""
    if not SEEN_FILE.exists():
        return None
    try:
        veri = json.loads(SEEN_FILE.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(veri, dict) or veri.get("surum") != SURUM:
        return None  # eski biçim: yeniden işaretle, kanalı doldurma
    return veri.get("linkler", []), veri.get("basliklar", [])


def durum_kaydet(linkler, basliklar):
    veri = {
        "surum": SURUM,
        "linkler": linkler[-SON_LINK_SAYISI:],
        "basliklar": basliklar[-SON_BASLIK_SAYISI:],
    }
    SEEN_FILE.write_text(json.dumps(veri, ensure_ascii=False), encoding="utf-8")


def haberlestir(haber) -> str:
    """Ham başlığı okunaklı, etiketli bir Telegram haberine çevirir."""
    baslik = baslik_temizle(haber["baslik"]).strip()
    kucuk = tr_kucuk(baslik)
    satirlar = [f"{haber['emoji']} <b>{html.escape(haber['etiket'])}</b>", "", f"<b>{html.escape(baslik)}</b>", ""]

    m = SAYI_DESENI.search(kucuk)
    if m:
        satirlar.append(f"👥 Alım: {html.escape(m.group(1).strip())} {html.escape(m.group(2))}")
    if haber["kaynak"]:
        satirlar.append(f"📌 Kaynak: {html.escape(haber['kaynak'])}")
    satirlar.append(f"🔗 <a href=\"{html.escape(haber['link'], quote=True)}\">Haberin tamamı</a>")
    portal = portal_bul(kucuk, haber["ad"])
    if portal:
        satirlar.append(f"📝 Başvuru: <a href=\"{html.escape(portal[1], quote=True)}\">{html.escape(portal[0])}</a>")

    etiketler = haber["hashtag"].split()
    for kelime, etiket in ETIKET_KURALLARI:
        if kelime in kucuk and etiket not in etiketler:
            etiketler.append(etiket)
    satirlar += ["", " ".join(etiketler[:6])]
    return "\n".join(satirlar)


def telegram_gonder(haber):
    metin = haberlestir(haber)
    veri = urllib.parse.urlencode(
        {
            "chat_id": KANAL,
            "text": metin,
            "parse_mode": "HTML",
            "disable_web_page_preview": "false",
        }
    ).encode()
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    with urllib.request.urlopen(urllib.request.Request(url, data=veri), timeout=30) as r:
        return json.loads(r.read())


def kontrol_et():
    haberler = haberleri_cek()
    durum = durum_yukle()

    if durum is None:
        # İlk çalıştırma: kanalı eski haberlerle doldurma, sadece işaretle.
        linkler, basliklar = [], []
        for h in haberler:
            linkler.append(h["link"])
            k = kelimeler(h["baslik"])
            if k and not any(benzer_mi(k, frozenset(b.split())) for b in basliklar):
                basliklar.append(" ".join(sorted(k)))
        durum_kaydet(linkler, basliklar)
        print(f"İlk çalıştırma: {len(haberler)} eski haber işaretlendi, gönderilmedi.")
        return

    linkler, basliklar = durum
    gorulen = set(linkler)
    kelime_seti = [frozenset(b.split()) for b in basliklar]

    yeniler = [h for h in haberler if h["link"] not in gorulen]
    # Resmî kaynaklar önce (aynı haber hem resmî hem haber sitesinde varsa resmî olan kalır),
    # her kaynağın içinde eskiden yeniye.
    yeniler.sort(key=lambda h: (h["sira"], tarih_deger(h)))
    gonderilen = tekrar = 0
    for h in yeniler:
        if gonderilen >= MAX_GONDERIM:
            break  # kalanlar bir sonraki çalışmada gönderilir
        k = kelimeler(h["baslik"])
        if any(benzer_mi(k, onceki) for onceki in kelime_seti):
            # Aynı haber başka siteden gelmiş: gönderme, sadece işaretle.
            linkler.append(h["link"])
            tekrar += 1
            continue
        try:
            telegram_gonder(h)
        except Exception as e:
            print(f"[hata] gönderilemedi: {e}", file=sys.stderr)
            continue
        linkler.append(h["link"])
        if k:
            kelime_seti.append(k)
            basliklar.append(" ".join(sorted(k)))
        gonderilen += 1
        durum_kaydet(linkler, basliklar)
        time.sleep(3)  # Telegram hız sınırına takılmamak için

    durum_kaydet(linkler, basliklar)
    print(f"{gonderilen} haber gönderildi, {tekrar} tekrar haber atlandı.")


def tarih_deger(haber):
    try:
        return email.utils.parsedate_to_datetime(haber.get("tarih", ""))
    except Exception:
        return datetime.min.replace(tzinfo=timezone.utc)


def son_gonder(n):
    """Bir kerelik: en yeni n haberi (tekrarsız) kanala gönderir, sonra çıkar."""
    haberler = haberleri_cek()
    haberler.sort(key=tarih_deger, reverse=True)

    secilen, setler = [], []
    for h in haberler:
        k = kelimeler(h["baslik"])
        if any(benzer_mi(k, s) for s in setler):
            continue
        secilen.append(h)
        setler.append(k)
        if len(secilen) >= n:
            break

    for h in reversed(secilen):  # eskiden yeniye gönder
        try:
            telegram_gonder(h)
            time.sleep(3)
        except Exception as e:
            print(f"[hata] gönderilemedi: {e}", file=sys.stderr)

    # Şu an görünen tüm haberleri işaretle ki bot bunları tekrar göndermesin.
    durum = durum_yukle()
    linkler, basliklar = durum if durum else ([], [])
    mevcut = set(linkler)
    for h in haberler:
        if h["link"] not in mevcut:
            linkler.append(h["link"])
    for k in setler:
        basliklar.append(" ".join(sorted(k)))
    durum_kaydet(linkler, basliklar)
    print(f"{len(secilen)} haber kanala gönderildi. Şimdi botu normal başlatabilirsin.")


def dongu(dakika, aralik=5 * 60):
    """Belirtilen süre boyunca her `aralik` saniyede bir kontrol eder, sonra çıkar.

    GitHub Actions zamanlayıcısı geciktiğinde bile haberler kısa sürede gitsin diye
    her çalışma kendi içinde sık sık kontrol eder.
    """
    bitis = time.time() + dakika * 60
    while True:
        try:
            kontrol_et()
        except Exception as e:
            print(f"[hata] {e}", file=sys.stderr)
        if time.time() + aralik > bitis:
            break
        time.sleep(aralik)


def main():
    # Arka planda (pencere olmadan) çalışırken çıktıları bot.log dosyasına yaz.
    if sys.stdout is None or sys.stderr is None or "--log" in sys.argv:
        log = open(KLASOR / "bot.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = log
    if not BOT_TOKEN or not KANAL:
        sys.exit("BOT_TOKEN ve KANAL ayarlanmamış. ayarlar.txt dosyasını doldur.")
    if "--son" in sys.argv:
        i = sys.argv.index("--son")
        n = int(sys.argv[i + 1]) if i + 1 < len(sys.argv) and sys.argv[i + 1].isdigit() else 5
        son_gonder(n)
        return
    if "--dongu" in sys.argv:
        i = sys.argv.index("--dongu")
        dk = int(sys.argv[i + 1]) if i + 1 < len(sys.argv) and sys.argv[i + 1].isdigit() else 25
        dongu(dk)
        return
    if "--once" in sys.argv:
        kontrol_et()
        return
    while True:
        try:
            kontrol_et()
        except Exception as e:
            print(f"[hata] {e}", file=sys.stderr)
        time.sleep(KONTROL_ARALIGI)


if __name__ == "__main__":
    main()
