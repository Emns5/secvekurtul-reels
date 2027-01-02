"""Kuyruktaki sıradaki videoyu Instagram'da Reels olarak paylaşır.

MOD=zamanli : her günkü otomatik çalışma. Biten oylamayı sayar, videoyu önceden hazırlar, PAYLASIM_SAATI gelince yayınlar.
MOD=paylas  : sıradaki videoyu beklemeden yayınlar.
MOD=deneme  : hiçbir şey yayınlamaz. Token'ı, hesabı, linkleri ve Instagram'ın videoyu işlemesini dener.
"""
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unicodedata
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests
from cryptography.fernet import Fernet, InvalidToken

SURUM = "v26.0"
GITHUB_API = "https://api.github.com"
TURKIYE = ZoneInfo("Europe/Istanbul")
KUYRUK = Path("queue.json")
TOKEN_DOSYASI = Path("token.enc")  # yenilenen token, şifreli

MOD = os.getenv("MOD", "deneme")
PAYLASIM_SAATI = os.getenv("PAYLASIM_SAATI", "19:00")
IG_ID = os.getenv("IG_USER_ID", "").strip()
ILK_TOKEN = os.getenv("IG_ACCESS_TOKEN", "").strip()
REPO = os.getenv("GITHUB_REPOSITORY", "")
DAL = os.getenv("GITHUB_REF_NAME", "main")
ACTIONS = os.getenv("GITHUB_ACTIONS") == "true"
GECICI_KODLAR = {-1, 1, 2, 4, 17, 32, 341, 613, 9007}  # sunucu hatası, hız sınırı, "henüz hazır değil"

token = ILK_TOKEN
hesap_adi = ""
yeni_token_dosyasi = None  # doluysa sıradaki kayıtta token.enc'e yazılır
# Meta iki tür token veriyor. "IG" ile başlayan 60 günlüktür ve yenilenir, "EAA" ile başlayanın süresi dolmaz.
ESKI_TUR = ILK_TOKEN.startswith("IG")
API = "https://graph.instagram.com" if ESKI_TUR else "https://graph.facebook.com"


class Dur(Exception):
    """Token, izin ya da ayar sorunu: hiçbir video paylaşılamaz."""


class VideoHatasi(Exception):
    """Sorun bu videoda: sıradakine geçilir."""


class Gecici(Exception):
    """Biraz sonra yeniden denenince düzelebilir."""


# ------------------------------------------------------------ mesajlar

def simdi():
    return datetime.now(TURKIYE)


def yaz(metin):
    """Kayda ve çalışmanın özet sayfasına yazar. Token hiçbir zaman görünmez."""
    for gizli in {token, ILK_TOKEN} - {""}:
        metin = metin.replace(gizli, "***")
    print(metin, flush=True)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(metin + "\n\n")
    return metin


def github_kimligi():
    return {"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}", "Accept": "application/vnd.github+json"}


def uyar(baslik, metin):
    """Repoda uyarı (Issue) açar, GitHub bunu e-posta olarak yollar."""
    metin = yaz(f"UYARI: {baslik}\n{metin}").split("\n", 1)[1]
    if not (ACTIONS and os.getenv("GITHUB_TOKEN")):
        return
    adres, kimlik = f"{GITHUB_API}/repos/{REPO}/issues", github_kimligi()
    try:
        acik = requests.get(adres, params={"state": "open", "per_page": 100}, headers=kimlik, timeout=30).json()
        if not any(i["title"] == baslik for i in acik):
            requests.post(adres, headers=kimlik, timeout=30, json={
                "title": baslik, "assignees": [REPO.split("/")[0]],
                "body": f"{metin}\n\nSorunu çözünce bu uyarıyı kapat (Close issue). Çalışmanın kaydı: "
                        f"https://github.com/{REPO}/actions/runs/{os.getenv('GITHUB_RUN_ID')}"})
    except (requests.RequestException, ValueError, TypeError, KeyError):
        yaz("Uyarı açılamadı, yukarıdaki mesaja bak.")


def uyariyi_kapat(baslik):
    """Paylaşım düzelince eski uyarıyı kapatır. Açık kalırsa sonraki sorunda yeni e-posta gelmez."""
    if not (ACTIONS and os.getenv("GITHUB_TOKEN")):
        return
    adres, kimlik = f"{GITHUB_API}/repos/{REPO}/issues", github_kimligi()
    try:
        for i in requests.get(adres, params={"state": "open", "per_page": 100}, headers=kimlik, timeout=30).json():
            if i["title"] == baslik:
                requests.patch(f"{adres}/{i['number']}", headers=kimlik, timeout=30, json={"state": "closed"})
    except (requests.RequestException, ValueError, TypeError, KeyError):
        yaz("Eski uyarı kapatılamadı.")


