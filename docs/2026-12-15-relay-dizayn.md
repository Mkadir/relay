# Relay — dizayn hujjati

Sana: 2026-12-15. Holat: tasdiqlanmagan loyiha (muhokama uchun).

## 1. Maqsad va sabab

Har xil kutubxonalarda yozilgan, polling rejimida ishlab turgan bir nechta Telegram botidan
keladigan ma'lumotni bitta tizimga yig'ish: har bot uchun foydalanuvchilar, xabarlar va
update'lar. Ustiga admin paneli — suhbatlarni ko'rish va javob yozish.

Qat'iy shart: ishlab turgan botlarning kodiga va ishlashiga tegmaslik.

## 2. Maqsad emas (non-goals)

- Botlarning biznes mantig'ini ko'chirish yoki almashtirish.
- Bot API'ni to'liq almashtiradigan shlyuz qurish (hozircha).
- Media fayllarni avtomatik yuklab olish.
- Real vaqt kafolati (sekundlarcha kechikish qabul qilinadi).

## 3. Buzilishi mumkin bo'lmagan shart (anti-goal)

Agar yechim ishlab turgan botlardan bitta ham update o'g'irlasa — yechim muvaffaqiyatsiz,
qolgan hamma imkoniyat qanchalik yaxshi bo'lmasin.

## 4. Cheklovlar (tekshirilgan)

- Telegram bot update'larini bir nechta iste'molchiga nusxalab bermaydi. Parallel
  sessiyalarda har bir update faqat bitta faol sessiyaga, tasodifiy tanlab yetkaziladi
  (core.telegram.org/api/updates).
- Bot o'zi yuborgan xabarlar uchun push update olmaydi; Bot API ularni umuman yetkazmaydi.
- `pts` butun akkaunt bo'ylab yagona ketma-ketlik va hamma sessiya uni bo'lishadi.
  Shuning uchun `updates.getDifference` push'dan mustaqil ravishda hammasini qaytaradi.
- `getDifference` — o'qish amali; u boshqa sessiyadan update "yeb qo'ymaydi".

## 5. Ko'rib chiqilgan yondashuvlar

### A. MTProto push tinglovchi (dastlabki prototip)
Push'ga tayanadi. Polling bilan update bo'lishadi — anti-goal'ni buzadi. Rad etildi.

### B. Bot API shlyuzi
Har bot API manzili hub'ga qaratiladi. To'liq, ikki yo'nalishli, kutubxonadan mustaqil.
Lekin har botda bitta konfiguratsiya satri o'zgaradi va hub kritik yo'lda turadi.
Zaxira variant sifatida saqlanadi.

### C. MTProto pull (getDifference) — TANLANDI
`receive_updates=False` bilan MTProto sessiyasi push olmaydi, demak polling'ga umuman
tegmaydi. Ma'lumot `updates.getDifference` orqali o'z kursori bilan tortib olinadi.
Botlarda nol o'zgarish.

Sababi: anti-goal'ni buzmaydi va botlarga tegmaslik shartini ham saqlaydi.

Savdolashuv: kechikish sekundlarda o'lchanadi, guruh/kanallar uchun alohida mexanizm
(`getChannelDifference`) kerak, va `getDifference` ning o'zi sessiyani push'ga obuna
qilib qo'ymasligi tekshirilishi shart (6-bo'lim).

## 6. Ochiq savollar — qurishdan oldin hal qilinadi

1. `updates.getDifference` chaqirig'i sessiyani push oluvchi qilib qo'yadimi?
   Agar ha bo'lsa, `receive_updates=False` aylanib o'tiladi va C yondashuvi o'ladi.
2. `getDifference` botning o'z chiquvchi xabarlarini (`message.out`) qaytaradimi?
   Agar ha — Bot API hech qachon bera olmaydigan ma'lumot qo'lga kiradi.

Ikkalasi bitta tajriba bilan hal bo'ladi: `receive_updates=False` + reconcile, yonida
haqiqiy poller, 40 ta raqamlangan xabar. O'lchanadi: poller nechtasini oldi, hub
nechtasini oldi, `out` xabarlar keldimi.

## 7. Arxitektura

