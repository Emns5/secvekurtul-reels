"""Kuyruktaki sıradaki videoyu Instagram'da Reels olarak paylaşır.

MOD=zamanli : her günkü otomatik çalışma. Videoyu önceden hazırlar, PAYLASIM_SAATI gelince yayınlar.
MOD=paylas  : sıradaki videoyu beklemeden yayınlar.
MOD=deneme  : hiçbir şey yayınlamaz. Token'ı, hesabı, linkleri ve Instagram'ın videoyu işlemesini dener.
"""
import base64
import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests
from cryptography.fernet import Fernet, InvalidToken

SURUM = "v26.0"
TURKIYE = ZoneInfo("Europe/Istanbul")
KUYRUK = Path("queue.json")
TOKEN_DOSYASI = Path("token.enc")  # yenilenen token, şifreli

MOD = os.getenv("MOD", "deneme")
PAYLASIM_SAATI = os.getenv("PAYLASIM_SAATI", "08:00")
IG_ID = os.getenv("IG_USER_ID", "").strip()
ILK_TOKEN = os.getenv("IG_ACCESS_TOKEN", "").strip()
REPO = os.getenv("GITHUB_REPOSITORY", "")
DAL = os.getenv("GITHUB_REF_NAME", "main")
ACTIONS = os.getenv("GITHUB_ACTIONS") == "true"
GECICI_KODLAR = {-1, 1, 2, 4, 17, 32, 341, 613, 9007}  # sunucu hatası, hız sınırı, "henüz hazır değil"

token = ILK_TOKEN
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


def uyar(baslik, metin):
    """Repoda uyarı (Issue) açar, GitHub bunu e-posta olarak yollar."""
    metin = yaz(f"UYARI: {baslik}\n{metin}").split("\n", 1)[1]
    if not (ACTIONS and os.getenv("GITHUB_TOKEN")):
        return
    adres = f"https://api.github.com/repos/{REPO}/issues"
    kimlik = {"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}", "Accept": "application/vnd.github+json"}
    try:
        acik = requests.get(adres, params={"state": "open", "per_page": 100}, headers=kimlik, timeout=30).json()
        if not any(i["title"] == baslik for i in acik):
            requests.post(adres, headers=kimlik, timeout=30, json={
                "title": baslik, "assignees": [REPO.split("/")[0]],
                "body": f"{metin}\n\nSorunu çözünce bu uyarıyı kapat (Close issue). Çalışmanın kaydı: "
                        f"https://github.com/{REPO}/actions/runs/{os.getenv('GITHUB_RUN_ID')}"})
    except (requests.RequestException, ValueError, TypeError, KeyError):
        yaz("Uyarı açılamadı, yukarıdaki mesaja bak.")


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
    """Bugüne tarih verilmiş video varsa o, yoksa sıradaki tarihsiz video."""
    bugun = simdi().date().isoformat()
    adaylar = [v for v in videolar if not (v.get("published") or v.get("error") or v["video"] in atla)]
    return next((v for v in adaylar if v.get("date") == bugun), None) or \
        next((v for v in adaylar if not v.get("date")), None)


# ------------------------------------------------------------ video

def video_linki(ad):
    release = kuyruk_oku().get("release", "videolar")
    return ad if ad.startswith("http") else f"https://github.com/{REPO}/releases/download/{release}/{quote(ad)}"


def kapak_linki(ad):
    return ad if ad.startswith("http") else f"https://raw.githubusercontent.com/{REPO}/{DAL}/kapaklar/{quote(ad)}"


def link_bak(adres):
    """Link açılıyorsa yönlendirmeden sonraki son adresi, açılmıyorsa None döndürür."""
    try:
        with requests.get(adres, stream=True, timeout=60) as y:
            return y.url if y.status_code == 200 else None
    except requests.RequestException:
        return None


def hazirla(v):
    """Videoyu Instagram'a verir, işlenmesini bekler, yayına hazır konteynerin numarasını döndürür."""
    link = video_linki(v["video"])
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


# ------------------------------------------------------------ ana akış

