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
- Har bir botning ikkita yozish navbati bor. Birida jonli xabarlar va javoblar, ikkinchisida
  eski tarix va media ma’lumotlari yoziladi. Yangi xabarlar, bo‘shliqlar va `pts` kursori
  bir tranzaksiyada saqlanadi.
- Telegram qaytarib bera olmagan oraliqlar (`DifferenceTooLong`) `gaps` jadvaliga yoziladi va panelda ko‘rinadi.
- Barcha xabar turlari (rasm, video, ovoz, stiker, fayl, kontakt, joylashuv, so‘rovnoma, xizmat
  xabarlari…) tafsilotlari bilan saqlanadi. Shaxsiy suhbatlarda foydalanuvchilar yuborgan foto
  va barcha formatdagi fayllar fonda server diskiga ko‘chadi. Panel saqlangan nusxani shu diskdan ochadi.

Batafsil: [`docs/2026-12-15-relay-dizayn.md`](docs/2026-12-15-relay-dizayn.md).

## Bir nechta bot tarixini tiklash

Har bir botda “Tarixni tiklash”ni alohida bosish mumkin. Relay bir safar 200 tagacha ID’ni
shu botning bazadagi shaxsiy xabarlari bilan solishtiradi. Hammasi mavjud bo‘lsa, Telegram’ga
so‘rov yubormay keyingi paketga o‘tadi. Qisman saqlangan paketda faqat yetishmayotgan ID’larni
so‘raydi. Muvaffaqiyatli so‘rovdan keyin bir soniya kutadi. Pauzadan yoki qayta ishga
tushirishdan keyin oxirgi saqlangan joyidan davom etadi.

Bot sahifasida tekshirilgan ID’lar, qayta so‘ralmagan ID va to‘liq paketlar soni, oxirgi
muvaffaqiyatli Telegram so‘rovining davomiyligi ko‘rinadi. Telegram kutishni talab qilsa,
Relay muddatni bazada saqlaydi, ulanish jurnaliga yozadi va qolgan vaqtni panelda ko‘rsatadi.
Jami kutish soniyalari Telegram belgilagan muddatlar yig‘indisi. Yangi hisoblagichlar
yangilanishdan boshlab yuritiladi. Avval tiklangan xabarlar soni va progress saqlanadi.

Katta PostgreSQL bazasida yangilashdan oldin yozuvlarni to‘xtatmasdan yangi indeksni
yaratish mumkin. Buyruqni alohida, tranzaksiyadan tashqarida bajaring.

```sql
CREATE INDEX CONCURRENTLY IF NOT EXISTS messages_restore_lookup ON messages(bot_id, message_id);
```

### Jonli xabarlar va media

Barcha botlarda yangi xabarlar va panelda fayl ochish tarixni tiklashdan ustun turadi.
Har bir bot yangi xabar bazaga yozilgandan keyin rasm, video, audio va hujjatni yuklash
uchun Telegram bergan ma’lumotni tezkor xotirada bir soatgacha ishlatadi. Jonli xabarlar
va avval ochilgan eski fayllar uchun alohida 512 tadan joy ajratiladi. Ulanish uzilganda
bu ma’lumotlar tozalanadi. Kiruvchi shaxsiy fayllarni fon navbati yuklaydi. Panel faylni alohida so‘rashi ham mumkin.

Shu sababli yangi faylni ochish uchun odatda `messages.getMessages` kerak bo‘lmaydi.
Havola eskirsa yoki topilmasa, bir vaqtda so‘ralgan xabarlar birlashtiriladi. Telegram
kutishni talab qilsa, kutish tugagach panelga birinchi navbat beriladi. Suhbat yoki media
bo‘limi ochiq turganda tanlangan fayl uchun panel `Retry-After` vaqtini kutib, qayta urinadi.
Fayl yuklanayotganda shu botning fon vazifalari keyingi so‘rovni kutib turadi.

“Media fayllar” bo‘limi arxivdagi biriktirmalarni barcha botlardan yig‘adi. “Xabarni chatda
ochish” havolasi aniq xabar va yonidagi yozishmalarni ochadi. “Faqat Relay yuklaganlar”
filtri ushbu versiyadan boshlab Relay to‘liq yuklagan fayllarni ko‘rsatadi. Fayl mazmuni
avval diskdagi arxivdan qidiriladi. Bazada birinchi muvaffaqiyatli yuklash vaqti saqlanadi.

### Yuklamalar

`#/downloads` sahifasida umumiy yoki bitta bot uchun pauza, parallel yuklash chegarasi,
tezlik (MiB/s), fayl hajmi (MiB), fayl turlari va eski fayllar jadvalini sozlang.
Botga berilgan 1–10 oralig‘idagi vazn uning navbatdagi ulushiga ta’sir qiladi.
Umumiy cheklovlar barcha botlarda amal qiladi. Bir xil boshlanish va tugash soati
kun bo‘yi ishlashni bildiradi. Jadval server vaqti bilan ishlaydi va yangi fayllarga tegmaydi.

