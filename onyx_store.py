#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ONYX STORE — single-file Telegram Bot + Telegram Mini App starter.

Install:
    pip install python-telegram-bot==21.10 flask

Configure environment variables:
    BOT_TOKEN="123456:..."
    ADMIN_IDS="123456789,987654321"
    WEBAPP_URL="https://your-domain.example"
    PAYMENT_TEXT="KPay/Wave payment instructions..."
    PRIVATE_CHANNEL_ID="-1001234567890"   # optional media source channel

Run:
    python onyx_store.py

Notes:
- This is a lawful digital-content storefront template. Only upload content you own
  or have explicit permission to distribute. It intentionally does not implement
  leaked, non-consensual, or adult-content distribution.
- Telegram Mini Apps require HTTPS and a public WEBAPP_URL.
- Payment approval is manual: users submit a receipt photo; admins approve/reject.
- Set BOT_TOKEN, ADMIN_IDS and WEBAPP_URL before starting.
"""

import os
import re
import json
import hmac
import time
import asyncio
import hashlib
import sqlite3
import logging
import secrets
import threading
from urllib.parse import parse_qsl
from functools import wraps

from flask import Flask, request, jsonify, render_template_string
from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup,
    WebAppInfo, KeyboardButton, ReplyKeyboardMarkup
)
from telegram.ext import (
    Application, CommandHandler, MessageHandler, CallbackQueryHandler,
    ConversationHandler, ContextTypes, filters
)

# ----------------------------- CONFIG ---------------------------------

BOT_TOKEN = os.getenv("BOT_TOKEN", "9297449968:AAE2H67R2IY7EDcrwJcLFQIPZrCsf7uF7yc").strip()
ADMIN_IDS = {
    int(x.strip()) for x in os.getenv("ADMIN_IDS", "7519707454").split(",")
    if x.strip().isdigit()
}
WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip().rstrip("/")
PAYMENT_TEXT = os.getenv(
    "PAYMENT_TEXT",
    "ငွေချေမှုအချက်အလက်ကို Admin ထံမှ ရယူပါ။ ငွေလွှဲပြီးပါက Screenshot ပို့ပါ။"
)
PRIVATE_CHANNEL_ID = os.getenv("PRIVATE_CHANNEL_ID", "").strip()
DB_PATH = os.getenv("DB_PATH", "onyx_store.db")
PORT = int(os.getenv("PORT", "8080"))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)
log = logging.getLogger("onyx-store")

# Conversation states
(
    ADD_CODE_NUMBER, ADD_CODE_COVER, ADD_CODE_CAPTION, ADD_CODE_MEDIA_LINK,
    ADD_GIRL_NAME, ADD_GIRL_COVER,
    EDIT_CODE_NUMBER, EDIT_CODE_COVER, EDIT_CODE_CAPTION, EDIT_CODE_MEDIA_LINK,
    EDIT_GIRL_NAME, EDIT_GIRL_COVER,
    MANUAL_PLAN_USER, MANUAL_PLAN_TYPE,
    MUSIC_UPLOAD,
) = range(15)

PLANS = {
    "VIP": {
        "price": 30000,
        "description": "Premium library access. Licensed content with ongoing backup.",
    },
    "VVIP": {
        "price": 50000,
        "description": "Premium library access with permitted offline-save features.",
    },
    "PREMIUM": {
        "price": 50000,
        "description": "Access to the premium creator library and its licensed collections.",
    },
}

# ----------------------------- DATABASE --------------------------------

def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            first_name TEXT DEFAULT '',
            username TEXT DEFAULT '',
            public_id TEXT UNIQUE,
            created_at INTEGER
        );
        CREATE TABLE IF NOT EXISTS user_plans (
            user_id INTEGER NOT NULL,
            plan TEXT NOT NULL,
            active INTEGER DEFAULT 1,
            updated_at INTEGER,
            PRIMARY KEY(user_id, plan)
        );
        CREATE TABLE IF NOT EXISTS codes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code_number TEXT UNIQUE NOT NULL,
            cover_file_id TEXT DEFAULT '',
            caption TEXT DEFAULT '',
            media_link TEXT DEFAULT '',
            created_at INTEGER
        );
        CREATE TABLE IF NOT EXISTS creator_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            cover_file_id TEXT DEFAULT '',
            created_at INTEGER
        );
        CREATE TABLE IF NOT EXISTS payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            plan TEXT NOT NULL,
            receipt_file_id TEXT NOT NULL,
            status TEXT DEFAULT 'PENDING',
            created_at INTEGER,
            reviewed_at INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT DEFAULT ''
        );
        """)
        con.execute(
            "INSERT OR IGNORE INTO settings(key,value) VALUES('music_file_id','')"
        )

