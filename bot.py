import os, re, json, sqlite3, logging
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import jdatetime
from telegram import (Update, InlineKeyboardButton as B, InlineKeyboardMarkup as M,
                      BotCommand, ReplyKeyboardMarkup)
from telegram.error import BadRequest
from telegram.ext import (Application, CommandHandler, CallbackQueryHandler,
                          MessageHandler, ContextTypes, filters)

from content import HANZI, QUOTES, PHILOSOPHY

logging.basicConfig(level=logging.INFO)

TOKEN = os.environ.get("BOT_TOKEN", "")
TZ = ZoneInfo(os.environ.get("TZ_NAME", "Europe/London"))
ALLOWED = os.environ.get("ALLOWED_USER_ID", "").strip()
DATA = os.environ.get("DATA_DIR", "./data")
os.makedirs(DATA, exist_ok=True)

db = sqlite3.connect(os.path.join(DATA, "bot.db"), check_same_thread=False)
db.row_factory = sqlite3.Row
db.executescript("""
CREATE TABLE IF NOT EXISTS users(chat_id INTEGER PRIMARY KEY, morning TEXT DEFAULT '08:00', evening TEXT DEFAULT '21:00', checkins TEXT DEFAULT '12:30,16:00,19:30');
CREATE TABLE IF NOT EXISTS checkins(chat_id INTEGER, ts TEXT, ans INTEGER);
CREATE TABLE IF NOT EXISTS exams(id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER, title TEXT, day TEXT);
CREATE TABLE IF NOT EXISTS board(chat_id INTEGER, k TEXT, issue TEXT DEFAULT '', due TEXT DEFAULT '', note TEXT DEFAULT '', done TEXT DEFAULT '[]', PRIMARY KEY(chat_id,k));
CREATE TABLE IF NOT EXISTS moods(chat_id INTEGER, day TEXT, mood INTEGER, PRIMARY KEY(chat_id,day));
CREATE TABLE IF NOT EXISTS lines(id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER, text TEXT);
""")
try:
    db.execute("ALTER TABLE users ADD COLUMN checkins TEXT DEFAULT '12:30,16:00,19:30'")
except sqlite3.OperationalError:
    pass
db.commit()

# ---------- helpers ----------
PD = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
AD = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
MONTHS = ["فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
          "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند"]


def fa(n):
    return str(n).translate(PD)


def today():
    return datetime.now(TZ).date()


def parse_date(s):
    """Accepts Jalali (1405/10/25) or Gregorian (2026-01-15), Persian or Latin digits."""
    s = s.strip().translate(AD).replace("/", "-").replace(".", "-")
    try:
        y, m, d = [int(x) for x in s.split("-")]
        if y < 1700:
            return jdatetime.date(y, m, d).togregorian()
        return date(y, m, d)
    except Exception:
        return None


def jal(d):
    j = jdatetime.date.fromgregorian(date=d)
    return f"{fa(j.day)} {MONTHS[j.month - 1]} {fa(j.year)}"


def gre(d):
    return d.strftime("%d %b %Y")


def left(d):
    n = (d - today()).days
    if n < 0:
        return f"{fa(-n)} روز پیش"
    if n == 0:
        return "امروز"
    if n == 1:
        return "فردا"
    return f"{fa(n)} روز مانده"


def allowed(update):
    u = update.effective_user
    return (not ALLOWED) or (u is not None and str(u.id) == ALLOWED)


def auth(fn):
    async def wrapper(update, ctx):
        if not allowed(update):
            return
        return await fn(update, ctx)
    return wrapper


async def safe_edit(q, text, kb=None):
    try:
        await q.edit_message_text(text, reply_markup=kb)
    except BadRequest:
        pass


# ---------- exams ----------
def exams(chat):
    return db.execute("SELECT * FROM exams WHERE chat_id=? ORDER BY day", (chat,)).fetchall()


