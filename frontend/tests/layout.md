# Relay panelini tekshirish

Repository ildizida `npm ci` bajarilgan, backend paketlari `.venv` muhitida
va Google Chrome o‘rnatilgan bo‘lishi kerak.

- `npm run test:layout --workspace frontend` frontendni yig‘adi va 7 ekran o‘lchamida sahifalar, filtrlar, dialoglar va tafsilot panellarini tekshiradi.
- `RELAY_VISUAL=1 npm run test:layout --workspace frontend` qo‘shimcha ravishda navigatsiya va filtrlarni saqlangan macOS Chrome rasmlari bilan solishtiradi. Boshqa platformada o‘sha muhitning rasmlarini yaratish kerak.
- `RELAY_SHOTS=/private/tmp/relay-shots npm run test:layout --workspace frontend` barcha tekshirilgan holatlarni PNG formatida saqlaydi.
- Dizayn ataylab o‘zgarganda farqlarni ko‘rib chiqib, `RELAY_VISUAL=1 npm run test:layout --workspace frontend -- --update-snapshots` bilan etalon rasmlarni yangilang.

Testlar 127.0.0.1:5199 portidagi demo panelni ishlatadi yoki uni avtomatik
ishga tushiradi. Interaktiv ko‘rish uchun `npm run build` va
`.venv/bin/python tools/demo_panel.py` buyruqlarini bajaring.
Demo vaqtinchalik SQLite bazasidan foydalanadi. Botlar Telegram’ga ulanmaydi.
Yuborish va tahrirlash amallari o‘chirilgan. Server ko‘rsatkichlari lokal kompyuterdan olinadi.