Telegram serveridan ikkita mustaqil yo'l, ular hech qayerda kesishmaydi:

    Telegram
      |-- Botlaringiz (polling, o'zgarmagan)
      '-- Relay hub: Puller -> Writer -> Baza -> API va panel

Hub ichidagi qismlar:

- **Puller** — har bot uchun bitta vazifa. Kursorni (`pts`, `date`, `qts`) bazadan oladi,
  `getDifference` chaqiradi, natijani navbatga qo'yadi, kursorni suradi.
  Moslashuvchan interval: diff to'la bo'lsa 0.25s, bo'sh bo'lsa 15-30s gacha cho'ziladi,
  har bot uchun tasodifiy siljish bilan (bir vaqtda urilmasin).
- **Writer** — har bir botda jonli oqim va tarix uchun alohida `asyncio.Queue` ishlatadi.
  Jonli xabarlar va javoblar bir guruh ishchi oqimlarda, tarix va media esa boshqasida
  yoziladi. Ikkala guruhning PostgreSQL ulanishlari alohida.
- **Baza** — xabarlar, foydalanuvchilar, kursorlar, bo'shliqlar, outbox, metrikalar.
- **Outbox worker** — chiquvchi xabarlar navbati, token-bucket limiter va FloodWait qayta
  urinishi bilan.
- **API va panel** — FastAPI (o'qish uchun alohida ulanish) va React.

## 8. Tuzatiladigan muammolar

### To'g'rilik

| Muammo | Tuzatish |
|---|---|
| `receive_updates` default `True`, push handler'lar yoqilgan — polling'dan o'g'irlaydi | `receive_updates=False`, `events.Raw` va `events.NewMessage` olib tashlanadi |
| Bitta xabar ikki yo'ldan kelib, dedup tasodifga tayanadi | Yagona kirish yo'li; `UNIQUE(bot_id, user_id, message_id)` + `ON CONFLICT` |
| `DifferenceTooLong` jimgina ma'lumot yo'qotadi | `gaps` jadvaliga yozuv; panel "bu yerda ma'lumot yetishmaydi" deb ko'rsatadi |
| Guruh va kanallar umuman qamrab olinmagan | `getChannelDifference` va har kanal uchun alohida kursor |
| Kursor `qts=0` dan boshlanishi mumkin | Doim `updates.getState` dan olinadi |

### Ishlash

| Muammo | Tuzatish |
|---|---|
| Sekin yozuv boshqa botlarni kutdiradi | Har botga ikki navbat, jonli oqim va tarixga alohida resurslar |
| Har update uchun alohida tranzaksiya | Paketlab yozish (vaqt yoki hajm chegarasi bilan) |
| Bitta ulanish o'qish va yozish uchun | Yozuvga bitta, o'qishga alohida ulanish |
| Qat'iy 5 soniyalik interval | Moslashuvchan interval va siljish |

### Ma'lumot modeli

| Muammo | Tuzatish |
|---|---|
| TL BLOB qidirib bo'lmaydi va Telethon layer'iga bog'langan | Normallashtirilgan JSON; xohlasa yoniga xom bayt va `layer` ustuni |
| Retention yo'q, `updates` cheksiz o'sadi | Bot bo'yicha saqlash muddati, eski ma'lumot JSONL arxivga |
| SQLite shifti | Sxema Postgres'ga ko'chishga tayyor bo'lsin; o'tish chegarasi oldindan belgilansin |

### Qaror: har bot uchun alohida jadval emas

Siz `bot1users`, `bot1updates` ko'rinishini aytgandingiz. Men buni **bitta sxema +
`bot_id` ustuni** qilishni taklif qilaman. Sabab: panel botlar bo'ylab qidirish va
taqqoslash qiladi, alohida jadvallarda har migratsiya N marta takrorlanadi va har
so'rov dinamik SQL bo'lib qoladi. "Har bot alohida" ko'rinishi UI darajasida beriladi.
Bu mening qarorim, sizniki emas — rozi bo'lmasangiz aytasiz.

## 9. Bosqichlar

**0. O'lchash.** `receive_updates=False`, push handler'lar olib tashlanadi, tajriba
o'tkaziladi. To'siq: 6-bo'limdagi 1-savolga javob "ha" bo'lsa, to'xtaymiz va B ga qaytamiz.

**1. Poydevor.** UNIQUE va ON CONFLICT; navbat va writer; moslashuvchan interval;
`gaps` jadvali; TL BLOB o'rniga JSON; kursor `getState` dan.

**2. Qamrov.** Guruh va kanallar; media metama'lumoti; FTS5 qidiruv.

**3. Ishonchlilik.** Outbox va limiter; metrikalar va sog'liq ko'rsatkichlari; ogohlantirish.

**4. Mahsulot.** Rollar va audit; teg va izohlar; analitika; eksport; tarixni backfill.

## 10. Quruvchiga qoldiriladi

- Navbat hajmi va paket chegaralarining aniq qiymatlari.
- Postgres'ga o'tish chegarasining aniq raqami.
- Panelning vizual dizayni.

## 11. Tizim dizayni — batafsil

### 11.1 Jarayonlar

Bitta Python jarayoni, bitta event loop, to'rt xil vazifa:

| Vazifa | Soni | Ish |
|---|---|---|
| Puller | har bot (va har kanal) uchun bitta | `getDifference` / `getChannelDifference`, kursor, moslashuvchan interval |
| Writer | har bot uchun ikkita | jonli xabarlarni kursor bilan, tarix paketini tiklash hisoblagichlari bilan saqlaydi |
| Outbox | har bot uchun bitta | chiquvchi xabarlar, token-bucket (~25/s global, 1/s har chat), FloodWait kutish |
| Broadcaster | bitta | yangi yozuvlarni SSE obunachilariga tarqatadi |

Bot uzilganda avval ishlab turgan vazifalar to'xtatiladi. Boshlangan tranzaksiyalar
tugagach, navbatlar yopiladi. Qayta ulanishda saqlangan kursorlar ishlatiladi.

### 11.2 Ma'lumot modeli

```sql
bots(id, name, telegram_id UNIQUE, username, token_enc, session_enc,
     status, last_error, created_at)

cursors(bot_id, scope,            -- 'common' yoki 'channel:<id>'
        pts, qts, date, updated_at,
        PRIMARY KEY (bot_id, scope))

users(bot_id, user_id, username, first_name, last_name, lang,
      access_hash, first_seen, last_seen, blocked_at,
      PRIMARY KEY (bot_id, user_id))

chats(bot_id, chat_id, type, title, access_hash,
      PRIMARY KEY (bot_id, chat_id))

messages(id, bot_id, chat_id, message_id,
         user_id, direction,       -- 'in' | 'out'
         sender,                   -- 'user' | 'bot' | 'admin:<id>'
         text, media_type, media_meta_json,
         sent_at, collected_at, edited_at, deleted_at,
         UNIQUE (bot_id, chat_id, message_id))

events(id, bot_id, kind, chat_id, user_id, pts,
       payload_json, raw_tl, layer, collected_at)

gaps(id, bot_id, scope, from_pts, to_pts, started_at, ended_at,
     reason, recovered)

outbox(id, bot_id, chat_id, text, status, attempts,
       not_before, error, admin_id, created_at, sent_message_id)

admins(id, name, key_hash, role)          -- 'owner' | 'operator' | 'viewer'
audit(id, admin_id, action, target, at)
tags(bot_id, user_id, tag)  notes(bot_id, user_id, text, admin_id, at)
messages_fts USING fts5(text, content='messages')
```

Eslatmalar:

- `messages.chat_id` qo'shildi: guruhlar uchun `user_id` va `chat_id` farq qiladi.
  UNIQUE kalit shuning uchun `(bot_id, chat_id, message_id)`.
- `sent_at` (Telegram vaqti) va `collected_at` (hub olgan vaqt) alohida — ularning
  farqi yig'ish kechikishi, panelda ko'rsatiladi.
- `sender` botning o'z javobini admin javobidan ajratadi.
- `events.payload_json` — normallashtirilgan, qidiriladigan. `raw_tl` + `layer`
  ixtiyoriy, faqat tekshiruv uchun.
- Foydalanuvchi bir nechta botda bo'lsa, `user_id` orqali bog'lanadi — panel
  "qaysi botlarda" ko'rsatadi.

### 11.3 API

Hozirgi panel har 3 soniyada 4 ta endpointni so'raydi (`bots`, `users`, `messages`,
`updates`). 10 ta ochiq tab = sekundiga ~13 so'rov, deyarli hammasi o'zgarmagan
ma'lumot. O'rniga:

```
GET  /api/stream                     SSE: message, event, bot_status, gap, outbox
GET  /api/overview?range=24h         ko'rsatkichlar, botlar holati, ogohlantirishlar
GET  /api/conversations?bot=&filter=unanswered|media&q=&cursor=
GET  /api/conversations/{bot}/{chat}/messages?before=&limit=
GET  /api/users/{user_id}            profil, qaysi botlarda, teglar, izoh
GET  /api/events?bot=&kind=&dir=&q=&before=
GET  /api/bots/{id}                  kursor, interval, kechikish, gaps, jurnal
POST /api/bots | /api/bots/{id}/start|stop|token
POST /api/outbox                     { bot, chat, text } -> 202 + outbox id
GET|POST /api/bots/{id}/history      (mavjud) tarixni tiklash
```

Qoidalar: hamma ro'yxat `cursor` bilan sahifalanadi (`OFFSET` emas); panel
birinchi yuklashda GET qiladi, keyin faqat SSE dan yangilanadi; `POST /api/outbox`
darhol javob beradi, natija SSE orqali keladi.

### 11.4 Panel tuzilmasi

Asosiy o'zgarish: bot endi navigatsiyaning yuqori darajasi emas, balki **filtr**.
Hozir har ish botni tanlashdan boshlanadi; tizimning maqsadi esa hamma botni
bitta joyda ko'rish.

| Ekran | Nima uchun |
|---|---|
| Umumiy ko'rinish | Hamma botlar holati, ko'rsatkichlar, ogohlantirishlar, faollik |
| Suhbatlar | Uch panel: ro'yxat (bot belgisi bilan), suhbat, foydalanuvchi profili |
| Foydalanuvchilar | Botlar bo'ylab jadval, teg va qidiruv bo'yicha |
| Hodisalar | Normallashtirilgan update'lar jadvali va JSON tafsiloti |
| Yuborish | Outbox va broadcast |
| Bot sahifasi | Kursor, interval, kechikish, bo'shliqlar, tarix tiklash, jurnal |

Dizayn kanvasi: https://claude.ai/artifact/HhwrBRpJoY3jkNXb5MK9J1
