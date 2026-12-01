"""Telegram Mini App для ресторанного бота: меню, корзина, заказ, история, профиль. Работает внутри процесса бота (aiohttp).
Включается, если заданы WEBAPP_URL (публичный https-адрес) и PORT. Заказ попадает в тот же поток, что и заказ из чата:
сообщение администраторам с кнопками «Принять / Отклонить» и дальше как обычно."""
import hashlib
import hmac
import json
import logging
import re
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qsl

from aiohttp import web

log = logging.getLogger("webapp")
UI = Path(__file__).resolve().parent / "webapp_ui"
MAX_AGE = 24 * 3600
PHONE_RE = re.compile(r"^\+?\d[\d\s\-()]{7,17}$")


def check_init_data(init_data, token, now=None):
    """Проверяет подпись Telegram (initData) и возвращает данные пользователя или None."""
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True))
        got = pairs.pop("hash", "")
        data = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
        secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
        calc = hmac.new(secret, data.encode(), hashlib.sha256).hexdigest()
        if not got or not hmac.compare_digest(calc, got):
            return None
        if (now or time.time()) - int(pairs.get("auth_date", "0")) > MAX_AGE:
            return None
        user = json.loads(pairs.get("user", "{}"))
        return user if isinstance(user.get("id"), int) else None
    except Exception:  # noqa: BLE001
        return None