def public_id_for(user_id):
    with db() as con:
        row = con.execute(
            "SELECT public_id FROM users WHERE user_id=?", (user_id,)
        ).fetchone()
        if row:
            return row["public_id"]
        while True:
            pid = str(secrets.randbelow(900_000_000) + 100_000_000)
            try:
                con.execute(
                    "INSERT INTO users(user_id, public_id, created_at) VALUES(?,?,?)",
                    (user_id, pid, int(time.time()))
                )
                return pid
            except sqlite3.IntegrityError:
                continue

def register_user(tg_user):
    pid = public_id_for(tg_user.id)
    with db() as con:
        con.execute("""
            UPDATE users SET first_name=?, username=? WHERE user_id=?
        """, (tg_user.first_name or "", tg_user.username or "", tg_user.id))
    return pid

def get_user_plans(user_id):
    with db() as con:
        rows = con.execute(
            "SELECT plan FROM user_plans WHERE user_id=? AND active=1",
            (user_id,)
        ).fetchall()
    return [r["plan"] for r in rows]

def is_admin(user_id):
    return user_id in ADMIN_IDS

# ----------------------------- MINI APP --------------------------------

app = Flask(__name__)

HTML = """
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1">
<title>ONYX STORE</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
:root{color-scheme:dark;--bg:#050505;--panel:#111;--panel2:#181818;--line:#292929;--white:#f5f5f5;--muted:#999}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--white);font-family:Arial, sans-serif}
button{border:0;border-radius:12px;padding:12px 15px;background:#f4f4f4;color:#050505;font-weight:700;font-size:14px}
button.secondary{background:#242424;color:#fff;border:1px solid #333}
header{padding:20px 16px 12px;display:flex;align-items:center;justify-content:space-between;gap:12px}
.profile{display:flex;align-items:center;gap:11px;min-width:0}
.avatar{width:48px;height:48px;border-radius:50%;background:#292929;object-fit:cover}
.name{font-weight:700;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.meta{font-size:11px;color:var(--muted);margin-top:4px}
.planline{font-size:11px;color:#bbb;margin-top:5px}
.cart{width:44px;height:44px;border-radius:13px;flex:none}
.tabs{display:flex;gap:8px;padding:10px 16px}
.tab{flex:1;background:#141414;color:#aaa;border:1px solid #292929}
.tab.active{background:#eee;color:#080808}
main{padding:8px 16px 30px}
.section-title{font-size:15px;font-weight:700;margin:10px 0 13px}
.code-card{background:var(--panel);border:1px solid var(--line);border-radius:18px;overflow:hidden;margin-bottom:14px}
.cover{width:100%;aspect-ratio:16/9;object-fit:cover;background:#222;display:block}
.card-body{padding:13px}
.caption{font-size:13px;color:#ddd;white-space:pre-wrap;margin:0 0 12px}
.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
.girl{background:var(--panel);border:1px solid var(--line);border-radius:16px;overflow:hidden}
.girl img{width:100%;aspect-ratio:1/1;object-fit:cover;background:#222;display:block}
.girl .card-body{padding:10px}
.girl .caption{font-weight:700;margin-bottom:10px}
.locked{opacity:.55}
.hidden{display:none!important}
.page{display:none}.page.active{display:block}
.plan-card{border:1px solid #333;background:#111;border-radius:20px;padding:18px;min-height:220px;display:flex;flex-direction:column;justify-content:space-between}
.price{font-size:27px;font-weight:800;margin:10px 0}
.desc{font-size:13px;line-height:1.6;color:#ccc;white-space:pre-line}
.dots{display:flex;justify-content:center;gap:6px;margin:12px}
.dot{width:6px;height:6px;border-radius:50%;background:#555}.dot.on{background:white}
.plan-options{display:grid;gap:9px;margin:15px 0}
.option{padding:14px;border:1px solid #333;border-radius:13px;background:#111;display:flex;justify-content:space-between;align-items:center}
.option.selected{border-color:#fff}
.field{width:100%;padding:13px;border-radius:11px;border:1px solid #333;background:#111;color:#fff;margin:7px 0}
.notice{font-size:12px;color:#aaa;line-height:1.5;margin:10px 0}
#toast{padding:10px;color:#ddd;font-size:12px}
</style>
</head>
<body>
<header>
 <div class="profile">
  <img id="avatar" class="avatar" src="" alt="">
  <div style="min-width:0">
   <div id="name" class="name">Telegram User</div>
   <div id="uid" class="meta">ID: ---------</div>
   <div id="plans" class="planline">Plans: None</div>
  </div>
 </div>
 <button class="cart" onclick="showPage('plans')" aria-label="Shop">🛒</button>
</header>
<div class="tabs">
 <button id="tab-codes" class="tab active" onclick="showTab('codes')">Codes</button>
 <button id="tab-creators" class="tab" onclick="showTab('creators')">Creator List</button>
</div>
<main>
 <section id="catalog" class="page active">
  <div id="codes-panel">
   <div class="section-title">Codes</div>
   <div id="codes"></div>
  </div>
  <div id="creators-panel" class="hidden">
   <div class="section-title">Creator Library</div>
   <div id="creators" class="grid"></div>
  </div>
 </section>
 <section id="plans-page" class="page">
  <div class="section-title">Choose your plan</div>
  <div id="plan-card" class="plan-card"></div>
  <div class="dots" id="dots"></div>
  <button style="width:100%" onclick="showPage('checkout')">Purchase a plan</button>
  <button class="secondary" style="width:100%;margin-top:9px" onclick="showPage('catalog')">Back to store</button>
 </section>
 <section id="checkout-page" class="page">
  <div class="section-title">Select a plan</div>
  <div id="options" class="plan-options"></div>
  <div class="notice" id="payment-text"></div>
  <button style="width:100%" onclick="requestPayment()">Continue to payment</button>
  <button class="secondary" style="width:100%;margin-top:9px" onclick="showPage('plans')">Back</button>
 </section>
 <section id="receipt-page" class="page">
  <div class="section-title">Payment receipt</div>
  <p class="notice">Press the button below and send your payment screenshot to the bot chat. Admin will review it manually.</p>
  <button style="width:100%" onclick="sendReceiptPrompt()">Send receipt in Telegram</button>
  <button class="secondary" style="width:100%;margin-top:9px" onclick="showPage('catalog')">Back to store</button>
 </section>
 <div id="toast"></div>
</main>
<script>
const tg=window.Telegram?.WebApp; tg?.ready(); tg?.expand();
const user=tg?.initDataUnsafe?.user || {};
const plans=[
 {name:'VIP',price:30000,desc:'Access to the licensed local content library.\\nRegularly maintained backup. Backup service: 1,000 Ks/month.'},
 {name:'VVIP',price:50000,desc:'Licensed library access with permitted save features.\\nRegularly maintained backup. Backup service: 1,000 Ks/month.'},
 {name:'PREMIUM',price:50000,desc:'Access to the premium creator library.\\nRegularly maintained backup. Backup service: 1,000 Ks/month.'}
];
let planIndex=0, selectedPlan='VIP', userPlans=[];
function toast(s){document.getElementById('toast').textContent=s}
function showPage(p){
 document.querySelectorAll('.page').forEach(x=>x.classList.remove('active'));
 document.getElementById(p==='catalog'?'catalog':p+'-page').classList.add('active');
 if(p==='plans')renderPlan();
 if(p==='checkout')renderOptions();
}
function showTab(t){
 document.getElementById('codes-panel').classList.toggle('hidden',t!=='codes');
 document.getElementById('creators-panel').classList.toggle('hidden',t!=='creators');
 document.getElementById('tab-codes').classList.toggle('active',t==='codes');
 document.getElementById('tab-creators').classList.toggle('active',t==='creators');
}
function renderPlan(){
 const p=plans[planIndex];
 document.getElementById('plan-card').innerHTML=`<div><b>${p.name}</b><div class="price">${p.price.toLocaleString()} Ks</div><div class="desc">${p.desc}</div></div><div style="display:flex;justify-content:space-between;margin-top:18px"><button class="secondary" onclick="planIndex=(planIndex+2)%3;renderPlan()">‹ Previous</button><button class="secondary" onclick="planIndex=(planIndex+1)%3;renderPlan()">Next ›</button></div>`;
 document.getElementById('dots').innerHTML=plans.map((_,i)=>`<span class="dot ${i===planIndex?'on':''}"></span>`).join('');
}
function renderOptions(){
 document.getElementById('options').innerHTML=plans.map(p=>`<div class="option ${selectedPlan===p.name?'selected':''}" onclick="selectedPlan='${p.name}';renderOptions()"><span><b>${p.name}</b><div class="meta">${p.price.toLocaleString()} Ks</div></span><span>${selectedPlan===p.name?'●':'○'}</span></div>`).join('');
}
async function requestPayment(){
 const r=await fetch('/api/payment-request',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({initData:tg?.initData||'',plan:selectedPlan})});
 const d=await r.json(); if(!r.ok){toast(d.error||'Could not continue');return}
 document.getElementById('payment-text').textContent=d.payment_text;
 showPage('receipt');
}
function sendReceiptPrompt(){
 tg?.close();
 toast('Return to the bot chat and send your screenshot.');
}
async function load(){
 if(user.first_name)document.getElementById('name').textContent=user.first_name+(user.last_name?' '+user.last_name:'');
 if(user.photo_url)document.getElementById('avatar').src=user.photo_url;
 const r=await fetch('/api/catalog?initData='+encodeURIComponent(tg?.initData||''));
 const d=await r.json();
 document.getElementById('uid').textContent='ID: '+(d.public_id||'---------');
 userPlans=d.plans||[];
 document.getElementById('plans').textContent='Plans: '+(userPlans.join(', ')||'None');
 document.getElementById('codes').innerHTML=(d.codes||[]).map(x=>`<article class="code-card"><img class="cover" src="${x.cover||''}"><div class="card-body"><p class="caption">${esc(x.caption)}</p><button onclick="openCode('${escAttr(x.number)}',${x.allowed?'true':'false'})" class="${x.allowed?'':'secondary locked'}">${x.allowed?'View':'🔒 View'}</button></div></article>`).join('')||'<p class="notice">No codes yet.</p>';
 document.getElementById('creators').innerHTML=(d.creators||[]).map(x=>`<article class="girl"><img src="${x.cover||''}"><div class="card-body"><p class="caption">${esc(x.name)}</p></div></article>`).join('')||'<p class="notice">No creator items yet.</p>';
}
function esc(s){return String(s||'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
function escAttr(s){return esc(s).replace(/`/g,'')}
function openCode(number,allowed){
 if(!allowed){showPage('plans');toast('A plan is required to view this item.');return}
 tg?.sendData(JSON.stringify({action:'open_code',number}));
 toast('The bot will send the licensed files in your Telegram chat.');
}
load();
</script>
</body></html>
"""

