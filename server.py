import asyncio, hashlib, hmac, json, os, sqlite3, time
from urllib.parse import parse_qsl

import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandObject, CommandStart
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

for col in ("qty INTEGER DEFAULT 1", "unit REAL", "bal_before REAL", "bal_after REAL", "done_ts INTEGER"):
    try:
        db.execute("ALTER TABLE tx ADD COLUMN " + col)
    except sqlite3.OperationalError:
        pass
db.commit()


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
    rows = db.execute("SELECT id,kind,title,usd,qty,unit,bal_before,bal_after,method,ref,status,ts,done_ts FROM tx WHERE uid=? ORDER BY id DESC LIMIT 30", (uid,)).fetchall()
    return web.json_response({"bal": round(u["bal"], 2), "tx": [dict(r) for r in rows]})


async def order(req):
    uid = auth(req)
    b = await req.json()
    cat = await catalog()
    c = next(x for x in cat["cats"] if x["id"] == b["cid"])
    i = c["items"][int(b["ix"])]
    unit = usd_of(i, cat["rate"])
    qty = int(b.get("qty", 1))
    if not 1 <= qty <= 100:
        raise ValueError
    price = round(unit * qty, 2)
    target = str(b["target"]).strip()[:200]
    if not target:
        raise ValueError
    u = db.execute("SELECT bal,name FROM users WHERE id=?", (uid,)).fetchone()
    if u["bal"] < price:
        return web.json_response({"err": "رصيدك غير كافٍ، اشحن رصيدك أولاً"}, status=400)
    before = round(u["bal"], 2)
    after = round(before - price, 2)
    db.execute("UPDATE users SET bal=? WHERE id=?", (after, uid))
    cur = db.execute("INSERT INTO tx(uid,kind,title,usd,qty,unit,bal_before,bal_after,ref,ts) VALUES(?,?,?,?,?,?,?,?,?,?)",
                     (uid, "order", i["n"], price, qty, unit, before, after, target, int(time.time())))
    db.commit()
    tid = cur.lastrowid
    await bot.send_message(ADMIN, f"🆕 طلب #{tid}\nالمنتج: {i['n']}\nالكمية: {qty}\nالسعر: ${price}\nالبيانات: {target}\nالزبون: {u['name']} ({uid})",
                           reply_markup=admin_kb("o", tid))
    return web.json_response({"ok": 1, "bal": after})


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
    now = int(time.time())
    db.execute("UPDATE tx SET status=?, done_ts=? WHERE id=?", ("done" if ok else "rejected", now, tid))
    if kind == "d" and ok:
        b0 = db.execute("SELECT bal FROM users WHERE id=?", (t["uid"],)).fetchone()["bal"]
        db.execute("UPDATE users SET bal=? WHERE id=?", (round(b0 + t["usd"], 2), t["uid"]))
        db.execute("UPDATE tx SET bal_before=?, bal_after=? WHERE id=?", (round(b0, 2), round(b0 + t["usd"], 2), tid))
    if kind == "o" and not ok:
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
    from aiogram.types import ReplyKeyboardRemove
    await m.answer("أهلاً بك 👋\nافتح المتجر من الزر الأزرق بجانب خانة الكتابة.", reply_markup=ReplyKeyboardRemove())


ADMIN_ONLY = F.from_user.id == ADMIN


def args(c, n):
    a = (c.args or "").split()
    if len(a) < n:
        raise ValueError
    return a


@dp.message(Command("help"), ADMIN_ONLY)
async def a_help(m: Message):
    await m.answer("أوامر الأدمن:\n/bal ID - رصيد زبون وآخر عملياته\n/add ID مبلغ - إضافة رصيد يدوي\n/sub ID مبلغ - خصم رصيد\n/pending - العمليات المعلقة\n/stats - إحصائيات")