# ------------------------------------------------------------ Instagram API

def istek(yontem, yol, veri):
    try:
        y = requests.request(yontem, f"{API}/{SURUM}/{yol}", timeout=90,
                             headers={"Authorization": f"Bearer {token}"},
                             params=veri if yontem == "GET" else None,
                             json=veri if yontem == "POST" else None)
        cevap = y.json()
    except (requests.RequestException, ValueError) as e:
        raise Gecici(f"Instagram cevap vermedi ({type(e).__name__})") from None
    hata = cevap.get("error") or {}
    if y.ok and not hata:
        return cevap
    kod, alt = hata.get("code"), hata.get("error_subcode")
    metin = f"{hata.get('error_user_msg') or hata.get('message') or y.status_code} (kod {kod}, alt kod {alt})"
    if kod == 190:
        raise Dur("Token geçersiz ya da süresi dolmuş. Meta panelinden yeni token al, Settings > Secrets and "
                  f"variables > Actions > IG_ACCESS_TOKEN içine yapıştır. Ayrıntı: {metin}")
    if alt == 5258005 or "access blocked" in str(hata.get("message")).lower():
        raise Dur("Meta geliştirici hesabını kilitlemiş, onay istiyor. developers.facebook.com'u aç, giriş yap, hesabını "
                  f"onayla. Token'ı değiştirmen gerekmez, robot kendiliğinden devam eder. Ayrıntı: {metin}")
    if kod in (3, 10) or kod in range(200, 300):
        raise Dur(f"Token'da paylaşım izni (content_publish) yok. Ayrıntı: {metin}")
    if alt == 33:
        raise Dur(f"Token bu hesabı göremiyor. Token'ı alırken secvekurtul'u seç, IG_USER_ID'yi kontrol et. Ayrıntı: {metin}")
    if kod == 368 or alt in (2207042, 2207051):  # engel, günlük sınır, spam sınırı
        raise Dur(f"Instagram bu hesap için isteği reddetti. Ayrıntı: {metin}")
    if hata.get("is_transient") or y.status_code >= 500 or kod in GECICI_KODLAR:
        raise Gecici(metin)
    raise VideoHatasi(metin)


def api(yontem, yol, deneme=4, **veri):
    """İstek atar. Geçici hatada 15, 30, 60 saniye bekleyip yeniden dener."""
    for n in range(deneme):
        try:
            return istek(yontem, yol, veri)
        except Gecici as e:
            if n == deneme - 1:
                raise
            yaz(f"Geçici hata, {15 * 2 ** n} sn sonra yeniden denenecek: {e}")
            time.sleep(15 * 2 ** n)


def token_hazirla():
    """60 günlük token'ı haftada bir yeniler. Yenisi token.enc'te şifreli durur, anahtarı Secrets'taki token'dır.
    Secrets'a yeni token yazılırsa eski dosya açılmaz, yeni token'dan devam edilir."""
    global token, yeni_token_dosyasi
    if not ESKI_TUR:
        return
    kilit = Fernet(base64.urlsafe_b64encode(hashlib.sha256(f"reels:{ILK_TOKEN}".encode()).digest()))
    try:
        kayit = json.loads(kilit.decrypt(TOKEN_DOSYASI.read_bytes()))
    except (FileNotFoundError, InvalidToken):
        kayit = {"token": ILK_TOKEN, "tarih": simdi().isoformat(), "yenilendi": False}
        yeni_token_dosyasi = kilit.encrypt(json.dumps(kayit).encode())
    token = kayit["token"]
    print(f"::add-mask::{token}", flush=True)
    yas = simdi() - datetime.fromisoformat(kayit["tarih"])
    if MOD == "deneme" or (kayit["yenilendi"] and yas < timedelta(days=7)):
        return
    try:
        cevap = requests.get(f"{API}/refresh_access_token", timeout=60, params={
            "grant_type": "ig_refresh_token", "access_token": token}).json()
    except (requests.RequestException, ValueError):
        cevap = {}
    if cevap.get("access_token"):
        token = cevap["access_token"]
        print(f"::add-mask::{token}", flush=True)
        kayit = {"token": token, "tarih": simdi().isoformat(), "yenilendi": True}
        yeni_token_dosyasi = kilit.encrypt(json.dumps(kayit).encode())
        repoya_yaz("Token yenilendi")
        yaz(f"Token yenilendi, {int(cevap.get('expires_in', 0)) // 86400} gün geçerli.")
    elif yas > timedelta(days=10):
        uyar("Instagram token'ı yenilenemiyor", "60 gün dolunca paylaşımlar durur. Meta panelinden yeni token al, "
             "Settings > Secrets and variables > Actions > IG_ACCESS_TOKEN içine yapıştır.")
    else:
        yaz("Token bugün yenilenemedi (Instagram ilk 24 saatte yenilemiyor), yarın yeniden denenecek.")