def hesap_kontrolu():
    """Token gerçekten bu Instagram hesabına mı ait?"""
    if ESKI_TUR:
        ben = api("GET", "me", fields="user_id,username")
        ben = ben["data"][0] if "data" in ben else ben
        if str(ben.get("user_id")) != IG_ID:
            raise Dur(f"IG_USER_ID yanlış. Bu token @{ben.get('username')} hesabının, numarası {ben.get('user_id')}.")
    else:
        ben = api("GET", IG_ID, fields="username")
    yaz(f"Hesap: @{ben.get('username')}")


def deneme_kontrolu(videolar):
    bekleyen = [v for v in videolar if not v.get("published")]
    linkler = [video_linki(v["video"]) for v in bekleyen] + [kapak_linki(v["cover"]) for v in bekleyen if v.get("cover")]
    eksik = [a for a in linkler if not link_bak(a)]
    yaz(f"Kuyrukta {len(bekleyen)} video var. " + (f"Bulunamayan {len(eksik)} dosya:\n" + "\n".join(eksik) if eksik
                                                    else "Bütün dosyalar yerinde."))


def calistir():
    if not (IG_ID and ILK_TOKEN):
        raise Dur("Secrets eksik. Adları birebir IG_ACCESS_TOKEN ve IG_USER_ID olmalı.")
    token_hazirla()
    hesap_kontrolu()
    videolar = kuyruk_oku()["videos"]
    if MOD == "deneme":
        deneme_kontrolu(videolar)

    atla = {}
    while len(atla) < 3:
        bugun = simdi().date().isoformat()
        if MOD == "zamanli" and any(v.get("by") == "zamanli" and v["published_at"].startswith(bugun)
                                    for v in videolar if v.get("published_at")):
            return yaz("Bugünün videosu zaten paylaşılmış.")
        v = siradaki(videolar, atla)
        if not v:
            break
        ad = v["video"]
        yaz(f"Sıradaki video: {ad}")
        if v.get("container_id") and MOD != "deneme" and yayinlandi_mi(v["container_id"]):
            # Önceki çalışma yayınlamış ama kaydedememiş: yeniden yayınlama, yalnızca işaretle.
            g = son_gonderi()
            an = datetime.strptime(g["timestamp"], "%Y-%m-%dT%H:%M:%S%z").astimezone(TURKIYE).isoformat()
            videolar = kaydet(ad, "Paylaşılmıştı", published=True, published_at=an, by=MOD,
                              media_id=g["id"], permalink=g.get("permalink"), container_id=None)
            continue
        try:
            konteyner = hazirla(v)
            if MOD == "deneme":
                return yaz("DENEME BAŞARILI. Instagram videoyu aldı ve işledi, hiçbir şey yayınlanmadı.")
            kaydet(ad, "Hazır", container_id=konteyner)
            if MOD == "zamanli":
                saat, dakika = map(int, PAYLASIM_SAATI.split(":"))
                kalan = (simdi().replace(hour=saat, minute=dakika, second=0, microsecond=0) - simdi()).total_seconds()
                if kalan > 0:
                    yaz(f"Video hazır, saat {PAYLASIM_SAATI} bekleniyor.")
                    time.sleep(min(kalan, 3600))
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
        videolar = kaydet(ad, "Paylaşıldı", published=True, published_at=an, by=MOD,
                          media_id=medya, permalink=link, container_id=None)
        yaz(f"PAYLAŞILDI: {ad} {link or ''}")
        if v.get("first_comment"):
            try:
                api("POST", f"{medya}/comments", deneme=2, message=v["first_comment"])
            except (Dur, VideoHatasi, Gecici) as e:
                yaz(f"İlk yorum yazılamadı, token'da manage_comments izni gerekiyor: {e}")
        for bozuk, hata in atla.items():  # başka video çıktıysa sorun bu dosyalarda, bir daha denenmez
            videolar = kaydet(bozuk, "Atlandı", error=hata)
            uyar(f"Atlanan video: {bozuk}", f"{hata}\nDüzeltince queue.json'da bu videonun error satırını sil.")
        kalan = sum(not (x.get("published") or x.get("error")) and x.get("date", bugun) >= bugun for x in videolar)
        if kalan <= 3:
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
