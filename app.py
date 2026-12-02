import os, hmac, hashlib, json, csv, io, asyncio, time, urllib.parse, logging
from datetime import date, datetime, timedelta
from datetime import date as DateT
from contextlib import asynccontextmanager
from typing import Optional
from dotenv import load_dotenv
from fastapi import FastAPI, Depends, HTTPException, Header
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import (create_engine, Column, Integer, BigInteger, String, Date, DateTime,
                        Boolean, ForeignKey, Text, func)
from sqlalchemy.orm import declarative_base, sessionmaker, Session, relationship
from aiogram import Bot, Dispatcher
from aiogram.filters import Command, CommandStart
from aiogram.types import (Message, InlineKeyboardMarkup, InlineKeyboardButton,
                           WebAppInfo, BufferedInputFile, MenuButtonWebApp)

load_dotenv()
log = logging.getLogger("nasiya")
logging.basicConfig(level=logging.INFO)
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMINS = {int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x}
WEBAPP_URL = os.getenv("WEBAPP_URL", "")
DEV_MODE = os.getenv("DEV_MODE", "0") == "1"
DB_URL = os.getenv("DATABASE_URL") or "sqlite:///nasiya.db"
if DB_URL.startswith("postgres://"):
    DB_URL = DB_URL.replace("postgres://", "postgresql://", 1)
engine = create_engine(DB_URL, pool_pre_ping=True,
                       connect_args={"check_same_thread": False} if DB_URL.startswith("sqlite") else {})
Session_ = sessionmaker(bind=engine, autoflush=False)
Base = declarative_base()
TZ = timedelta(hours=5)  # Toshkent
def today(): return (datetime.utcnow() + TZ).date()

class Customer(Base):
    __tablename__ = "customers"
    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False)
    phone = Column(String(40), default="", index=True)
    address = Column(String(300), default="")
    note = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    deleted = Column(Boolean, default=False)
class Sale(Base):
    __tablename__ = "sales"
    id = Column(Integer, primary_key=True)
    customer_id = Column(Integer, ForeignKey("customers.id"), index=True)
    product = Column(String(300), nullable=False)
    price = Column(BigInteger, nullable=False)
    qty = Column(Integer, default=1)
    total = Column(BigInteger, nullable=False)
    down = Column(BigInteger, default=0)
    date = Column(Date, default=today)
    due = Column(Date, nullable=True)
    note = Column(Text, default="")
    deleted = Column(Boolean, default=False)
class Payment(Base):
    __tablename__ = "payments"
    id = Column(Integer, primary_key=True)
    customer_id = Column(Integer, ForeignKey("customers.id"), index=True)
    amount = Column(BigInteger, nullable=False)
    method = Column(String(20), default="naqd")
    date = Column(Date, default=today)
    note = Column(Text, default="")
    deleted = Column(Boolean, default=False)
class Audit(Base):
    __tablename__ = "audit"
    id = Column(Integer, primary_key=True)
    ts = Column(DateTime, default=datetime.utcnow)
    admin = Column(BigInteger)
    action = Column(String(60))
    detail = Column(Text)
class Meta(Base):
    __tablename__ = "meta"
    k = Column(String(50), primary_key=True)
    v = Column(String(200))

def db():
    s = Session_()
    try: yield s
    finally: s.close()

def money(n): return f"{int(n):,}".replace(",", " ") + " so'm"
def audit(s, admin, action, detail):
    s.add(Audit(admin=admin, action=action, detail=detail))

# ---------- Telegram auth ----------
def verify_init(init_data: str) -> Optional[int]:
    try:
        pairs = dict(urllib.parse.parse_qsl(init_data, keep_blank_values=True))
        h = pairs.pop("hash", None)
        s = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
        key = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        calc = hmac.new(key, s.encode(), hashlib.sha256).hexdigest()
        if not h or not hmac.compare_digest(calc, h): return None
        if time.time() - int(pairs.get("auth_date", 0)) > 86400 * 3: return None
        return int(json.loads(pairs["user"])["id"])
    except Exception:
        return None