# ------------------------------------------------------------ kuyruk ve repo

def kuyruk_oku():
    try:
        return json.loads(KUYRUK.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise Dur(f"queue.json bozuk, {e.lineno}. satıra bak (genelde eksik ya da fazla virgül).") from None


def git(*komut, hata_olur=False):
    s = subprocess.run(["git", *komut], capture_output=True, text=True)
    if s.returncode and not hata_olur:
        raise Dur(f"git {komut[0]} çalışmadı: {s.stderr.strip()[-300:]}")
    return s.returncode == 0


def repoya_yaz(mesaj, degistir=lambda videolar: None):
    """queue.json'un en güncel hâlini değiştirip repoya gönderir. O sırada elle yaptığın değişiklik kaybolmaz."""
    global yeni_token_dosyasi
    for n in range(6):
        if ACTIONS:
            git("fetch", "origin", DAL)
            git("reset", "--hard", "FETCH_HEAD")
        kuyruk = kuyruk_oku()
        degistir(kuyruk["videos"])
        KUYRUK.write_text(json.dumps(kuyruk, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if yeni_token_dosyasi:
            TOKEN_DOSYASI.write_bytes(yeni_token_dosyasi)
        if ACTIONS:
            git("config", "user.name", "reels-bot")
            git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
            git("add", "queue.json", *(["token.enc"] if TOKEN_DOSYASI.exists() else []))
            if not git("diff", "--cached", "--quiet", hata_olur=True):
                git("commit", "-m", mesaj)
                if not git("push", "origin", f"HEAD:{DAL}", hata_olur=True):
                    time.sleep(5 * (n + 1))
                    continue
        yeni_token_dosyasi = None
        return kuyruk["videos"]
    raise Dur("queue.json repoya yazılamadı, git push reddediliyor.")


def kaydet(ad, mesaj, **alanlar):
    """Videonun queue.json'daki alanlarını değiştirir. None verilen alan silinir."""
    def degistir(videolar):
        v = next((v for v in videolar if v["video"] == ad and not v.get("published")), {})
        v.update(alanlar)
        for alan in [a for a, deger in v.items() if deger is None]:
            del v[alan]
    return repoya_yaz(f"{mesaj}: {ad}", degistir)


def siradaki(videolar, atla):
    """Önce bugünün tarihlisi, sonra oy beklerken günü geçen bölüm, sonra sıradaki tarihsiz video."""
    bugun = simdi().date().isoformat()
    bekleyen = [v for v in videolar if not (v.get("published") or v.get("error") or v["video"] in atla)]
    adaylar = [v for v in bekleyen if v.get("date") == bugun]
    adaylar += [v for v in bekleyen if v.get("vote") and v.get("date", bugun) < bugun]
    adaylar += [v for v in bekleyen if not v.get("date")]
    return next(filter(None, (kazanani_koy(v, videolar) for v in adaylar)), None)


# ------------------------------------------------------------ oylama

# Plaka sırasıyla: sadece "58" yazan da oy vermiş olur.
ILLER = """Adana Adiyaman Afyonkarahisar Agri Amasya Ankara Antalya Artvin Aydin Balikesir Bilecik Bingol Bitlis Bolu
Burdur Bursa Canakkale Cankiri Corum Denizli Diyarbakir Edirne Elazig Erzincan Erzurum Eskisehir Gaziantep Giresun
Gumushane Hakkari Hatay Isparta Mersin Istanbul Izmir Kars Kastamonu Kayseri Kirklareli Kirsehir Kocaeli Konya Kutahya
Malatya Manisa Kahramanmaras Mardin Mugla Mus Nevsehir Nigde Ordu Rize Sakarya Samsun Siirt Sinop Sivas Tekirdag Tokat
Trabzon Tunceli Sanliurfa Usak Van Yozgat Zonguldak Aksaray Bayburt Karaman Kirikkale Batman Sirnak Bartin Ardahan
Igdir Yalova Karabuk Kilis Osmaniye Duzce""".split()
IL_ADLARI = {il.lower(): il for il in ILLER} | {
    "afyon": "Afyonkarahisar", "antep": "Gaziantep", "urfa": "Sanliurfa", "maras": "Kahramanmaras",
    "kmaras": "Kahramanmaras", "izmit": "Kocaeli", "gebze": "Kocaeli", "adapazari": "Sakarya", "antakya": "Hatay",
    "iskenderun": "Hatay", "icel": "Mersin", "tarsus": "Mersin", "dersim": "Tunceli"}
IL_EKI = re.compile(r"(l[iu](y[iu][mz]|lar|ler)?|[dt][ae]n?|[iu]?m)?")  # Sivaslıyım, Rize'den, Konyam
AYLAR = "Ocak Şubat Mart Nisan Mayıs Haziran Temmuz Ağustos Eylül Ekim Kasım Aralık".split()
GUNLER = "Pazartesi Salı Çarşamba Perşembe Cuma Cumartesi Pazar".split()


def oylama_sonu(cikis):
    """Oylama, video çıktıktan sonraki gün 20.00'de biter."""
    return (cikis + timedelta(days=1)).replace(hour=20, minute=0, second=0, microsecond=0)


def tarih_yaz(an):
    return f"{an.day} {AYLAR[an.month - 1]} {GUNLER[an.weekday()]} {an:%H.%M}"


def duz(metin):
    """Karşılaştırma için: küçük harf, ç/ğ/ı/ö/ş/ü düz, noktalama ve @etiketler yok."""
    metin = re.sub(r"@[\w.]+", " ", metin).replace("🅰", " a ").replace("🅱", " b ")
    metin = unicodedata.normalize("NFKD", metin).lower().replace("ı", "i")
    metin = "".join(h for h in metin if not unicodedata.combining(h))
    return " ".join(re.findall(r"[a-z0-9]+", metin))


def oy_bul(yorum, secenekler, haric=()):
    """Yorumdaki oyu döndürür. Oy yoksa ya da iki seçenek birden yazılmışsa None."""
    metin = duz(yorum)
    kelimeler = metin.split()
    if secenekler == "iller":
        if len(kelimeler) == 1 and kelimeler[0].isdigit() and 1 <= int(kelimeler[0]) <= 81:
            kelimeler = [ILLER[int(kelimeler[0]) - 1].lower()]
        return next((il for k in kelimeler for ad, il in IL_ADLARI.items()
                     if il not in haric and k.startswith(ad) and IL_EKI.fullmatch(k[len(ad):])), None)
    tek_harf = len(kelimeler) == 1 and len(set(metin)) == 1  # "AAAA"
    bulunan = {s for s in secenekler if s.lower() in kelimeler or tek_harf and metin[0] == s.lower()}
    if not bulunan and not re.match(r"\s*[cçd](?!\w)", yorum.lower()):  # "C: vur kaç" A ya da B değildir
        # "Kaç bölüm sürecek?" bir soru, KAÇ oyu değil
        metin = re.sub(r"\bkac (?=(?:bolum|tane|kisi|gun|yil|saat|dakika|yas|kere|kez|ay|hafta|sezon|para|lira)\w*)", " ", metin)
        bulunan = {s for s, sozler in secenekler.items() for soz in sozler if f" {duz(soz)} " in f" {metin} "}
    return bulunan.pop() if len(bulunan) == 1 else None


def sayfalar(yol, **veri):
    """Bir listenin bütün sayfalarındaki kayıtları sırayla verir."""
    while True:
        cevap = api("GET", yol, limit=50, **veri)
        yield from cevap.get("data", [])
        sonraki = cevap.get("paging", {}).get("cursors", {}).get("after")
        if not cevap.get("data") or not sonraki or sonraki == veri.get("after"):
            return
        veri["after"] = sonraki


def oylanan_gonderi(post, videolar):
    """Oyların yazıldığı gönderinin numarası ve çıkış anı. Daha çıkmadıysa None."""
    if post.startswith("http"):
        kod = post.rstrip("/").split("/")[-1]
        for g in sayfalar(f"{IG_ID}/media", fields="id,permalink,timestamp"):
            if g.get("permalink", "").rstrip("/").endswith("/" + kod):
                return g["id"], datetime.strptime(g["timestamp"], "%Y-%m-%dT%H:%M:%S%z").astimezone(TURKIYE)
        raise VideoHatasi(f"{post} hesapta bulunamadı.")
    v = next((v for v in videolar if v["video"] == post and v.get("media_id")), None)
    return v and (v["media_id"], datetime.fromisoformat(v["published_at"]))


def oylari_oku(medya, oylama):
    """Yorumlardaki ve yanıtlardaki oylar, eskiden yeniye: [(an, seçenek)]. Kişi başı ilk oy, hesabın kendisi hariç."""
    alanlar = "id,text,username,timestamp"
    yorumlar = []
    for y in sayfalar(f"{medya}/comments", fields=f"{alanlar},replies.limit(50){{{alanlar}}}"):
        yanitlar = y.get("replies", {})
        cok = len(yanitlar.get("data", [])) >= 50
        yorumlar += [y, *(sayfalar(f"{y['id']}/replies", fields=alanlar) if cok else yanitlar.get("data", []))]
    oylar = {}
    for y in sorted(yorumlar, key=lambda y: y["timestamp"]):
        kisi = y.get("username") or y["id"]
        secim = oy_bul(y.get("text", ""), oylama["options"], oylama.get("except", ()))
        if secim and kisi != hesap_adi and kisi not in oylar:
            oylar[kisi] = datetime.strptime(y["timestamp"], "%Y-%m-%dT%H:%M:%S%z"), secim
    return list(oylar.values())


def oylari_say(videolar):
    """Oylaması biten bölümün kazananını queue.json'a yazar. Hiç oy yoksa bölüm bekler, ilk gelen oy belirler."""
    for v in list(videolar):
        oylama = v.get("vote")
        if not oylama or oylama.get("winner") or v.get("published"):
            continue
        try:
            gonderi = oylanan_gonderi(oylama["post"], videolar)
            if not gonderi:
                continue
            oylar = oylari_oku(gonderi[0], oylama)
        except (Dur, VideoHatasi, Gecici) as e:
            uyar("Oylar okunamadı", f"{v['video']} için oylar sayılamadı: {e}")
            continue
        bitis = datetime.fromisoformat(oylama["until"]).replace(tzinfo=TURKIYE) if oylama.get("until") \
            else oylama_sonu(gonderi[1])
        bitti = simdi() >= bitis
        gecerli = [s for an, s in oylar if an <= bitis] or [s for _, s in oylar if bitti]
        sayim = dict(Counter(gecerli).most_common())  # eşitlikte ilk oyu alan önde
        yaz(f"Oylama ({v['video']}): " + (", ".join(f"{s} {n}" for s, n in sayim.items()) or "henüz oy yok")
            + f". {'Bitti' if bitti else 'Bitiş'}: {tarih_yaz(bitis)}")
        if bitti and sayim and MOD != "deneme":
            videolar = kaydet(v["video"], "Oylama bitti", vote=oylama | {"winner": next(iter(sayim)), "count": sayim})
    return videolar


def oy_bitisini_bekle(videolar, paylasim):
    """Sıradaki bölümün oylaması paylaşım saatinden önce bitiyorsa bitişini bekler, sonra oyları yeniden sayar."""
    bugun = simdi().date().isoformat()
    for v in videolar:
        oylama = v.get("vote")
        if v.get("published") or v.get("error") or v.get("date") != bugun:
            continue
        if not oylama or oylama.get("winner"):
            break  # sıradaki belli
        if not oylama.get("until"):
            continue
        bitis = datetime.fromisoformat(oylama["until"]).replace(tzinfo=TURKIYE)
        if simdi() < bitis <= paylasim - timedelta(minutes=10):
            yaz(f"{v['video']} için oylamanın bitmesi bekleniyor: {tarih_yaz(bitis)}")
            time.sleep((bitis - simdi()).total_seconds() + 20)
            return oylari_say(videolar)
    return videolar


def oylu_ad(kalip, kazanan, videolar):
    """"bolum_4_{bolum_3}_{oy}.mp4" gibi bir kalıpta {oy} kazanan, {bolum_3} o bölümde çıkan seçenektir."""
    secilenler = {x["video"].removesuffix(".mp4"): x["choice"] for x in videolar if x.get("choice")}
    return kalip.format(oy=kazanan, **secilenler)


def parcadan_yap(dosya, parcalar, ses):
    """Yüklenmemiş bir hâli Releases'taki parçaları ekleyerek yapar, sonucu Releases'a koyar. Olmazsa False."""
    try:
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "imageio-ffmpeg"], check=True)
        import imageio_ffmpeg
        with tempfile.TemporaryDirectory() as gecici:
            klasor = Path(gecici)
            for ad in [*parcalar, ses]:
                y = requests.get(video_linki(ad), timeout=120)
                y.raise_for_status()
                (klasor / ad).write_bytes(y.content)
            subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-i", "concat:" + "|".join(parcalar), "-i", ses,
                            "-map", "0:v", "-map", "1:a", "-c", "copy", "-movflags", "+faststart", dosya],
                           cwd=klasor, check=True)
            release = kuyruk_oku().get("release", "videolar")
            y = requests.get(f"{GITHUB_API}/repos/{REPO}/releases/tags/{release}", headers=github_kimligi(), timeout=60)
            y.raise_for_status()
            requests.post(y.json()["upload_url"].split("{")[0], params={"name": dosya}, timeout=300,
                          headers=github_kimligi() | {"Content-Type": "video/mp4"},
                          data=(klasor / dosya).read_bytes()).raise_for_status()
        yaz(f"{dosya} parçalardan yapıldı.")
        for _ in range(6):  # GitHub'ın linki açması birkaç saniye sürebilir
            if link_bak(video_linki(dosya)):
                return True
            time.sleep(10)
        return False
    except (requests.RequestException, subprocess.CalledProcessError, ImportError, OSError, KeyError) as e:
        yaz(f"{dosya} parçalardan yapılamadı ({type(e).__name__}).")
        return False