def validate_webapp_init_data(init_data):
    """Verify Telegram WebApp initData signature; return user dict or None."""
    if not BOT_TOKEN or not init_data:
        return None
    try:
        parsed = dict(parse_qsl(init_data, keep_blank_values=True))
        received_hash = parsed.pop("hash", None)
        if not received_hash:
            return None
        data_check_string = "\n".join(
            f"{k}={v}" for k, v in sorted(parsed.items())
        )
        secret_key = hmac.new(
            b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256
        ).digest()
        calculated = hmac.new(
            secret_key, data_check_string.encode(), hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(calculated, received_hash):
            return None
        auth_date = int(parsed.get("auth_date", "0"))
        if abs(int(time.time()) - auth_date) > 86400:
            return None
        return json.loads(parsed.get("user", "{}"))
    except Exception:
        return None

def web_user_from_request():
    init_data = request.args.get("initData", "") or (
        request.get_json(silent=True) or {}
    ).get("initData", "")
    user = validate_webapp_init_data(init_data)
    if not user or not user.get("id"):
        return None
    return user

@app.get("/")
def index():
    return render_template_string(HTML)

@app.get("/health")
def health():
    return jsonify({"ok": True, "service": "onyx-store"})

@app.get("/api/catalog")
def catalog():
    user = web_user_from_request()
    if not user:
        return jsonify({"error": "Open this Mini App from the Telegram bot."}), 401
    uid = int(user["id"])
    public_id = register_web_user(uid, user)
    plans = get_user_plans(uid)
    with db() as con:
        codes = con.execute(
            "SELECT code_number,cover_file_id,caption FROM codes ORDER BY id DESC"
        ).fetchall()
        creators = con.execute(
            "SELECT name,cover_file_id FROM creator_items ORDER BY id DESC"
        ).fetchall()
    return jsonify({
        "public_id": public_id,
        "plans": plans,
        "codes": [{
            "number": r["code_number"],
            "cover": telegram_file_url(r["cover_file_id"]),
            "caption": r["caption"],
            "allowed": bool(plans),
        } for r in codes],
        "creators": [{
            "name": r["name"],
            "cover": telegram_file_url(r["cover_file_id"])
        } for r in creators],
    })

def register_web_user(uid, user):
    class U:
        id = uid
        first_name = user.get("first_name", "")
        username = user.get("username", "")
    return register_user(U())

def telegram_file_url(file_id):
    # Bot API file URLs are not exposed to Mini App because they contain the bot token.
    # Use Telegram photo file_id as a fallback placeholder; bot sends full media in chat.
    return ""

@app.post("/api/payment-request")
def payment_request():
    user = web_user_from_request()
    if not user:
        return jsonify({"error": "Telegram authentication failed."}), 401
    payload = request.get_json(silent=True) or {}
    plan = str(payload.get("plan", "")).upper()
    if plan not in PLANS:
        return jsonify({"error": "Invalid plan."}), 400
    uid = int(user["id"])
    register_web_user(uid, user)
    with db() as con:
        con.execute(
            "INSERT INTO payments(user_id,plan,receipt_file_id,status,created_at) "
            "VALUES(?,?,?,'AWAITING_RECEIPT',?)",
            (uid, plan, "WAITING", int(time.time()))
        )
    return jsonify({"ok": True, "payment_text": PAYMENT_TEXT})

# ----------------------------- BOT HELPERS -----------------------------

def main_keyboard():
    if not WEBAPP_URL:
        return ReplyKeyboardMarkup(
            [[KeyboardButton("Open Store (configure WEBAPP_URL)")]],
            resize_keyboard=True
        )
    return ReplyKeyboardMarkup(
        [[KeyboardButton("🖤 Open ONYX Store", web_app=WebAppInfo(url=WEBAPP_URL))]],
        resize_keyboard=True
    )

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    pid = register_user(user)
    music_id = ""
    with db() as con:
        row = con.execute(
            "SELECT value FROM settings WHERE key='music_file_id'"
        ).fetchone()
        music_id = row["value"] if row else ""
    await update.message.reply_text(
        f"Welcome to ONYX STORE.\nYour ID: {pid}\n\nOpen the Mini App below.",
        reply_markup=main_keyboard()
    )
    if music_id:
        try:
            await update.message.reply_audio(music_id)
        except Exception:
            log.exception("Could not send configured music")

async def web_app_data(update: Update, context: ContextTypes.DEFAULT_TYPE):
    raw = update.effective_message.web_app_data.data
    try:
        data = json.loads(raw)
    except Exception:
        return
    if data.get("action") == "open_code":
        number = str(data.get("number", ""))
        uid = update.effective_user.id
        plans = get_user_plans(uid)
        if not plans:
            await update.effective_message.reply_text(
                "Plan ဝယ်ယူထားသူများသာ ကြည့်ရှုနိုင်ပါသည်။",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("🛒 Plan ဝယ်မည်", web_app=WebAppInfo(url=WEBAPP_URL))
                ]]) if WEBAPP_URL else None
            )
            return
        await send_code_media(context, uid, number)