def admin(x_init_data: str = Header(default="")) -> int:
    if DEV_MODE and not x_init_data: return next(iter(ADMINS), 0)
    uid = verify_init(x_init_data)
    if uid is None or uid not in ADMINS:
        raise HTTPException(401, "Ruxsat yo'q")
    return uid

# ---------- hisob-kitob ----------
def balances(s: Session):
    """customer_id -> dict(total, paid, debt)"""
    out = {}
    for cid, t, d in s.query(Sale.customer_id, func.sum(Sale.total), func.sum(Sale.down)).filter(Sale.deleted == False).group_by(Sale.customer_id):
        out[cid] = {"total": int(t or 0), "paid": int(d or 0)}
    for cid, p in s.query(Payment.customer_id, func.sum(Payment.amount)).filter(Payment.deleted == False).group_by(Payment.customer_id):
        out.setdefault(cid, {"total": 0, "paid": 0})["paid"] += int(p or 0)
    for v in out.values(): v["debt"] = v["total"] - v["paid"]
    return out
def bal(s, cid):
    return balances_one(s, cid)
def balances_one(s, cid):
    t = s.query(func.coalesce(func.sum(Sale.total), 0), func.coalesce(func.sum(Sale.down), 0)).filter(Sale.customer_id == cid, Sale.deleted == False).one()
    p = s.query(func.coalesce(func.sum(Payment.amount), 0)).filter(Payment.customer_id == cid, Payment.deleted == False).scalar()
    total, paid = int(t[0]), int(t[1]) + int(p)
    return {"total": total, "paid": paid, "debt": total - paid}
def cust_dict(c, b=None):
    b = b or {"total": 0, "paid": 0, "debt": 0}
    return {"id": c.id, "name": c.name, "phone": c.phone, "address": c.address, "note": c.note,
            "created": c.created_at.date().isoformat(), **b}

# ---------- Bot ----------
bot: Optional[Bot] = Bot(BOT_TOKEN) if BOT_TOKEN else None
dp = Dispatcher()
async def notify(text: str):
    if not bot: return
    for a in ADMINS:
        try: await bot.send_message(a, text, parse_mode="HTML")
        except Exception as e: log.warning("notify %s: %s", a, e)
def kb():
    if not WEBAPP_URL.startswith("https"): return None
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="📱 Panelni ochish", web_app=WebAppInfo(url=WEBAPP_URL))]])
def is_admin(m: Message): return m.from_user and m.from_user.id in ADMINS
async def deny(m: Message): await m.answer("⛔ Kechirasiz, bu bot faqat administratorlar uchun.")

@dp.message(CommandStart())
async def c_start(m: Message):
    if not is_admin(m): return await deny(m)
    await m.answer("👋 <b>Nasiya boshqaruv botiga xush kelibsiz!</b>\n\nBuyruqlar: /panel /qarz /qarzdorlar /hisobot /zaxira /yordam", parse_mode="HTML", reply_markup=kb())
@dp.message(Command("panel"))
async def c_panel(m: Message):
    if not is_admin(m): return await deny(m)
    await m.answer("Boshqaruv paneli:" if kb() else "WEBAPP_URL (https) sozlanmagan.", reply_markup=kb())
@dp.message(Command("qarz"))
async def c_qarz(m: Message):
    if not is_admin(m): return await deny(m)
    with Session_() as s:
        b = balances(s); d = [v for v in b.values() if v["debt"] > 0]
    await m.answer(f"💰 <b>Umumiy qarz:</b> {money(sum(v['debt'] for v in d))}\n👥 Qarzdorlar: {len(d)} ta", parse_mode="HTML")
@dp.message(Command("qarzdorlar"))
async def c_list(m: Message):
    if not is_admin(m): return await deny(m)
    with Session_() as s:
        b = balances(s)
        rows = [(c, b.get(c.id, {}).get("debt", 0)) for c in s.query(Customer).filter(Customer.deleted == False)]
    rows = sorted([r for r in rows if r[1] > 0], key=lambda r: -r[1])[:30]
    if not rows: return await m.answer("🎉 Qarzdorlar yo'q.")
    await m.answer("<b>Eng katta qarzdorlar:</b>\n" + "\n".join(f"{i}. {c.name} — {money(d)}" for i, (c, d) in enumerate(rows, 1)), parse_mode="HTML", reply_markup=kb())