def kazanani_koy(v, videolar):
    """Oylamalı bölümü çıkacak hâline getirir. Sonuç belli değilse ya da dosyası yoksa None: o gün sıradaki çıkar."""
    if not v.get("vote"):
        return v
    kazanan = v["vote"].get("winner")
    if not kazanan:
        yaz(f"{v['video']} oy bekliyor, bugün başka video çıkacak.")
        return None
    try:
        dosya, *parcalar = [oylu_ad(k, kazanan, videolar) for k in [v["vote"]["video"], *v["vote"].get("parts", [])]]
    except KeyError as e:
        yaz(f"{v['video']} bekliyor, önce {e} bölümü çıkmalı.")
        return None
    if not link_bak(video_linki(dosya)) and not (parcalar and parcadan_yap(dosya, parcalar, v["vote"]["audio"])):
        uyar(f"Eksik video: {dosya}", f"Oylamayı {kazanan} kazandı ama bu dosya Releases'ta yok. Yükleyince ilk boş "
             "akşam kendiliğinden çıkar.")
        return None
    secili = {k: m[kazanan] if isinstance(m, dict) else m  # yazı ve ilk yorum her seçenek için ayrı olabilir
              for k in ("caption", "first_comment") if (m := v.get(k))}
    return v | {"file": dosya, "choice": kazanan} | secili