async def send_code_media(context, user_id, number):
    with db() as con:
        row = con.execute(
            "SELECT caption,media_link FROM codes WHERE code_number=?",
            (number,)
        ).fetchone()
    if not row:
        await context.bot.send_message(user_id, "ဒီ Code ကို ရှာမတွေ့ပါ။")
        return
    link = row["media_link"]
    await context.bot.send_message(
        user_id,
        f"Code: {number}\n{row['caption']}\n\nContent link:\n{link}"
    )

async def receipt_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    photo = update.message.photo[-1].file_id
    with db() as con:
        row = con.execute("""
            SELECT id,plan FROM payments
            WHERE user_id=? AND status='AWAITING_RECEIPT'
            ORDER BY id DESC LIMIT 1
        """, (user.id,)).fetchone()
        if not row:
            await update.message.reply_text(
                "လက်ရှိ pending payment မရှိပါ။ Store ထဲမှ Plan ရွေးပြီး ပြန်စတင်ပါ။"
            )
            return
        con.execute(
            "UPDATE payments SET receipt_file_id=?,status='PENDING' WHERE id=?",
            (photo, row["id"])
        )
    await update.message.reply_text("Payment screenshot လက်ခံရရှိပါပြီ။ Admin စစ်ဆေးပေးပါမည်။")
    for admin_id in ADMIN_IDS:
        try:
            kb = InlineKeyboardMarkup([[
                InlineKeyboardButton("Approve", callback_data=f"pay:ok:{row['id']}"),
                InlineKeyboardButton("Reject", callback_data=f"pay:no:{row['id']}")
            ]])
            await context.bot.send_photo(
                admin_id, photo,
                caption=f"Payment #{row['id']}\nUser: {user.id}\nPlan: {row['plan']}",
                reply_markup=kb
            )
        except Exception:
            log.exception("Could not notify admin %s", admin_id)

