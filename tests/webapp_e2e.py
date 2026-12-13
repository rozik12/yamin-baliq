import asyncio, hashlib, hmac, json, os, sys, time
from urllib.parse import urlencode
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, ROOT); os.chdir(ROOT)
import importlib.util
spec = importlib.util.spec_from_file_location("rbot", "bot.py"); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
import webapp
from aiohttp.test_utils import TestClient, TestServer
from unittest.mock import AsyncMock, MagicMock
TOKEN = os.environ["BOT_TOKEN"]
def init(uid=555, age=0):
    user = json.dumps({"id": uid, "first_name": "Али", "language_code": "ru"}, ensure_ascii=False)
    d = {"auth_date": str(int(time.time()) - age), "user": user, "query_id": "q"}
    s = "\n".join(f"{k}={v}" for k, v in sorted(d.items()))
    h = hmac.new(hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest(), s.encode(), hashlib.sha256).hexdigest()
    return urlencode({**d, "hash": h})
async def main():
    bot = MagicMock(); bot.send_message = AsyncMock(); bot.send_photo = AsyncMock(); bot.me = AsyncMock(return_value=MagicMock(username="pazandachickbot"))
    m.ADMINS.add(111)
    m.INFO["work_hours"] = {"on": False, "open": "10:00", "close": "23:00"}  # тест не должен зависеть от времени суток
    async with TestClient(TestServer(webapp.make_app(m, bot, TOKEN))) as c:
        H = {"X-Init-Data": init()}
        r = await c.get("/api/menu"); assert r.status == 401
        r = await c.get("/api/menu", headers={"X-Init-Data": init(age=90000)}); assert r.status == 401
        r = await c.get("/api/menu", headers={"X-Init-Data": init().replace("query_id=q", "query_id=z")}); assert r.status == 401
        r = await c.get("/api/menu", headers=H); j = await r.json(); assert r.status == 200, j
        ids = [i["id"] for ct in j["cats"] for i in ct["items"]]; print("items", ids, j["lang"], j["info"]["payments"])
        assert (await c.get("/photo/doner.jpg")).status == 200 and (await c.get("/photo/logo.jpg")).status == 200
        assert (await c.get("/photo/..%2Fbot.py")).status == 404
        assert (await c.get("/")).status == 200
        base = {"items": {"doner": 2, "lavash": 1}, "kind": "delivery", "address": "ул. Навои 5", "phone": "+998901234567", "pay": "pay_cash"}
        for bad in ({**base, "items": {}}, {**base, "phone": "x"}, {**base, "address": ""}, {**base, "items": {"nope": 1}}, {**base, "items": {"doner": 999}}):
            r = await c.post("/api/order", headers=H, json=bad); assert r.status == 400, (bad, r.status)
        r = await c.post("/api/order", headers=H, json=base); j = await r.json(); assert r.status == 200 and j["ok"], j
        print("order", j)
        assert j["total"] == 25000 * 3
        sent = [a.args[0] for a in bot.send_message.call_args_list]; assert 111 in sent and 555 in sent, sent
        r = await c.get("/api/orders", headers=H); o = (await r.json())["orders"]; assert o[0]["id"] == j["id"] and o[0]["items"] == {"doner": 2, "lavash": 1}
        pr = await c.post("/api/promo", headers=H, json={"code": "nope"}); assert pr.status == 404
        m.db.execute("INSERT OR REPLACE INTO promos(code,percent) VALUES('PZ10',10)"); m.db.commit()
        pr = await c.post("/api/promo", headers=H, json={"code": "pz10"}); assert (await pr.json())["percent"] == 10
        r = await c.post("/api/order", headers=H, json={**base, "promo": "PZ10"}); j2 = await r.json(); assert j2["total"] == 67500, j2
        for _ in range(3):
            r = await c.post("/api/order", headers=H, json=base)
        assert r.status == 429  # не больше 3 заказов за 5 минут
        r = await c.post("/api/review", headers=H, json={"text": "Вкусно", "rating": 5}); assert r.status == 200
        r = await c.post("/api/lang", headers=H, json={"lang": "uz"}); assert m.lang_of(555) == "uz"
        # часы работы: вне часов заказ «на сейчас» не принимается, предзаказ ко времени принимается
        m.INFO["work_hours"] = {"on": True, "open": "00:00", "close": "00:01"}
        H2 = {"X-Init-Data": init(uid=777)}
        r = await c.post("/api/order", headers=H2, json=base); assert r.status == 409, r.status
        from datetime import datetime, timedelta, timezone
        m.INFO["work_hours"] = {"on": True, "open": "00:00", "close": "23:59"}
        when = (datetime.now(timezone.utc) + timedelta(hours=m.TZ_HOURS, days=1)).replace(hour=12, minute=0).strftime("%Y-%m-%dT%H:%M")
        r = await c.post("/api/order", headers=H2, json={**base, "when": when}); assert r.status == 200, await r.text()
        r = await c.post("/api/order", headers=H2, json={**base, "when": "2000-01-01T12:00"}); assert r.status == 400
        m.INFO["work_hours"] = {"on": False}
        # панель владельца: чужому нельзя, владельцу можно
        r = await c.get("/api/admin", headers=H); assert r.status == 403
        A = {"X-Init-Data": init(uid=111)}
        r = await c.get("/api/admin", headers=A); d = await r.json(); assert r.status == 200 and d["orders"], d
        r = await c.post("/api/admin/item", headers=H, json={"id": "doner", "price": 1000}); assert r.status == 403
        r = await c.post("/api/admin/item", headers=A, json={"id": "doner", "price": 30000, "disc": 10, "stop": True}); assert r.status == 200, await r.text()
        assert m.ITEMS["doner"]["price"] == 27000 and m.ITEMS["doner"]["base_price"] == 30000
        r = await c.post("/api/admin/item", headers=A, json={"id": "doner", "stop": False}); assert r.status == 200
        r = await c.post("/api/admin/new", headers=A, json={"cat": m.DATA["categories"][0]["id"], "name": {"ru": "Комбо 1"}, "price": 50000})
        nid = (await r.json())["id"]; assert nid in m.ITEMS
        jpg = (await c.get("/photo/doner.jpg"))
        r = await c.post(f"/api/admin/photo?id={nid}", headers={**A, "Content-Type": "image/jpeg"}, data=await jpg.read()); assert r.status == 200, await r.text()
        assert (await c.get(f"/photo/{nid}.jpg")).status == 200
        r = await c.post("/api/admin/delete", headers=A, json={"id": nid}); assert r.status == 200 and nid not in m.ITEMS
        r = await c.post("/api/admin/promo", headers=A, json={"code": "TEST5", "percent": 5}); assert r.status == 200
        oid = d["orders"][0]["id"]
        r = await c.post("/api/admin/status", headers=A, json={"id": oid, "res": "ok"}); assert r.status == 200, await r.text()
        r = await c.post("/api/admin/hours", headers=A, json={"paused": True}); assert r.status == 200 and m.INFO.get("paused")
        r = await c.post("/api/admin/hours", headers=A, json={"paused": False}); assert r.status == 200
        r = await c.post("/api/admin/broadcast", headers=H, json={"text": "Привет"}); assert r.status == 403
        # острота и добавки: владелец задаёт, клиент заказывает вариант, цена = блюдо + добавки
        opts = {"spicy": True, "addons": [{"name": {"ru": "Сыр", "uz": "Pishloq"}, "price": 3000}, {"name": {"ru": "Халапеньо"}, "price": 2000}]}
        r = await c.post("/api/admin/item", headers=A, json={"id": "lavash", "opts": opts}); assert r.status == 200, await r.text()
        H3 = {"X-Init-Data": init(uid=888)}
        j = await (await c.get("/api/menu", headers=H3)).json()
        lv = [i for ct in j["cats"] for i in ct["items"] if i["id"] == "lavash"][0]; assert lv["opts"]["spicy"] and len(lv["opts"]["addons"]) == 2, lv
        lp = m.ITEMS["lavash"]["price"]
        for bad in ("lavash~3~", "lavash~1~zz", "doner~1~", "lavash~1~a0~x"):
            r = await c.post("/api/order", headers=H3, json={**base, "items": {bad: 1}}); assert r.status == 400, (bad, r.status)
        r = await c.post("/api/order", headers=H3, json={**base, "items": {"lavash~2~a1.a0": 1, "lavash~1~a1": 2}}); j = await r.json(); assert r.status == 200, j
        assert j["total"] == lp + 5000 + 2 * (lp + 2000), (j, lp)
        o = (await (await c.get("/api/orders", headers=H3)).json())["orders"][0]
        assert "Сыр" in o["names"]["lavash~2~a0.a1"] and "очень остро" in o["names"]["lavash~2~a0.a1"], o
        # «Пригласи друга»: выключено по умолчанию, владелец включает
        j = await (await c.get("/api/menu", headers=H3)).json(); assert not j["referral"]["on"]
        assert m.register_referral(901, "ref888") == 0
        r = await c.post("/api/admin/referral", headers=H, json={"on": True, "friend": 15, "bonus": 10}); assert r.status == 403
        r = await c.post("/api/admin/referral", headers=A, json={"on": True, "friend": 99, "bonus": 10}); assert r.status == 400
        r = await c.post("/api/admin/referral", headers=A, json={"on": True, "friend": 15, "bonus": 10}); assert r.status == 200
        j = await (await c.get("/api/menu", headers=H3)).json(); assert j["referral"]["link"] == "https://t.me/pazandachickbot?start=ref888", j["referral"]
        assert m.register_referral(888, "ref888") == 0 and m.register_referral(901, "ref123456") == 0
        assert m.register_referral(901, "ref888") == 15 and m.register_referral(901, "ref888") == 0
        H4 = {"X-Init-Data": init(uid=901)}
        j = await (await c.get("/api/menu", headers=H4)).json(); assert j["referral"]["my_bonus"] == 15, j["referral"]
        r = await c.post("/api/order", headers=H4, json={**base, "kind": "pickup", "items": {"doner": 1}}); jo = await r.json(); assert r.status == 200, jo
        dp = m.ITEMS["doner"]["price"]; assert jo["total"] == dp - dp * 15 // 100, (jo, dp)
        assert m.open_bonus(901) is None  # бонус потрачен
        bot.send_message.reset_mock()
        for st in ("ok", "done"):
            r = await c.post("/api/admin/status", headers=A, json={"id": jo["id"], "res": st}); assert r.status == 200, (st, await r.text())
        assert m.open_bonus(888)[1] == 10, "пригласивший получает бонус"
        assert 888 in [a.args[0] for a in bot.send_message.call_args_list]
        r = await c.post("/api/admin/status", headers=A, json={"id": jo["id"], "res": "done"})
        assert len(m.db.execute("SELECT * FROM bonuses WHERE user_id=888").fetchall()) == 1  # только один раз
        d = await (await c.get("/api/admin", headers=A)).json(); assert d["referral"]["invited"] == 1 and d["referral"]["rewarded"] == 1, d["referral"]
        print("ALL OK")
asyncio.run(main())
