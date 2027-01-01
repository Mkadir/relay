# Relay

Relay bir nechta Telegram botining xabarlari va fayllarini bitta panelda jamlaydi.
Har bir botning tarixini alohida tiklash va fayl yuklamalarini boshqarish mumkin.
Botlar odatdagi polling rejimida ishlashda davom etadi.

## O‘rnatish

Python 3.11+, Node.js 22+ va Docker Compose kerak. Loyiha ildizida quyidagi buyruqlarni bajaring.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r backend/requirements.txt
npm install
cp -n .env.example backend/.env
docker compose up -d postgres
```

## Sozlash

`backend/.env` faylida quyidagi qiymatlarni kiriting.

| O‘zgaruvchi | Qiymat |
| --- | --- |
| `ADMIN_API_KEY` | Panelga kirish uchun maxfiy kalit |
| `ENCRYPTION_KEY` | Bot tokenlari va sessiyalarini shifrlash uchun 64 belgili hex kalit |
| `TELEGRAM_API_ID`, `TELEGRAM_API_HASH` | [my.telegram.org](https://my.telegram.org) orqali olinadi. Paneldagi “Sozlamalar”da ham kiritish mumkin. Paneldagi qiymatlar ustun turadi. |

Har bir kalit uchun quyidagi buyruqni alohida bajaring.

```sh
.venv/bin/python -c 'import secrets; print(secrets.token_hex(32))'
```

**`ENCRYPTION_KEY` nusxasini xavfsiz joyda saqlang.** Kalit yo‘qolsa, saqlangan tokenlar va sessiyalarni ochib bo‘lmaydi.

Lokal Docker bazasi uchun [`.env.example`](.env.example) dagi `DATABASE_URL` mos keladi.

## Ishga tushirish

Backend va panelni ikkita alohida terminalda ishga tushiring.

```sh
# 1-terminal
.venv/bin/python backend/app.py
```

```sh
# 2-terminal
npm run dev
```

[Panelni oching](http://localhost:5173), `ADMIN_API_KEY` bilan kiring va birinchi botni tokeni orqali qo‘shing.
API manzili — `http://127.0.0.1:3001`.

## Qo‘llanmalar

- [Xabarlar, tarixni tiklash va fayl yuklamalari](docs/foydalanish.md)
- [Bazani ko‘chirish, yangilash va testlar](docs/texnik-xizmat.md)
- [Relay arxitekturasi](docs/2026-12-15-relay-dizayn.md)