async def payment_review(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        return
    _, action, payment_id = q.data.split(":")
    with db() as con:
        row = con.execute(
            "SELECT user_id,plan,status FROM payments WHERE id=?",
            (int(payment_id),)
        ).fetchone()
        if not row or row["status"] != "PENDING":
            await q.edit_message_caption("Already reviewed or not found.")
            return
        if action == "ok":
            con.execute(
                "INSERT INTO user_plans(user_id,plan,active,updated_at) VALUES(?,?,1,?) "
                "ON CONFLICT(user_id,plan) DO UPDATE SET active=1,updated_at=excluded.updated_at",
                (row["user_id"], row["plan"], int(time.time()))
            )
            con.execute(
                "UPDATE payments SET status='APPROVED',reviewed_at=? WHERE id=?",
                (int(time.time()), int(payment_id))
            )
        else:
            con.execute(
                "UPDATE payments SET status='REJECTED',reviewed_at=? WHERE id=?",
                (int(time.time()), int(payment_id))
            )
    await q.edit_message_caption(f"Payment #{payment_id}: {action.upper()}")
    await context.bot.send_message(
        row["user_id"],
        "Payment approved. Your plan is now active."
        if action == "ok" else "Payment rejected. Please contact the admin."
    )

# ----------------------------- ADMIN PANEL -----------------------------

async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("Admin only.")
        return
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("➕ Add Code", callback_data="admin:addcode"),
         InlineKeyboardButton("✏️ Edit Code", callback_data="admin:editcode")],
        [InlineKeyboardButton("➕ Add Creator Item", callback_data="admin:addcreator"),
         InlineKeyboardButton("✏️ Edit Creator Item", callback_data="admin:editcreator")],
        [InlineKeyboardButton("🎵 Set Store Music", callback_data="admin:music")],
        [InlineKeyboardButton("👤 Add Plan to User", callback_data="admin:manualplan")],
        [InlineKeyboardButton("📊 User Count", callback_data="admin:count")],
    ])
    await update.message.reply_text("ONYX ADMIN PANEL", reply_markup=kb)

