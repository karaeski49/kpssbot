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

# Google Haberler arama RSS'i. Arama kelimelerini istediğin gibi değiştir/ekle.
ARAMALAR = [
    "KPSS memur alımı",
    "KPSS personel alımı kamu",
    "Kariyer Kapısı sürekli işçi memur alımı",
    "ÖSYM KPSS duyuru",
    "KPSS tercih kılavuzu",
]

# Başlıkta bu kelimelerden en az biri geçmeli (küçük harfe çevrilerek bakılır).
ANAHTAR_KELIMELER = ["kpss", "memur", "personel alım", "kamu", "ösym", "atama", "tercih"]

# Başlıkta bu kelimeler varsa haber atlanır (örnek: reklam, alakasız içerik).
YASAKLI_KELIMELER = []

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


def haberleri_cek():
    sonuc = {}
    for sorgu in ARAMALAR:
        try:
            kok = ET.fromstring(http_get(rss_url(sorgu)))
        except Exception as e:
            print(f"[uyari] '{sorgu}' alınamadı: {e}", file=sys.stderr)
            continue
        for item in kok.iter("item"):
            baslik = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            kaynak = (item.findtext("source") or "").strip()
            if not baslik or not link:
                continue
            kucuk = tr_kucuk(baslik)
            if not any(k in kucuk for k in ANAHTAR_KELIMELER):
                continue
            if any(y in kucuk for y in YASAKLI_KELIMELER):
                continue
            tarih = (item.findtext("pubDate") or "").strip()
            sonuc[link] = {"baslik": baslik, "link": link, "kaynak": kaynak, "tarih": tarih}
    return list(sonuc.values())


def durum_yukle():
    """(linkler, basliklar) döndürür. İlk çalıştırmada None."""
    if not SEEN_FILE.exists():
        return None
    try:
        veri = json.loads(SEEN_FILE.read_text(encoding="utf-8"))
    except Exception:
        return None
    if isinstance(veri, list):  # eski biçim: sadece link listesi
        return veri, []
    return veri.get("linkler", []), veri.get("basliklar", [])


def durum_kaydet(linkler, basliklar):
    veri = {
        "linkler": linkler[-SON_LINK_SAYISI:],
        "basliklar": basliklar[-SON_BASLIK_SAYISI:],
    }
    SEEN_FILE.write_text(json.dumps(veri, ensure_ascii=False), encoding="utf-8")


def telegram_gonder(haber):
    metin = f"📢 <b>{html.escape(baslik_temizle(haber['baslik']))}</b>"
    if haber["kaynak"]:
        metin += f"\n\nKaynak: {html.escape(haber['kaynak'])}"
    metin += f"\n\n🔗 <a href=\"{html.escape(haber['link'], quote=True)}\">Haberin devamı</a>"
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
    gonderilen = tekrar = 0
    for h in reversed(yeniler):  # eskiden yeniye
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
