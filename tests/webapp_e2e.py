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
    bot = MagicMock(); bot.send_message = AsyncMock(); bot.send_photo = AsyncMock()
    m.ADMINS.add(111)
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
        print("ALL OK")
asyncio.run(main())