@dp.message(Command("hisobot"))
async def c_rep(m: Message):
    if not is_admin(m): return await deny(m)
    with Session_() as s: r = dashboard_data(s)
    await m.answer(f"📊 <b>Hisobot</b>\nUmumiy qarz: {money(r['total_debt'])}\nQarzdorlar: {r['debtors']} ta\nBugun tushgan: {money(r['today_in'])}\nJami to'langan: {money(r['total_paid'])}", parse_mode="HTML", reply_markup=kb())
@dp.message(Command("zaxira"))
async def c_backup(m: Message):
    if not is_admin(m): return await deny(m)
    with Session_() as s: data = backup_data(s)
    await m.answer_document(BufferedInputFile(json.dumps(data, ensure_ascii=False, indent=1).encode(), f"zaxira_{today()}.json"), caption="💾 Zaxira nusxa")
@dp.message(Command("yordam"))
async def c_help(m: Message):
    if not is_admin(m): return await deny(m)
    await m.answer("/panel — boshqaruv paneli\n/qarz — umumiy qarz\n/qarzdorlar — ro'yxat\n/hisobot — qisqa hisobot\n/zaxira — ma'lumotlar nusxasi\n\nTo'lov va nasiyalarni Mini App orqali kiriting.")

async def reminder_loop():
    sent = None
    while True:
        try:
            now = datetime.utcnow() + TZ
            if now.hour >= 9 and sent != now.date():
                sent = now.date()
                with Session_() as s:
                    b = balances(s); lim = now.date() + timedelta(days=1); lines = []
                    for cid, in s.query(Sale.customer_id).filter(Sale.deleted == False, Sale.due != None, Sale.due <= lim).distinct():
                        if b.get(cid, {}).get("debt", 0) > 0:
                            c = s.get(Customer, cid)
                            if c and not c.deleted:
                                due = min(x.due for x in s.query(Sale).filter(Sale.customer_id == cid, Sale.deleted == False, Sale.due != None))
                                tag = "❗ muddati o'tgan" if due < now.date() else "⏰ yaqin"
                                lines.append(f"{tag}: {c.name} {c.phone} — {money(b[cid]['debt'])} ({due})")
                if lines: await notify("🔔 <b>To'lov eslatmasi</b>\n" + "\n".join(lines))
        except Exception as e: log.warning("reminder: %s", e)
        await asyncio.sleep(600)

@asynccontextmanager
async def lifespan(app):
    Base.metadata.create_all(engine)
    tasks = [asyncio.create_task(reminder_loop())]
    if bot:
        await bot.delete_webhook(drop_pending_updates=False)
        if WEBAPP_URL.startswith("https"):
            try: await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text="Panel", web_app=WebAppInfo(url=WEBAPP_URL)))
            except Exception as e: log.warning("menu: %s", e)
        tasks.append(asyncio.create_task(dp.start_polling(bot, handle_signals=False)))
    else: log.warning("BOT_TOKEN yo'q: bot ishlamaydi")
    yield
    for t in tasks: t.cancel()
    if bot: await bot.session.close()

app = FastAPI(lifespan=lifespan)

# ---------- schemalar ----------
class CustIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    phone: str = ""; address: str = ""; note: str = ""
class SaleIn(BaseModel):
    customer_id: Optional[int] = None
    new_customer: Optional[CustIn] = None
    product: str = Field(min_length=1)
    price: int = Field(gt=0); qty: int = Field(default=1, gt=0)
    down: int = Field(default=0, ge=0)
    date: Optional[DateT] = None; due: Optional[DateT] = None; note: str = ""
class PayIn(BaseModel):
    customer_id: Optional[int] = None
    amount: int = Field(gt=0)
    method: str = "naqd"; date: Optional[DateT] = None; note: str = ""