async def admin_actions(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        return ConversationHandler.END
    action = q.data.split(":")[1]
    if action == "addcode":
        await q.message.reply_text("Code number ပို့ပါ။")
        return ADD_CODE_NUMBER
    if action == "editcode":
        await q.message.reply_text("ပြင်မည့် Code number ပို့ပါ။")
        return EDIT_CODE_NUMBER
    if action == "addcreator":
        await q.message.reply_text("Creator item name ပို့ပါ။")
        return ADD_GIRL_NAME
    if action == "editcreator":
        await q.message.reply_text("ပြင်မည့် Creator item name ပို့ပါ။")
        return EDIT_GIRL_NAME
    if action == "music":
        await q.message.reply_text("Store ဖွင့်ချိန်တွင် ပို့မည့် audio file ပို့ပါ။")
        return MUSIC_UPLOAD
    if action == "manualplan":
        await q.message.reply_text("Plan ထည့်ပေးမည့် Telegram User ID ပို့ပါ။")
        return MANUAL_PLAN_USER
    if action == "count":
        with db() as con:
            count = con.execute("SELECT COUNT(*) n FROM users").fetchone()["n"]
        await q.message.reply_text(f"Registered users: {count}")
        return ConversationHandler.END
    return ConversationHandler.END

async def add_code_number(update, context):
    context.user_data["code_number"] = update.message.text.strip()
    await update.message.reply_text("Cover photo ပို့ပါ။")
    return ADD_CODE_COVER

async def add_code_cover(update, context):
    if not update.message.photo:
        await update.message.reply_text("Photo ပို့ပေးပါ။")
        return ADD_CODE_COVER
    context.user_data["cover"] = update.message.photo[-1].file_id
    await update.message.reply_text("Caption ရေးပို့ပါ။")
    return ADD_CODE_CAPTION

async def add_code_caption(update, context):
    context.user_data["caption"] = update.message.text
    await update.message.reply_text("ဒီ Code ရဲ့ authorized media link ပို့ပါ။")
    return ADD_CODE_MEDIA_LINK

async def add_code_link(update, context):
    d = context.user_data
    with db() as con:
        try:
            con.execute(
                "INSERT INTO codes(code_number,cover_file_id,caption,media_link,created_at) "
                "VALUES(?,?,?,?,?)",
                (d["code_number"], d["cover"], d["caption"],
                 update.message.text.strip(), int(time.time()))
            )
            await update.message.reply_text("Code တင်ပြီးပါပြီ။")
        except sqlite3.IntegrityError:
            await update.message.reply_text("ဒီ Code number ရှိပြီးသားပါ။ /admin မှ ပြန်စပါ။")
    context.user_data.clear()
    return ConversationHandler.END

async def edit_code_number(update, context):
    number = update.message.text.strip()
    with db() as con:
        row = con.execute(
            "SELECT * FROM codes WHERE code_number=?", (number,)
        ).fetchone()
    if not row:
        await update.message.reply_text("Code မတွေ့ပါ။")
        return ConversationHandler.END
    context.user_data["edit_code_number"] = number
    await update.message.reply_text("အသစ် Cover photo ပို့ပါ။")
    return EDIT_CODE_COVER

async def edit_code_cover(update, context):
    if not update.message.photo:
        await update.message.reply_text("Photo ပို့ပေးပါ။")
        return EDIT_CODE_COVER
    context.user_data["edit_cover"] = update.message.photo[-1].file_id
    await update.message.reply_text("အသစ် Caption ပို့ပါ။")
    return EDIT_CODE_CAPTION

async def edit_code_caption(update, context):
    context.user_data["edit_caption"] = update.message.text
    await update.message.reply_text("အသစ် authorized media link ပို့ပါ။")
    return EDIT_CODE_MEDIA_LINK

async def edit_code_link(update, context):
    d = context.user_data
    with db() as con:
        con.execute(
            "UPDATE codes SET cover_file_id=?,caption=?,media_link=? WHERE code_number=?",
            (d["edit_cover"], d["edit_caption"], update.message.text.strip(),
             d["edit_code_number"])
        )
    await update.message.reply_text("Code ကို အစအဆုံးပြင်ပြီးပါပြီ။")
    context.user_data.clear()
    return ConversationHandler.END

async def add_creator_name(update, context):
    context.user_data["creator_name"] = update.message.text.strip()
    await update.message.reply_text("Cover photo ပို့ပါ။")
    return ADD_GIRL_COVER

async def add_creator_cover(update, context):
    if not update.message.photo:
        await update.message.reply_text("Photo ပို့ပေးပါ။")
        return ADD_GIRL_COVER
    name = context.user_data["creator_name"]
    cover = update.message.photo[-1].file_id
    with db() as con:
        try:
            con.execute(
                "INSERT INTO creator_items(name,cover_file_id,created_at) VALUES(?,?,?)",
                (name, cover, int(time.time()))
            )
            await update.message.reply_text("Creator item တင်ပြီးပါပြီ။")
        except sqlite3.IntegrityError:
            await update.message.reply_text("ဒီ Name ရှိပြီးသားပါ။")
    context.user_data.clear()
    return ConversationHandler.END

async def edit_creator_name(update, context):
    name = update.message.text.strip()
    with db() as con:
        row = con.execute(
            "SELECT id FROM creator_items WHERE name=?", (name,)
        ).fetchone()
    if not row:
        await update.message.reply_text("Name မတွေ့ပါ။")
        return ConversationHandler.END
    context.user_data["edit_creator_name"] = name
    await update.message.reply_text("အသစ် Cover photo ပို့ပါ။")
    return EDIT_GIRL_COVER

async def edit_creator_cover(update, context):
    if not update.message.photo:
        await update.message.reply_text("Photo ပို့ပေးပါ။")
        return EDIT_GIRL_COVER
    with db() as con:
        con.execute(
            "UPDATE creator_items SET cover_file_id=? WHERE name=?",
            (update.message.photo[-1].file_id, context.user_data["edit_creator_name"])
        )
    await update.message.reply_text("Creator item ပြင်ပြီးပါပြီ။")
    context.user_data.clear()
    return ConversationHandler.END

async def manual_plan_user(update, context):
    try:
        uid = int(update.message.text.strip())
    except ValueError:
        await update.message.reply_text("မှန်ကန်တဲ့ Telegram User ID ပို့ပါ။")
        return MANUAL_PLAN_USER
    context.user_data["manual_uid"] = uid
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton(p, callback_data=f"manual:{p}")
        for p in PLANS
    ]])
    await update.message.reply_text("ထည့်ပေးမည့် Plan ရွေးပါ။", reply_markup=kb)
    return MANUAL_PLAN_TYPE

