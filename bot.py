# -*- coding: utf-8 -*-
"""
ربات انجمن علمی — feedback + polls + sign-ups + FAQ.

Members: send suggestions / criticism / questions (sender visible only to the crew),
vote in polls, sign up for events, read the FAQ and the semester plan.
Crew: everything is managed from the admin chat with simple commands (/adminhelp).

Environment variables (Railway -> Variables):
  BOT_TOKEN       token from @BotFather            (required)
  ADMIN_CHAT_ID   chat id of the crew group/chat   (required for receiving)
  DB_PATH         sqlite file path                 (optional, default anjoman.db)
"""
import asyncio
import csv
import html
import io
import json
import logging
import os
import sqlite3
import time
from datetime import datetime

from telegram import (
    BotCommand,
    BotCommandScopeAllGroupChats,
    BotCommandScopeAllPrivateChats,
    BotCommandScopeChat,
    BotCommandScopeDefault,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    MenuButtonCommands,
    ReplyKeyboardRemove,
    Update,
)
from telegram.constants import ParseMode
from telegram.error import BadRequest, Forbidden, TelegramError
from telegram.ext import (
    Application,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO
)
log = logging.getLogger("anjoman-bot")

# ───────────────────────── config ─────────────────────────
TOKEN = (
    os.getenv("BOT_TOKEN")
    or os.getenv("TELEGRAM_BOT_TOKEN")
    or os.getenv("TELEGRAM_TOKEN")
    or os.getenv("TOKEN")
)
if not TOKEN:
    raise SystemExit("BOT_TOKEN is not set")

ADMIN_CHAT_ID = int(os.getenv("ADMIN_CHAT_ID", "0") or 0)
DB_PATH = os.getenv("DB_PATH", "anjoman.db")
COOLDOWN_SECONDS = 20  # minimum gap between two submissions from one user

ASSOCIATION = "انجمن علمی زبان و ادبیات چینی"

ABOUT_DEFAULT = (
    f"این ربات راه ارتباط مستقیم شما با اعضای {ASSOCIATION} است.\n\n"
    "پیشنهاد، انتقاد، پرسش یا ایده‌ات را بفرست؛ همه‌ی پیام‌ها را خود اعضای "
    "انجمن می‌خوانند. نام تو فقط برای اعضای انجمن قابل مشاهده است و هرگز "
    "برای دیگران منتشر نمی‌شود. پاسخ ما را هم همین‌جا دریافت می‌کنی."
)
EVENTS_DEFAULT = "برنامه‌های این ترم هنوز نهایی نشده‌اند؛ به‌زودی همین‌جا اعلام می‌شود 🌱"

CATS = {
    "suggestion": ("💡 پیشنهاد", "پیشنهادت را بنویس. هر چیزی که فکر می‌کنی انجمن می‌تواند بهتر یا متفاوت انجام دهد."),
    "criticism": ("🗣 انتقاد", "انتقادت را بنویس؛ صریح و راحت. ما برای شنیدنش اینجاییم."),
    "question": ("❓ پرسش", "پرسشت را بنویس تا اعضای انجمن پاسخ بدهند."),
    "event": ("🎯 ایده برای رویداد", "ایده‌ات برای رویداد، کارگاه، نشست یا مسابقه را بنویس."),
    "magazine": ("✍️ ارسال مطلب برای نشریه", "مطلب، ترجمه، عکس یا طرحت را بفرست. متن، عکس و فایل پذیرفته می‌شود."),
    "join": ("🤝 همکاری با انجمن", "بنویس چه کاری از دستت برمی‌آید و دوست داری در کدام بخش کمک کنی (طراحی، نوشتن، برگزاری و ...)."),
}

USER_COMMANDS = [BotCommand("start", "منوی اصلی 📋")]
ADMIN_COMMANDS = [
    BotCommand("adminhelp", "راهنمای اعضای انجمن"),
    BotCommand("stats", "آمار"),
    BotCommand("export", "خروجی CSV پیام‌ها"),
    BotCommand("announce", "اعلان برای همه"),
    BotCommand("newpoll", "ساخت نظرسنجی"),
    BotCommand("newsignup", "ساخت ثبت‌نام"),
    BotCommand("addfaq", "افزودن سؤال متداول"),
    BotCommand("notify", "اعلان نظرسنجی/ثبت‌نام"),
    BotCommand("signups", "فهرست ثبت‌نام‌ها"),
]

# ───────────────────────── database ─────────────────────────
os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
db = sqlite3.connect(DB_PATH, check_same_thread=False)
db.row_factory = sqlite3.Row
db.executescript(
    """
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    name TEXT, username TEXT,
    subscribed INTEGER DEFAULT 1,
    blocked INTEGER DEFAULT 0,
    last_sent REAL DEFAULT 0,
    joined_at TEXT
);
CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    category TEXT,
    anonymous INTEGER,
    text TEXT,
    replied INTEGER DEFAULT 0,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS admin_msgs (
    admin_chat_id INTEGER,
    message_id INTEGER,
    ticket_id INTEGER,
    PRIMARY KEY (admin_chat_id, message_id)
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS faq (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    question TEXT, answer TEXT
);
CREATE TABLE IF NOT EXISTS polls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    question TEXT, options TEXT,
    open INTEGER DEFAULT 1, created_at TEXT
);
CREATE TABLE IF NOT EXISTS votes (
    poll_id INTEGER, user_id INTEGER, option_idx INTEGER,
    PRIMARY KEY (poll_id, user_id)
);
CREATE TABLE IF NOT EXISTS signups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT, description TEXT,
    capacity INTEGER DEFAULT 0,
    open INTEGER DEFAULT 1, created_at TEXT
);
CREATE TABLE IF NOT EXISTS signup_entries (
    signup_id INTEGER, user_id INTEGER, created_at TEXT,
    PRIMARY KEY (signup_id, user_id)
);
"""
)
db.commit()


