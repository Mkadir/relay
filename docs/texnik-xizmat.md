# Relay’ga texnik xizmat

Buyruqlarni loyiha ildizida bajaring.

## PostgreSQL

PostgreSQL ma’lumotlari Docker volume’da saqlanadi. `docker compose down` xizmatni to‘xtatadi va ma’lumotlarni saqlab qoladi.

## SQLite bazasini ko‘chirish

Eski SQLite bazasi bo‘lsa, Relay’ni to‘xtatib, PostgreSQL’ni ishga tushiring va yangi driver’ni o‘rnating.
Migratsiya SQLite faylini faqat o‘qish uchun ochadi. PostgreSQL’dagi mos jadvallar bo‘sh bo‘lishi kerak.

```sh
docker compose up -d postgres
.venv/bin/python -m pip install -r backend/requirements.txt
.venv/bin/python backend/migrate_sqlite_to_postgres.py backend/data.sqlite \
  --database-url postgresql://relay:relay@localhost:5432/relay
```

SQLite faylingiz boshqa joyda bo‘lsa, buyruqdagi `backend/data.sqlite` yo‘lini almashtiring.
Skript `bots`, `users`, `messages` va `updates` jadvallarini talab qiladi. Eski sxemada qo‘shimcha
jadvallar yetishmasa, ularning nomlarini ko‘rsatadi. Noma’lum jadval yoki ustun, majburiy ustun
yetishmasligi va takroriy kalitlar migratsiyani to‘xtatadi. Xabar va update takrorlari sonini
tekshirib, manbaning nusxasida hal qiling. Skript 500 qatorli paketlarda ko‘chiradi va
tranzaksiyani saqlashdan oldin har bir jadvaldagi qatorlar sonini solishtiradi.
`message_cursor` dan yaratilgan qo‘shimcha kursorlar ham yakuniy hisobga kiradi.

macOS’da ikkalasini qayta ishga tushirish uchun `restart-relay.command` ni ikki marta bosing
(loglar: `backend/relay.log`, `frontend/vite.log`).

Panelda admin kalitini kiriting va “Bot ulash” orqali BotFather tokenini qo‘shing. Bot o‘z kodida
hech qanday o‘zgarishsiz ishlashda davom etadi.

Oldingi `backend/.env` faylida `DB_FILE` bo‘lsa, PostgreSQL’ga o‘tishda uni olib tashlab,
`DATABASE_URL` qatorini kiriting.

## Panel va API’ni yangilash

Backend kutubxonalarini `backend/requirements.txt` orqali yangilang va panelni shu versiyadan
yig‘ing. PostgreSQL ulanishlari tekshiriladi va uzilgan ulanishlar almashtiriladi. Yangi ustun
va indekslar birinchi ishga tushishda yaratiladi. Katta arxivda buning uchun vaqt ajrating.

- `POST /api/bots/{bot_id}/send` va `POST /api/broadcasts` uchun `request_id` majburiy.
  Har bir yangi yuborish uchun UUID tanlang. Javob olinmasa aynan shu kalit va so‘rovni
  qaytaring. Boshqa mazmun bilan shu kalitni ishlatish HTTP 409 qaytaradi.
- Ommaviy yuborishdan oldin `POST /api/broadcasts/preview` ga `bot` va `audience` ni yuboring.
  Tasdiqlangan javobdagi `audience_version` ni kampaniya so‘roviga kiriting. Qabul qiluvchilar
  almashsa, API HTTP 409 qaytaradi. Yangi ro‘yxatni tekshirib, qayta tasdiqlang.
- `GET /api/conversations?paged=true&limit=100&offset=0` javobida `items`, `total` va
  `unanswered` bor. Suhbatni yopishda `POST /api/conversations/{bot_id}/{user_id}/resolve`
  ga `resolved=true` va ko‘rilgan oxirgi kiruvchi xabarning `message_id` qiymatini yuboring.
- Faol foydalanuvchi hisobida tanlangan davrda xabar yozgan har bir odam bir marta sanaladi.
  Yangilar shu doirada birinchi marta yozgan odamlardir. Grafik `range_start` dan boshlanib,
  `range_end` gacha davom etadi. Oxirgi chegara keyingi davrga kiradi.

## Testlar

```sh
.venv/bin/python -m pip install -r backend/requirements-dev.txt
.venv/bin/python -m pytest backend/tests
```

PostgreSQL testlari uchun `RELAY_TEST_DATABASE_URL` ni alohida sinov bazasining PostgreSQL
URL manziliga o‘rnating. Har bir test alohida vaqtinchalik sxema yaratib, oxirida uni o‘chiradi.
Bu o‘zgaruvchi berilmasa PostgreSQL testlari o‘tkazib yuboriladi.

Brauzer testlari yig‘ilgan panelni sinov API javoblari bilan ochadi. Haqiqiy bot kerak emas.

```sh
npm run build
.venv/bin/python -m pip install 'playwright>=1.45'
.venv/bin/python -m playwright install chromium
.venv/bin/python frontend/tests/panel_e2e.py -v
```

O‘rnatilgan Chrome bilan sinash uchun `RELAY_BROWSER_CHANNEL=chrome` ni belgilang.

## Polling’ga tegmasligini tekshirish

`tools/split_test.py` — yangi test bot bilan bir vaqtda oddiy Bot API poller va Relay’ning pull-only
sessiyasini ishga tushiradi va polling birorta update yo‘qotmaganini o‘lchaydi:

```sh
set -a; source backend/.env; set +a
BOT_TOKEN='...' API_ID=$TELEGRAM_API_ID API_HASH=$TELEGRAM_API_HASH SENT=40 .venv/bin/python tools/split_test.py
```

Faqat yangi test bot bilan ishlating.

Panel ko‘rinishini tekshirish uchun [Playwright yo‘riqnomasini](../frontend/tests/layout.md) ko‘ring.