def exams_text(chat):
    rows = exams(chat)
    if not rows:
        return "هنوز موردی ثبت نشده.\nمثل این بفرست:\n/addexam امتحان دستور | 1405/10/25"
    out = ["⏳ شمارش معکوس\n"]
    for r in rows:
        d = date.fromisoformat(r["day"])
        mark = "✓ " if d < today() else ""
        out.append(f"{mark}{r['title']}\n   {left(d)} · {jal(d)} · {gre(d)}")
    return "\n".join(out)


def exams_kb(chat):
    rows = exams(chat)
    if not rows:
        return None
    return M([[B("🗑 " + r["title"][:40], callback_data=f"x:{r['id']}")] for r in rows])


@auth
async def cmd_exams(update, ctx):
    chat = update.effective_chat.id
    await update.message.reply_text(exams_text(chat), reply_markup=exams_kb(chat))


@auth
async def cmd_addexam(update, ctx):
    await add_exam(update, ctx, " ".join(ctx.args).strip())


async def add_exam(update, ctx, text):
    chat = update.effective_chat.id
    if "|" in text:
        title, ds = text.rsplit("|", 1)
    else:
        parts = text.rsplit(" ", 1)
        title, ds = (parts + [""])[:2] if len(parts) == 2 else ("", "")
    d = parse_date(ds) if ds else None
    title = title.strip()
    if not title or not d:
        await update.message.reply_text(
            "این‌طور بفرست:\n/addexam عنوان | تاریخ\nمثال:\n/addexam امتحان دستور | 1405/10/25\nیا\n/addexam Grammar test | 2026-01-15")
        return
    ensure_user(chat, ctx)
    db.execute("INSERT INTO exams(chat_id,title,day) VALUES(?,?,?)", (chat, title[:80], d.isoformat()))
    db.commit()
    await update.message.reply_text(f"ثبت شد: {title}\n{left(d)} · {jal(d)} · {gre(d)}")


# ---------- daily content ----------
def pick(lst, offset=0):
    return lst[(today().toordinal() + offset) % len(lst)]


def morning_text(chat):
    out = ["☀️ صبح بخیر"]
    up = [(r, date.fromisoformat(r["day"])) for r in exams(chat)]
    up = [(r, d) for r, d in up if d >= today()][:3]
    if up:
        out.append("⏳ نزدیک‌ترین‌ها\n" + "\n".join(f"• {r['title']} — {left(d)}" for r, d in up))
    w, p, m, note, ez, ep, ef = pick(HANZI)
    out.append(f"🈶 واژه‌ی امروز\n{w}  ({p})\n{m}\n\n💡 {note}\n\nمثال:\n{ez}\n{ep}\n{ef}")
    zh, py, fa_, src = pick(QUOTES, 3)
    out.append(f"📜 جمله‌ی امروز\n{zh}\n{py}\n{fa_}\n— {src}")
    orig, fq, who = pick(PHILOSOPHY, 5)
    block = (orig + "\n" if orig else "") + fq
    out.append(f"🧠 فلسفه‌ی امروز\n{block}\n— {who}")
    return "\n\n".join(out)


@auth
async def cmd_today(update, ctx):
    await update.message.reply_text(morning_text(update.effective_chat.id))


# ---------- mood ----------
MOODS = ["😄 سرحال", "🙂 خوب", "😐 معمولی", "😔 دلگیر", "😴 خسته", "😰 مضطرب"]


def mood_kb():
    btns = [B(m, callback_data=f"m:{i}") for i, m in enumerate(MOODS)]
    return M([btns[:3], btns[3:]])


@auth
async def cmd_mood(update, ctx):
    ensure_user(update.effective_chat.id, ctx)
    await update.message.reply_text("امروز چه حالی داری؟", reply_markup=mood_kb())


@auth
async def cmd_week(update, ctx):
    chat = update.effective_chat.id
    rows = {r["day"]: r["mood"] for r in db.execute("SELECT day,mood FROM moods WHERE chat_id=?", (chat,))}
    out = ["🙂 حال این هفته\n"]
    for i in range(6, -1, -1):
        d = date.fromordinal(today().toordinal() - i)
        j = jdatetime.date.fromgregorian(date=d)
        m = rows.get(d.isoformat())
        out.append(f"{fa(j.day)} {MONTHS[j.month - 1]}:  {MOODS[m] if m is not None else '—'}")
    await update.message.reply_text("\n".join(out))


