import asyncio, hashlib, hmac, json, os, sqlite3, time
from urllib.parse import parse_qsl

import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import (CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup,
                           KeyboardButton, Message, ReplyKeyboardMarkup, WebAppInfo)

TOKEN = os.environ["BOT_TOKEN"]
ADMIN = int(os.environ["ADMIN_ID"])
SITE = "https://jonessteph589-ai.github.io/Shop/"
ORIGIN = "https://jonessteph589-ai.github.io"
PORT = 8080

bot = Bot(TOKEN)
dp = Dispatcher()
db = sqlite3.connect("shop.db")
db.row_factory = sqlite3.Row
db.executescript("""
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT, bal REAL DEFAULT 0);
CREATE TABLE IF NOT EXISTS tx(id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER, kind TEXT,
  title TEXT, usd REAL, method TEXT, ref TEXT, status TEXT DEFAULT 'pending', ts INTEGER);
""")

_cache = {"t": 0, "d": None}


async def catalog():
    if time.time() - _cache["t"] > 60:
        async with aiohttp.ClientSession() as s:
            async with s.get(SITE + "products.json") as r:
                _cache["d"] = json.loads(await r.text())
                _cache["t"] = time.time()
    return _cache["d"]


def usd_of(i, rate):
    return i["d"] if "d" in i else round(i["p"] / rate, 2)


def auth(req):
    d = dict(parse_qsl(req.headers.get("X-Init", "")))
    h = d.pop("hash", "")
    chk = "\n".join(f"{k}={v}" for k, v in sorted(d.items()))
    key = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    good = hmac.new(key, chk.encode(), hashlib.sha256).hexdigest()
    if not h or not hmac.compare_digest(good, h) or time.time() - int(d.get("auth_date", 0)) > 86400:
        raise web.HTTPUnauthorized()
    u = json.loads(d["user"])
    db.execute("INSERT INTO users(id,name) VALUES(?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name",
               (u["id"], u.get("first_name", "")))
    db.commit()
    return u["id"]


def admin_kb(prefix, i):
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ قبول", callback_data=f"{prefix}ok:{i}"),
        InlineKeyboardButton(text="❌ رفض", callback_data=f"{prefix}no:{i}"),
    ]])


@web.middleware
async def cors(req, handler):
    try:
        r = web.Response() if req.method == "OPTIONS" else await handler(req)
    except web.HTTPException as e:
        r = e
    except (StopIteration, IndexError, KeyError, ValueError, TypeError):
        r = web.json_response({"err": "طلب غير صالح"}, status=400)
    r.headers["Access-Control-Allow-Origin"] = ORIGIN
    r.headers["Access-Control-Allow-Headers"] = "Content-Type, X-Init"
    return r


async def health(req):
    return web.Response(text="ok")


async def me(req):
    uid = auth(req)
    u = db.execute("SELECT bal FROM users WHERE id=?", (uid,)).fetchone()
    rows = db.execute("SELECT id,kind,title,usd,method,status,ts FROM tx WHERE uid=? ORDER BY id DESC LIMIT 30", (uid,)).fetchall()
    return web.json_response({"bal": round(u["bal"], 2), "tx": [dict(r) for r in rows]})


async def order(req):
    uid = auth(req)
    b = await req.json()
    cat = await catalog()
    c = next(x for x in cat["cats"] if x["id"] == b["cid"])
    i = c["items"][int(b["ix"])]
    price = usd_of(i, cat["rate"])
    target = str(b["target"]).strip()[:200]
    if not target:
        raise ValueError
    u = db.execute("SELECT bal,name FROM users WHERE id=?", (uid,)).fetchone()
    if u["bal"] < price:
        return web.json_response({"err": "رصيدك غير كافٍ، اشحن رصيدك أولاً"}, status=400)
    db.execute("UPDATE users SET bal=bal-? WHERE id=?", (price, uid))
    cur = db.execute("INSERT INTO tx(uid,kind,title,usd,ref,ts) VALUES(?,?,?,?,?,?)",
                     (uid, "order", i["n"], price, target, int(time.time())))
    db.commit()
    tid = cur.lastrowid
    await bot.send_message(ADMIN, f"🆕 طلب #{tid}\nالمنتج: {i['n']}\nالسعر: ${price}\nالبيانات: {target}\nالزبون: {u['name']} ({uid})",
                           reply_markup=admin_kb("o", tid))
    return web.json_response({"ok": 1, "bal": round(u["bal"] - price, 2)})


async def deposit(req):
    uid = auth(req)
    b = await req.json()
    amt = round(float(b["usd"]), 2)
    txn = str(b["txn"]).strip()[:100]
    method = str(b["method"]).strip()[:40]
    if amt <= 0 or not txn:
        raise ValueError
    if db.execute("SELECT 1 FROM tx WHERE kind='deposit' AND ref=? AND status!='rejected'", (txn,)).fetchone():
        return web.json_response({"err": "رقم العملية مستخدم سابقاً"}, status=400)
    name = db.execute("SELECT name FROM users WHERE id=?", (uid,)).fetchone()["name"]
    cur = db.execute("INSERT INTO tx(uid,kind,title,usd,method,ref,ts) VALUES(?,?,?,?,?,?,?)",
                     (uid, "deposit", "إيداع", amt, method, txn, int(time.time())))
    db.commit()
    tid = cur.lastrowid
    await bot.send_message(ADMIN, f"💰 إيداع #{tid}\nالمبلغ: ${amt}\nالطريقة: {method}\nرقم العملية: {txn}\nالزبون: {name} ({uid})",
                           reply_markup=admin_kb("d", tid))
    return web.json_response({"ok": 1})


@dp.callback_query(F.data.regexp(r"^[do](ok|no):\d+$"))
async def decide(c: CallbackQuery):
    if c.from_user.id != ADMIN:
        return await c.answer("غير مسموح", show_alert=True)
    kind, act, tid = c.data[0], c.data[1:3], int(c.data.split(":")[1])
    t = db.execute("SELECT * FROM tx WHERE id=?", (tid,)).fetchone()
    if not t or t["status"] != "pending":
        return await c.answer("تمت معالجته مسبقاً")
    ok = act == "ok"
    db.execute("UPDATE tx SET status=? WHERE id=?", ("done" if ok else "rejected", tid))
    if (kind == "d" and ok) or (kind == "o" and not ok):
        db.execute("UPDATE users SET bal=bal+? WHERE id=?", (t["usd"], t["uid"]))
    db.commit()
    if kind == "d":
        msg = f"✅ تم شحن رصيدك بمبلغ ${t['usd']}" if ok else f"❌ تم رفض الإيداع #{tid}"
    else:
        msg = f"✅ تم تنفيذ طلبك #{tid}" if ok else f"❌ تم رفض طلبك #{tid} وأُعيد المبلغ لرصيدك"
    await bot.send_message(t["uid"], msg)
    await c.message.edit_text(c.message.text + f"\n\nالحالة: {'✅ تم' if ok else '❌ مرفوض'}")
    await c.answer("تم")


@dp.message(CommandStart())
async def start(m: Message):
    kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="🛍 افتح المتجر", web_app=WebAppInfo(url=SITE))]],
        resize_keyboard=True)
    await m.answer("أهلاً بك 👋 افتح المتجر من الزر بالأسفل", reply_markup=kb)


async def main():
    app = web.Application(middlewares=[cors])
    app.add_routes([web.get("/", health), web.get("/api/me", me),
                    web.post("/api/order", order), web.post("/api/deposit", deposit)])
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", PORT).start()
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
