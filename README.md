# میز من — Telegram bot

Exam countdown (Jalali + Gregorian), a daily message (Hanzi, quote, poem line),
a mood log, and the issue board (نقطه‌چین, Ren, podcast, چین‌نویس, workshops, book club, films).

## 1. Make the bot
1. In Telegram, open @BotFather, send `/newbot`, and follow the steps.
2. Copy the token it gives you.
3. Open @userinfobot, send `/start`, and copy your numeric user id (this keeps the bot private to you).

## 2. Put it on GitHub
Create a repo and upload all of these files at the top level:
`bot.py`, `content.py`, `requirements.txt`, `Procfile`, `README.md`

## 3. Deploy on Railway
1. New Project, then Deploy from GitHub repo, and pick the repo.
2. Open the service, then Variables, and add:
   - `BOT_TOKEN` = the token from BotFather
   - `ALLOWED_USER_ID` = your numeric id
   - `TZ_NAME` = your time zone, e.g. `Europe/London` or `Asia/Tehran`
   - `DATA_DIR` = `/data`
3. Open the service, then Settings, then Volumes (or right-click the service canvas, then Add Volume), and mount a volume at `/data`.
   Without the volume, your saved data is erased on every redeploy.
4. Start command: `python bot.py` (the Procfile sets this). It is a worker, so no port or domain is needed.
5. Open your bot in Telegram and send `/start`.

## Commands
| Command | What it does |
|---|---|
| `/exams` | List with days left; tap an item to delete |
| `/addexam عنوان \| تاریخ` | e.g. `/addexam امتحان دستور \| 1405/10/25` (Jalali or Gregorian) |
| `/board` | Issue board: tick stages, set issue number, due date, note |
| `/mood` | Log today's mood. `/week` shows the last 7 days |
| `/today` | Today's message now (countdown, word, quote, poem line) |
| `/addline متن` | Add your own line to the daily rotation. `/lines` lists and deletes |
| `/time 08:00 21:00` | Morning message time and evening mood prompt |

## Editing the daily content
Open `content.py` and add entries to `HANZI`, `QUOTES` or `POEMS`, keeping the same format.
Each day picks the next entry by date.
