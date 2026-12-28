# 🤖 Fortuna-bot

Fortuna Biznes mikromoliya tashkilotining Telegram boti: kredit turlari, kalkulyator, filiallar,
valyuta kursi, vakansiyalar, reklama nazorati, kassa hisobotlari va bosh admin uchun web panel.

Bitta kod ikki joyda ishlaydi (farqi faqat `BOT_TOKEN`):
**@gallaorol_fbbot** (render.com) va **@fortunakredit_bot** (koyeb.com).

## Tuzilishi

```
main.py            kirish nuqtasi: routerlar, Redis qulfi, rejalashtirilgan ishlar
keep_alive.py      health-check (/ , /health) + /panel va /web sahifalari
core/              config, Supabase (db), media ombori, sozlamalar, rollar, referal, qulflar
handlers/          bot bo'limlari (start, products, filial, editor, reklama, panel, ...)
web/               bosh admin paneli (panel.py + panel.html), foydalanuvchi sahifasi (cabinet.py + cabinet.html)
kassa/ konvertatsiya/ konveyer/   alohida modullar
sql/bot_schema.sql Supabase jadvallari (bir marta SQL Editor'da ishga tushiriladi)
tools/migrate_sheets_to_supabase.py   Google Sheets → Supabase bir martalik ko'chirish
temp/              eski rasmlar (media omborida kalit bo'lmasa zaxira sifatida)
```

## Muhit o'zgaruvchilari

| Nomi | Izoh |
|---|---|
| `BOT_TOKEN` | Bot tokeni |
| `ADMIN_ID` | Bosh admin — barcha qo'shish/tahrirlash/o'chirish faqat shunda |
| `ADMINS` | Qo'shimcha adminlar (vergul bilan), faqat ko'rish huquqi |
| `JOB_ID`, `BOSS_ID`, `GROUP_ID` | Scoring xodimi, kassa rahbari, reklama guruhi |
| `MEDIA_CHANNEL_ID` | Rasm/video ombori — yopiq kanal (ikkala bot ham admin) |
| `SUPABASE_URL`, `SUPABASE_SERVICE_KEY` | Supabase (service_role kaliti — faqat serverda) |
| `UPSTASH_REDIS_REST_URL`, `UPSTASH_REDIS_REST_TOKEN` | Qulflar (ixtiyoriy, tavsiya etiladi) |
| `SHARED_JOBS` | `1` — umumiy ishlar shu servisda, `0` — hech qachon, bo'sh — Redis qulfi hal qiladi |
| `PUBLIC_URL` | Panel manzili (ixtiyoriy: Render/Koyeb manzili avtomatik aniqlanadi) |
| `PANEL_SECRET` | Panel imzosi uchun qo'shimcha maxfiy so'z (ixtiyoriy) |
| `GOOGLE_CREDENTIALS_B64` | Faqat kassa Sheets sinxroni va ko'chirish skripti uchun |

## Birinchi ishga tushirish

1. Supabase SQL Editor'da `sql/bot_schema.sql` ni ishga tushiring.
2. Yopiq kanal oching, ikkala botni **admin** qiling, ID sini `MEDIA_CHANNEL_ID` ga yozing.
3. Ma'lumotlarni ko'chiring:
   `python tools/migrate_sheets_to_supabase.py` (sinov) → `--apply` → `--apply --media`.
4. Ikkala servisni qayta deploy qiling.

## Testlar

```
pip install -r requirements-dev.txt
python -m pytest -q
```

GitHub'ga har yuklashda o'zi ishlaydi (`.github/workflows/tests.yml`). Testlar haqiqiy bazaga va Telegramga ulanmaydi.

## Bosh admin buyruqlari

- `/web` — hamma uchun, menyuda ko'rsatilmaydi: bosh adminga panel, boshqalarga o'z sahifasi (xodimga Scoring bilan). Havola shaxsiy, 5 daqiqa, bir martalik.
- Har kuni 08:00 da bosh adminga kecha botga qo'shilgan va chiqib ketganlar ro'yxati keladi (`handlers/members.py`; kunlik hisobot yoqilgan bo'lsa).
- `/panel` — web panel havolasi (5 daqiqa, bir martalik). `/panel_yopish` — barcha sessiyalarni yopish.
- `/tahrir` — kredit turlari, filiallar, telefonlar, matnlar, rasmlar, sozlamalarni bot ichida tahrirlash.
- `/job` — vakansiyalar, `/broadcast`, `/xabar`, `/chanel`, `/reklama_reyting`, `/kassa`, `/hisobot` va boshqalar.
- **Baza zaxirasi** — haftada bir marta (07:30) va `/download` → "💾 Zaxira nusxa" orqali: butun baza bitta zip'da faqat bosh adminning shaxsiy chatiga keladi (`core/backup.py`). Tiklash: zip ichidagi `OQING.txt`. Baza 400 MB dan oshsa ogohlantiradi (Supabase bepul limiti 500 MB).
- `/tanlov_sozlama` — haftalik reklama tanlovi (beta, standart holatda o'chiq). Yopiq guruhda `/tanlov_guruh` (tasdiq bosh adminning shaxsiy chatida; ulangach buyruq menyudan olinadi va qulflanadi), keyin "🧪 Sinov" yoki "🟢 Yoqish". Xodim: `/tanlov`, boshliq: `/baholash`, `/goliblar` (o'tgan g'oliblar). Natijalar panelda: "🎯 Tanlov" bo'limi. Hafta yakunlangach g'oliblarga QR-kodli sertifikat beriladi (`core/cert.py`, tekshirish sahifasi `/certs/<id>` — `web/certs.py`).
- Rasm almashtirish: kanalga `#pensiya #almashtir` izohi bilan yangi rasm joylang.

## Kalkulyator limiti

`/kredit` kalkulyatori har foydalanuvchiga 1 marta tekin, keyin har bir taklif qilingan
(telefonini tasdiqlagan) odam uchun +3 imkoniyat. Sonlar `/tahrir → Sozlamalar` dagi
`calc_free` va `calc_per_ref` da o'zgaradi. Taklif havolasi: `/taklif`.
Kredit turlari ichidagi kalkulyatorlar cheklanmagan.
