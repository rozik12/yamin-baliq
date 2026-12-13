"""Telegram Mini App для ресторанного бота: меню, корзина, заказ, история, профиль. Работает внутри процесса бота (aiohttp).
Включается, если заданы WEBAPP_URL (публичный https-адрес) и PORT. Заказ попадает в тот же поток, что и заказ из чата:
сообщение администраторам с кнопками «Принять / Отклонить» и дальше как обычно."""
import asyncio
import hashlib
import hmac
import json
import logging
import re
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qsl

from aiohttp import web

log = logging.getLogger("webapp")
UI = Path(__file__).resolve().parent / "webapp_ui"
MAX_AGE = 24 * 3600
PHONE_RE = re.compile(r"^\+?\d[\d\s\-()]{7,17}$")
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
MAX_PHOTO = 5 * 1024 * 1024
PREORDER_DAYS = 7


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
        self.sending = False  # идёт рассылка
        self.username = None  # @username бота для ссылки «пригласи друга»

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
        for base, rel in ((self.m.PHOTO_DIR, name), (self.m.CDIR / "photos", name), (self.m.CDIR, name)):
            p = (base / rel).resolve()
            if p.is_file() and p.suffix.lower() in (".jpg", ".jpeg", ".png") and base.resolve() in p.parents:
                return web.FileResponse(p, headers={"Cache-Control": "public, max-age=600"})
        raise web.HTTPNotFound()

    # ---- API
    async def menu(self, request):
        u = self.auth(request)
        if not u:
            return web.json_response({"error": "auth"}, status=401)
        self.ensure_user(u)
        m = self.m
        stop = {r[0] for r in m.db.execute("SELECT item_id FROM stoplist")}
        rates = {r[0]: (round(r[1], 1), r[2]) for r in m.db.execute("SELECT item_id, AVG(rating), COUNT(*) FROM dish_reviews GROUP BY item_id")}
        cats = [{"id": c["id"], "name": c["name"], "items": [self.item_json(i, stop, rates) for i in c["items"]]} for c in m.DATA["categories"]]
        info = {k: m.INFO.get(k) for k in ("name", "emoji", "address", "phone", "hours", "delivery_fee", "free_delivery_from", "min_order", "paused", "about", "banner")}
        info["payments"] = [k for k in m.pay_methods() if k in ("pay_cash", "pay_card", "pay_online")] or ["pay_cash"]
        info["open"] = m.is_open()
        info["work_hours"] = m.INFO.get("work_hours") or {}
        info["preorder_days"] = PREORDER_DAYS
        return web.json_response({"info": info, "cats": cats, "lang": m.lang_of(u["id"]), "logo": "/photo/logo.jpg",
                                  "admin": m.is_admin(u["id"]), "referral": await self.referral_info(u["id"])})

    async def referral_info(self, uid):
        """«Пригласи друга»: ссылка клиента, сколько друзей пришло и есть ли у него бонус на следующий заказ."""
        m = self.m
        cfg = m.referral_cfg()
        bonus = m.open_bonus(uid)
        out = {"on": cfg["on"], "friend": cfg["friend"], "bonus": cfg["bonus"], "my_bonus": bonus[1] if bonus else 0}
        if cfg["on"]:
            if self.username is None:
                try:
                    self.username = (await self.bot.me()).username or ""
                except Exception:
                    self.username = ""
            out["link"] = f"https://t.me/{self.username}?start=ref{uid}" if self.username else ""
            out["invited"] = m.db.execute("SELECT COUNT(*) FROM referrals WHERE referrer=?", (uid,)).fetchone()[0]
        return out

    def photo_url(self, iid):
        p = self.m.photo_file(iid)
        return f"/photo/{p.name}?v={int(p.stat().st_mtime)}" if p else ""

    def item_json(self, i, stop, rates=None):
        r = (rates or {}).get(i["id"])
        out = {"id": i["id"], "price": i["price"], "name": i["name"], "desc": i.get("desc", {}), "stop": i["id"] in stop,
               "tag": i.get("tag", ""), "photo": self.photo_url(i["id"])}
        opts = self.m.clean_opts(i.get("opts"))
        if opts["spicy"] or opts["addons"]:
            out["opts"] = opts
        if i.get("disc"):
            out.update(old_price=i["base_price"], disc=i["disc"])
        if r:
            out.update(rating=r[0], votes=r[1])
        return out

    async def reviews(self, request):
        """Последние отзывы о блюде для карточки в меню."""
        if not self.auth(request):
            return web.json_response({"error": "auth"}, status=401)
        rows = self.m.db.execute("SELECT rating, text, created FROM dish_reviews WHERE item_id=? AND text!='' ORDER BY created DESC LIMIT 10",
                                 (request.match_info["iid"],)).fetchall()
        return web.json_response({"reviews": [{"rating": r, "text": tx, "created": c} for r, tx, c in rows]})

    async def rate_items(self, request):
        """Клиент оценивает блюда своего выполненного заказа (1–5 звёзд и отзыв)."""
        u = self.auth(request)
        if not u:
            return web.json_response({"error": "auth"}, status=401)
        try:
            body = await request.json()
            oid = int(body.get("order_id"))
        except (ValueError, TypeError):
            return web.json_response({"error": "bad"}, status=400)
        m = self.m
        row = m.db.execute("SELECT items, status FROM orders WHERE id=? AND user_id=?", (oid, u["id"])).fetchone()
        if not row or row[1] != "done":
            return web.json_response({"error": "notdone"}, status=400)
        ordered = {m.base_of(k) for k in json.loads(row[0] or "{}")}
        text = str(body.get("text", "")).strip()[:500]
        saved = 0
        for iid, rating in (body.get("ratings") or {}).items():
            if iid in ordered and isinstance(rating, int) and 1 <= rating <= 5:
                m.db.execute("INSERT OR REPLACE INTO dish_reviews(order_id,item_id,user_id,rating,text) VALUES(?,?,?,?,?)",
                             (oid, iid, u["id"], rating, text))
                saved += 1
        m.db.commit()
        if not saved:
            return web.json_response({"error": "empty"}, status=400)
        names = ", ".join(f"{m.ITEMS[i]['name']['ru']} {'⭐' * r}" for i, r in body["ratings"].items() if i in m.ITEMS and i in ordered and isinstance(r, int))
        who = " ".join(x for x in (u.get("first_name"), u.get("last_name")) if x) or str(u["id"])
        await m.notify_admins(self.bot, f"⭐ Оценки блюд, заказ №{oid} ({who}): {names}" + (f"\n{text}" if text else ""))
        return web.json_response({"ok": True})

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
        m = self.m
        rows = m.db.execute("SELECT id,total,status,created,items,scheduled,courier_lat,courier_lon,courier_at FROM orders "
                            "WHERE user_id=? ORDER BY id DESC LIMIT 20", (u["id"],)).fetchall()
        rated = {r[0] for r in m.db.execute("SELECT DISTINCT order_id FROM dish_reviews WHERE user_id=?", (u["id"],))}
        out = []
        for oid, total, status, created, items, when, clat, clon, cat in rows:
            try:
                its = json.loads(items or "{}")
            except ValueError:
                its = {}
            lang = m.lang_of(u["id"])
            o = {"id": oid, "total": total, "status": status, "created": created, "items": its, "when": when, "rated": oid in rated,
                 "names": {k: m.item_name(k, lang) for k in its if "~" in k}}
            fresh = cat and datetime.utcnow() - datetime.fromisoformat(cat) < timedelta(minutes=15)
            if status == "delivering" and clat is not None and fresh:
                o["courier"] = {"lat": clat, "lon": clon, "at": cat}
            out.append(o)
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
        when = self.parse_when(body.get("when"))
        if body.get("when") and not when:
            return web.json_response({"error": "when"}, status=400)
        if m.INFO.get("paused") or (not when and not m.is_open()):
            return web.json_response({"error": "closed"}, status=409)
        stop = {r[0] for r in m.db.execute("SELECT item_id FROM stoplist")}
        cart = {}
        for k, v in (body.get("items") or {}).items():
            key = m.variant(k)  # блюдо или блюдо с остротой и добавками
            if key and m.base_of(key) not in stop and isinstance(v, int) and 1 <= v <= 50:
                cart[key] = cart.get(key, 0) + v
        if not cart:
            return web.json_response({"error": "empty"}, status=400)
        kind = "delivery" if body.get("kind") == "delivery" else "pickup"
        phone = str(body.get("phone", "")).strip()
        address = str(body.get("address", "")).strip()[:300]
        if not PHONE_RE.match(phone):
            return web.json_response({"error": "phone"}, status=400)
        if kind == "delivery" and len(address) < 3 and not (body.get("lat") and body.get("lon")):
            return web.json_response({"error": "address"}, status=400)
        method = body.get("pay") if body.get("pay") in ("pay_cash", "pay_card", "pay_online") else "pay_cash"
        if method not in m.pay_methods():
            method = "pay_cash"
        if sum(cart.values()) > 50:
            return web.json_response({"error": "empty"}, status=400)
        total = sum(m.ITEMS[k]["price"] * q for k, q in cart.items())
        if total < m.INFO.get("min_order", 0):
            return web.json_response({"error": "min", "min": m.INFO.get("min_order", 0)}, status=400)
        lat, lon = body.get("lat"), body.get("lon")
        d = {"kind": kind, "address": address or "📍", "phone": phone, "comment": str(body.get("comment", ""))[:300],
             "when": when.strftime("%d.%m %H:%M") if when else None,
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
        if method == "pay_online":  # Click / Payme через Telegram: заказ ждёт оплату, ресторан видит его после оплаты
            oid, _, total = m.create_order_row(uid, user, d, method, False, status="awaiting")
            m.carts.pop(uid, None)
            m.promos_applied.pop(uid, None)
            link = await self.bot.create_invoice_link(
                title=m.INFO["name"], description=f"{m.t(uid, 'invoice_desc')} №{oid}", payload=f"wa:{oid}",
                provider_token=m.PAY_TOKEN, currency="UZS", prices=[m.LabeledPrice(label=f"{m.t(uid, 'order_w')} №{oid}", amount=total * 100)])
            return web.json_response({"ok": True, "id": oid, "total": total, "invoice": link})
        await m.finalize(self.bot, user, S(), method, False)
        row = m.db.execute("SELECT id,total FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 1", (uid,)).fetchone()
        return web.json_response({"ok": True, "id": row[0], "total": row[1]})

    def parse_when(self, raw):
        """Время «ко времени» / предзаказа: 'YYYY-MM-DDTHH:MM' по местному времени, не раньше чем через 30 минут,
        не дальше PREORDER_DAYS дней и (если заданы часы работы) в рабочее время."""
        if not raw:
            return None
        try:
            when = datetime.strptime(str(raw)[:16], "%Y-%m-%dT%H:%M")
        except ValueError:
            return None
        now = self.m.now_local().replace(tzinfo=None)
        if not now + timedelta(minutes=29) <= when <= now + timedelta(days=PREORDER_DAYS):
            return None
        wh = dict(self.m.INFO.get("work_hours") or {})
        if wh.get("on"):
            paused, self.m.INFO["paused"] = self.m.INFO.get("paused"), False
            try:
                if not self.m.is_open(when):
                    return None
            finally:
                self.m.INFO["paused"] = paused
        return when

    # ---- панель владельца: каждый запрос проверяет подпись Telegram и что это владелец или админ бота
    def owner(self, request):
        u = self.auth(request)
        return u if u and self.m.is_admin(u["id"]) else None

    def deny(self):
        return web.json_response({"error": "auth"}, status=403)

    async def admin_home(self, request):
        if not self.owner(request):
            return self.deny()
        m = self.m
        stop = {r[0] for r in m.db.execute("SELECT item_id FROM stoplist")}
        custom = {r[0] for r in m.db.execute("SELECT id FROM custom_items")}
        cats = [{"id": c["id"], "name": c["name"], "items": [{**self.item_json(i, stop), "base_price": i.get("base_price", i["price"]),
                                                              "disc": i.get("disc", 0), "custom": i["id"] in custom} for i in c["items"]]}
                for c in m.DATA["categories"]]
        orders = []
        for oid, text, total, status, created, when in m.db.execute(
                f"SELECT id,text,total,status,created,scheduled FROM orders WHERE status IN {m.ACTIVE} ORDER BY id DESC LIMIT 50"):
            orders.append({"id": oid, "text": text, "total": total, "status": status, "created": created, "when": when,
                           "actions": m.order_actions(status, text)})
        promos = [{"code": c, "percent": p} for c, p in m.db.execute("SELECT code, percent FROM promos ORDER BY code")]
        users = m.db.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        return web.json_response({"cats": cats, "orders": orders, "promos": promos, "users": users, "paused": bool(m.INFO.get("paused")),
                                  "work_hours": m.INFO.get("work_hours") or {"on": False, "open": "10:00", "close": "23:00"},
                                  "stats": {k: self.stats(k) for k in ("today", "week", "month")}, "courier": bool(m.COURIER),
                                  "reviews": self.last_reviews(), "referral": {**m.referral_cfg(),
                                  "invited": m.db.execute("SELECT COUNT(*) FROM referrals").fetchone()[0],
                                  "rewarded": m.db.execute("SELECT COUNT(*) FROM referrals WHERE rewarded=1").fetchone()[0]}})

    def stats(self, period):
        m = self.m
        _, cond = m.PERIODS[period]
        n, total = m.db.execute(f"SELECT COUNT(*), COALESCE(SUM(total),0) FROM orders WHERE status IN {m.PAID_STATUSES} AND {cond}").fetchone()
        counts = {}
        for (items,) in m.db.execute(f"SELECT items FROM orders WHERE status IN {m.PAID_STATUSES} AND {cond}"):
            for iid, q in json.loads(items or "{}").items():
                counts[m.base_of(iid)] = counts.get(m.base_of(iid), 0) + q
        top = [{"id": i, "name": m.ITEMS[i]["name"], "qty": q} for i, q in sorted(counts.items(), key=lambda x: -x[1]) if i in m.ITEMS][:5]
        return {"orders": n, "revenue": total, "avg": total // n if n else 0, "top": top}

    def last_reviews(self):
        m = self.m
        out = []
        for oid, iid, rating, text, created in m.db.execute(
                "SELECT order_id,item_id,rating,text,created FROM dish_reviews ORDER BY created DESC LIMIT 20"):
            out.append({"order": oid, "name": m.ITEMS[iid]["name"] if iid in m.ITEMS else {"ru": iid}, "rating": rating, "text": text, "created": created})
        return out

    async def admin_item(self, request):
        """Правка блюда: цена, скидка, наличие (стоп-лист), название и описание."""
        if not self.owner(request):
            return self.deny()
        m = self.m
        body = await request.json()
        iid = str(body.get("id", ""))
        if iid not in m.ITEMS:
            return web.json_response({"error": "notfound"}, status=404)
        if "price" in body:
            price = body["price"]
            if not isinstance(price, int) or not 100 <= price <= 100_000_000:
                return web.json_response({"error": "price"}, status=400)
            m.set_override(f"price:{iid}", price)
        if "disc" in body:
            disc = body["disc"]
            if not isinstance(disc, int) or not 0 <= disc <= 90:
                return web.json_response({"error": "disc"}, status=400)
            m.set_override(f"disc:{iid}", disc)
        if "stop" in body:
            if body["stop"]:
                m.db.execute("INSERT OR IGNORE INTO stoplist(item_id) VALUES(?)", (iid,))
            else:
                m.db.execute("DELETE FROM stoplist WHERE item_id=?", (iid,))
            m.db.commit()
        if isinstance(body.get("name"), dict) or isinstance(body.get("desc"), dict):
            patch = {}
            for f in ("name", "desc"):
                if isinstance(body.get(f), dict):
                    patch[f] = {k: str(v).strip()[:120 if f == "name" else 400] for k, v in body[f].items() if k in ("ru", "uz", "en")}
            if not (patch.get("name", {}).get("ru", "x") or patch.get("name", {}).get("uz", "x")):
                return web.json_response({"error": "name"}, status=400)
            m.set_override(f"text:{iid}", json.dumps(patch, ensure_ascii=False))
        if isinstance(body.get("opts"), dict):  # острота и добавки к блюду
            m.set_override(f"opts:{iid}", json.dumps(m.clean_opts(body["opts"]), ensure_ascii=False))
        return web.json_response({"ok": True})

    async def admin_referral(self, request):
        """«Пригласи друга»: включить и задать скидки новому клиенту и тому, кто пригласил."""
        if not self.owner(request):
            return self.deny()
        body = await request.json()
        friend, bonus = body.get("friend"), body.get("bonus")
        if not all(isinstance(x, int) and 0 <= x <= 50 for x in (friend, bonus)):
            return web.json_response({"error": "percent"}, status=400)
        self.m.set_override("referral", json.dumps({"on": bool(body.get("on")), "friend": friend, "bonus": bonus}))
        return web.json_response({"ok": True})

    async def admin_new_item(self, request):
        if not self.owner(request):
            return self.deny()
        m = self.m
        body = await request.json()
        cat = str(body.get("cat", ""))
        price = body.get("price")
        name = m.full_text({k: str(v)[:120] for k, v in (body.get("name") or {}).items() if k in ("ru", "uz", "en")})
        desc = m.full_text({k: str(v)[:400] for k, v in (body.get("desc") or {}).items() if k in ("ru", "uz", "en")})
        if cat not in m.CATS:
            return web.json_response({"error": "cat"}, status=400)
        if not name["ru"]:
            return web.json_response({"error": "name"}, status=400)
        if not isinstance(price, int) or not 100 <= price <= 100_000_000:
            return web.json_response({"error": "price"}, status=400)
        item = {"id": m.new_item_id(), "price": price, "name": name, "desc": desc}
        m.add_item(cat, item)
        return web.json_response({"ok": True, "id": item["id"]})

    async def admin_new_cat(self, request):
        """Новый раздел меню, например «🍱 Комбо-наборы»: комбо добавляются в него как обычные блюда."""
        if not self.owner(request):
            return self.deny()
        body = await request.json()
        name = self.m.full_text({k: str(v)[:60] for k, v in (body.get("name") or {}).items() if k in ("ru", "uz", "en")})
        if not name["ru"]:
            return web.json_response({"error": "name"}, status=400)
        return web.json_response({"ok": True, "id": self.m.add_category(name)})

    async def admin_del_item(self, request):
        if not self.owner(request):
            return self.deny()
        body = await request.json()
        if not self.m.remove_item(str(body.get("id", ""))):
            return web.json_response({"error": "notcustom"}, status=400)
        return web.json_response({"ok": True})

    async def admin_photo(self, request):
        """Новое фото блюда (JPEG, до 5 МБ). Хранится рядом с базой и сразу видно в Mini App и в чате бота."""
        if not self.owner(request):
            return self.deny()
        m = self.m
        iid = request.query.get("id", "")
        if iid not in m.ITEMS:
            return web.json_response({"error": "notfound"}, status=404)
        data = await request.read()
        if not data or len(data) > MAX_PHOTO or not data.startswith(b"\xff\xd8\xff"):
            return web.json_response({"error": "photo"}, status=400)
        m.PHOTO_DIR.mkdir(parents=True, exist_ok=True)
        for ext in ("jpeg", "png"):
            (m.PHOTO_DIR / f"{iid}.{ext}").unlink(missing_ok=True)
        (m.PHOTO_DIR / f"{iid}.jpg").write_bytes(data)
        m.db.execute("DELETE FROM overrides WHERE key=?", (f"photo:{iid}",))  # старое фото из чата больше не показываем
        m.db.commit()
        m.ITEMS[iid].pop("photo_override", None)
        return web.json_response({"ok": True, "photo": self.photo_url(iid)})

    async def admin_status(self, request):
        if not self.owner(request):
            return self.deny()
        body = await request.json()
        try:
            res = await self.m.apply_order_status(self.bot, int(body.get("id")), str(body.get("res", "")))
        except (TypeError, ValueError):
            return web.json_response({"error": "bad"}, status=400)
        return web.json_response({"ok": res == "ok", "result": res}, status=200 if res == "ok" else 400)

    async def admin_promo(self, request):
        if not self.owner(request):
            return self.deny()
        m = self.m
        body = await request.json()
        code = re.sub(r"[^A-Z0-9_]", "", str(body.get("code", "")).upper())[:20]
        if not code:
            return web.json_response({"error": "code"}, status=400)
        if body.get("off"):
            m.db.execute("DELETE FROM promos WHERE code=?", (code,))
        else:
            pct = body.get("percent")
            if not isinstance(pct, int) or not 1 <= pct <= 90:
                return web.json_response({"error": "percent"}, status=400)
            m.db.execute("INSERT OR REPLACE INTO promos(code,percent) VALUES(?,?)", (code, pct))
        m.db.commit()
        return web.json_response({"ok": True})

    async def admin_hours(self, request):
        """Часы работы (вне их заказы не принимаются, кроме предзаказа на рабочее время) и пауза приёма заказов."""
        if not self.owner(request):
            return self.deny()
        m = self.m
        body = await request.json()
        if "paused" in body:
            m.toggle_pause(bool(body["paused"]))
        if "work_hours" in body:
            wh = body["work_hours"] or {}
            if not (TIME_RE.match(str(wh.get("open", ""))) and TIME_RE.match(str(wh.get("close", "")))):
                return web.json_response({"error": "time"}, status=400)
            m.set_override("work_hours", json.dumps({"on": bool(wh.get("on")), "open": wh["open"], "close": wh["close"]}))
        return web.json_response({"ok": True, "open": m.is_open()})

    async def admin_broadcast(self, request):
        """Рассылка от владельца всем клиентам бота. Идёт в фоне, по 20 сообщений в секунду, итог приходит владельцу в чат."""
        u = self.owner(request)
        if not u:
            return self.deny()
        if self.sending:
            return web.json_response({"error": "busy"}, status=409)
        body = await request.json()
        text = str(body.get("text", "")).strip()[:3500]
        if len(text) < 2:
            return web.json_response({"error": "empty"}, status=400)
        ids = [r[0] for r in self.m.db.execute("SELECT id FROM users")]
        self.sending = True
        asyncio.get_running_loop().create_task(self._broadcast(u["id"], ids, text))
        return web.json_response({"ok": True, "queued": len(ids)})

    async def _broadcast(self, owner_id, ids, text):
        sent = 0
        try:
            for uid in ids:
                try:
                    await self.bot.send_message(uid, text)
                    sent += 1
                except Exception:  # noqa: BLE001
                    pass
                await asyncio.sleep(0.05)
        finally:
            self.sending = False
        try:
            await self.bot.send_message(owner_id, f"📣 Рассылка завершена: доставлено {sent} из {len(ids)}")
        except Exception:  # noqa: BLE001
            pass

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
    app = web.Application(client_max_size=MAX_PHOTO + 64 * 1024)
    app.add_routes([web.get("/", w.index), web.get("/health", lambda r: web.json_response({"ok": True})), web.get("/photo/{name}", w.static),
                    web.get("/api/menu", w.menu), web.post("/api/lang", w.set_lang), web.post("/api/promo", w.promo), web.get("/api/orders", w.orders),
                    web.post("/api/order", w.order), web.post("/api/review", w.review), web.get("/api/reviews/{iid}", w.reviews),
                    web.post("/api/rate", w.rate_items),
                    web.get("/api/admin", w.admin_home), web.post("/api/admin/item", w.admin_item), web.post("/api/admin/new", w.admin_new_item), web.post("/api/admin/cat", w.admin_new_cat),
                    web.post("/api/admin/delete", w.admin_del_item), web.post("/api/admin/photo", w.admin_photo),
                    web.post("/api/admin/status", w.admin_status), web.post("/api/admin/promo", w.admin_promo),
                    web.post("/api/admin/hours", w.admin_hours), web.post("/api/admin/broadcast", w.admin_broadcast),
                    web.post("/api/admin/referral", w.admin_referral)])
    return app


async def start(mod, bot, token, port):
    runner = web.AppRunner(make_app(mod, bot, token))
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", port).start()
    log.info("Mini App on port %s", port)
    return runner