class WebApp:
    def __init__(self, mod, bot, token):
        self.m = mod  # модуль bot.py: db, carts, INFO, ITEMS, finalize, ...
        self.bot = bot
        self.token = token
        self.recent = {}  # uid -> времена последних заказов (защита от повторной отправки)

    def auth(self, request):
        return check_init_data(request.headers.get("X-Init-Data", ""), self.token)

    def ensure_user(self, u):
        m = self.m
        if m.db.execute("SELECT 1 FROM users WHERE id=?", (u["id"],)).fetchone() is None:
            lang = (u.get("language_code") or "uz")[:2]
            m.db.execute("INSERT INTO users(id,lang) VALUES(?,?)", (u["id"], lang if lang in ("ru", "uz", "en") else "uz"))
            m.db.commit()

    # ---- страницы
    async def index(self, _):
        return web.FileResponse(UI / "index.html", headers={"Cache-Control": "no-cache"})

    async def static(self, request):
        name = request.match_info["name"]
        for base, rel in ((self.m.CDIR / "photos", name), (self.m.CDIR, name)):
            p = (base / rel).resolve()
            if p.is_file() and p.suffix.lower() in (".jpg", ".jpeg", ".png") and base.resolve() in p.parents:
                return web.FileResponse(p, headers={"Cache-Control": "public, max-age=3600"})
        raise web.HTTPNotFound()

    # ---- API
    async def menu(self, request):
        u = self.auth(request)
        if not u:
            return web.json_response({"error": "auth"}, status=401)
        self.ensure_user(u)
        m = self.m
        stop = {r[0] for r in m.db.execute("SELECT item_id FROM stoplist")}
        cats = [{"id": c["id"], "name": c["name"], "items": [
            {"id": i["id"], "price": i["price"], "name": i["name"], "desc": i.get("desc", {}), "stop": i["id"] in stop,
             "tag": i.get("tag", ""), "photo": f"/photo/{i['id']}.jpg" if (m.CDIR / "photos" / f"{i['id']}.jpg").exists() else ""} for i in c["items"]]} for c in m.DATA["categories"]]
        info = {k: m.INFO.get(k) for k in ("name", "emoji", "address", "phone", "hours", "delivery_fee", "free_delivery_from", "min_order", "paused", "about", "banner")}
        info["payments"] = [k for k in m.pay_methods() if k in ("pay_cash", "pay_card")] or ["pay_cash"]
        return web.json_response({"info": info, "cats": cats, "lang": m.lang_of(u["id"]), "logo": "/photo/logo.jpg"})

    async def promo(self, request):
        u = self.auth(request)
        if not u:
            return web.json_response({"error": "auth"}, status=401)
        body = await request.json()
        row = self.m.db.execute("SELECT code, percent FROM promos WHERE code=?", (str(body.get("code", "")).strip().upper(),)).fetchone()
        if not row:
            return web.json_response({"error": "promo"}, status=404)
        return web.json_response({"code": row[0], "percent": row[1]})

    async def set_lang(self, request):
        u = self.auth(request)
        body = await request.json()
        if not u or body.get("lang") not in ("ru", "uz", "en"):
            return web.json_response({"error": "bad"}, status=400)
        self.ensure_user(u)
        self.m.db.execute("UPDATE users SET lang=? WHERE id=?", (body["lang"], u["id"]))
        self.m.db.commit()
        return web.json_response({"ok": True})

    async def orders(self, request):
        u = self.auth(request)
        if not u:
            return web.json_response({"error": "auth"}, status=401)
        rows = self.m.db.execute("SELECT id,total,status,created,items FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 20", (u["id"],)).fetchall()
        out = []
        for oid, total, status, created, items in rows:
            try:
                its = json.loads(items or "{}")
            except ValueError:
                its = {}
            out.append({"id": oid, "total": total, "status": status, "created": created, "items": its})
        return web.json_response({"orders": out})

    async def order(self, request):
        u = self.auth(request)
        if not u:
            return web.json_response({"error": "auth"}, status=401)
        m = self.m
        try:
            body = await request.json()
        except ValueError:
            return web.json_response({"error": "bad"}, status=400)
        self.ensure_user(u)
        uid = u["id"]
        now = time.time()
        self.recent[uid] = [x for x in self.recent.get(uid, []) if now - x < 300]
        if len(self.recent[uid]) >= 3:
            return web.json_response({"error": "rate"}, status=429)
        if m.is_banned(uid):
            return web.json_response({"error": "banned"}, status=403)
        if m.INFO.get("paused"):
            return web.json_response({"error": "closed"}, status=409)
        stop = {r[0] for r in m.db.execute("SELECT item_id FROM stoplist")}
        cart = {}
        for k, v in (body.get("items") or {}).items():
            if k in m.ITEMS and k not in stop and isinstance(v, int) and 1 <= v <= 50:
                cart[k] = v
        if not cart:
            return web.json_response({"error": "empty"}, status=400)
        kind = "delivery" if body.get("kind") == "delivery" else "pickup"
        phone = str(body.get("phone", "")).strip()
        address = str(body.get("address", "")).strip()[:300]
        if not PHONE_RE.match(phone):
            return web.json_response({"error": "phone"}, status=400)
        if kind == "delivery" and len(address) < 3 and not (body.get("lat") and body.get("lon")):
            return web.json_response({"error": "address"}, status=400)
        method = body.get("pay") if body.get("pay") in ("pay_cash", "pay_card") else "pay_cash"
        total = sum(m.ITEMS[k]["price"] * q for k, q in cart.items())
        if total < m.INFO.get("min_order", 0):
            return web.json_response({"error": "min", "min": m.INFO.get("min_order", 0)}, status=400)
        lat, lon = body.get("lat"), body.get("lon")
        d = {"kind": kind, "address": address or "📍", "phone": phone, "comment": str(body.get("comment", ""))[:300],
             "lat": float(lat) if isinstance(lat, (int, float)) else None, "lon": float(lon) if isinstance(lon, (int, float)) else None}
        user = SimpleNamespace(id=uid, full_name=" ".join(x for x in (u.get("first_name"), u.get("last_name")) if x) or u.get("username") or str(uid))

        class S:  # минимальная замена FSMContext для finalize
            async def get_data(self):
                return d

            async def clear(self):
                pass
        m.carts[uid] = cart
        m.promos_applied.pop(uid, None)
        code = str(body.get("promo", "")).strip().upper()
        if code:
            row = m.db.execute("SELECT code, percent FROM promos WHERE code=?", (code,)).fetchone()
            if row:
                m.promos_applied[uid] = (row[0], row[1])
        self.recent[uid].append(now)
        await m.finalize(self.bot, user, S(), method, False)
        row = m.db.execute("SELECT id,total FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 1", (uid,)).fetchone()
        return web.json_response({"ok": True, "id": row[0], "total": row[1]})

    async def review(self, request):
        u = self.auth(request)
        if not u:
            return web.json_response({"error": "auth"}, status=401)
        body = await request.json()
        text = str(body.get("text", "")).strip()[:500]
        rating = body.get("rating")
        if not text and not isinstance(rating, int):
            return web.json_response({"error": "empty"}, status=400)
        who = " ".join(x for x in (u.get("first_name"), u.get("last_name")) if x) or str(u["id"])
        stars = "⭐" * rating if isinstance(rating, int) and 1 <= rating <= 5 else ""
        await self.m.notify_admins(self.bot, f"💬 Отзыв от {who} (id {u['id']}) {stars}\n{text}")
        return web.json_response({"ok": True})


def make_app(mod, bot, token):
    w = WebApp(mod, bot, token)
    app = web.Application(client_max_size=1024 * 1024)
    app.add_routes([web.get("/", w.index), web.get("/health", lambda r: web.json_response({"ok": True})), web.get("/photo/{name}", w.static),
                    web.get("/api/menu", w.menu), web.post("/api/lang", w.set_lang), web.post("/api/promo", w.promo), web.get("/api/orders", w.orders),
                    web.post("/api/order", w.order), web.post("/api/review", w.review)])
    return app


async def start(mod, bot, token, port):
    runner = web.AppRunner(make_app(mod, bot, token))
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", port).start()
    log.info("Mini App on port %s", port)
    return runner