def get_cust(s, cid):
    c = s.get(Customer, cid)
    if not c or c.deleted: raise HTTPException(404, "Mijoz topilmadi")
    return c

# ---------- API ----------
def dashboard_data(s):
    b = balances(s); d = [v["debt"] for v in b.values() if v["debt"] > 0]
    t = today()
    pays = s.query(func.coalesce(func.sum(Payment.amount), 0)).filter(Payment.deleted == False, Payment.date == t).scalar()
    downs = s.query(func.coalesce(func.sum(Sale.down), 0)).filter(Sale.deleted == False, Sale.date == t).scalar()
    names = {c.id: c.name for c in s.query(Customer)}
    rc = [cust_dict(c, b.get(c.id)) for c in s.query(Customer).filter(Customer.deleted == False).order_by(Customer.id.desc()).limit(5)]
    rp = [{"id": p.id, "customer": names.get(p.customer_id, "?"), "amount": p.amount, "method": p.method, "date": p.date.isoformat()}
          for p in s.query(Payment).filter(Payment.deleted == False).order_by(Payment.id.desc()).limit(5)]
    return {"total_debt": sum(d), "debtors": len(d), "today_in": int(pays) + int(downs),
            "total_paid": sum(v["paid"] for v in b.values()), "total_sold": sum(v["total"] for v in b.values()),
            "open_count": len(d), "recent_customers": rc, "recent_payments": rp}

@app.get("/api/dashboard")
def api_dash(a=Depends(admin), s: Session = Depends(db)): return dashboard_data(s)

@app.get("/api/customers")
def api_customers(q: str = "", sort: str = "new", flt: str = "all", a=Depends(admin), s: Session = Depends(db)):
    b = balances(s); qs = s.query(Customer).filter(Customer.deleted == False)
    if q:
        like = f"%{q}%"; qs = qs.filter((Customer.name.ilike(like)) | (Customer.phone.ilike(like)))
    rows = [cust_dict(c, b.get(c.id)) for c in qs]
    if flt == "open": rows = [r for r in rows if r["debt"] > 0]
    if flt == "closed": rows = [r for r in rows if r["debt"] <= 0]
    key = {"most": lambda r: -r["debt"], "least": lambda r: r["debt"], "new": lambda r: -r["id"]}.get(sort, lambda r: -r["id"])
    rows.sort(key=key)
    return rows

@app.post("/api/customers")
def api_cust_add(d: CustIn, a=Depends(admin), s: Session = Depends(db)):
    c = Customer(**d.model_dump()); s.add(c); s.flush(); audit(s, a, "mijoz_qoshildi", f"{c.name} #{c.id}"); s.commit()
    return cust_dict(c)

@app.get("/api/customers/{cid}")
def api_cust(cid: int, a=Depends(admin), s: Session = Depends(db)):
    c = get_cust(s, cid)
    sales = [{"id": x.id, "product": x.product, "price": x.price, "qty": x.qty, "total": x.total, "down": x.down,
              "date": x.date.isoformat(), "due": x.due.isoformat() if x.due else None, "note": x.note}
             for x in s.query(Sale).filter(Sale.customer_id == cid, Sale.deleted == False).order_by(Sale.date.desc(), Sale.id.desc())]
    pays = [{"id": x.id, "amount": x.amount, "method": x.method, "date": x.date.isoformat(), "note": x.note}
            for x in s.query(Payment).filter(Payment.customer_id == cid, Payment.deleted == False).order_by(Payment.date.desc(), Payment.id.desc())]
    first = min([x["date"] for x in sales], default=None)
    return {**cust_dict(c, balances_one(s, cid)), "since": first, "sales": sales, "payments": pays}

@app.put("/api/customers/{cid}")
def api_cust_edit(cid: int, d: CustIn, a=Depends(admin), s: Session = Depends(db)):
    c = get_cust(s, cid); old = cust_dict(c)
    for k, v in d.model_dump().items(): setattr(c, k, v)
    audit(s, a, "mijoz_tahrirlandi", f"#{cid}: {old['name']}/{old['phone']} → {c.name}/{c.phone}"); s.commit(); return cust_dict(c)