# ------------------------------------------------------------ video

def video_linki(ad):
    release = kuyruk_oku().get("release", "videolar")
    return ad if ad.startswith("http") else f"https://github.com/{REPO}/releases/download/{release}/{quote(ad)}"


def kapak_linki(ad):
    return ad if ad.startswith("http") else f"https://raw.githubusercontent.com/{REPO}/{DAL}/kapaklar/{quote(ad)}"


def link_bak(adres):
    """Link açılıyorsa yönlendirmeden sonraki son adresi, açılmıyorsa None döndürür."""
    for n in range(3):
        try:
            with requests.get(adres, stream=True, timeout=60) as y:
                if y.status_code == 200:
                    return y.url
                if y.status_code == 404:
                    return None
        except requests.RequestException:
            pass
        time.sleep(10 * (n + 1))
    return None


def hazirla(v):
    """Videoyu Instagram'a verir, işlenmesini bekler, yayına hazır konteynerin numarasını döndürür."""
    link = video_linki(v.get("file", v["video"]))
    son_adres = link_bak(link)
    if not son_adres:
        raise VideoHatasi(f"{link} açılmıyor. Dosya Releases'ta mı, adı birebir aynı mı, repo Public mi?")
    kapak = kapak_linki(v["cover"]) if v.get("cover") else None
    for adres, kapak_adresi in ((link, kapak), (son_adres, kapak), (link, None)):  # olmazsa: yönlendirmesiz, kapaksız
        veri = {"media_type": "REELS", "video_url": adres, "caption": v.get("caption", ""),
                "share_to_feed": True, "is_ai_generated": v.get("ai_label", True)}
        if kapak_adresi:
            veri["cover_url"] = kapak_adresi
        try:
            konteyner = api("POST", f"{IG_ID}/media", **veri)["id"]
            bitis = time.monotonic() + 15 * 60
            while time.monotonic() < bitis:
                d = api("GET", konteyner, fields="status_code,status")
                if d.get("status_code") == "FINISHED":
                    return konteyner
                if d.get("status_code") in ("ERROR", "EXPIRED"):
                    raise VideoHatasi(f"Instagram videoyu işleyemedi: {d.get('status')}")
                time.sleep(20)
            raise VideoHatasi("Instagram videoyu 15 dakikada işleyemedi.")
        except VideoHatasi as e:
            hata = e
            yaz(f"Olmadı, başka yoldan denenecek: {e}")
    raise hata


