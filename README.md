# Günlük Reels

Her gün Türkiye saatiyle 08.00'de `queue.json`'daki sıradaki videoyu @secvekurtul hesabında paylaşır.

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
| `published` ve sonrası | Sistem doldurur. |

## Saati değiştirmek

`.github/workflows/daily_reels.yml` içinde üç yer. 20.00 için: `35 7` yerine `35 19`, `20 8` yerine `20 20`, `"08:00"` yerine `"20:00"`.

## Token

`EAA` ile başlayan token'ın süresi dolmuyor. `IG` ile başlayan 60 günlük, onu sistem haftada bir kendisi yeniler ve `token.enc` içinde şifreli saklar. İkisini de kimseyle paylaşma, süresi dolmuş olsa bile.

Bir sorun çıkarsa repoda **Issue** açılır ve GitHub sana e-posta yollar. Yeni token aldığında `IG_ACCESS_TOKEN`'ı değiştirmen yeter.
