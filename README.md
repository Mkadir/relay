# Relay

Bir nechta Telegram botining ma’lumotlarini bitta panelga yig‘adi — **botlarning o‘ziga tegmasdan**.
Botlaringiz o‘z polling’ida ishlashda davom etadi; Relay ularning update’larini MTProto orqali
faqat *tortib oladi* va hech narsani “yeb qo‘ymaydi”.

## Qanday ishlaydi

- Har bir bot uchun Telethon sessiyasi `receive_updates=False` bilan ochiladi: Telegram bu sessiyaga
  push yubormaydi, shuning uchun botning `getUpdates` polling’i hamma update’ni oladi.
- Ma’lumot `updates.getDifference` orqali o‘z kursori (`pts`) bilan olinadi. `pts` botning barcha
  sessiyalari uchun bitta ketma-ketlik, shuning uchun push qaysi sessiyaga ketganidan qat’i nazar
  hammasi qaytariladi — botning o‘z javoblari ham.
- Xabarlar, bo‘shliqlar va kursor bitta tranzaksiyada, yagona yozuvchi (`writer.py`) orqali yoziladi:
  kursor saqlanmagan ma’lumotdan oldinga o‘tmaydi, qayta ishga tushganda hech narsa yo‘qolmaydi.
- Telegram qaytarib bera olmagan oraliqlar (`DifferenceTooLong`) `gaps` jadvaliga yoziladi va panelda ko‘rinadi.
- Barcha xabar turlari (rasm, video, ovoz, stiker, fayl, kontakt, joylashuv, so‘rovnoma, xizmat
  xabarlari…) tafsilotlari bilan saqlanadi. Fayllarning o‘zi saqlanmaydi — panel ularni kerak bo‘lganda Telegram’dan oladi.

Batafsil: [`docs/2026-12-15-relay-dizayn.md`](docs/2026-12-15-relay-dizayn.md).

## O‘rnatish

Python 3.11+ va Node.js 22+ kerak.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r backend/requirements.txt
cp .env.example backend/.env
npm install
```

`backend/.env` ichida:

- `TELEGRAM_API_ID`, `TELEGRAM_API_HASH` — [my.telegram.org](https://my.telegram.org) dan
  (ixtiyoriy: ularni panelning “Sozlamalar” sahifasida ham kiritish mumkin — panelda saqlangani ustun turadi)
- `ENCRYPTION_KEY` — `.venv/bin/python -c 'import secrets; print(secrets.token_hex(32))'`
  (bot tokenlari va sessiyalar shu kalit bilan AES-256-GCM’da shifrlanadi; yo‘qotsangiz bazani ochib bo‘lmaydi)
- `ADMIN_API_KEY` — panelga kirish kaliti, uzun tasodifiy qator

## Ishga tushirish

```sh
.venv/bin/python backend/app.py   # backend, 127.0.0.1:3001
npm run dev                       # panel, http://localhost:5173
```

macOS’da ikkalasini qayta ishga tushirish uchun `restart-relay.command` ni ikki marta bosing
(loglar: `backend/relay.log`, `frontend/vite.log`).

Panelda admin kalitini kiriting va “Bot ulash” orqali BotFather tokenini qo‘shing. Bot o‘z kodida
hech qanday o‘zgarishsiz ishlashda davom etadi.

## Testlar

```sh
.venv/bin/python -m pip install -r backend/requirements-dev.txt
cd backend && ../.venv/bin/python -m pytest
```

## Polling’ga tegmasligini tekshirish

`tools/split_test.py` — yangi test bot bilan bir vaqtda oddiy Bot API poller va Relay’ning pull-only
sessiyasini ishga tushiradi va polling birorta update yo‘qotmaganini o‘lchaydi:

```sh
set -a; source backend/.env; set +a
BOT_TOKEN='...' API_ID=$TELEGRAM_API_ID API_HASH=$TELEGRAM_API_HASH SENT=40 .venv/bin/python tools/split_test.py
```

Faqat yangi test bot bilan ishlating.