def yayinlandi_mi(konteyner):
    try:
        return api("GET", konteyner, fields="status_code").get("status_code") == "PUBLISHED"
    except VideoHatasi:
        return False


def son_gonderi():
    return api("GET", f"{IG_ID}/media", fields="id,permalink,timestamp", limit=1)["data"][0]


def yayinla(konteyner):
    """Yayına alır. Hata gelirse önce yayınlanıp yayınlanmadığına bakar ki aynı video iki kez çıkmasın."""
    for _ in range(6):
        try:
            return api("POST", f"{IG_ID}/media_publish", deneme=1, creation_id=konteyner)["id"]
        except (Gecici, VideoHatasi) as e:
            hata = e
            yaz(f"Yayın onayı gelmedi, kontrol ediliyor: {e}")
            time.sleep(20)
            if yayinlandi_mi(konteyner):
                return son_gonderi()["id"]
    raise VideoHatasi(f"Instagram yayına almadı: {hata}")


def elle_paylasilan(v, videolar, paylasim):
    """Robot çalışamadığında video elle atılmış olabilir. O gönderiyi döndürür ki aynı video iki kez çıkmasın.
    Yazısının ilk satırı aynıysa odur. Robot geç kaldıysa o akşam elle atılan video da sıradaki video sayılır."""
    def ilk_satir(yazi):
        return duz((yazi or "").strip().split("\n")[0])
    bilinen = {x.get("media_id") for x in videolar}
    gec_kaldi = MOD == "zamanli" and simdi() > paylasim + timedelta(minutes=15)
    for g in api("GET", f"{IG_ID}/media", fields="id,permalink,timestamp,caption,media_type", limit=10).get("data", []):
        if g["id"] in bilinen:
            continue
        g["an"] = datetime.strptime(g["timestamp"], "%Y-%m-%dT%H:%M:%S%z").astimezone(TURKIYE)
        if ilk_satir(v.get("caption")) and ilk_satir(g.get("caption")) == ilk_satir(v["caption"]):
            return g
        if gec_kaldi and g.get("media_type") == "VIDEO" and g["an"] > paylasim - timedelta(hours=1):
            return g
    return None