- Yangi (24 soatgacha) va eski fayllar alohida, har birida avval kelgan fayl oldin olinadi.
  “Oldinga olish” navbatdagi faylga ustuvorlik beradi. Telegram kutish muddatlari saqlanadi.
- Avtomatik rejim 2 ta parallel yuklashdan boshlanadi. Tezlik, CPU, RAM, diskdagi bo‘sh joy,
  Telegram kutishlari va jonli so‘rovlar hisobga olinadi. Standart yuqori chegara 16,
  sozlanadigan eng katta qiymat 128. Qat’iy ketma-ketlik uchun parallel chegarani 1 qiling.
- Sozlamalar `settings` jadvalida, navbat `messages` jadvalida saqlanadi. Filtr o‘zgarsa,
  avval filtrlangan fayllar qayta tekshiriladi. Yuklangan nusxalar o‘chirilmaydi.
- Hujjatlar 512 KiB bloklarda davom etadi. Bir sutka yozilmagan vaqtinchalik fayllar
  tozalanadi. Rasmlar qayta yuklanadi. Pauza yangi ishlarni to‘xtatadi, joriy hujjat
  blok chegarasida to‘xtaydi. Rasmlar tugashi mumkin. Tezlik chegarasi o‘rtacha qiymat.
- SHA-256 bir xil bo‘lsa, fayl tizimi qo‘llaydigan joyda qattiq havola yaratiladi.
  Bu diskni tejaydi. Telegram’dan har bir nusxa yuklab tekshiriladi.
- Bitta backend jarayoni barcha botlarni boshqaradi. Birinchi ishga tushishda yangi
  ustunlar va indekslar avtomatik yaratiladi. Katta bazada bunga vaqt ajrating.
  Panel statistikasi har 4 soniyada yangilanadi.

Bosh sahifadagi “Statistikani yangilash” tugmasi butun arxiv bo‘yicha hisoblaydi. Keyingi
hisobgacha barcha operatorlar bazada saqlangan bitta hisobotni ko‘radi. Unda botlar,
foydalanuvchilar, xabarlar, fayllar va har bir jadval bo‘yicha qatorlar soni beriladi.
PostgreSQL uchun jadval, indeks va butun bazaning hajmi baytgacha ko‘rsatiladi.

### Moslashuvchan tiklash

Sinov rejimini alohida botda yoqish uchun `backend/.env` faylida `HISTORY_ADAPTIVE_BOT_IDS`
qiymatiga `GET /api/bots` javobidagi ichki `id` ni yozing va Relay’ni qayta ishga tushiring.
Bir nechta ID vergul bilan ajratiladi. Qiymat bo‘sh bo‘lsa barcha botlar odatdagi tartibda
ishlaydi. Ro‘yxatdan olib tashlangan bot keyingi ishga tushishda o‘z kursoridan davom etadi.

- Har bir so‘rov uchun 800 tagacha ketma-ket ID tekshiriladi. Turli oraliqlardagi bo‘sh
  joylar bitta paketga yig‘iladi. Javob barcha so‘ralgan ID’larni, jumladan Telegram o‘chirilgan
  xabarlar uchun yuboradigan `MessageEmpty` yozuvlarini qamrashi kerak. Chala javobda kursor
  siljimaydi va tiklash xato bilan to‘xtaydi.
- Relay 200, 150, 100 va 50 talik paketlarni real tiklash paytida solishtiradi. Har hajm uchun
  uchta to‘liq paket oralig‘idagi jami vaqtga Telegram belgilagan kutish ham kiradi. Eng ko‘p ID
  tekshirgan tezlik tanlanadi. 100 ta to‘liq paketdan so‘ng tanlov takrorlanadi. Muvaffaqiyatli
  so‘rovdan keyingi qo‘shimcha tanaffus 1–6 soniya orasida o‘zgaradi. Telegram belgilagan
  majburiy kutish muddatiga har doim rioya qilinadi.
- Tiklash, media ma’lumotlarini to‘ldirish va panelda fayl ochish bir botning `messages.getMessages`
  so‘rovlarini navbat bilan bajaradi. `getDifference` va xabar yuborish bu navbatni kutmaydi.
  Jonli oqim band bo‘lsa, ortda qolsa yoki xatoga uchrasa, fon so‘rovlari kutadi. Jonli so‘rov
  3 soniyadan oshsa yoki 8 soniyadan kech kelgan xabar aniqlansa, 10 soniya qo‘shimcha vaqt beriladi.