async def move(m, command, sign):
    try:
        a = args(command, 2)
        uid, amt = int(a[0]), round(float(a[1]), 2)
        u = db.execute("SELECT bal FROM users WHERE id=?", (uid,)).fetchone()
        if amt <= 0 or not u or (sign < 0 and u["bal"] < amt):
            raise ValueError
    except ValueError:
        return await m.answer("تأكد من الصيغة: /add ID مبلغ\nوأن الزبون فتح المتجر مرة، وأن الرصيد يكفي عند الخصم.")
    db.execute("UPDATE users SET bal=bal+? WHERE id=?", (sign * amt, uid))
    kind, title = ("deposit", "إيداع") if sign > 0 else ("order", "خصم يدوي")
    now = int(time.time())
    db.execute("INSERT INTO tx(uid,kind,title,usd,method,ref,status,ts,done_ts,bal_before,bal_after) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               (uid, kind, title, amt, "يدوي", f"manual-{time.time_ns()}", "done", now, now,
                round(u["bal"], 2), round(u["bal"] + sign * amt, 2)))
    db.commit()
    try:
        await bot.send_message(uid, f"✅ تم شحن رصيدك بمبلغ ${amt}" if sign > 0 else f"ℹ️ تم خصم ${amt} من رصيدك")
    except Exception:
        pass
    await m.answer(f"تم. الرصيد الجديد: ${round(u['bal'] + sign * amt, 2)}")


@dp.message(Command("add"), ADMIN_ONLY)
async def a_add(m: Message, command: CommandObject):
    await move(m, command, 1)


@dp.message(Command("sub"), ADMIN_ONLY)
async def a_sub(m: Message, command: CommandObject):
    await move(m, command, -1)


@dp.message(Command("bal"), ADMIN_ONLY)
async def a_bal(m: Message, command: CommandObject):
    try:
        uid = int(args(command, 1)[0])
    except ValueError:
        return await m.answer("الصيغة: /bal ID")
    u = db.execute("SELECT name,bal FROM users WHERE id=?", (uid,)).fetchone()
    if not u:
        return await m.answer("زبون غير موجود")
    rows = db.execute("SELECT id,kind,title,usd,status FROM tx WHERE uid=? ORDER BY id DESC LIMIT 5", (uid,)).fetchall()
    lines = "\n".join(f"#{r['id']} {'إيداع' if r['kind'] == 'deposit' else r['title']} ${r['usd']} {r['status']}" for r in rows)
    await m.answer(f"{u['name']} ({uid})\nالرصيد: ${round(u['bal'], 2)}\n\n{lines or 'لا عمليات'}")


@dp.message(Command("pending"), ADMIN_ONLY)
async def a_pending(m: Message):
    rows = db.execute("SELECT id,kind,title,usd,uid FROM tx WHERE status='pending' ORDER BY id").fetchall()
    lines = "\n".join(f"#{r['id']} {'إيداع' if r['kind'] == 'deposit' else r['title']} ${r['usd']} ({r['uid']})" for r in rows)
    await m.answer(lines or "لا توجد عمليات معلقة")


@dp.message(Command("stats"), ADMIN_ONLY)
async def a_stats(m: Message):
    q = lambda s: db.execute(s).fetchone()[0]
    users = q("SELECT COUNT(*) FROM users")
    held = round(q("SELECT COALESCE(SUM(bal),0) FROM users"), 2)
    pend = q("SELECT COUNT(*) FROM tx WHERE status='pending'")
    deps = round(q("SELECT COALESCE(SUM(usd),0) FROM tx WHERE kind='deposit' AND status='done'"), 2)
    sales = round(q("SELECT COALESCE(SUM(usd),0) FROM tx WHERE kind='order' AND status='done' AND title!='خصم يدوي'"), 2)
    await m.answer(f"👥 الزبائن: {users}\n💼 مجموع الأرصدة: ${held}\n⏳ معلّق: {pend}\n💰 إجمالي الإيداعات: ${deps}\n🛒 إجمالي المبيعات: ${sales}")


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