async def manual_plan_type(update, context):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id) or not q.data.startswith("manual:"):
        return ConversationHandler.END
    plan = q.data.split(":")[1]
    uid = context.user_data.get("manual_uid")
    with db() as con:
        con.execute(
            "INSERT INTO user_plans(user_id,plan,active,updated_at) VALUES(?,?,1,?) "
            "ON CONFLICT(user_id,plan) DO UPDATE SET active=1,updated_at=excluded.updated_at",
            (uid, plan, int(time.time()))
        )
    await q.message.reply_text(f"{uid} အတွက် {plan} plan ထည့်ပေးပြီးပါပြီ။")
    try:
        await context.bot.send_message(uid, f"Admin က သင့်အတွက် {plan} plan ထည့်ပေးထားပါသည်။")
    except Exception:
        pass
    context.user_data.clear()
    return ConversationHandler.END

async def set_music(update, context):
    if not update.message.audio:
        await update.message.reply_text("Audio file ပို့ပေးပါ။")
        return MUSIC_UPLOAD
    with db() as con:
        con.execute(
            "UPDATE settings SET value=? WHERE key='music_file_id'",
            (update.message.audio.file_id,)
        )
    await update.message.reply_text("Store music သိမ်းပြီးပါပြီ။ /start ပြန်နှိပ်ပါ။")
    return ConversationHandler.END