# ------------------------------------------------------------ ana akış

def hesap_kontrolu():
    """Token gerçekten bu Instagram hesabına mı ait?"""
    global hesap_adi
    if ESKI_TUR:
        ben = api("GET", "me", fields="user_id,username")
        ben = ben["data"][0] if "data" in ben else ben
        if str(ben.get("user_id")) != IG_ID:
            raise Dur(f"IG_USER_ID yanlış. Bu token @{ben.get('username')} hesabının, numarası {ben.get('user_id')}.")
    else:
        ben = api("GET", IG_ID, fields="username")
    hesap_adi = ben.get("username")
    yaz(f"Hesap: @{hesap_adi}")


def deneme_kontrolu(videolar):
    bekleyen = [v for v in videolar if not v.get("published")]
    dosyalar = [v["video"] for v in bekleyen if not v.get("vote")]
    for o in (v["vote"] for v in bekleyen if v.get("vote")):  # oylamalı bölümün bütün hâlleri hazır olmalı
        haller = [il for il in ILLER if il not in o.get("except", ())] if o["options"] == "iller" else o["options"]
        for kalip in [*o["parts"], o["audio"]] if o.get("parts") else [o["video"]]:
            try:
                dosyalar += dict.fromkeys(oylu_ad(kalip, s, videolar) for s in haller)
            except KeyError:  # önceki bölümün seçimi belli olunca bakılır
                pass
    linkler = [video_linki(d) for d in dosyalar] + [kapak_linki(v["cover"]) for v in bekleyen if v.get("cover")]
    eksik = [a for a in linkler if not link_bak(a)]
    yaz(f"Kuyrukta {len(bekleyen)} video var. " + (f"Bulunamayan {len(eksik)} dosya:\n" + "\n".join(eksik) if eksik
                                                    else "Bütün dosyalar yerinde."))


def bugun_cikan(videolar):
    """Bugün robotun ya da elle paylaşılan video sayısı."""
    return sum(v.get("by") in ("zamanli", "elle") and v["published_at"].startswith(simdi().date().isoformat())
               for v in videolar if v.get("published_at"))