# ---------- issue board ----------
SECS = [
    ("noqte", "مجله نقطه‌چین", ["انتخاب موضوع", "جمع‌آوری مطالب", "نوشتن", "صفحه‌آرایی", "غلط‌گیری", "چاپ و انتشار"]),
    ("ren", "مجله Ren", ["انتخاب موضوع", "جمع‌آوری مطالب", "نوشتن", "صفحه‌آرایی", "غلط‌گیری", "چاپ و انتشار"]),
    ("pod", "پادکست نقطه‌چین", ["موضوع و مهمان", "ضبط", "تدوین", "کاور", "انتشار"]),
    ("chin", "چین‌نویس", ["انتخاب اثر", "ترجمه", "ویرایش", "زیرنویس یا تایپ‌ست", "انتشار"]),
    ("work", "کارگاه‌ها", ["موضوع و استاد", "پوستر", "ثبت‌نام", "برگزاری", "جمع‌بندی"]),
    ("book", "باشگاه کتاب", ["انتخاب کتاب", "تعیین جلسه", "خوانش", "سؤال‌های بحث", "برگزاری"]),
    ("film", "فیلم و سریال", ["انتخاب فیلم", "اعلام", "نمایش", "بحث"]),
]
SD = {k: (n, s) for k, n, s in SECS}
FIELDS = {"issue": "شماره", "due": "مهلت", "note": "یادداشت"}


def brow(chat, k):
    db.execute("INSERT OR IGNORE INTO board(chat_id,k) VALUES(?,?)", (chat, k))
    db.commit()
    return db.execute("SELECT * FROM board WHERE chat_id=? AND k=?", (chat, k)).fetchone()


def done_list(r, n):
    d = json.loads(r["done"])
    return (d + [False] * n)[:n]


def board_menu(chat):
    kb = []
    for k, n, st in SECS:
        c = sum(done_list(brow(chat, k), len(st)))
        kb.append([B(f"{n}  ({fa(c)}/{fa(len(st))})", callback_data=f"b:{k}")])
    return "🗂 میز نشریه\nیک بخش را انتخاب کن:", M(kb)


def board_view(chat, k):
    n, st = SD[k]
    r = brow(chat, k)
    done = done_list(r, len(st))
    lines = [f"🗂 {n}", f"پیشرفت: {fa(sum(done))} از {fa(len(st))}"]
    if r["issue"]:
        lines.append(f"شماره: {r['issue']}")
    if r["due"]:
        d = date.fromisoformat(r["due"])
        lines.append(f"مهلت: {jal(d)} · {left(d)}")
    if r["note"]:
        lines.append(f"یادداشت: {r['note']}")
    kb = [[B(("✅ " if done[i] else "⬜ ") + s, callback_data=f"t:{k}:{i}")] for i, s in enumerate(st)]
    kb.append([B("🔢 شماره", callback_data=f"e:{k}:issue"),
               B("📅 مهلت", callback_data=f"e:{k}:due"),
               B("📝 یادداشت", callback_data=f"e:{k}:note")])
    kb.append([B("⬅️ بازگشت", callback_data="b:")])
    return "\n".join(lines), M(kb)


@auth
async def cmd_board(update, ctx):
    ensure_user(update.effective_chat.id, ctx)
    text, kb = board_menu(update.effective_chat.id)
    await update.message.reply_text(text, reply_markup=kb)