- Bot sahifasidagi tezliklar kamida bir daqiqadan so‘ng, ko‘pi bilan oxirgi bir soat bo‘yicha
  hisoblanadi. Samaradorlik yangi saqlangan xabarlarning so‘ralgan ID’larga nisbatidir.
  Taxminiy yakun hisobida mahalliy bazadan topilgan ID’lar tezlikni sun’iy oshirmaydi.
  Tezlik oynasi pauzadan so‘ng, sinov natijalari esa qayta ulanishda yangidan boshlanadi.
  Tarix kursori, saqlangan xabarlar va tiklash uchun Telegram belgilagan kutish bazada qoladi.

Bitta Relay jarayoni PostgreSQL’da jonli yozuvlar uchun 4 tagacha va tarix hamda media
uchun yana 4 tagacha ulanish ishlatadi. API va boshqa so‘rovlar uchun 8 tagacha ulanish bor.
Jami ko‘pi bilan 16 ta ulanish kerak bo‘ladi. Har bir bot uchun doimiy ulanish ochilmaydi.
To‘rttadan ortiq botda ham tiklashni boshlash mumkin. Bo‘sh joy kutayotgan tarix paketlari
jonli yozuvlar uchun ajratilgan ulanishlarni egallamaydi.

Protsessor, disk va tarmoq umumiy. Bir xil qatorga yozuvlar to‘qnashsa, tarixni tiklash
qisqa tanaffus bilan shu paketni qayta sinaydi. SQLite bir vaqtda faqat bitta yozuv
tranzaksiyasini bajaradi.

## O‘rnatish

Python 3.11+ va Node.js 22+ kerak.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r backend/requirements.txt
cp .env.example backend/.env
docker compose up -d postgres
npm install
```

`backend/.env` ichida:

- `TELEGRAM_API_ID`, `TELEGRAM_API_HASH` — [my.telegram.org](https://my.telegram.org) dan
  (ixtiyoriy: ularni panelning “Sozlamalar” sahifasida ham kiritish mumkin — panelda saqlangani ustun turadi)
- `ENCRYPTION_KEY` — `.venv/bin/python -c 'import secrets; print(secrets.token_hex(32))'`
  (bot tokenlari va sessiyalar shu kalit bilan AES-256-GCM’da shifrlanadi; yo‘qotsangiz bazani ochib bo‘lmaydi)
- `ADMIN_API_KEY` — panelga kirish kaliti, uzun tasodifiy qator
- `DATABASE_URL` — PostgreSQL manzili (`.env.example` dagi lokal Docker bazasi sozlamasi)
- `RELAY_MEDIA_DIR` — fayllar uchun doimiy katalog. Standart manzil `~/.local/share/relay/media`.
  Zaxira olayotganda yoki serverni almashtirganda ushbu katalogni baza bilan birga ko‘chiring.
- `RELAY_MEDIA_MIN_FREE_GIB` — diskda qoldiriladigan bo‘sh joy, standart qiymat 3 GiB.
  Oxirgi 24 soatdagi fayllar uchun alohida yuklash navbati bor. Eski fayllar yana 2 GiB zaxira
  qoldiradi. Joy bo‘shatilganda yuklash avtomatik davom etadi. Telegram o‘chirgan va o‘z-o‘zidan
  yo‘qoladigan biriktirmalar o‘tkazib yuboriladi.

Oldingi `backend/.env` faylida `DB_FILE` bo‘lsa, PostgreSQL’ga o‘tishda uni olib tashlab,
`DATABASE_URL` qatorini kiriting.

## Ishga tushirish

```sh
.venv/bin/python backend/app.py   # backend, 127.0.0.1:3001
npm run dev                       # panel, http://localhost:5173
```

PostgreSQL ma’lumotlari Docker volume’da saqlanadi. Bazani to‘xtatish uchun `docker compose down`,
volume’ni o‘chirmasdan xizmatni to‘xtatadi.

### SQLite bazasini ko‘chirish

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

### Arxiv diski va parallel yuklashlar

Telegram ogohlantirishlarini yoqish uchun botga /start yuboring, backend/.env faylida
`RELAY_ALERT_BOT_TOKEN` va `RELAY_ALERT_CHAT_ID` (qabul qiluvchi chatning raqamli ID’si)
qiymatlarini kiriting va backendni qayta ishga tushiring. Tokenni Git’ga qo‘shmang.
Ikkala qiymat ham kerak. Backend panel yopiq bo‘lsa ham har daqiqada arxiv diskini tekshiradi.
Disk kamida 90% band bo‘lsa, bir marta xabar yuboradi. Bandlik 85% dan pastga
tushganda yoki backend qayta ishga tushganda ogohlantirish qayta faollashadi.
Xabar yuborilmasa, keyingi tekshiruvda qayta urinadi.

CPU 90% yoki RAM 92% dan oshsa, navbat parallel yuklash limitini yarmiga
kamaytiradi (kamida 1). Boshlangan yuklashlar davom etadi. CPU 80% va RAM 85%
dan past bo‘lib, navbat to‘liq band va tezlik barqaror bo‘lsa, har uchta
o‘lchovdan so‘ng avvalgi limitgacha bittadan joy qaytariladi.