@app.delete("/api/customers/{cid}")
def api_cust_del(cid: int, a=Depends(admin), s: Session = Depends(db)):
    c = get_cust(s, cid); c.deleted = True
    audit(s, a, "mijoz_ochirildi", f"{c.name} #{cid}, qarz {money(balances_one(s, cid)['debt'])}"); s.commit(); return {"ok": True}

@app.post("/api/sales")
async def api_sale(d: SaleIn, a=Depends(admin), s: Session = Depends(db)):
    if d.customer_id: c = get_cust(s, d.customer_id)
    elif d.new_customer and d.new_customer.name.strip():
        c = Customer(**d.new_customer.model_dump()); s.add(c); s.flush()
    else: raise HTTPException(400, "Mijozni tanlang yoki yangisini kiriting")
    total = d.price * d.qty
    if d.down > total: raise HTTPException(400, "Boshlang'ich to'lov jami summadan oshmasligi kerak")
    sale = Sale(customer_id=c.id, product=d.product, price=d.price, qty=d.qty, total=total, down=d.down,
                date=d.date or today(), due=d.due, note=d.note)
    s.add(sale); s.flush(); audit(s, a, "nasiya_qoshildi", f"{c.name}: {d.product} {money(total)} (boshlang'ich {money(d.down)})")
    s.commit(); b = balances_one(s, c.id)
    await notify(f"🧾 <b>Yangi nasiya</b>\n👤 {c.name} {c.phone}\n📦 {d.product} × {d.qty}\nJami: {money(total)}\nBoshlang'ich: {money(d.down)}\n<b>Qolgan qarz: {money(b['debt'])}</b>" + (f"\n⏰ Muddat: {d.due}" if d.due else ""))
    return {"ok": True, "customer_id": c.id, "debt": b["debt"]}

@app.delete("/api/sales/{sid}")
def api_sale_del(sid: int, a=Depends(admin), s: Session = Depends(db)):
    x = s.get(Sale, sid)
    if not x or x.deleted: raise HTTPException(404, "Topilmadi")
    x.deleted = True
    if balances_one(s, x.customer_id)["debt"] < 0:
        s.rollback(); raise HTTPException(400, "Avval shu mijozning ortiqcha to'lovlarini tuzating")
    audit(s, a, "nasiya_ochirildi", f"#{sid} {x.product} {money(x.total)}"); s.commit(); return {"ok": True}

@app.post("/api/payments")
async def api_pay(d: PayIn, a=Depends(admin), s: Session = Depends(db)):
    if not d.customer_id: raise HTTPException(400, "Mijoz kerak")
    c = get_cust(s, d.customer_id); before = balances_one(s, c.id)["debt"]
    if d.amount > before: raise HTTPException(400, f"To'lov qarzdan ({money(before)}) oshib ketdi")
    if d.method not in ("naqd", "karta"): raise HTTPException(400, "Usul noto'g'ri")
    p = Payment(customer_id=c.id, amount=d.amount, method=d.method, date=d.date or today(), note=d.note)
    s.add(p); s.flush(); audit(s, a, "tolov_qabul", f"{c.name}: {money(d.amount)} {d.method}"); s.commit()
    await notify(f"✅ <b>To'lov qabul qilindi</b>\n👤 {c.name} {c.phone}\n💵 {money(d.amount)} ({d.method})\nOldingi qarz: {money(before)}\n<b>Qolgan qarz: {money(before - d.amount)}</b>")
    return {"ok": True, "debt": before - d.amount}

@app.put("/api/payments/{pid}")
def api_pay_edit(pid: int, d: PayIn, a=Depends(admin), s: Session = Depends(db)):
    p = s.get(Payment, pid)
    if not p or p.deleted: raise HTTPException(404, "Topilmadi")
    other = balances_one(s, p.customer_id)["debt"] + p.amount
    if d.amount > other: raise HTTPException(400, "Summa qarzdan oshib ketdi")
    old = f"{money(p.amount)} {p.method} {p.date}"
    p.amount, p.method, p.date, p.note = d.amount, d.method, d.date or p.date, d.note
    audit(s, a, "tolov_tahrirlandi", f"#{pid}: {old} → {money(p.amount)} {p.method} {p.date}"); s.commit(); return {"ok": True}