# ---------- callbacks ----------
@auth
async def on_cb(update, ctx):
    q = update.callback_query
    chat = q.message.chat_id
    data = q.data or ""
    await q.answer()
    p = data.split(":")
    if p[0] == "b":
        if len(p) > 1 and p[1] in SD:
            text, kb = board_view(chat, p[1])
        else:
            text, kb = board_menu(chat)
        await safe_edit(q, text, kb)
    elif p[0] == "t" and len(p) == 3 and p[1] in SD and p[2].isdigit():
        n, st = SD[p[1]]
        i = int(p[2])
        if i < len(st):
            r = brow(chat, p[1])
            done = done_list(r, len(st))
            done[i] = not done[i]
            db.execute("UPDATE board SET done=? WHERE chat_id=? AND k=?", (json.dumps(done), chat, p[1]))
            db.commit()
        text, kb = board_view(chat, p[1])
        await safe_edit(q, text, kb)
    elif p[0] == "e" and len(p) == 3 and p[1] in SD and p[2] in FIELDS:
        ctx.user_data["await"] = (p[1], p[2])
        hint = "تاریخ را بفرست (مثل 1405/10/25 یا 2026-01-15). برای پاک کردن بنویس -" if p[2] == "due" \
            else f"{FIELDS[p[2]]} را بفرست. برای پاک کردن بنویس -"
        await ctx.bot.send_message(chat, hint)
    elif p[0] == "m" and len(p) == 2 and p[1].isdigit() and int(p[1]) < len(MOODS):
        db.execute("INSERT OR REPLACE INTO moods(chat_id,day,mood) VALUES(?,?,?)",
                   (chat, today().isoformat(), int(p[1])))
        db.commit()
        await safe_edit(q, f"ثبت شد: {MOODS[int(p[1])]}\nبا /week حال این هفته را ببین.")
    elif p[0] == "c" and len(p) == 2 and p[1].isdigit() and int(p[1]) < len(CK_BTNS):
        db.execute("INSERT INTO checkins(chat_id,ts,ans) VALUES(?,?,?)",
                   (chat, datetime.now(TZ).isoformat(timespec="minutes"), int(p[1])))
        db.commit()
        await safe_edit(q, CK_REPLY[int(p[1])])
    elif p[0] == "x" and len(p) == 2 and p[1].isdigit():
        db.execute("DELETE FROM exams WHERE id=? AND chat_id=?", (int(p[1]), chat))
        db.commit()
        await safe_edit(q, exams_text(chat), exams_kb(chat))


@auth
async def on_text(update, ctx):
    chat = update.effective_chat.id
    a = ctx.user_data.pop("await", None)
    if not a:
        await update.message.reply_text("برای دیدن دستورها /start را بزن.")
        return
    k, f = a
    val = update.message.text.strip()
    if k == "__exam":
        await add_exam(update, ctx, val)
        return
    if val in ("-", "حذف"):
        v = ""
    elif f == "due":
        d = parse_date(val)
        if not d:
            ctx.user_data["await"] = a
            await update.message.reply_text("تاریخ را این‌طور بفرست: 1405/10/25 یا 2026-01-15. برای پاک کردن بنویس -")
            return
        v = d.isoformat()
    else:
        v = val[:200]
    brow(chat, k)
    db.execute(f"UPDATE board SET {f}=? WHERE chat_id=? AND k=?", (v, chat, k))
    db.commit()
    text, kb = board_view(chat, k)
    await update.message.reply_text(text, reply_markup=kb)


# ---------- schedule ----------
async def morning_job(ctx):
    await ctx.bot.send_message(ctx.job.chat_id, morning_text(ctx.job.chat_id))


async def evening_job(ctx):
    chat = ctx.job.chat_id
    r = db.execute("SELECT 1 FROM moods WHERE chat_id=? AND day=?", (chat, today().isoformat())).fetchone()
    if not r:
        await ctx.bot.send_message(chat, "امشب حالت چطور بود؟", reply_markup=mood_kb())


