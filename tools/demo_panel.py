"""Run after npm run build with .venv/bin/python tools/demo_panel.py."""
import json
import os
import sys
import tempfile
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import uvicorn
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "frontend/dist"


def seed(db):
    now = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    db.execute("BEGIN")
    for i in range(40):
        bot = f"demo{i:02}"
        name = ["Samarqand savdo markazi", "Yetkazib berish va xalqaro buyurtmalar bo‘yicha yordam markazi",
                "Toshkent_Regional_Mijozlar_Bilan_Ishlash_Markazi_24_7", "Kitoblar 📚", "Support"][i % 5]
        status = ["running", "error", "running", "stopped", "starting", "running"][i % 6]
        error = "Telegram bilan ulanish vaqti tugadi. Qayta urinish kutilmoqda." if status == "error" else None
        db.execute("INSERT INTO bots(id,name,telegram_id,token_enc,status,last_error) VALUES(?,?,?,?,?,?)",
                   (bot, f"{name} · {i+1:02}", str(7000000000+i), "demo", status, error))
        db.execute("INSERT INTO bot_events(bot_id,kind,detail) VALUES(?,?,?)",
                   (bot, "flood_wait", "Tarixni tiklash · 120 s"))
        for j in range(100):
            n = i*100+j
            uid = str(9000000000+n)
            first = ["Abdulazizbek Muhammadaliyevich", "Malika", "Jasur", "Dilnoza"][j%4]
            db.execute("INSERT INTO users(bot_id,user_id,username,first_name,last_name) VALUES(?,?,?,?,?)",
                       (bot, uid, f"demo_foydalanuvchi_{n}", first, "Abdurahmonov" if j%4 else "Qodirov-Abdurahmonov"))
            db.execute("INSERT INTO tags VALUES(?,?)", (uid, ["VIP", "Yangi", "Doimiy mijoz"][j%3]))
            for k in range(12):
                stamp = str(now - timedelta(seconds=n*17 + k*7200))
                incoming = (k+j)%3 != 2
                text = ["Buyurtmam qachon keladi? " * 9, "Ariza raqami: " + "AB12345678"*14,
                        "Assalomu alaykum!", "Manzilni aniqlashtirib yuboring."][k%4]
                file = k == 3 or (k == 0 and j%5 == 1)
                meta = json.dumps(dict(file_name=f"Shartnoma_{n}_"+"yakuniy_tasdiqlangan_"*5+f"{k}.pdf",
                                       size=3456789, type="document", has_file=True, mime="application/pdf")) if file else None
                db.execute("""INSERT INTO messages(bot_id,user_id,chat_id,message_id,text,received_at,
                    collected_at,direction,sender,media_type,media_json,media_loaded_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (bot, uid, uid, str(1000000-n*12-k), text, stamp, stamp,
                     "in" if incoming else "out", "user" if incoming else "bot",
                     "MessageMediaDocument" if file else None, meta, stamp if file else None))
    db.commit()


def run(tmp):
    sys.path.insert(0, str(ROOT / "backend"))
    os.environ.update(DATABASE_URL="", DB_FILE=str(tmp/"demo.sqlite"), RELAY_MEDIA_DIR=str(tmp),
                      ADMIN_API_KEY="demo", ENCRYPTION_KEY="00"*32, TELEGRAM_API_ID="1",
                      TELEGRAM_API_HASH="demo", RELAY_ALERT_CHAT_ID="", RELAY_ALERT_BOT_TOKEN="",
                      PYTHON_DOTENV_DISABLED="1")
    from app import app, lifespan

    @asynccontextmanager
    async def demo(application):
        async with lifespan(application):
            # Insert simulated statuses only after listener startup has finished.
            seed(application.state.store.db)
            yield

    app.router.lifespan_context = demo

    @app.middleware("http")
    async def readonly(request, call_next):
        if request.method != "GET" and request.url.path != "/api/broadcasts/preview":
            return JSONResponse({"detail": "Demo faqat ko‘rish uchun"}, status_code=403)
        return await call_next(request)

    @app.get("/")
    async def index():
        html = (DIST/"index.html").read_text().replace("<head>", """<head>
        <script>sessionStorage.setItem('adminKey','demo')</script>""").replace("<title>", "<title>DEMO · ")
        return HTMLResponse(html)

    app.mount("/assets", StaticFiles(directory=DIST/"assets"))
    uvicorn.run(app, host="127.0.0.1", port=5199, access_log=False)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="relay-demo-") as directory:
        run(Path(directory))