async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text("Cancelled.")
    return ConversationHandler.END

# ----------------------------- STARTUP ---------------------------------

def run_flask():
    app.run(host="0.0.0.0", port=PORT, debug=False, use_reloader=False)

def main():
    if not BOT_TOKEN:
        raise SystemExit("Set BOT_TOKEN environment variable first.")
    if not ADMIN_IDS:
        raise SystemExit("Set ADMIN_IDS environment variable first.")
    init_db()

    threading.Thread(target=run_flask, daemon=True).start()

    application = Application.builder().token(BOT_TOKEN).build()
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("admin", admin_panel))
    application.add_handler(MessageHandler(filters.StatusUpdate.WEB_APP_DATA, web_app_data))
    application.add_handler(MessageHandler(filters.PHOTO, receipt_photo))
    application.add_handler(CallbackQueryHandler(payment_review, pattern=r"^pay:"))

    conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(admin_actions, pattern=r"^admin:")],
        states={
            ADD_CODE_NUMBER: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_code_number)],
            ADD_CODE_COVER: [MessageHandler(filters.PHOTO, add_code_cover)],
            ADD_CODE_CAPTION: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_code_caption)],
            ADD_CODE_MEDIA_LINK: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_code_link)],
            EDIT_CODE_NUMBER: [MessageHandler(filters.TEXT & ~filters.COMMAND, edit_code_number)],
            EDIT_CODE_COVER: [MessageHandler(filters.PHOTO, edit_code_cover)],
            EDIT_CODE_CAPTION: [MessageHandler(filters.TEXT & ~filters.COMMAND, edit_code_caption)],
            EDIT_CODE_MEDIA_LINK: [MessageHandler(filters.TEXT & ~filters.COMMAND, edit_code_link)],
            ADD_GIRL_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_creator_name)],
            ADD_GIRL_COVER: [MessageHandler(filters.PHOTO, add_creator_cover)],
            EDIT_GIRL_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, edit_creator_name)],
            EDIT_GIRL_COVER: [MessageHandler(filters.PHOTO, edit_creator_cover)],
            MANUAL_PLAN_USER: [MessageHandler(filters.TEXT & ~filters.COMMAND, manual_plan_user)],
            MANUAL_PLAN_TYPE: [CallbackQueryHandler(manual_plan_type, pattern=r"^manual:")],
            MUSIC_UPLOAD: [MessageHandler(filters.AUDIO, set_music)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
        per_user=True,
        per_chat=True,
    )
    application.add_handler(conv)
    log.info("ONYX STORE bot starting; Mini App server port=%s", PORT)
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    application.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