CK_MSGS = [
    "سلام! یه سر زدم ببینم روزت چطور می‌گذره؟",
    "وسط روز یه نفس عمیق بکش. تا اینجا چطور بوده؟",
    "یه لحظه از کار بیا بیرون: آب خوردی؟ نشستنت راحته؟",
    "حال‌وهوات چطوره؟ لازم نیست چیز خاصی بنویسی، فقط یکی از دکمه‌ها.",
    "تا اینجا چه کار کوچکی انجام دادی که ازش راضی هستی؟",
    "کمی استراحت هم جزو کار است. حالت چطوره؟",
]
CK_BTNS = ["😄 عالیه", "🙂 خوبم", "😮‍💨 سخته", "💧 استراحت"]
CK_REPLY = [
    "عالیه! همین ریتم را نگه دار 💪",
    "خوبه. ادامه بده و یادت نره آب بخوری.",
    "سخت می‌گذره؟ فقط یک کار کوچک انتخاب کن و همان را انجام بده، بعد پنج دقیقه استراحت. اگر سنگینی‌اش زیاد است، با یکی از آدم‌های نزدیکت حرف بزن.",
    "👍 یک استراحت کوتاه: آب، کمی کشش، چند نفس عمیق. بعد برگرد.",
]


async def checkin_job(ctx):
    chat = ctx.job.chat_id
    now = datetime.now(TZ)
    text = CK_MSGS[(now.date().toordinal() + now.hour) % len(CK_MSGS)]
    near = [(r, date.fromisoformat(r["day"])) for r in exams(chat)]
    near = [(r, d) for r, d in near if 0 <= (d - today()).days <= 3]
    if near:
        r, d = near[0]
        text += f"\n\n⏳ {r['title']} — {left(d)}"
    kb = M([[B(CK_BTNS[0], callback_data="c:0"), B(CK_BTNS[1], callback_data="c:1")],
            [B(CK_BTNS[2], callback_data="c:2"), B(CK_BTNS[3], callback_data="c:3")]])
    await ctx.bot.send_message(chat, text, reply_markup=kb)


def hm(s):
    h, m = s.split(":")
    return time(int(h), int(m), tzinfo=TZ)


def schedule(app, chat):
    r = db.execute("SELECT * FROM users WHERE chat_id=?", (chat,)).fetchone()
    for name in (f"m{chat}", f"e{chat}"):
        for j in app.job_queue.get_jobs_by_name(name):
            j.schedule_removal()
    app.job_queue.run_daily(morning_job, hm(r["morning"]), chat_id=chat, name=f"m{chat}")
    app.job_queue.run_daily(evening_job, hm(r["evening"]), chat_id=chat, name=f"e{chat}")
    for i in range(6):
        for j in app.job_queue.get_jobs_by_name(f"c{chat}-{i}"):
            j.schedule_removal()
    for i, t in enumerate([x for x in (r["checkins"] or "").split(",") if x][:5]):
        app.job_queue.run_daily(checkin_job, hm(t), chat_id=chat, name=f"c{chat}-{i}")


def ensure_user(chat, ctx):
    r = db.execute("SELECT 1 FROM users WHERE chat_id=?", (chat,)).fetchone()
    if not r:
        db.execute("INSERT INTO users(chat_id) VALUES(?)", (chat,))
        db.commit()
        schedule(ctx.application, chat)


