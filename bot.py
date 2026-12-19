# -*- coding: utf-8 -*-
"""
ربات انجمن علمی — a two-way feedback bot.

Members send suggestions / criticism / questions / ideas (named or anonymous).
Everything lands in the crew's admin chat. The crew replies simply by using
Telegram's "Reply" on the message, and the bot relays the answer back
(anonymity is preserved).

Environment variables (Railway -> Variables):
  BOT_TOKEN       token from @BotFather            (required)
  ADMIN_CHAT_ID   chat id of the crew group/chat   (required for receiving)
  DB_PATH         sqlite file path                 (optional, default anjoman.db)
"""
import asyncio
import csv
import html
import io
import logging
import os
import sqlite3
import time
from datetime import datetime

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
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
"""
)
db.commit()


def run(sql, params=()):
    cur = db.execute(sql, params)
    db.commit()
    return cur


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
        (user.id, user.full_name, user.username or "", datetime.now().isoformat(timespec="seconds")),
    )


# ───────────────────────── keyboards ─────────────────────────
def main_menu(user_id):
    row = run("SELECT subscribed FROM users WHERE user_id=?", (user_id,)).fetchone()
    subscribed = bool(row and row["subscribed"])
    keys = list(CATS)
    rows = []
    for i in range(0, len(keys), 2):
        rows.append(
            [InlineKeyboardButton(CATS[k][0], callback_data=f"cat:{k}") for k in keys[i : i + 2]]
        )
    rows.append(
        [
            InlineKeyboardButton("📅 برنامه‌های ترم", callback_data="events"),
            InlineKeyboardButton("ℹ️ درباره انجمن", callback_data="about"),
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(
                "🔕 قطع اعلان‌ها" if subscribed else "🔔 دریافت اعلان‌ها",
                callback_data="sub",
            )
        ]
    )
    return InlineKeyboardMarkup(rows)


BACK = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت به منو", callback_data="menu")]])
CANCEL = InlineKeyboardMarkup([[InlineKeyboardButton("✖️ لغو", callback_data="cancel")]])

WELCOME = (
    f"سلام 👋\nبه ربات <b>{ASSOCIATION}</b> خوش آمدی.\n\n"
    "اینجا می‌توانی پیشنهاد، انتقاد و پرسش‌هایت را مستقیم برای اعضای انجمن بفرستی. "
    "یکی از گزینه‌ها را انتخاب کن 👇"
)


async def show(query, text, markup):
    try:
        await query.edit_message_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
    except BadRequest as e:
        if "not modified" not in str(e).lower():
            raise


# ───────────────────────── user side ─────────────────────────
async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type != "private":
        await update.effective_message.reply_text("برای استفاده از ربات، در چت خصوصی به من پیام بده 🙂")
        return
    upsert_user(update.effective_user)
    ctx.user_data.clear()
    await update.effective_message.reply_text(
        WELCOME, reply_markup=main_menu(update.effective_user.id), parse_mode=ParseMode.HTML
    )


async def menu_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    uid = query.from_user.id
    upsert_user(query.from_user)

    if data in ("menu", "cancel"):
        ctx.user_data.clear()
        await show(query, WELCOME, main_menu(uid))

    elif data.startswith("cat:"):
        cat = data.split(":", 1)[1]
        if cat not in CATS:
            return
        ctx.user_data.clear()
        ctx.user_data["cat"] = cat
        ctx.user_data["anon"] = 0
        ctx.user_data["state"] = "writing"
        await show(
            query,
            f"<b>{CATS[cat][0]}</b>\n\n{html.escape(CATS[cat][1])}\n\n"
            "🔒 هویت تو برای دیگران نمایش داده نمی‌شود و فقط اعضای انجمن آن را می‌بینند.\n\n"
            "پیامت را همین حالا بفرست ✍️",
            CANCEL,
        )

    elif data == "events":
        text = html.escape(get_setting("events", EVENTS_DEFAULT))
        await show(query, f"📅 <b>برنامه‌های ترم</b>\n\n{text}", BACK)

    elif data == "about":
        text = html.escape(get_setting("about", ABOUT_DEFAULT))
        await show(query, f"ℹ️ <b>درباره انجمن</b>\n\n{text}", BACK)

    elif data == "sub":
        row = run("SELECT subscribed FROM users WHERE user_id=?", (uid,)).fetchone()
        new = 0 if (row and row["subscribed"]) else 1
        run("UPDATE users SET subscribed=? WHERE user_id=?", (new, uid))
        await show(
            query,
            WELCOME + ("\n\n🔔 اعلان‌ها فعال شد." if new else "\n\n🔕 اعلان‌ها قطع شد."),
            main_menu(uid),
        )


async def on_user_message(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    user = update.effective_user
    menu_btn = InlineKeyboardMarkup([[InlineKeyboardButton("📋 منو", callback_data="menu")]])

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
    anon = int(ctx.user_data.get("anon", 0))
    text = msg.text or msg.caption or "[رسانه]"
    tid = run(
        "INSERT INTO tickets(user_id,category,anonymous,text,created_at) VALUES(?,?,?,?,?)",
        (user.id, cat, anon, text, datetime.now().isoformat(timespec="seconds")),
    ).lastrowid

    who = html.escape(user.full_name) + (f" (@{html.escape(user.username)})" if user.username else "")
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


async def cmd_stats(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    n_users = run("SELECT COUNT(*) c FROM users").fetchone()["c"]
    n_sub = run("SELECT COUNT(*) c FROM users WHERE subscribed=1 AND blocked=0").fetchone()["c"]
    n_t = run("SELECT COUNT(*) c FROM tickets").fetchone()["c"]
    n_r = run("SELECT COUNT(*) c FROM tickets WHERE replied=1").fetchone()["c"]
    lines = [
        "📊 <b>آمار</b>",
        f"کاربران: {n_users} (دریافت‌کننده‌ی اعلان: {n_sub})",
        f"پیام‌ها: {n_t} — پاسخ‌داده‌شده: {n_r} — بی‌پاسخ: {n_t - n_r}",
        "",
    ]
    for r in run("SELECT category, COUNT(*) c FROM tickets GROUP BY category ORDER BY c DESC"):
        label = CATS.get(r["category"], (r["category"],))[0]
        lines.append(f"{label}: {r['c']}")
    await update.effective_message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def cmd_export(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id", "date", "category", "from", "text", "replied"])
    rows = run(
        "SELECT t.*, u.name FROM tickets t LEFT JOIN users u ON u.user_id=t.user_id ORDER BY t.id"
    ).fetchall()
    for r in rows:
        w.writerow(
            [
                r["id"],
                r["created_at"],
                CATS.get(r["category"], (r["category"],))[0],
                "ناشناس" if r["anonymous"] else (r["name"] or ""),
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
    ids = [r["user_id"] for r in run("SELECT user_id FROM users WHERE subscribed=1 AND blocked=0")]
    ok = fail = 0
    status = await msg.reply_text(f"در حال ارسال به {len(ids)} نفر…")
    for uid in ids:
        try:
            if src:
                await src.copy(uid)
            else:
                await ctx.bot.send_message(uid, "📢 " + text)
            ok += 1
        except Forbidden:
            run("UPDATE users SET subscribed=0 WHERE user_id=?", (uid,))
            fail += 1
        except TelegramError:
            fail += 1
        await asyncio.sleep(0.05)
    await status.edit_text(f"📢 ارسال شد: {ok} ✅ | ناموفق: {fail}")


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


async def cmd_block(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await _block(update, block=True)


async def cmd_unblock(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await _block(update, block=False)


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


async def cmd_adminhelp(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "🛠 دستورهای اعضای انجمن:\n\n"
        "• روی هر پیام دریافتی Reply بزنید ← پاسخ به فرستنده می‌رسد\n"
        "• /stats ← آمار\n"
        "• /export ← فایل CSV همه‌ی پیام‌ها\n"
        "• /announce متن ← اعلان برای همه‌ی اعضا (یا Reply روی یک پیام)\n"
        "• /setevents متن ← تعیین «برنامه‌های ترم»\n"
        "• /setabout متن ← تعیین «درباره انجمن»\n"
        "• /block 12 و /unblock 12 ← مسدود/آزاد کردن فرستنده‌ی پیام #12"
    )


async def cmd_id(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        f"chat id: {update.effective_chat.id}\nyour id: {update.effective_user.id}"
    )


async def post_init(app: Application):
    await app.bot.delete_webhook(drop_pending_updates=True)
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
        app.add_handler(CommandHandler("stats", cmd_stats, filters=admin))
        app.add_handler(CommandHandler("export", cmd_export, filters=admin))
        app.add_handler(CommandHandler("announce", cmd_announce, filters=admin))
        app.add_handler(CommandHandler("setevents", cmd_setevents, filters=admin))
        app.add_handler(CommandHandler("setabout", cmd_setabout, filters=admin))
        app.add_handler(CommandHandler("block", cmd_block, filters=admin))
        app.add_handler(CommandHandler("unblock", cmd_unblock, filters=admin))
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