def run(sql, params=()):
    cur = db.execute(sql, params)
    db.commit()
    return cur


def now():
    return datetime.now().isoformat(timespec="seconds")


def esc(t):
    return html.escape(t or "")


def get_setting(key, default):
    row = run("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key, value):
    run(
        "INSERT INTO settings(key,value) VALUES(?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


def upsert_user(user):
    run(
        "INSERT INTO users(user_id,name,username,joined_at) VALUES(?,?,?,?) "
        "ON CONFLICT(user_id) DO UPDATE SET name=excluded.name, username=excluded.username",
        (user.id, user.full_name, user.username or "", now()),
    )


# ───────────────────────── keyboards & views ─────────────────────────
def btn(text, data):
    return InlineKeyboardButton(text, callback_data=data)


def back_to(target="menu", label="🔙 بازگشت"):
    return InlineKeyboardMarkup([[btn(label, target)]])


BACK = back_to("menu", "🔙 بازگشت به منو")
CANCEL = InlineKeyboardMarkup([[btn("✖️ لغو", "cancel")]])

WELCOME = (
    f"سلام 👋\nبه ربات <b>{ASSOCIATION}</b> خوش آمدی.\n\n"
    "از اینجا می‌توانی پیام‌هایت را برای انجمن بفرستی، در نظرسنجی‌ها شرکت کنی، "
    "برای رویدادها ثبت‌نام کنی و پاسخ پرسش‌های رایج را ببینی. یکی از گزینه‌ها را انتخاب کن 👇"
)


def badge(n):
    return f" ({n})" if n else ""


def main_menu(user_id):
    row = run("SELECT subscribed FROM users WHERE user_id=?", (user_id,)).fetchone()
    subscribed = bool(row and row["subscribed"])
    n_polls = run("SELECT COUNT(*) c FROM polls WHERE open=1").fetchone()["c"]
    n_su = run("SELECT COUNT(*) c FROM signups WHERE open=1").fetchone()["c"]
    rows = [
        [btn("📅 برنامه‌های ترم", "events"), btn("📝 ثبت‌نام‌ها" + badge(n_su), "signups")],
        [btn("🗳 نظرسنجی‌ها" + badge(n_polls), "polls"), btn("❓ سؤالات متداول", "faq")],
        [btn("💬 ارتباط با انجمن", "contact")],
        [
            btn("ℹ️ درباره انجمن", "about"),
            btn("🔕 قطع اعلان‌ها" if subscribed else "🔔 دریافت اعلان‌ها", "sub"),
        ],
    ]
    return InlineKeyboardMarkup(rows)


def contact_menu():
    keys = list(CATS)
    rows = [[btn(CATS[k][0], f"cat:{k}") for k in keys[i : i + 2]] for i in range(0, len(keys), 2)]
    rows.append([btn("🔙 بازگشت به منو", "menu")])
    return InlineKeyboardMarkup(rows)


CONTACT_TEXT = (
    "💬 <b>ارتباط با انجمن</b>\n\n"
    "موضوع پیامت را انتخاب کن. 🔒 نام تو برای دیگران نمایش داده نمی‌شود و فقط اعضای انجمن آن را می‌بینند."
)


def short(t, n=48):
    t = (t or "").replace("\n", " ")
    return t if len(t) <= n else t[: n - 1] + "…"


# ----- FAQ -----
def faq_list_view():
    rows = run("SELECT id,question FROM faq ORDER BY id").fetchall()
    if not rows:
        return "❓ <b>سؤالات متداول</b>\n\nهنوز سؤالی اضافه نشده است.", BACK
    kb = [[btn(short(r["question"]), f"faq:{r['id']}")] for r in rows]
    kb.append([btn("🔙 بازگشت به منو", "menu")])
    return "❓ <b>سؤالات متداول</b>\n\nروی سؤال موردنظر بزن:", InlineKeyboardMarkup(kb)


def faq_view(fid):
    r = run("SELECT * FROM faq WHERE id=?", (fid,)).fetchone()
    if not r:
        return faq_list_view()
    return (
        f"❓ <b>{esc(r['question'])}</b>\n\n{esc(r['answer'])}",
        InlineKeyboardMarkup(
            [[btn("🔙 سؤالات دیگر", "faq")], [btn("💬 هنوز سؤال دارم", "contact")]]
        ),
    )


# ----- polls -----
def poll_counts(pid, n_opts):
    counts = [0] * n_opts
    for r in run("SELECT option_idx, COUNT(*) c FROM votes WHERE poll_id=? GROUP BY option_idx", (pid,)):
        if 0 <= r["option_idx"] < n_opts:
            counts[r["option_idx"]] = r["c"]
    return counts


def poll_results_text(poll):
    opts = json.loads(poll["options"])
    counts = poll_counts(poll["id"], len(opts))
    total = sum(counts)
    lines = []
    for o, c in zip(opts, counts):
        pct = round(100 * c / total) if total else 0
        bar = "█" * round(pct / 12.5) + "░" * (8 - round(pct / 12.5))
        lines.append(f"{esc(o)}\n{bar} {c} ({pct}٪)")
    return "\n\n".join(lines) + f"\n\nمجموع آرا: {total}"


def polls_list_view():
    rows = run("SELECT id,question FROM polls WHERE open=1 ORDER BY id DESC").fetchall()
    if not rows:
        return "🗳 <b>نظرسنجی‌ها</b>\n\nدر حال حاضر نظرسنجی فعالی نداریم.", BACK
    kb = [[btn("🗳 " + short(r["question"]), f"poll:{r['id']}")] for r in rows]
    kb.append([btn("🔙 بازگشت به منو", "menu")])
    return "🗳 <b>نظرسنجی‌ها</b>\n\nیکی را برای شرکت انتخاب کن:", InlineKeyboardMarkup(kb)


def poll_view(pid, uid):
    p = run("SELECT * FROM polls WHERE id=?", (pid,)).fetchone()
    if not p:
        return polls_list_view()
    opts = json.loads(p["options"])
    mine = run("SELECT option_idx FROM votes WHERE poll_id=? AND user_id=?", (pid, uid)).fetchone()
    head = f"🗳 <b>{esc(p['question'])}</b>\n\n"
    if not p["open"]:
        return head + "این نظرسنجی بسته شده است.\n\n" + poll_results_text(p), back_to("polls")
    if mine is None:
        return head + "یکی از گزینه‌ها را انتخاب کن:", InlineKeyboardMarkup(
            [[btn(o, f"vote:{pid}:{i}")] for i, o in enumerate(opts)] + [[btn("🔙 بازگشت", "polls")]]
        )
    counts = poll_counts(pid, len(opts))
    kb = [
        [btn(("✅ " if i == mine["option_idx"] else "") + f"{o} — {counts[i]}", f"vote:{pid}:{i}")]
        for i, o in enumerate(opts)
    ]
    kb.append([btn("🔙 بازگشت", "polls")])
    return (
        head + "رأی تو ثبت شد ✅ (می‌توانی گزینه‌ی دیگری را بزنی تا رأیت تغییر کند)\n\n" + poll_results_text(p),
        InlineKeyboardMarkup(kb),
    )


# ----- sign-ups -----
def signups_list_view():
    rows = run("SELECT id,title FROM signups WHERE open=1 ORDER BY id DESC").fetchall()
    if not rows:
        return "📝 <b>ثبت‌نام‌ها</b>\n\nدر حال حاضر ثبت‌نام بازی نداریم.", BACK
    kb = [[btn("📝 " + short(r["title"]), f"su:{r['id']}")] for r in rows]
    kb.append([btn("🔙 بازگشت به منو", "menu")])
    return "📝 <b>ثبت‌نام‌ها</b>\n\nیکی را انتخاب کن:", InlineKeyboardMarkup(kb)


def signup_count(sid):
    return run("SELECT COUNT(*) c FROM signup_entries WHERE signup_id=?", (sid,)).fetchone()["c"]


def signup_view(sid, uid):
    s = run("SELECT * FROM signups WHERE id=?", (sid,)).fetchone()
    if not s:
        return signups_list_view()
    n = signup_count(sid)
    mine = run("SELECT 1 FROM signup_entries WHERE signup_id=? AND user_id=?", (sid, uid)).fetchone()
    cap = s["capacity"]
    text = f"📝 <b>{esc(s['title'])}</b>\n\n"
    if s["description"]:
        text += esc(s["description"]) + "\n\n"
    text += f"👥 ثبت‌نام‌شده: {n}" + (f" از {cap}" if cap else "")
    kb = []
    if not s["open"]:
        text += "\n\n🔒 ثبت‌نام بسته شده است."
        if mine:
            text += "\n✅ تو ثبت‌نام کرده بودی."
    elif mine:
        text += "\n\n✅ ثبت‌نام تو انجام شده است."
        kb.append([btn("❌ لغو ثبت‌نام", f"sul:{sid}")])
    elif cap and n >= cap:
        text += "\n\n⛔️ ظرفیت تکمیل شده است."
    else:
        kb.append([btn("✅ ثبت‌نام می‌کنم", f"suj:{sid}")])
    kb.append([btn("🔙 بازگشت", "signups")])
    return text, InlineKeyboardMarkup(kb)


async def show(query, text, markup):
    try:
        await query.edit_message_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
    except BadRequest as e:
        if "not modified" not in str(e).lower():
            raise


# ───────────────────────── user side ─────────────────────────
async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    if update.effective_chat.type != "private":
        await msg.reply_text("برای استفاده از ربات، در چت خصوصی به من پیام بده 🙂")
        return
    upsert_user(update.effective_user)
    ctx.user_data.clear()
    try:  # clear any leftover keyboard from the previous bot version
        tmp = await msg.reply_text("🔄", reply_markup=ReplyKeyboardRemove())
        await tmp.delete()
    except TelegramError:
        pass
    await msg.reply_text(
        WELCOME, reply_markup=main_menu(update.effective_user.id), parse_mode=ParseMode.HTML
    )


async def menu_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data or ""
    user = query.from_user
    uid = user.id
    upsert_user(user)
    parts = data.split(":")
    cmd = parts[0]
    toast = None

    def num(i):
        try:
            return int(parts[i])
        except (IndexError, ValueError):
            return -1

    if cmd in ("menu", "cancel"):
        ctx.user_data.clear()
        await show(query, WELCOME, main_menu(uid))

    elif cmd == "contact":
        ctx.user_data.clear()
        await show(query, CONTACT_TEXT, contact_menu())

    elif cmd == "cat" and len(parts) > 1 and parts[1] in CATS:
        cat = parts[1]
        ctx.user_data.clear()
        ctx.user_data.update(cat=cat, anon=0, state="writing")
        await show(
            query,
            f"<b>{CATS[cat][0]}</b>\n\n{esc(CATS[cat][1])}\n\n"
            "🔒 هویت تو برای دیگران نمایش داده نمی‌شود و فقط اعضای انجمن آن را می‌بینند.\n\n"
            "پیامت را همین حالا بفرست ✍️",
            CANCEL,
        )

    elif cmd == "events":
        text = esc(get_setting("events", EVENTS_DEFAULT))
        await show(query, f"📅 <b>برنامه‌های ترم</b>\n\n{text}", BACK)

    elif cmd == "about":
        text = esc(get_setting("about", ABOUT_DEFAULT))
        await show(query, f"ℹ️ <b>درباره انجمن</b>\n\n{text}", BACK)

    elif cmd == "sub":
        row = run("SELECT subscribed FROM users WHERE user_id=?", (uid,)).fetchone()
        new = 0 if (row and row["subscribed"]) else 1
        run("UPDATE users SET subscribed=? WHERE user_id=?", (new, uid))
        await show(query, WELCOME, main_menu(uid))
        toast = "🔔 اعلان‌ها فعال شد" if new else "🔕 اعلان‌ها قطع شد"

    elif cmd == "faq":
        text, kb = faq_view(num(1)) if len(parts) > 1 else faq_list_view()
        await show(query, text, kb)

    elif cmd == "polls":
        text, kb = polls_list_view()
        await show(query, text, kb)

    elif cmd == "poll":
        text, kb = poll_view(num(1), uid)
        await show(query, text, kb)

    elif cmd == "vote":
        pid, idx = num(1), num(2)
        p = run("SELECT * FROM polls WHERE id=?", (pid,)).fetchone()
        if p and p["open"] and 0 <= idx < len(json.loads(p["options"])):
            run(
                "INSERT INTO votes(poll_id,user_id,option_idx) VALUES(?,?,?) "
                "ON CONFLICT(poll_id,user_id) DO UPDATE SET option_idx=excluded.option_idx",
                (pid, uid, idx),
            )
            toast = "✅ رأی تو ثبت شد"
        else:
            toast = "این نظرسنجی بسته شده است"
        text, kb = poll_view(pid, uid)
        await show(query, text, kb)

    elif cmd == "signups":
        text, kb = signups_list_view()
        await show(query, text, kb)

    elif cmd == "su":
        text, kb = signup_view(num(1), uid)
        await show(query, text, kb)

    elif cmd in ("suj", "sul"):
        sid = num(1)
        s = run("SELECT * FROM signups WHERE id=?", (sid,)).fetchone()
        if not s or not s["open"]:
            toast = "این ثبت‌نام بسته شده است"
        elif cmd == "suj":
            if s["capacity"] and signup_count(sid) >= s["capacity"]:
                toast = "ظرفیت تکمیل شده است"
            else:
                run("INSERT OR IGNORE INTO signup_entries VALUES(?,?,?)", (sid, uid, now()))
                toast = "✅ ثبت‌نام شد"
        else:
            run("DELETE FROM signup_entries WHERE signup_id=? AND user_id=?", (sid, uid))
            toast = "ثبت‌نام لغو شد"
        text, kb = signup_view(sid, uid)
        await show(query, text, kb)

    else:  # button left over from the previous bot version
        await query.message.reply_text(
            "این دکمه مربوط به نسخه‌ی قبلی ربات است. /start را بزن تا منوی جدید را ببینی 👇"
        )

    try:
        await query.answer(toast)
    except TelegramError:
        pass


async def on_user_message(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    user = update.effective_user
    menu_btn = InlineKeyboardMarkup([[btn("📋 منو", "menu")]])

    if ctx.user_data.get("state") != "writing":
        await msg.reply_text("برای ارسال پیام، از منو یکی از گزینه‌ها را انتخاب کن 👇", reply_markup=menu_btn)
        return

    upsert_user(user)
    row = run("SELECT blocked,last_sent FROM users WHERE user_id=?", (user.id,)).fetchone()
    if row["blocked"]:
        await msg.reply_text("متأسفیم، امکان ارسال پیام برای شما فعال نیست.")
        return
    wait = COOLDOWN_SECONDS - (time.time() - row["last_sent"])
    if wait > 0:
        await msg.reply_text(f"لطفاً {int(wait) + 1} ثانیه دیگر دوباره تلاش کن ⏳")
        return
    if not ADMIN_CHAT_ID:
        log.warning("ADMIN_CHAT_ID is not set; cannot deliver message")
        await msg.reply_text("ربات هنوز کامل راه‌اندازی نشده؛ کمی بعد دوباره امتحان کن 🙏")
        return

    cat = ctx.user_data.get("cat", "suggestion")
    text = msg.text or msg.caption or "[رسانه]"
    tid = run(
        "INSERT INTO tickets(user_id,category,anonymous,text,created_at) VALUES(?,?,?,?,?)",
        (user.id, cat, 0, text, now()),
    ).lastrowid

    who = esc(user.full_name) + (f" (@{esc(user.username)})" if user.username else "")
    header_text = (
        f"📨 <b>پیام #{tid}</b> — {CATS[cat][0]}\n"
        f"👤 {who}\n"
        f"🆔 <code>{user.id}</code>\n"
        "🔒 هویت فرستنده فقط برای اعضای انجمن است؛ لطفاً منتشر نشود.\n\n"
        "↩️ برای پاسخ، روی همین پیام یا پیامِ زیرش Reply بزنید."
    )
    try:
        header = await ctx.bot.send_message(ADMIN_CHAT_ID, header_text, parse_mode=ParseMode.HTML)
        copied = await ctx.bot.copy_message(
            ADMIN_CHAT_ID, msg.chat_id, msg.message_id, reply_to_message_id=header.message_id
        )
    except TelegramError as e:
        log.error("delivery failed: %s", e)
        run("DELETE FROM tickets WHERE id=?", (tid,))
        await msg.reply_text("مشکلی در ارسال پیش آمد؛ لطفاً کمی بعد دوباره تلاش کن 🙏")
        return

    for mid in (header.message_id, copied.message_id):
        run("INSERT OR REPLACE INTO admin_msgs VALUES(?,?,?)", (ADMIN_CHAT_ID, mid, tid))
    run("UPDATE users SET last_sent=? WHERE user_id=?", (time.time(), user.id))
    ctx.user_data.clear()
    await msg.reply_text(
        f"✅ پیامت با شماره <b>#{tid}</b> ثبت شد. ممنون که با ما در میان گذاشتی!\n"
        "اگر پاسخی داشته باشیم، همین‌جا برایت می‌فرستیم.",
        reply_markup=menu_btn,
        parse_mode=ParseMode.HTML,
    )


# ───────────────────────── admin side ─────────────────────────
async def on_admin_reply(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Crew replies (Telegram 'Reply') to a ticket message -> relayed to the member."""
    msg = update.effective_message
    row = run(
        "SELECT t.id, t.user_id FROM admin_msgs a JOIN tickets t ON t.id=a.ticket_id "
        "WHERE a.admin_chat_id=? AND a.message_id=?",
        (msg.chat_id, msg.reply_to_message.message_id),
    ).fetchone()
    if not row:
        return  # a normal conversation between crew members
    try:
        await ctx.bot.send_message(row["user_id"], f"💬 پاسخ انجمن به پیام شماره #{row['id']}:")
        await msg.copy(row["user_id"])
        run("UPDATE tickets SET replied=1 WHERE id=?", (row["id"],))
        note = f"✅ پاسخ به #{row['id']} ارسال شد."
    except Forbidden:
        note = f"⚠️ کاربرِ #{row['id']} ربات را بلاک کرده؛ پاسخ ارسال نشد."
    except TelegramError as e:
        note = f"⚠️ ارسال نشد: {e}"
    await ctx.bot.send_message(msg.chat_id, note, reply_to_message_id=msg.message_id)
    raise ApplicationHandlerStop


def arg_text(msg):
    parts = (msg.text or "").split(None, 1)
    return parts[1].strip() if len(parts) > 1 else ""


def split_args(msg):
    return [p.strip() for p in arg_text(msg).split("|") if p.strip()]


def arg_id(msg):
    a = arg_text(msg).lstrip("#")
    return int(a) if a.isdigit() else None


async def send_long(bot, chat_id, text):
    for i in range(0, len(text), 3800):
        await bot.send_message(chat_id, text[i : i + 3800])


async def broadcast(sender):
    ids = [r["user_id"] for r in run("SELECT user_id FROM users WHERE subscribed=1 AND blocked=0")]
    ok = fail = 0
    for uid in ids:
        try:
            await sender(uid)
            ok += 1
        except Forbidden:
            run("UPDATE users SET subscribed=0 WHERE user_id=?", (uid,))
            fail += 1
        except TelegramError:
            fail += 1
        await asyncio.sleep(0.05)
    return len(ids), ok, fail


async def cmd_stats(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    c = lambda sql: run(sql).fetchone()["c"]
    n_t = c("SELECT COUNT(*) c FROM tickets")
    n_r = c("SELECT COUNT(*) c FROM tickets WHERE replied=1")
    lines = [
        "📊 <b>آمار</b>",
        f"کاربران: {c('SELECT COUNT(*) c FROM users')} "
        f"(دریافت‌کننده‌ی اعلان: {c('SELECT COUNT(*) c FROM users WHERE subscribed=1 AND blocked=0')})",
        f"پیام‌ها: {n_t} — پاسخ‌داده‌شده: {n_r} — بی‌پاسخ: {n_t - n_r}",
        f"نظرسنجی‌های باز: {c('SELECT COUNT(*) c FROM polls WHERE open=1')} — "
        f"ثبت‌نام‌های باز: {c('SELECT COUNT(*) c FROM signups WHERE open=1')}",
        "",
    ]
    for r in run("SELECT category, COUNT(*) c FROM tickets GROUP BY category ORDER BY c DESC"):
        label = CATS.get(r["category"], (r["category"],))[0]
        lines.append(f"{label}: {r['c']}")
    await update.effective_message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def cmd_export(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id", "date", "category", "from", "username", "text", "replied"])
    rows = run(
        "SELECT t.*, u.name, u.username FROM tickets t LEFT JOIN users u ON u.user_id=t.user_id ORDER BY t.id"
    ).fetchall()
    for r in rows:
        w.writerow(
            [
                r["id"],
                r["created_at"],
                CATS.get(r["category"], (r["category"],))[0],
                r["name"] or "",
                r["username"] or "",
                r["text"],
                "بله" if r["replied"] else "خیر",
            ]
        )
    data = io.BytesIO(("\ufeff" + buf.getvalue()).encode("utf-8"))  # BOM so Excel reads Farsi
    data.name = f"anjoman-messages-{datetime.now():%Y%m%d}.csv"
    await update.effective_message.reply_document(data, caption=f"{len(rows)} پیام")


async def cmd_announce(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    src = msg.reply_to_message
    text = arg_text(msg)
    if not src and not text:
        await msg.reply_text("استفاده: /announce متن اعلان\nیا روی یک پیام Reply بزنید و /announce بنویسید.")
        return
    status = await msg.reply_text("در حال ارسال…")

    async def sender(uid):
        if src:
            await src.copy(uid)
        else:
            await ctx.bot.send_message(uid, "📢 " + text)

    total, ok, fail = await broadcast(sender)
    await status.edit_text(f"📢 ارسال شد: {ok} از {total} ✅ | ناموفق: {fail}")


async def cmd_setevents(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = arg_text(update.effective_message)
    if not text:
        await update.effective_message.reply_text(
            "استفاده: /setevents و بعد متن برنامه‌های ترم (می‌تواند چندخطی باشد).\n"
            "برای بازگشت به پیش‌فرض: /setevents reset"
        )
        return
    if text.lower() == "reset":
        run("DELETE FROM settings WHERE key='events'")
    else:
        set_setting("events", text)
    await update.effective_message.reply_text("✅ بخش «برنامه‌های ترم» به‌روز شد.")


async def cmd_setabout(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = arg_text(update.effective_message)
    if not text:
        await update.effective_message.reply_text(
            "استفاده: /setabout و بعد متن «درباره انجمن».\nبرای پیش‌فرض: /setabout reset"
        )
        return
    if text.lower() == "reset":
        run("DELETE FROM settings WHERE key='about'")
    else:
        set_setting("about", text)
    await update.effective_message.reply_text("✅ بخش «درباره انجمن» به‌روز شد.")


async def _block(update, block):
    arg = arg_text(update.effective_message).lstrip("#")
    row = run("SELECT user_id FROM tickets WHERE id=?", (arg,)).fetchone() if arg.isdigit() else None
    if not row:
        await update.effective_message.reply_text("استفاده: /block شماره‌ی پیام (مثلاً /block 12)")
        return
    run("UPDATE users SET blocked=? WHERE user_id=?", (1 if block else 0, row["user_id"]))
    await update.effective_message.reply_text(
        f"{'🚫 مسدود شد' if block else '✅ رفع مسدودیت شد'} (فرستنده‌ی #{arg})"
    )


async def cmd_block(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await _block(update, True)


async def cmd_unblock(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await _block(update, False)


# ----- FAQ admin -----
async def cmd_addfaq(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    parts = arg_text(update.effective_message).split("|", 1)
    if len(parts) < 2 or not parts[0].strip() or not parts[1].strip():
        await update.effective_message.reply_text("استفاده: /addfaq سؤال | پاسخ")
        return
    fid = run("INSERT INTO faq(question,answer) VALUES(?,?)", (parts[0].strip(), parts[1].strip())).lastrowid
    await update.effective_message.reply_text(f"✅ سؤال #{fid} اضافه شد.")


async def cmd_delfaq(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    fid = arg_id(update.effective_message)
    if fid is None:
        await update.effective_message.reply_text("استفاده: /delfaq شماره (شماره‌ها در /faqlist)")
        return
    run("DELETE FROM faq WHERE id=?", (fid,))
    await update.effective_message.reply_text(f"🗑 سؤال #{fid} حذف شد.")


async def cmd_faqlist(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    rows = run("SELECT id,question FROM faq ORDER BY id").fetchall()
    text = "\n".join(f"#{r['id']} — {r['question']}" for r in rows) or "هنوز سؤالی نیست."
    await send_long(ctx.bot, update.effective_chat.id, text)


# ----- polls admin -----
async def cmd_newpoll(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    parts = split_args(update.effective_message)
    if len(parts) < 3 or len(parts) > 9:
        await update.effective_message.reply_text(
            "استفاده: /newpoll سؤال | گزینه ۱ | گزینه ۲ | ...\n(از ۲ تا ۸ گزینه)"
        )
        return
    pid = run(
        "INSERT INTO polls(question,options,created_at) VALUES(?,?,?)",
        (parts[0], json.dumps(parts[1:], ensure_ascii=False), now()),
    ).lastrowid
    await update.effective_message.reply_text(
        f"✅ نظرسنجی #{pid} ساخته شد و در منوی اعضا دیده می‌شود.\n"
        f"برای اعلان به همه: /notify poll {pid}\n"
        f"نتایج: /pollresults {pid} — بستن: /closepoll {pid}"
    )


async def cmd_pollresults(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    pid = arg_id(update.effective_message)
    if pid is None:
        rows = run("SELECT id,question,open FROM polls ORDER BY id DESC LIMIT 20").fetchall()
        text = "\n".join(f"#{r['id']} {'🟢' if r['open'] else '🔴'} {r['question']}" for r in rows) or "نظرسنجی‌ای نیست."
        await update.effective_message.reply_text("استفاده: /pollresults شماره\n\n" + text)
        return
    p = run("SELECT * FROM polls WHERE id=?", (pid,)).fetchone()
    if not p:
        await update.effective_message.reply_text("چنین نظرسنجی‌ای نیست.")
        return
    await update.effective_message.reply_text(
        f"🗳 <b>{esc(p['question'])}</b>\n{'🟢 باز' if p['open'] else '🔴 بسته'}\n\n" + poll_results_text(p),
        parse_mode=ParseMode.HTML,
    )


async def cmd_closepoll(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    pid = arg_id(update.effective_message)
    if pid is None:
        await update.effective_message.reply_text("استفاده: /closepoll شماره")
        return
    run("UPDATE polls SET open=0 WHERE id=?", (pid,))
    await update.effective_message.reply_text(f"🔴 نظرسنجی #{pid} بسته شد. نتایج: /pollresults {pid}")


# ----- sign-ups admin -----
async def cmd_newsignup(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    parts = split_args(update.effective_message)
    if not parts:
        await update.effective_message.reply_text(
            "استفاده: /newsignup عنوان | توضیحات | ظرفیت\n"
            "(توضیحات و ظرفیت اختیاری‌اند؛ ظرفیت خالی = نامحدود)\n"
            "مثال: /newsignup حلقه کتابخوانی | چهارشنبه‌ها ساعت ۱۶ | 20"
        )
        return
    desc = parts[1] if len(parts) > 1 else ""
    cap = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
    sid = run(
        "INSERT INTO signups(title,description,capacity,created_at) VALUES(?,?,?,?)",
        (parts[0], desc, cap, now()),
    ).lastrowid
    await update.effective_message.reply_text(
        f"✅ ثبت‌نام #{sid} ساخته شد و در منوی اعضا دیده می‌شود.\n"
        f"برای اعلان به همه: /notify signup {sid}\n"
        f"فهرست ثبت‌نام‌شده‌ها: /signups {sid} — بستن: /closesignup {sid}"
    )


async def cmd_signups(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    sid = arg_id(update.effective_message)
    chat = update.effective_chat.id
    if sid is None:
        rows = run("SELECT * FROM signups ORDER BY id DESC LIMIT 30").fetchall()
        lines = [
            f"#{r['id']} {'🟢' if r['open'] else '🔴'} {r['title']} — {signup_count(r['id'])}"
            + (f"/{r['capacity']}" if r["capacity"] else "")
            for r in rows
        ]
        await send_long(ctx.bot, chat, ("\n".join(lines) or "ثبت‌نامی نیست.") + "\n\nجزئیات: /signups شماره")
        return
    s = run("SELECT * FROM signups WHERE id=?", (sid,)).fetchone()
    if not s:
        await update.effective_message.reply_text("چنین ثبت‌نامی نیست.")
        return
    people = run(
        "SELECT u.name,u.username,e.user_id FROM signup_entries e LEFT JOIN users u ON u.user_id=e.user_id "
        "WHERE e.signup_id=? ORDER BY e.created_at",
        (sid,),
    ).fetchall()
    lines = [f"📝 {s['title']} — {'باز' if s['open'] else 'بسته'}", f"تعداد: {len(people)}" + (f" از {s['capacity']}" if s["capacity"] else ""), ""]
    for i, p in enumerate(people, 1):
        lines.append(f"{i}. {p['name'] or '؟'}" + (f" (@{p['username']})" if p["username"] else "") + f" — {p['user_id']}")
    await send_long(ctx.bot, chat, "\n".join(lines))


async def cmd_closesignup(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    sid = arg_id(update.effective_message)
    if sid is None:
        await update.effective_message.reply_text("استفاده: /closesignup شماره")
        return
    run("UPDATE signups SET open=0 WHERE id=?", (sid,))
    await update.effective_message.reply_text(f"🔴 ثبت‌نام #{sid} بسته شد.")


async def cmd_notify(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    args = arg_text(msg).split()
    if len(args) != 2 or args[0] not in ("poll", "signup") or not args[1].isdigit():
        await msg.reply_text("استفاده: /notify poll 3  یا  /notify signup 2")
        return
    kind, ident = args[0], int(args[1])
    if kind == "poll":
        row = run("SELECT * FROM polls WHERE id=? AND open=1", (ident,)).fetchone()
        if row:
            text = f"🗳 نظرسنجی جدید:\n\n{row['question']}"
            markup = InlineKeyboardMarkup([[btn("🗳 شرکت در نظرسنجی", f"poll:{ident}")]])
    else:
        row = run("SELECT * FROM signups WHERE id=? AND open=1", (ident,)).fetchone()
        if row:
            text = f"📝 ثبت‌نام جدید:\n\n{row['title']}" + (f"\n{row['description']}" if row["description"] else "")
            markup = InlineKeyboardMarkup([[btn("📝 ثبت‌نام", f"su:{ident}")]])
    if not row:
        await msg.reply_text("مورد باز با این شماره پیدا نشد.")
        return
    status = await msg.reply_text("در حال ارسال…")

    async def sender(uid):
        await ctx.bot.send_message(uid, text, reply_markup=markup)

    total, ok, fail = await broadcast(sender)
    await status.edit_text(f"📢 ارسال شد: {ok} از {total} ✅ | ناموفق: {fail}")


async def cmd_adminhelp(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "🛠 راهنمای اعضای انجمن\n\n"
        "پیام‌ها\n"
        "• روی هر پیام دریافتی Reply بزنید ← پاسخ به فرستنده می‌رسد\n"
        "• /block 12 و /unblock 12 ← مسدود/آزاد کردن فرستنده‌ی پیام #12\n"
        "• /stats ← آمار — /export ← فایل CSV پیام‌ها\n\n"
        "اعلان و صفحه‌ها\n"
        "• /announce متن ← اعلان برای همه (یا Reply روی یک پیام)\n"
        "• /setevents متن ← «برنامه‌های ترم»\n"
        "• /setabout متن ← «درباره انجمن»\n\n"
        "نظرسنجی\n"
        "• /newpoll سؤال | گزینه ۱ | گزینه ۲ | ...\n"
        "• /pollresults 3 — /closepoll 3\n\n"
        "ثبت‌نام\n"
        "• /newsignup عنوان | توضیحات | ظرفیت\n"
        "• /signups (فهرست) — /signups 2 (اسامی) — /closesignup 2\n\n"
        "سؤالات متداول\n"
        "• /addfaq سؤال | پاسخ — /faqlist — /delfaq 3\n\n"
        "اعلان نظرسنجی/ثبت‌نام برای همه\n"
        "• /notify poll 3 — /notify signup 2"
    )


async def cmd_id(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        f"chat id: {update.effective_chat.id}\nyour id: {update.effective_user.id}"
    )


async def post_init(app: Application):
    bot = app.bot
    try:
        await bot.delete_webhook(drop_pending_updates=True)
        # wipe command menus left over from the previous bot version, then set the new ones
        for scope in (BotCommandScopeDefault(), BotCommandScopeAllPrivateChats(), BotCommandScopeAllGroupChats()):
            await bot.delete_my_commands(scope=scope)
        await bot.set_my_commands(USER_COMMANDS)
        await bot.set_chat_menu_button(menu_button=MenuButtonCommands())
        if ADMIN_CHAT_ID:
            await bot.set_my_commands(ADMIN_COMMANDS, scope=BotCommandScopeChat(ADMIN_CHAT_ID))
    except TelegramError as e:
        log.warning("could not refresh bot menus: %s", e)
    if not ADMIN_CHAT_ID:
        log.warning("ADMIN_CHAT_ID not set. Send /id in your crew chat, then set it in Railway.")


async def on_error(update, ctx: ContextTypes.DEFAULT_TYPE):
    log.error("Unhandled error", exc_info=ctx.error)


def main():
    app = Application.builder().token(TOKEN).post_init(post_init).build()

    app.add_handler(CommandHandler("id", cmd_id))
    app.add_handler(CommandHandler("start", start))

    if ADMIN_CHAT_ID:
        admin = filters.Chat(chat_id=ADMIN_CHAT_ID)
        for name, fn in [
            ("stats", cmd_stats), ("export", cmd_export), ("announce", cmd_announce),
            ("setevents", cmd_setevents), ("setabout", cmd_setabout),
            ("block", cmd_block), ("unblock", cmd_unblock),
            ("addfaq", cmd_addfaq), ("delfaq", cmd_delfaq), ("faqlist", cmd_faqlist),
            ("newpoll", cmd_newpoll), ("pollresults", cmd_pollresults), ("closepoll", cmd_closepoll),
            ("newsignup", cmd_newsignup), ("signups", cmd_signups), ("closesignup", cmd_closesignup),
            ("notify", cmd_notify),
        ]:
            app.add_handler(CommandHandler(name, fn, filters=admin))
        app.add_handler(CommandHandler(["adminhelp", "help"], cmd_adminhelp, filters=admin))
        app.add_handler(
            MessageHandler(admin & filters.REPLY & ~filters.COMMAND, on_admin_reply), group=0
        )

    app.add_handler(CallbackQueryHandler(menu_cb))
    app.add_handler(
        MessageHandler(filters.ChatType.PRIVATE & ~filters.COMMAND, on_user_message), group=1
    )
    app.add_error_handler(on_error)

    log.info("Bot started (admin chat: %s)", ADMIN_CHAT_ID or "not set")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