@app.delete("/api/payments/{pid}")
def api_pay_del(pid: int, a=Depends(admin), s: Session = Depends(db)):
    p = s.get(Payment, pid)
    if not p or p.deleted: raise HTTPException(404, "Topilmadi")
    p.deleted = True; audit(s, a, "tolov_ochirildi", f"#{pid} {money(p.amount)} {p.date}"); s.commit(); return {"ok": True}

@app.get("/api/reports")
def api_reports(period: str = "day", a=Depends(admin), s: Session = Depends(db)):
    t = today()
    if period == "week": n, keyf = 8, lambda d: (d - timedelta(days=d.weekday())).isoformat()
    elif period == "month": n, keyf = 12, lambda d: d.strftime("%Y-%m")
    else: n, keyf = 14, lambda d: d.isoformat()
    keys = []
    for i in range(n * 31 if period == "month" else n * (7 if period == "week" else 1)):
        k = keyf(t - timedelta(days=i))
        if k not in keys: keys.append(k)
    keys = keys[:n][::-1]; sold = dict.fromkeys(keys, 0); got = dict.fromkeys(keys, 0)
    for x in s.query(Sale).filter(Sale.deleted == False):
        k = keyf(x.date)
        if k in sold: sold[k] += x.total; got[k] += x.down
    for x in s.query(Payment).filter(Payment.deleted == False):
        k = keyf(x.date)
        if k in got: got[k] += x.amount
    r = dashboard_data(s)
    return {"labels": keys, "sold": [sold[k] for k in keys], "collected": [got[k] for k in keys],
            "total_sold": r["total_sold"], "total_paid": r["total_paid"], "total_debt": r["total_debt"], "debtors": r["debtors"]}

@app.get("/api/export.csv")
def api_csv(a=Depends(admin), s: Session = Depends(db)):
    b = balances(s); o = io.StringIO(); w = csv.writer(o)
    w.writerow(["ID", "Ism", "Telefon", "Manzil", "Jami nasiya", "To'langan", "Qolgan qarz", "Izoh"])
    for c in s.query(Customer).filter(Customer.deleted == False).order_by(Customer.name):
        v = b.get(c.id, {"total": 0, "paid": 0, "debt": 0}); w.writerow([c.id, c.name, c.phone, c.address, v["total"], v["paid"], v["debt"], c.note])
    return StreamingResponse(iter(["\ufeff" + o.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": f"attachment; filename=hisobot_{today()}.csv"})

def backup_data(s):
    def dump(M): return [{c.name: (str(getattr(r, c.name)) if getattr(r, c.name) is not None else None) for c in M.__table__.columns} for r in s.query(M)]
    return {"created": datetime.utcnow().isoformat(), **{M.__tablename__: dump(M) for M in (Customer, Sale, Payment, Audit)}}
@app.get("/api/backup")
def api_backup(a=Depends(admin), s: Session = Depends(db)):
    data = json.dumps(backup_data(s), ensure_ascii=False, indent=1)
    return StreamingResponse(iter([data]), media_type="application/json", headers={"Content-Disposition": f"attachment; filename=zaxira_{today()}.json"})

@app.get("/api/audit")
def api_audit(a=Depends(admin), s: Session = Depends(db)):
    return [{"ts": (x.ts + TZ).strftime("%d.%m %H:%M"), "action": x.action, "detail": x.detail}
            for x in s.query(Audit).order_by(Audit.id.desc()).limit(100)]

@app.get("/api/me")
def api_me(a=Depends(admin)): return {"id": a, "admins": sorted(ADMINS)}

@app.get("/")
def index(): return FileResponse("static/index.html")
import os
os.makedirs("static", exist_ok=True)
app.mount("/static", StaticFiles(directory="static"), name="static")
