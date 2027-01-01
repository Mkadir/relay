"""Browser regressions against the built panel. Every request is intercepted."""
import base64
import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

DIST = Path(__file__).resolve().parents[1] / "dist"
ORIGIN = "http://127.0.0.1:5173"
BOT = {"id": "b", "status": "running", "name": "Test bot", "gaps": 0, "users": 501, "messages": 200}
NOW = datetime.now(timezone.utc).replace(microsecond=0)


def person(i):
    return {"user_id": str(i), "first_name": f"Person {i}", "messages": 60, "tags": [], "note": f"Note {i}",
            "bots": [{"bot_id": "b", "bot_name": BOT["name"], "messages": 60, "blocked": False}]}


class Panel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(channel=os.getenv("RELAY_BROWSER_CHANNEL") or None)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.page = self.browser.new_page(viewport={"width": 1440, "height": 900}, timezone_id="Asia/Tashkent")
        self.addCleanup(self.page.close)
        self.errors, self.sends, self.campaigns, self.resolves = [], [], [], []
        self.media, self.downloads = {}, []
        self.details, self.report, self.refreshes = [], None, 0
        self.report_reads, self.library_queries = 0, []
        self.metric_reads, self.metric_error = 0, False
        self.old_page, self.event_calls = None, 0
        self.page.on("pageerror", lambda exc: self.errors.append(str(exc)))
        self.page.route("**/*", self.respond)
        self.page.add_init_script("sessionStorage.setItem('adminKey','test')")
        self.page.clock.install()
        self.page.goto(ORIGIN)

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def respond(self, route):
        req = route.request
        url = urlsplit(req.url)
        if not req.url.startswith(ORIGIN + "/"):
            return route.abort()
        if not url.path.startswith("/api/"):
            path = (DIST / (url.path.lstrip("/") or "index.html")).resolve()
            if path.is_relative_to(DIST) and path.is_file():
                return route.fulfill(path=path)
            return route.fulfill(status=404, body="")
        path, query = url.path[4:], parse_qs(url.query)
        offset = int(query.get("offset", [0])[0])
        limit = int(query.get("limit", [100])[0])
        if path == "/bots":
            data = [BOT]
        elif path == "/bots/b/history":
            data = self.history
        elif path == "/bots/b/health":
            data = {"pts": 42, "cursor_updated_at": NOW.isoformat(), "flood_waits": 1,
                    "last_flood_wait": NOW.isoformat(), "interval": 1}
        elif path == "/bots/b/log":
            data = [{"id": 1, "at": NOW.isoformat(), "kind": "flood_wait", "detail": "Tarixni tiklash · 30 s"}]
        elif path == "/bots/b/gaps":
            data = []
        elif path == "/counts":
            data = {"unanswered": 201}
        elif path == "/settings":
            data = {"telegram": {"source": "env"}}
        elif path == "/server/metrics":
            self.assertEqual(req.headers.get("authorization"), "Bearer test")
            self.metric_reads += 1
            if self.metric_error:
                return route.fulfill(status=503, json={"detail": "O‘lchov olinmadi"})
            at = int(NOW.timestamp() * 1000) + self.metric_reads * 5000
            cpu = 12 if self.metric_reads == 1 else 28
            data = {"host": {"os": "Ubuntu", "architecture": "x86_64", "cpu_model": "Test CPU", "logical_cpus": 4},
                    "measured_at": at, "uptime_seconds": 89000, "cpu_percent": cpu,
                    "cpu_history": [{"at": at, "age": 0, "percent": cpu}],
                    "memory": {"total": 8 * 2**30, "available": 6 * 2**30, "used": 2 * 2**30},
                    "disk": {"total": 48 * 2**30, "used": 14 * 2**30, "available": 32 * 2**30, "reserved": 2 * 2**30},
                    "network": {"rx_bytes_per_second": 1000, "tx_bytes_per_second": 500}}
        elif path == "/statistics":
            self.report_reads += 1
            data = {"snapshot": self.report}
        elif path == "/statistics/refresh":
            self.assertEqual(req.method, "POST")
            self.refreshes += 1
            stats = {"users": 2, "messages": self.refreshes * 100, "incoming": 70, "outgoing": 25,
                     "files": 4, "loaded_files": 2, "pending_details": 1}
            self.report = {"measured_at": NOW.isoformat(), "engine": "PostgreSQL", "schema": "public", "database_bytes": 2000000000,
                           "tables_bytes": 2345678, "tables": [{"name": "messages", "rows": stats["messages"], "data_bytes": 2000000,
                                                                "index_bytes": 345678, "total_bytes": 2345678}],
                           "totals": {**stats, "bots": 1, "contacts": 2, "running": 1, "updates": 11, "gaps": 0},
                           "bots": [{**BOT, **stats}]}
            data = {"snapshot": self.report}
        elif path == "/media":
            self.library_queries.append(query)
            items = [{"id": 13, "bot_id": "b", "bot_name": BOT["name"], "user_id": "1", "first_name": "Person 1",
                      "message_id": "13", "direction": "in", "media_type": "MessageMediaDocument",
                      "media_json": '{"type":"document","file_name":"old.pdf","mime":"application/pdf"}',
                      "received_at": NOW.isoformat(), "text": "old attachment", "media_loaded_at": None}]
            data = {"items": [] if query.get("loaded") else items, "next_before": None}
        elif path == "/overview":
            hours = int(query["hours"][0])
            size = {1: 12, 24: 24, 168: 7}[hours]
            start = NOW - timedelta(hours=hours)
            rows = [{"hour": (start + (NOW - start) * i / size).isoformat(), "inn": int(i == 0), "out": 0, "unknown": 0}
                    for i in range(size)]
            data = {"range_start": start.isoformat(), "range_end": NOW.isoformat(), "activity": rows, "bots": [BOT],
                    "totals": {"messages": 1, "active_users": 1, "new_users": 1, "bots": 1, "running": 1, "gaps": 0}}
        elif path == "/users":
            self.assertLessEqual(limit, 500)
            data = {"total": 501, "users": [person(i + 1) for i in range(offset, min(offset + limit, 501))]}
        elif path == "/users/2":
            return route.fulfill(status=500, json={"detail": "profile unavailable"})
        elif path.startswith("/users/"):
            data = person(int(path.split("/")[-1]))
        elif path == "/conversations":
            self.assertEqual(query["paged"], ["true"])
            items = [{**person(i + 1), "bot_id": "b", "bot_name": BOT["name"], "open": True,
                      "last_message_at": NOW.isoformat(), "last_direction": "in", "last_message_id": "100"}
                     for i in range(offset, min(offset + limit, 201))]
            data = {"total": 201, "items": items, "unanswered": 201}
        elif path == "/bots/b/messages":
            user = query["userId"][0]
            if "before" in query:
                self.old_page = route
                return
            if user == "2":
                return route.fulfill(status=500, json={"detail": "history unavailable"})
            ids = range(16, 9, -1) if "around" in query else range(100, 40, -1)
            data = [{"id": i, "message_id": str(i), "user_id": user, "direction": "in", "text": f"Thread {user} row {i}",
                     "received_at": NOW.isoformat()} for i in ids]
            for message in data:
                if message["id"] in self.media:
                    if self.media[message["id"]] == "pending":
                        message.update(text="", media_json=None, media_type="MessageMediaPhoto")
                    else:
                        message["media_json"] = json.dumps({"type": self.media[message["id"]]})
        elif path.endswith("/load") and path.startswith("/bots/b/messages/"):
            mid = int(path.split("/")[-2])
            self.assertEqual(req.method, "POST")
            self.assertEqual(query["userId"], ["1"])
            self.details.append(mid)
            if self.details.count(mid) == 1:
                return route.fulfill(status=429, headers={"Retry-After": "180"}, json={"detail": "wait"})
            data = {"text": "restored caption", "media_json": '{"type":"photo"}'}
        elif path.startswith("/bots/b/media/"):
            self.assertEqual(req.headers.get("authorization"), "Bearer test")
            mid = int(path.split("/")[-1])
            self.downloads.append(mid)
            if mid == 13:
                return route.fulfill(content_type="application/pdf", body=b"%PDF-1.4")
            if self.downloads.count(mid) == 1:
                if self.media[mid] == "voice":
                    return route.fulfill(status=502, json={"detail": "temporary error"})
                return route.fulfill(status=429, headers={"Retry-After": "10"}, json={"detail": "wait"})
            if self.media[mid] in ("photo", "pending"):
                image = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
                return route.fulfill(content_type="image/png", body=image)
            return route.fulfill(content_type="audio/ogg" if self.media[mid] == "voice" else "video/mp4", body=b"test")
        elif path.endswith("/resolve"):
            self.resolves.append(req.post_data_json)
            data = {"ok": True}
        elif path == "/bots/b/send":
            self.sends.append(req.post_data_json)
            if len(self.sends) == 1:
                return route.fulfill(status=502, body="gateway failed")
            data = {"ok": True, "messageId": "101"}
        elif path == "/broadcasts/preview":
            audience = req.post_data_json["audience"]
            count = len(audience["user_ids"]) if audience["kind"] == "users" else 501
            data = {"count": count, "audience_version": ("a" if count == 1 else "b") * 64}
        elif path == "/broadcasts" and req.method == "POST":
            self.campaigns.append(req.post_data_json)
            if len(self.campaigns) == 1:
                return route.fulfill(status=409, json={"detail": "preview changed"})
            if len(self.campaigns) == 2:
                return route.abort()
            data = {"id": 7, "total": 501}
        elif path in ("/broadcasts", "/tags"):
            data = []
        elif path == "/events":
            self.event_calls += 1
            top = 100 if "before" in query else 200
            data = [{"source": "message", "id": i, "bot_id": "b", "bot_name": BOT["name"], "kind": "message",
                     "text": f"Event {i}", "at": NOW.isoformat()} for i in range(top, top - 100, -1)]
        else:
            self.errors.append(path)
            return route.abort()
        route.fulfill(json=data)

    def nav(self, label):
        self.page.locator(".side-nav").get_by_role("button", name=label, exact=True).click()

    def test_history_progress_and_wait_countdown(self):
        p = self.page
        self.history = {"state": "running", "upper_id": 900, "next_id": 500, "added_users": 0,
                        "added_messages": 1, "skipped_ids": 399, "skipped_batches": 1,
                        "last_request_ms": 135, "retry_at": 0, "retry_in": 30, "wait_count": 2,
                        "last_wait_seconds": 30, "wait_seconds": 58}
        p.locator(".side-bots button").first.click()
        panel = p.locator(".restore")
        expect(panel.get_by_role("progressbar")).to_have_attribute("value", "400")
        expect(panel).to_contain_text("400 / 900 ID")
        self.assertIn(panel.locator(".restore-progress strong").inner_text(), ("44,444%", "44.444%"))
        expect(panel).to_contain_text("399")
        expect(panel).to_contain_text("2 marta · 58 s")
        expect(panel).to_contain_text("135 ms")
        expect(p.locator(".log")).to_contain_text("Tarixni tiklash · 30 s")
        expect(panel.get_by_role("timer")).to_contain_text("30 s")
        p.clock.fast_forward(2100)
        expect(panel.get_by_role("timer")).to_contain_text("28 s")
        self.history.update(state="complete", next_id=0, retry_in=0)
        p.clock.fast_forward(4100)
        expect(panel.get_by_role("timer")).to_have_count(0)
        expect(panel).to_contain_text("Tiklash yakunlandi.")
        expect(panel).to_contain_text("100%")

    def test_adaptive_history_speed_and_live_priority(self):
        p = self.page
        self.history = {"state": "running", "upper_id": 5000, "next_id": 3200,
                        "added_users": 10, "added_messages": 1200, "retry_in": 0,
                        "adaptive": {"batch_size": 150, "interval": 2.5, "sampling": False,
                                     "rates_by_size": {"200": 24500, "150": 30200, "100": 21000, "50": 13000},
                                     "protecting_live": True, "next_request_in": 0, "sample_seconds": 300,
                                     "ids_per_hour": 21600, "messages_per_hour": 14400, "efficiency": 80,
                                     "eta_seconds": 640}}
        p.locator(".side-bots button").first.click()
        panel = p.locator(".restore")
        expect(panel).to_contain_text("Avval jonli xabarlar olinmoqda")
        metrics = panel.locator(".restore-adaptive")
        expect(metrics).to_contain_text("Paket hajmi tanlandi")
        expect(metrics).to_contain_text("150 ID")
        expect(metrics).to_contain_text("ID/soat")
        expect(metrics).to_contain_text("xabar/soat")
        expect(metrics).to_contain_text("80%")
        self.assertNotIn("—", metrics.inner_text())
        metrics.locator("summary").click()
        expect(metrics.locator("details dd")).to_have_count(4)
        self.history.pop("adaptive")
        p.clock.fast_forward(5000)
        expect(metrics).to_have_count(0)

    def test_chart_and_user_paging(self):
        p = self.page
        p.get_by_role("button", name="1 soat").click()
        expect(p.locator(".bars > div")).to_have_count(12)
        self.assertIn("1 kiruvchi", p.locator(".bars > div").first.get_attribute("title"))
        self.nav("Foydalanuvchilar")
        p.locator("tbody input").first.check()
        for i in range(5):
            p.get_by_label("Keyingi sahifa").click()
            expect(p.locator("tbody strong").first).to_have_text(f"Person {(i + 1) * 100 + 1}")
        expect(p.locator(".selection-bar")).to_contain_text("1 ta tanlandi")
        p.locator("tbody input").first.check()
        expect(p.locator(".selection-bar")).to_contain_text("2 ta tanlandi")

    def test_media_auto_retry_and_manual_retry(self):
        p = self.page
        self.media = {100: "photo", 99: "voice", 98: "video"}
        self.nav("Suhbatlar")
        p.locator(".thread").first.click()
        expect(p.get_by_role("button", name="Rasmni yuklash")).to_be_visible()
        self.assertEqual(self.downloads, [])
        p.get_by_role("button", name="Rasmni yuklash").click()
        expect(p.locator(".media-missing")).to_contain_text("qayta uriniladi")
        self.assertEqual(self.downloads, [100])
        p.get_by_role("button", name="Videoni ochish").click()
        expect(p.locator(".media-card")).to_have_count(2)
        expect(p.locator(".media-card").filter(has_text="Video")).to_contain_text("qayta uriniladi")
        p.clock.fast_forward(5000)
        self.assertEqual(self.downloads, [100, 98])
        p.clock.fast_forward(5500)
        expect(p.locator("img.media-img")).to_have_js_property("naturalWidth", 1)
        expect(p.locator("video.media-video")).to_have_count(1)
        p.get_by_role("button", name="Tinglash").click()
        expect(p.locator(".media-error")).to_have_text("temporary error")
        p.get_by_role("button", name="Qayta urinish").click()
        expect(p.locator("audio.media-audio")).to_have_count(1)
        self.assertCountEqual(self.downloads, [100, 100, 98, 98, 99, 99])

    def test_media_retry_stops_on_thread_switch(self):
        self.media = {100: "photo"}
        self.nav("Suhbatlar")
        self.page.locator(".thread").first.click()
        self.page.get_by_role("button", name="Rasmni yuklash").click()
        expect(self.page.locator(".media-missing")).to_contain_text("qayta uriniladi")
        self.page.locator(".thread").nth(1).click()
        expect(self.page.locator(".history")).to_contain_text("history unavailable")
        self.page.clock.fast_forward(12000)
        self.assertEqual(self.downloads, [100])

    def test_selecting_old_attachment_loads_details_and_file_with_one_click(self):
        self.media = {100: "pending", 99: "photo"}
        self.nav("Suhbatlar")
        p = self.page
        p.locator(".thread").first.click()
        p.get_by_role("button", name="Xabar va mediani yuklash").click()
        expect(p.locator(".media-card")).to_contain_text("qayta uriniladi")
        self.assertEqual(self.downloads, [])
        p.clock.fast_forward(179000)
        self.assertEqual(self.details, [100])
        p.clock.fast_forward(1500)
        expect(p.get_by_text("restored caption")).to_be_visible()
        expect(p.locator(".media-missing").filter(has_text="qayta uriniladi")).to_be_visible()
        p.clock.fast_forward(11000)
        expect(p.locator("img.media-img")).to_have_js_property("naturalWidth", 1)
        self.assertEqual(self.details, [100, 100])
        self.assertEqual(self.downloads, [100, 100])

    def test_server_monitor_refreshes_recovers_and_fits_mobile(self):
        p = self.page
        monitor = p.get_by_role("region", name="Server holati")
        expect(monitor).to_contain_text("32 GiB")
        expect(monitor.get_by_role("img")).to_have_accessible_name("Oxirgi 60 soniyadagi CPU yuklamasi, hozir 12%")
        self.metric_error = True
        p.clock.fast_forward(5500)
        expect(monitor).to_contain_text("Aloqa uzildi")
        expect(monitor).to_contain_text("32 GiB")
        self.metric_error = False
        p.clock.fast_forward(5500)
        expect(monitor.get_by_role("img")).to_have_accessible_name("Oxirgi 60 soniyadagi CPU yuklamasi, hozir 28%")
        expect(monitor).to_contain_text("Jonli")
        self.assertEqual((self.report_reads, self.refreshes), (1, 0))
        p.set_viewport_size({"width": 360, "height": 780})
        monitor.scroll_into_view_if_needed()
        self.assertTrue(monitor.evaluate("(e) => e.scrollWidth <= e.clientWidth && e.getBoundingClientRect().right <= innerWidth"))
        self.nav("Media fayllar")
        reads = self.metric_reads
        p.clock.fast_forward(15000)
        self.assertEqual(reads, self.metric_reads)

    def test_manual_snapshot_stays_fixed_on_poll_navigation_and_reload(self):
        p = self.page
        stats = p.locator(".archive-statistics")
        expect(stats).to_contain_text("Birinchi hisobot")
        self.assertEqual(self.refreshes, 0)
        stats.get_by_role("button", name="Statistikani yangilash").click()
        expect(stats.locator(".storage-table")).to_contain_text("messages")
        expect(stats.locator(".storage-table tbody td").last).to_contain_text("bayt")
        p.clock.fast_forward(61000)
        self.assertEqual((self.report_reads, self.refreshes), (1, 1))
        p.get_by_role("button", name="1 soat").click()
        self.nav("Media fayllar")
        self.nav("Umumiy ko‘rinish")
        expect(stats.locator("tbody").first).to_contain_text("100")
        p.reload()
        expect(stats.locator("tbody").first).to_contain_text("100")
        self.assertEqual(self.refreshes, 1)
        stats.get_by_role("button", name="Statistikani yangilash").click()
        expect(stats.locator("tbody").first).to_contain_text("200")

    def test_library_file_and_permalink_reach_the_exact_old_message(self):
        p = self.page
        self.nav("Media fayllar")
        p.get_by_role("button", name="Media fayllar boti").click()
        p.get_by_role("option", name="Test bot").click()
        p.get_by_role("button", name="Fayl turi:").click()
        p.get_by_role("option", name="Hujjatlar").click()
        p.get_by_label("Faqat Relay yuklaganlar").check()
        expect(p.get_by_text("Bu tanlovda fayl topilmadi.")).to_be_visible()
        self.assertEqual(self.library_queries[-1], {"bot": ["b"], "kind": ["document"], "loaded": ["true"]})
        p.get_by_label("Faqat Relay yuklaganlar").uncheck()
        p.get_by_role("button", name="Faylni yuklash").click()
        expect(p.get_by_role("link", name="PDFni ochish")).to_be_visible()
        link = p.get_by_role("link", name="Xabarni chatda ochish")
        self.assertEqual(link.get_attribute("href"), "#/inbox/b/1/13")
        link.click()
        expect(p.locator(".msg[aria-current=location]")).to_contain_text("Thread 1 row 13")
        expect(p.get_by_text("Hal qilindi", exact=True)).to_have_count(0)
        p.reload()
        expect(p.locator(".msg[aria-current=location]")).to_contain_text("Thread 1 row 13")
        p.go_back()
        expect(p.get_by_role("heading", name="Media fayllar")).to_be_visible()
        p.get_by_role("link", name="Xabarni chatda ochish").click()
        p.get_by_role("button", name="Jonli rejimga qaytish").click()
        expect(p.get_by_text("Thread 1 row 100")).to_be_visible()
        expect(p.locator(".msg[aria-current=location]")).to_have_count(0)

    def test_thread_switch_and_interrupted_send(self):
        self.nav("Suhbatlar")
        p = self.page
        expect(p.locator(".chips")).to_contain_text("201")
        p.locator(".thread").first.click()
        expect(p.locator("#note-1")).to_have_value("Note 1")
        p.locator("#reply").fill("hello")
        p.locator(".compose button").click()
        expect(p.locator(".chat .error")).to_be_visible()
        p.locator(".compose button").click()
        expect(p.locator("#reply")).to_have_value("")
        self.assertEqual(self.sends[0]["request_id"], self.sends[1]["request_id"])
        p.get_by_text("Hal qilindi", exact=True).click()
        p.get_by_text("Eskiroq xabarlar", exact=True).click()
        expect(p.get_by_text("Jonli rejimga qaytish", exact=True)).to_be_visible()
        self.assertEqual(self.resolves, [{"resolved": True, "message_id": "100"}])
        p.locator(".thread").nth(1).click()
        expect(p.locator(".profile")).to_contain_text("profile unavailable")
        self.old_page.fulfill(json=[{"id": 40, "user_id": "1", "message_id": "40", "text": "late"}])
        expect(p.locator(".history")).to_contain_text("history unavailable")
        expect(p.locator(".msg, .profile textarea")).to_have_count(0)
        expect(p.locator("#reply")).to_be_disabled()
        p.get_by_label("Keyingi sahifa").click()
        expect(p.locator(".thread").first).to_contain_text("Person 101")

    def test_reconfirm_new_audience_and_retry(self):
        self.nav("Yuborish")
        p = self.page
        p.locator("input[name=aud]").last.check()
        p.locator(".picker-list li").first.click()
        p.locator("#send-text").fill("test")
        ask, confirm = p.locator(".composer-foot button"), p.locator(".confirm .primary")
        ask.click()
        expect(p.locator(".confirm")).to_contain_text("1 ta")
        p.locator("input[name=aud]").first.check()
        expect(confirm).to_have_count(0)
        expect(p.locator(".recipients strong")).to_have_text("501")
        self.assertFalse(self.campaigns)
        ask.click()
        p.locator("#send-text").fill("changed")
        expect(confirm).to_have_count(0)
        ask.click()
        confirm.click()
        expect(p.locator(".composer .error")).to_have_text("preview changed")
        expect(confirm).to_have_count(0)
        ask.click()
        confirm.click()
        expect(p.locator(".composer .error")).to_be_visible()
        confirm.click()
        expect(p.locator(".composer .all-good")).to_contain_text("501")
        self.assertNotEqual(self.campaigns[0]["request_id"], self.campaigns[1]["request_id"])
        self.assertEqual(self.campaigns[1], self.campaigns[2])
        self.assertEqual(self.campaigns[2]["audience_version"], "b" * 64)

    def test_pausing_and_browsing_events(self):
        self.nav("Hodisalar")
        p = self.page
        rows = p.locator(".events-table tbody tr")
        expect(rows).to_have_count(100)
        p.locator(".live").click()
        p.clock.fast_forward(6000)
        self.assertEqual(self.event_calls, 1)
        p.get_by_text("Eskiroqlarini yuklash").click()
        expect(rows).to_have_count(200)
        p.clock.fast_forward(6000)
        self.assertEqual(self.event_calls, 2)
        expect(rows.nth(99)).to_contain_text("Event 101")
        expect(rows.nth(100)).to_contain_text("Event 100")
        p.locator(".live").click()
        expect(rows).to_have_count(100)
        p.clock.fast_forward(6000)
        self.assertGreater(self.event_calls, 2)


if __name__ == "__main__":
    unittest.main()
