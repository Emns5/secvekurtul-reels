# Günlük Reels

Her gün Türkiye saatiyle 19.00'da `queue.json`'daki sıradaki videoyu @secvekurtul hesabında paylaşır. Oylamalı bölümlerde yorumlardaki oyları sayar, kazanan hâli çıkarır.

## Yeni video eklemek

1. **Releases > videolar > Edit** (kalem) ile videoyu sürükle, **Update release**'e bas. Dosya adında boşluk ve Türkçe harf olmasın.
2. Kapağı varsa `kapaklar` klasörüne yükle (JPG, 1080x1920).
3. `queue.json`'ın sonuna ekle. Bir önceki `}` işaretinden sonra virgül koymayı unutma.

```json
{
  "video": "dosya_adi.mp4",
  "cover": "dosya_adi.jpg",
  "caption": "Açıklama ve #etiketler",
  "first_comment": "İlk yorum",
  "published": false
}
```

| Alan | Ne işe yarar |
| --- | --- |
| `video` | Releases'taki dosyanın adı. Başka yerdeyse tam `https://...mp4` linki de olur. |
| `cover`, `first_comment` | İsteğe bağlı. |
| `date` | İsteğe bağlı. `"2026-12-31"` yazarsan video yalnızca o gün çıkar, o gün geçerse atlanır. |
| `ai_label` | Yazmazsan AI etiketi eklenir. Yapay zekâ kullanılmayan video için `false` yaz. |
| `vote` | Oylamalı bölüm, aşağıda. |
| `published` ve sonrası | Sistem doldurur. |

## Oylamalı bölüm

```json
{
  "video": "bolum_3.mp4",
  "date": "2026-12-30",
  "vote": {
    "post": "https://www.instagram.com/p/KOD/",
    "options": { "A": ["aç", "açsın"], "B": ["açma", "açmasın"] },
    "video": "bolum_3_{oy}.mp4"
  }
}
```

- `post`: oyların yazıldığı gönderinin linki, ya da kuyruktaki önceki bölümün adı (`"bolum_2.mp4"`).
- `options`: seçenekler ve onların yerine geçen sözler. `"iller"` yazarsan 81 il ve plaka kodu sayılır, `except` sayılmayacak illerdir.
- `video`: `{oy}` yerine kazanan yazılır. Önceki bir bölümde çıkan seçenek de girebilir: `"bolum_4_{bolum_3}_{oy}.mp4"`.
- `until`: isteğe bağlı bitiş saati. Yazmazsan oylama, gönderi çıktıktan sonraki gün 20.00'de biter. İlk yorumda `{oylama_sonu}` yazan yere bu tarih gelir.
- `caption` her seçenek için ayrı olabilir: `{ "A": "...", "B": "..." }`.
- `parts` ve `audio`: isteğe bağlı. Kazananın dosyası yüklü değilse sistem onu Releases'taki bu parçaları ekleyerek yapar. Parçalar aynı ayarla kodlanmış `.ts`, ses `.m4a` olmalı.

Kişi başı ilk oy sayılır, hesabın kendi yorumu sayılmaz, eşitlikte ilk oyu alan kazanır. Hiç oy yoksa ya da kazananın dosyası yüklü değilse o akşam sıradaki video çıkar, bölüm ilk boş akşama kalır.

## Saati değiştirmek

`.github/workflows/daily_reels.yml` içinde üç yer. 21.00 için: `35 18` yerine `35 20`, `20 19` yerine `20 21`, `"19:00"` yerine `"21:00"`. `saat.yml`'ın sonundaki `1730` da paylaşımdan bir buçuk saat önce olmalı: `1930`.

## Saat işi

GitHub'ın zamanlayıcısı saatlerce gecikebildiği için saati `saat.yml` tutar: `bir-saat` ortamında 60 dakika bekler, sonraki çalışmasını kurar, akşamsa Günlük Reels'i başlatır. **Actions > Saat** içinde her zaman bir tane *Waiting* çalışma görünmeli. Yoksa **Run workflow** ile yeniden başlat. **Settings > Environments > bir-saat** içindeki *Wait timer* 60 kalmalı.

## Token

`EAA` ile başlayan token'ın süresi dolmuyor. `IG` ile başlayan 60 günlük, onu sistem haftada bir kendisi yeniler ve `token.enc` içinde şifreli saklar. İkisini de kimseyle paylaşma, süresi dolmuş olsa bile.

Bir sorun çıkarsa repoda **Issue** açılır ve GitHub sana e-posta yollar. Yeni token aldığında `IG_ACCESS_TOKEN`'ı değiştirmen yeter.