def calistir():
    if not (IG_ID and ILK_TOKEN):
        raise Dur("Secrets eksik. Adları birebir IG_ACCESS_TOKEN ve IG_USER_ID olmalı.")
    token_hazirla()
    hesap_kontrolu()
    kuyruk = kuyruk_oku()
    videolar = kuyruk["videos"]
    # queue.json'daki "times" tek bir günün saatini değiştirir ("2026-12-29": "18:00"). Liste yazılırsa o gün o kadar
    # video çıkar ("2026-12-31": ["13:00", "18:00"]): her saatte sıradaki.
    saatler = kuyruk.get("times", {}).get(simdi().date().isoformat(), PAYLASIM_SAATI)
    saatler = sorted([saatler] if isinstance(saatler, str) else saatler)
    if not saatler:  # boş liste ("2027-01-04": []): o gün paylaşım yok
        if MOD == "zamanli":
            return yaz("Bugün paylaşım yok.")
        saatler = [PAYLASIM_SAATI]
    if MOD == "deneme":
        deneme_kontrolu(videolar)
    videolar = oylari_say(videolar)

    atla = {}
    while len(atla) < 3:
        bugun = simdi().date().isoformat()
        cikan = bugun_cikan(videolar)
        if MOD == "zamanli" and cikan >= len(saatler):
            return yaz("Bugünün videosu zaten paylaşılmış.")
        cikis_saati = saatler[min(cikan, len(saatler) - 1)]
        saat, dakika = map(int, cikis_saati.split(":"))
        paylasim = simdi().replace(hour=saat, minute=dakika, second=0, microsecond=0)
        if MOD == "zamanli" and paylasim - simdi() > timedelta(minutes=100):
            return yaz(f"Saat daha erken, bugünün videosu {cikis_saati} için hazırlanacak.")
        if MOD == "zamanli":
            videolar = oy_bitisini_bekle(videolar, paylasim)
        v = siradaki(videolar, atla)
        if not v:
            break
        ad = v["video"]
        yaz(f"Sıradaki video: {v.get('file', ad)}")
        if v.get("container_id") and MOD != "deneme" and yayinlandi_mi(v["container_id"]):
            # Önceki çalışma yayınlamış ama kaydedememiş: yeniden yayınlama, yalnızca işaretle.
            g = son_gonderi()
            an = datetime.strptime(g["timestamp"], "%Y-%m-%dT%H:%M:%S%z").astimezone(TURKIYE).isoformat()
            videolar = kaydet(ad, "Paylaşılmıştı", published=True, published_at=an, by=MOD, choice=v.get("choice"),
                              media_id=g["id"], permalink=g.get("permalink"), container_id=None)
            continue
        g = elle_paylasilan(v, videolar, paylasim) if MOD != "deneme" else None
        if g:
            yaz(f"{ad} elle paylaşılmış: {g['permalink']}")
            videolar = kaydet(ad, "Elle paylaşılmış", published=True, published_at=g["an"].isoformat(), by="elle",
                              choice=v.get("choice"), media_id=g["id"], permalink=g["permalink"], container_id=None)
            continue
        try:
            konteyner = hazirla(v)
            if MOD == "deneme":
                return yaz("DENEME BAŞARILI. Instagram videoyu aldı ve işledi, hiçbir şey yayınlanmadı.")
            kaydet(ad, "Hazır", container_id=konteyner)
            if MOD == "zamanli" and simdi() < paylasim:
                yaz(f"Video hazır, saat {cikis_saati} bekleniyor.")
                time.sleep((paylasim - simdi()).total_seconds())
            medya = yayinla(konteyner)
        except VideoHatasi as e:
            atla[ad] = str(e)
            yaz(f"{ad} paylaşılamadı, sıradakine geçiliyor.")
            continue

        an = simdi().isoformat(timespec="seconds")
        try:
            link = api("GET", medya, fields="permalink").get("permalink")
        except (VideoHatasi, Gecici):
            link = None
        videolar = kaydet(ad, "Paylaşıldı", published=True, published_at=an, by=MOD, choice=v.get("choice"),
                          media_id=medya, permalink=link, container_id=None)
        yaz(f"PAYLAŞILDI: {ad} {link or ''}")
        uyariyi_kapat("Reels paylaşılamadı")
        if v.get("first_comment"):
            try:
                api("POST", f"{medya}/comments", deneme=2, message=v["first_comment"].replace(
                    "{oylama_sonu}", tarih_yaz(oylama_sonu(simdi()))))
            except (Dur, VideoHatasi, Gecici) as e:
                yaz(f"İlk yorum yazılamadı, token'da manage_comments izni gerekiyor: {e}")
        for bozuk, hata in atla.items():  # başka video çıktıysa sorun bu dosyalarda, bir daha denenmez
            if any(x["video"] == bozuk and x.get("vote") for x in videolar):  # seri kopmasın, yarın yeniden denenir
                uyar(f"Çıkamayan bölüm: {bozuk}", f"{hata}\nYarın yeniden denenecek.")
                continue
            videolar = kaydet(bozuk, "Atlandı", error=hata)
            uyar(f"Atlanan video: {bozuk}", f"{hata}\nDüzeltince queue.json'da bu videonun error satırını sil.")
        kalan = sum(not (x.get("published") or x.get("error")) and bool(x.get("vote") or x.get("date", bugun) >= bugun)
                    for x in videolar)
        if kalan <= kuyruk.get("az", 3):  # "az": -1 yazılırsa bu uyarı gelmez
            uyar("Kuyruk bitiyor", f"{kalan} video kaldı. Yenilerini Releases'a yükle, queue.json'a ekle.")
        return yaz(f"Kuyrukta {kalan} video kaldı.")

    if atla:
        raise Dur("Üst üste videolar paylaşılamadı:\n" + "\n".join(f"{a}: {h}" for a, h in atla.items()))
    raise Dur("Kuyrukta paylaşılacak video kalmadı. Yenilerini Releases'a yükle, queue.json'a ekle.")


if __name__ == "__main__":
    try:
        calistir()
    except (Dur, VideoHatasi, Gecici) as e:
        uyar("Reels paylaşılamadı", str(e))
        sys.exit(1)