@auth
async def cmd_time(update, ctx):
    chat = update.effective_chat.id
    ok = len(ctx.args) == 2 and all(re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", a) for a in ctx.args)
    if not ok:
        await update.message.reply_text("این‌طور بفرست:\n/time 08:00 21:00\n(اولی ساعت پیام صبح، دومی ساعت پرسش حال)")
        return
    ensure_user(chat, ctx)
    db.execute("UPDATE users SET morning=?, evening=? WHERE chat_id=?", (ctx.args[0], ctx.args[1], chat))
    db.commit()
    schedule(ctx.application, chat)
    await update.message.reply_text(f"تنظیم شد. پیام صبح {ctx.args[0]} و پرسش حال {ctx.args[1]}.")


@auth
async def cmd_checkin(update, ctx):
    chat = update.effective_chat.id
    ensure_user(chat, ctx)
    args = ctx.args
    if not args:
        cur = db.execute("SELECT checkins FROM users WHERE chat_id=?", (chat,)).fetchone()[0]
        status = "خاموش است" if not cur else "ساعت‌ها: " + " ، ".join(cur.split(","))
        await update.message.reply_text(
            f"سر زدن‌های روزانه: {status}\nتغییر: /checkin 12:30 16:00 19:30\nخاموش کردن: /checkin off")
        return
    if args[0].lower() == "off":
        val = ""
    elif 1 <= len(args) <= 5 and all(re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", a) for a in args):
        val = ",".join(f"{int(a.split(':')[0]):02d}:{a.split(':')[1]}" for a in args)
    else:
        await update.message.reply_text("این‌طور بفرست:\n/checkin 12:30 16:00 19:30\nیا برای خاموش کردن:\n/checkin off")
        return
    db.execute("UPDATE users SET checkins=? WHERE chat_id=?", (val, chat))
    db.commit()
    schedule(ctx.application, chat)
    await update.message.reply_text("خاموش شد." if not val else f"تنظیم شد. سر می‌زنم ساعت {' ، '.join(val.split(','))}.")


HELP = """سلام 👋
این میز کار توست. دستورها:

⏳ /exams — امتحان‌ها و روزهای مانده
➕ /addexam عنوان | تاریخ
   مثال: /addexam امتحان دستور | 1405/10/25
🗂 /board — میز نشریه
🙂 /mood — حال امروز
📅 /week — حال این هفته
🌅 /today — پیام امروز (واژه، جمله، فلسفه)
💬 /checkin — سر زدن‌های وسط روز (ساعت‌ها یا خاموش)
🕗 /time 08:00 21:00 — ساعت پیام صبح و پرسش حال"""


L_EX, L_BD, L_MD = "⏳ امتحان‌ها", "🗂 میز نشریه", "🙂 حال امروز"
L_WK, L_TD, L_ADD = "📅 حال هفته", "🌅 پیام امروز", "➕ امتحان جدید"
MENU = ReplyKeyboardMarkup(
    [[L_EX, L_BD, L_MD], [L_WK, L_TD, L_ADD]],
    resize_keyboard=True, is_persistent=True)
MENU_RE = "^(" + "|".join([L_EX, L_BD, L_MD, L_WK, L_TD, L_ADD]) + ")$"


@auth
async def cmd_start(update, ctx):
    ensure_user(update.effective_chat.id, ctx)
    await update.message.reply_text(HELP, reply_markup=MENU)


@auth
async def on_menu(update, ctx):
    ctx.user_data.pop("await", None)
    t = update.message.text
    if t == L_ADD:
        ctx.user_data["await"] = ("__exam", "")
        await update.message.reply_text("عنوان و تاریخ را این‌طور بفرست:\nامتحان دستور | 1405/10/25")
        return
    fn = {L_EX: cmd_exams, L_BD: cmd_board, L_MD: cmd_mood,
          L_WK: cmd_week, L_TD: cmd_today}[t]
    await fn(update, ctx)


async def post_init(app):
    for r in db.execute("SELECT chat_id FROM users").fetchall():
        schedule(app, r["chat_id"])
    await app.bot.set_my_commands([
        BotCommand("exams", "امتحان‌ها و روزهای مانده"),
        BotCommand("addexam", "افزودن امتحان"),
        BotCommand("board", "میز نشریه"),
        BotCommand("mood", "حال امروز"),
        BotCommand("week", "حال این هفته"),
        BotCommand("today", "پیام امروز"),
        BotCommand("checkin", "سر زدن‌های وسط روز"),
        BotCommand("time", "ساعت پیام‌ها"),
    ])


def main():
    if not TOKEN:
        raise SystemExit("BOT_TOKEN is not set")
    app = Application.builder().token(TOKEN).post_init(post_init).build()
    for name, fn in [("start", cmd_start), ("help", cmd_start), ("exams", cmd_exams),
                     ("addexam", cmd_addexam), ("board", cmd_board), ("mood", cmd_mood),
                     ("week", cmd_week), ("today", cmd_today), ("checkin", cmd_checkin),
                     ("time", cmd_time)]:
        app.add_handler(CommandHandler(name, fn))
    app.add_handler(CallbackQueryHandler(on_cb))
    app.add_handler(MessageHandler(filters.Regex(MENU_RE), on_menu))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
