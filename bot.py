"""Edit Guard Bot - edit protection, content control, NSFW filter and group moderation."""
import asyncio
import hashlib
import html
import logging
import os
import re
import shutil
import sqlite3
import tempfile
import time
from collections import deque
from datetime import datetime, time as dtime, timedelta, timezone
from types import SimpleNamespace

from telegram import (
    BotCommand,
    BotCommandScopeAllChatAdministrators,
    BotCommandScopeAllGroupChats,
    BotCommandScopeAllPrivateChats,
    ChatPermissions,
    InlineKeyboardMarkup,
    Update,
)
from telegram import InlineKeyboardButton as Btn
from telegram.constants import ChatMemberStatus, MessageEntityType, ParseMode
from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter, TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    TypeHandler,
    filters,
)

import ai_mod
import automod
import vision

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("editguard")

DB_PATH = os.environ.get("DB_PATH", "bot.db")
MAX_DELAY = 48 * 3600
LOG_RETENTION = 48 * 3600  # how long message IDs are remembered for /purgeuser
# One explicit-looking sticker never blocks its whole pack by itself. The bot first checks
# up to PACK_SAMPLE stickers from the pack and blocks it only when at least PACK_MIN_BAD of
# them (and PACK_BAD_SHARE of those checked) are explicit too. Mixed meme packs, baby and
# cat packs stay usable; only the explicit stickers in them get removed one by one.
PACK_SAMPLE = int(os.environ.get("PACK_SAMPLE", "12"))
PACK_MIN_BAD = int(os.environ.get("PACK_MIN_BAD", "4"))
PACK_BAD_SHARE = float(os.environ.get("PACK_BAD_SHARE", "0.4"))
PACK_AUDIT_TTL = 7 * 24 * 3600  # a checked pack isn't checked again for a week
# Stickers from a pack the bot blocked by itself are removed without a strike: the pack
# may hold harmless stickers too, and nobody should be banned for those.
LEARNED_PACK = "auto-blocked sticker pack"
# Score needed to act on each model's verdict (see vision.py). Raise if you see false alarms.
MEDIA_MIN = {
    "explicit": float(os.environ.get("NSFW_MODEL_MIN", "0.8")),
    "gore": float(os.environ.get("CLIP_GORE", "0.6")),
    "drugs": float(os.environ.get("CLIP_DRUGS", "0.6")),
}
CORROBORATE = float(os.environ.get("NSFW_CORROBORATE", "0.5"))
# Stickers are drawings, memes and baby/pet photos, where every model misfires now and
# then (a blushing anime face and a crying toddler both scored 0.8+). A sticker counts as
# explicit only when two of the three models agree: NudeNet finds nudity, the classifier
# scores MEDIA_MIN["explicit"]+, CLIP scores it STICKER_CLIP+ as porn.
STICKER_CLIP = float(os.environ.get("STICKER_CLIP", "0.45"))
STICKER_SOLO = 0.97  # classifier alone, only when CLIP isn't installed
MAX_DOWNLOAD = 20_000_000  # bots can't download bigger files
STRIKE_WINDOW = 24 * 3600
# Someone who keeps posting explicit or gory media in a short time is spamming, whatever
# model flagged it: this many removals within MEDIA_SPAM_WINDOW means a ban (0 = off).
MEDIA_SPAM_LIMIT = int(os.environ.get("MEDIA_SPAM_LIMIT", "4"))
MEDIA_SPAM_WINDOW = 10 * 60
MEDIA_SPAM_KINDS = {"nsfw", "gore"}  # the drug detector is too unsure to ban on
AUTO_MUTE = 24 * 3600
FLOOD_MUTE = 30 * 60
DEFAULT_NOTICE_TTL = 60  # my own messages disappear after a minute unless a chat changes it
DEFAULT_WELCOME = "Hey {name}, welcome to {group}. Glad you're here!"

# ----------------------------------------------------------------- database
db = sqlite3.connect(DB_PATH, isolation_level=None)
db.row_factory = sqlite3.Row
db.executescript(
    """
    PRAGMA journal_mode=WAL;
    PRAGMA synchronous=NORMAL;
    CREATE TABLE IF NOT EXISTS chats(chat_id INTEGER PRIMARY KEY);
    CREATE TABLE IF NOT EXISTS auth(
        chat_id INTEGER, user_id INTEGER, kind TEXT, name TEXT,
        PRIMARY KEY(chat_id, user_id, kind));
    CREATE TABLE IF NOT EXISTS users(
        username TEXT PRIMARY KEY, user_id INTEGER, name TEXT);
    CREATE TABLE IF NOT EXISTS pending(
        chat_id INTEGER, message_id INTEGER, due REAL, kind TEXT, mention TEXT,
        PRIMARY KEY(chat_id, message_id));
    CREATE TABLE IF NOT EXISTS warns(
        chat_id INTEGER, user_id INTEGER, reason TEXT, ts REAL);
    CREATE TABLE IF NOT EXISTS blocklist(
        chat_id INTEGER, term TEXT, PRIMARY KEY(chat_id, term));
    CREATE TABLE IF NOT EXISTS msglog(
        chat_id INTEGER, message_id INTEGER, user_id INTEGER, ts REAL,
        PRIMARY KEY(chat_id, message_id));
    CREATE INDEX IF NOT EXISTS msglog_user ON msglog(chat_id, user_id);
    CREATE TABLE IF NOT EXISTS filter_log(
        chat_id INTEGER, user_id INTEGER, name TEXT, category TEXT, rule TEXT,
        action TEXT, snippet TEXT, ts REAL);
    CREATE INDEX IF NOT EXISTS filter_log_chat ON filter_log(chat_id, ts);
    CREATE TABLE IF NOT EXISTS strikes(chat_id INTEGER, user_id INTEGER, ts REAL);
    CREATE TABLE IF NOT EXISTS bad_packs(
        chat_id INTEGER, pack TEXT, source TEXT, ts REAL, PRIMARY KEY(chat_id, pack));
    CREATE TABLE IF NOT EXISTS pack_tokens(token TEXT PRIMARY KEY, pack TEXT);
    CREATE TABLE IF NOT EXISTS bans(
        chat_id INTEGER, user_id INTEGER, name TEXT, ts REAL, PRIMARY KEY(chat_id, user_id));
    """
)
# Per-group settings. New columns are added automatically to existing databases.
CHAT_COLUMNS = {
    "edit_on": "INTEGER DEFAULT 1",
    "edit_delay": "INTEGER DEFAULT 0",
    "edit_scope": "TEXT DEFAULT 'user'",
    "media_delay": "INTEGER DEFAULT 0",
    "media_scope": "TEXT DEFAULT 'all'",
    "nsfw": "INTEGER DEFAULT 0",
    "nsfw_scope": "TEXT DEFAULT 'user'",
    "antilink": "INTEGER DEFAULT 0",
    "antiforward": "INTEGER DEFAULT 0",
    "lock_files": "INTEGER DEFAULT 0",
    "lock_videos": "INTEGER DEFAULT 0",
    "lock_audio": "INTEGER DEFAULT 0",
    "lock_channels": "INTEGER DEFAULT 0",
    "warn_limit": "INTEGER DEFAULT 3",
    "warn_action": "TEXT DEFAULT 'mute'",
    "welcome_on": "INTEGER DEFAULT 0",
    "welcome_text": "TEXT",
    "rules": "TEXT",
    "clean_service": "INTEGER DEFAULT 0",
    "notice_ttl": "INTEGER DEFAULT 0",
    "antiflood": "INTEGER DEFAULT 1",
    "ai": "INTEGER DEFAULT 1",
    "nsfw_strikes": "INTEGER DEFAULT 3",
    "gore": "INTEGER DEFAULT 1",
    "drugs": "INTEGER DEFAULT 1",
    "log_chat": "INTEGER DEFAULT 0",  # channel that gets a record of every automatic action
}
# One action column per auto-moderation category: f_promo, f_dmbait, ...
FILTER_COLUMNS = {cat: f"f_{cat}" for cat in automod.CATEGORIES}
for _cat, (_label, _default) in automod.CATEGORIES.items():
    CHAT_COLUMNS[FILTER_COLUMNS[_cat]] = f"TEXT DEFAULT '{_default}'"
_existing = {r["name"] for r in db.execute("PRAGMA table_info(chats)")}
for _col, _decl in CHAT_COLUMNS.items():
    if _col not in _existing:
        db.execute(f"ALTER TABLE chats ADD COLUMN {_col} {_decl}")
if db.execute("PRAGMA user_version").fetchone()[0] < 1:
    # One-time upgrade: chats that never chose a notice lifetime get the 1-minute default.
    db.execute("UPDATE chats SET notice_ttl=? WHERE notice_ttl=0", (DEFAULT_NOTICE_TTL,))
    db.execute("PRAGMA user_version=1")
if db.execute("PRAGMA user_version").fetchone()[0] < 2:
    # Hindi gaali is no longer filtered unless a chat switches it on with /gaali.
    db.execute("UPDATE chats SET f_abuse='off' WHERE f_abuse='warn'")
    db.execute("PRAGMA user_version=2")
if db.execute("PRAGMA user_version").fetchone()[0] < 3:
    # Packs auto-blocked before stickers needed a second opinion may be harmless
    # (a crying anime sticker was one). Real adult packs get learned again.
    db.execute("DELETE FROM bad_packs WHERE source='auto'")
    db.execute("PRAGMA user_version=3")
if db.execute("PRAGMA user_version").fetchone()[0] < 4:
    # Text filters only delete now; bans are left to NudeNet-confirmed explicit media.
    for _col in FILTER_COLUMNS.values():
        db.execute(f"UPDATE chats SET {_col}='delete' WHERE {_col} IN ('warn','mute','ban')")
    db.execute("PRAGMA user_version=4")
if db.execute("PRAGMA user_version").fetchone()[0] < 5:
    # Which part of the bot took each action (word filter, AI, media scan...).
    if "source" not in {r[1] for r in db.execute("PRAGMA table_info(filter_log)")}:
        db.execute("ALTER TABLE filter_log ADD COLUMN source TEXT")
    db.execute("PRAGMA user_version=5")
if db.execute("PRAGMA user_version").fetchone()[0] < 6:
    # Packs used to be blocked after a single flagged sticker, which caught baby, cat and
    # meme packs. They are now blocked only after a check of the whole pack.
    db.execute("DELETE FROM bad_packs WHERE source='auto'")
    db.execute("PRAGMA user_version=6")
if db.execute("PRAGMA user_version").fetchone()[0] < 7:
    # Thirty seconds was too short to read a notice; a minute is now the shortest choice.
    db.execute("UPDATE chats SET notice_ttl=? WHERE notice_ttl BETWEEN 1 AND ?",
               (DEFAULT_NOTICE_TTL, DEFAULT_NOTICE_TTL - 1))
    db.execute("PRAGMA user_version=7")


# New chats get the filters' current defaults explicitly: SQLite can't change a column's
# default, and older databases still carry the earlier ones ('ban').
_NEW_CHAT_COLS = ["chat_id", "notice_ttl", *FILTER_COLUMNS.values()]
_NEW_CHAT_SQL = (f"INSERT OR IGNORE INTO chats({', '.join(_NEW_CHAT_COLS)}) "
                 f"VALUES({', '.join('?' * len(_NEW_CHAT_COLS))})")


def settings(chat_id: int) -> sqlite3.Row:
    defaults = [automod.CATEGORIES[cat][1] for cat in FILTER_COLUMNS]
    db.execute(_NEW_CHAT_SQL, (chat_id, DEFAULT_NOTICE_TTL, *defaults))
    return db.execute("SELECT * FROM chats WHERE chat_id=?", (chat_id,)).fetchone()


def set_setting(chat_id: int, key: str, value) -> None:
    assert key in CHAT_COLUMNS
    settings(chat_id)
    db.execute(f"UPDATE chats SET {key}=? WHERE chat_id=?", (value, chat_id))


def is_authed(chat_id: int, user_id: int, kind: str) -> bool:
    return db.execute(
        "SELECT 1 FROM auth WHERE chat_id=? AND user_id=? AND kind=?", (chat_id, user_id, kind)
    ).fetchone() is not None


def warn_count(chat_id: int, user_id: int) -> int:
    return db.execute(
        "SELECT COUNT(*) FROM warns WHERE chat_id=? AND user_id=?", (chat_id, user_id)
    ).fetchone()[0]


def blocked_terms(chat_id: int) -> list:
    return [r["term"] for r in db.execute("SELECT term FROM blocklist WHERE chat_id=?", (chat_id,))]


def schedule(chat_id: int, message_id: int, delay: int, kind: str, mention: str = "") -> None:
    """Queue a deletion. An earlier deadline for the same message always wins."""
    due = time.time() + delay
    row = db.execute(
        "SELECT due FROM pending WHERE chat_id=? AND message_id=?", (chat_id, message_id)
    ).fetchone()
    if row is None or due < row["due"]:
        db.execute(
            "INSERT OR REPLACE INTO pending VALUES(?,?,?,?,?)",
            (chat_id, message_id, due, kind, mention),
        )


# ------------------------------------------------------------------ helpers
_UNIT = {
    1: "s sec secs second seconds",
    60: "m min mins minute minutes",
    3600: "h hr hrs hour hours",
    86400: "d day days",
}
UNITS = {word: mult for mult, words in _UNIT.items() for word in words.split()}
UNITS[""] = 60  # a bare number means minutes


def parse_duration(text: str):
    """'2 minute', '10m', '1h 30m', '45 sec', '0', 'off' -> seconds (None if invalid)."""
    text = text.strip().lower()
    if text in ("0", "off", "none", "disable"):
        return 0
    parts = re.findall(r"(\d+)\s*([a-z]*)", text)
    if not parts or re.sub(r"\d+\s*[a-z]*|\s", "", text):
        return None
    total = 0
    for num, unit in parts:
        if unit not in UNITS:
            return None
        total += int(num) * UNITS[unit]
    return total


def fmt_duration(sec: int) -> str:
    if not sec:
        return "immediately"
    out = []
    for name, size in (("d", 86400), ("h", 3600), ("m", 60), ("s", 1)):
        if sec >= size:
            out.append(f"{sec // size}{name}")
            sec %= size
    return " ".join(out)


def link(user_id: int, name: str, username: str = None) -> str:
    """Clickable name that opens the user's full profile."""
    url = f"https://t.me/{username}" if username else f"tg://user?id={user_id}"
    return f'<a href="{url}">{html.escape(name or "User")}</a>'


def mention_of(msg) -> str:
    if msg.sender_chat:  # anonymous admin / channel
        return html.escape(msg.sender_chat.title or "Admin")
    u = msg.from_user
    return link(u.id, u.first_name, u.username)


# One admin-list fetch per chat every 2 minutes instead of one lookup per member.
_admin_lists: dict = {}  # chat_id -> (admin ids, fetched at)
_admin_locks: dict = {}
ADMIN_TTL = 120


async def is_admin(context, chat_id: int, user_id: int, fresh: bool = False) -> bool:
    """Is the user an admin of the chat? `fresh` re-checks (at most every 10s) - used when
    someone is refused an admin command, so a newly promoted admin isn't kept waiting."""
    hit = _admin_lists.get(chat_id)
    now = time.time()
    if hit and (now - hit[1] < ADMIN_TTL) and not (fresh and now - hit[1] > 10 and user_id not in hit[0]):
        return user_id in hit[0]
    lock = _admin_locks.setdefault(chat_id, asyncio.Lock())
    async with lock:
        hit = _admin_lists.get(chat_id)
        if not hit or time.time() - hit[1] >= ADMIN_TTL or fresh and time.time() - hit[1] > 10:
            try:
                admins = await context.bot.get_chat_administrators(chat_id)
                hit = ({a.user.id for a in admins}, time.time())
                _admin_lists[chat_id] = hit
            except TelegramError:  # e.g. a private chat
                try:
                    member = await context.bot.get_chat_member(chat_id, user_id)
                    return member.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)
                except TelegramError:
                    return False
    return user_id in hit[0]


async def sender_info(msg, context):
    """-> (sender_id, is_admin). Anonymous admins post as the group itself."""
    if msg.sender_chat:
        return msg.sender_chat.id, msg.sender_chat.id == msg.chat_id
    return msg.from_user.id, await is_admin(context, msg.chat_id, msg.from_user.id)


async def notify(bot, chat_id: int, text: str, markup=None, ttl: int = None) -> None:
    """Send a bot notice; it cleans itself up if the group has a notice lifetime set."""
    try:
        sent = await bot.send_message(
            chat_id,
            text,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
            reply_markup=markup,
        )
    except TelegramError as e:
        log.warning("notify failed in %s: %s", chat_id, e)
        return
    ttl = settings(chat_id)["notice_ttl"] if ttl is None else ttl
    if ttl:
        schedule(chat_id, sent.message_id, ttl, "notice")


async def delete(bot, chat_id: int, message_id: int) -> bool:
    try:
        await bot.delete_message(chat_id, message_id)
        return True
    except TelegramError as e:
        log.info("delete failed %s/%s: %s", chat_id, message_id, e)
        return False


async def bulk_delete(bot, chat_id: int, ids: list) -> None:
    for i in range(0, len(ids), 100):
        await bot.delete_messages(chat_id, ids[i : i + 100])


def long_ttl(chat_id: int) -> int:
    """Lifetime for things people need time to read or use (panels, help)."""
    ttl = settings(chat_id)["notice_ttl"]
    return max(ttl, 300) if ttl else 0


async def reply(msg, text: str, markup=None, ttl: int = None):
    """Answer a message. In groups the answer expires like any other notice of mine."""
    sent = await msg.reply_text(
        text, parse_mode=ParseMode.HTML, disable_web_page_preview=True, reply_markup=markup
    )
    if msg.chat.type != "private":
        ttl = settings(msg.chat_id)["notice_ttl"] if ttl is None else ttl
        if ttl:
            schedule(msg.chat_id, sent.message_id, ttl, "notice")
    return sent


EDIT_NOTICE = "✏️ {} — edited messages aren't kept in this chat, so yours was removed."
MEDIA_NOTICE = "🔞 {} — that media was flagged as {} and has been removed."
MEDIA_KINDS = {"nsfw": "explicit", "gore": "graphic violence", "drugs": "drug content"}
nsfw_score = vision.nsfw_score
LOCK_NOTICE = "🔒 {} — {} are switched off in this chat. Your message was removed."
BLOCK_NOTICE = "⛔ {} — your message matched this chat's blocklist and was removed."


# ------------------------------------------------------------ media screening
_scan_slot = asyncio.Semaphore(1)  # one scan at a time keeps CPU and memory in check


def _media_sources(msg) -> list:
    """What to download for a scan -> [(file, 'image' | 'video', duration)]."""
    if msg.photo:
        return [(msg.photo[-1], "image", 0)]
    out = []
    st = msg.sticker
    if st:
        if st.is_video and (getattr(st, "file_size", 0) or 0) <= MAX_DOWNLOAD:
            out.append((st, "video", 3))
        elif not st.is_animated:
            out.append((st, "image", 0))
        if st.thumbnail and (st.is_animated or st.is_video):
            out.append((st.thumbnail, "image", 0))
        return out
    doc = msg.document
    mime = (doc.mime_type or "") if doc else ""
    if doc and mime.startswith("image/") and (doc.file_size or 0) < 10_000_000:
        return [(doc, "image", 0)]
    media = msg.video or msg.animation or msg.video_note or (doc if mime.startswith("video/") else None)
    if media and (getattr(media, "file_size", 0) or 0) <= MAX_DOWNLOAD:
        out.append((media, "video", getattr(media, "duration", 0) or 0))
    thumb = getattr(media or doc, "thumbnail", None)
    if thumb:
        out.append((thumb, "image", 0))
    return out


def _scan_sync(raw, workdir, want, preview=False):
    frames = vision.prepare_frames(raw, workdir)
    scores = vision.analyse(frames, want)
    if preview:  # built now because the frames are deleted after the scan
        scores["preview"] = vision.pixel_preview(frames)
    return scores


async def scan_media(msg, want=("nudity", "explicit", "gore", "drugs"), preview=False) -> dict:
    """Download the message's media (several frames for videos/GIFs) and score it.

    `preview` adds a coarse mosaic of the frames (scores["preview"]) for the log channel.
    """
    sources = _media_sources(msg)
    if not sources:
        return {}
    workdir = tempfile.mkdtemp(prefix="scan_")
    try:
        raw = []
        for i, (obj, kind, duration) in enumerate(sources):
            path = os.path.join(workdir, f"src_{i}")
            try:
                await (await obj.get_file()).download_to_drive(path)
                raw.append((path, kind, duration))
            except Exception as e:
                log.info("download for scan failed: %s", e)
        if not raw:
            return {}
        async with _scan_slot:
            return await asyncio.to_thread(_scan_sync, raw, workdir, tuple(want), preview)
    except Exception as e:  # never let a scan failure break the bot
        log.warning("media scan failed: %s", e)
        return {}
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def media_decision(scores: dict, checks, drawn: bool = False) -> tuple:
    """-> (kind, reason, score) for the first check that fires, else None.

    `drawn` is True for stickers, which need a second opinion before counting as explicit.
    """
    if "nsfw" in checks:
        # NudeNet alone mistakes doughnuts and apples for breasts: when the classifier is
        # installed it has to agree (CORROBORATE) before a NudeNet hit counts.
        explicit, nude, porn = scores.get("explicit", 0), scores.get("nudity", 0), scores.get("porn")
        if drawn:
            votes = (nude > 0) + (explicit >= MEDIA_MIN["explicit"]) + (porn is not None and porn >= STICKER_CLIP)
            if porn is None and explicit >= STICKER_SOLO:  # CLIP not installed
                votes = 2
            if votes >= 2:
                return ("nsfw", "nudity", nude) if nude > 0 else ("nsfw", "explicit content", explicit)
        else:
            agrees = not scores.get("classifier") or explicit >= CORROBORATE
            if nude > 0 and agrees:
                return "nsfw", "nudity", nude
            if explicit >= MEDIA_MIN["explicit"]:
                return "nsfw", "explicit content", explicit
    if "gore" in checks and scores.get("gore", 0) >= MEDIA_MIN["gore"]:
        return "gore", "graphic violence", scores["gore"]
    if "drugs" in checks and scores.get("drugs", 0) >= MEDIA_MIN["drugs"]:
        return "drugs", "drugs", scores["drugs"]
    return None


# ---------------------------------------------------------- content control
LINK_TYPES = (MessageEntityType.URL, MessageEntityType.TEXT_LINK)


def has_link(msg) -> bool:
    entities = list(msg.entities or ()) + list(msg.caption_entities or ())
    return any(e.type in LINK_TYPES for e in entities)


# name -> (settings column, button label, plural noun for notices, test)
LOCKS = {
    "links": ("antilink", "🔗 Links", "links", has_link),
    "forwards": ("antiforward", "↪️ Forwards", "forwarded messages", lambda m: bool(m.forward_origin)),
    "files": ("lock_files", "📁 Files", "file uploads", lambda m: bool(m.document and not m.animation)),
    "videos": ("lock_videos", "🎬 Videos", "videos", lambda m: bool(m.video or m.video_note)),
    "audio": ("lock_audio", "🎵 Audio", "audio and voice messages", lambda m: bool(m.audio or m.voice)),
    "channels": ("lock_channels", "📢 Channel posts", "posts sent as a channel", None),
}


def searchable_text(msg) -> str:
    """Everything a blocklist term can match: text, caption, file names, forward source."""
    parts = [msg.text, msg.caption]
    for media in (msg.document, msg.video, msg.audio):
        parts.append(getattr(media, "file_name", None))
        parts.append(getattr(media, "title", None))
    origin = msg.forward_origin
    if origin:
        src = getattr(origin, "chat", None) or getattr(origin, "sender_chat", None)
        parts += [getattr(src, "title", None), getattr(src, "username", None)]
    return " ".join(p for p in parts if p).casefold()


def content_violation(msg, s, terms):
    """-> notice template args for the first lock or blocklist rule the message breaks."""
    for name, (column, _, noun, test) in LOCKS.items():
        if test and s[column] and test(msg):
            return LOCK_NOTICE, noun
    if terms:
        haystack = searchable_text(msg)
        if any(t in haystack for t in terms):
            return BLOCK_NOTICE, None
    return None


async def enforce_content(msg, s, context, terms) -> bool:
    """Delete the message if it breaks a lock or the blocklist. True when removed."""
    hit = content_violation(msg, s, terms)
    if not hit:
        return False
    template, noun = hit
    if await delete(context.bot, msg.chat_id, msg.message_id):
        who = mention_of(msg)
        await notify(context.bot, msg.chat_id, template.format(who, noun) if noun else template.format(who))
    return True


# ---------------------------------------------------------- auto-moderation
ACTION_ICON = {"delete": "🗑", "warn": "⚠️", "mute": "🔇", "ban": "🚫"}
ACTION_LABEL = {"off": "Off", "delete": "Delete", "warn": "Warn", "mute": "Mute 24h", "ban": "Ban"}
EXTRA_LABELS = {"flood": "Flooding", "nsfw": "Explicit media", "gore": "Graphic violence",
                "drugs": "Drug content"}


def category_label(category: str) -> str:
    if category in automod.CATEGORIES:
        return automod.CATEGORIES[category][0]
    return EXTRA_LABELS.get(category, category)


def filter_actions(s) -> dict:
    return {cat: s[col] for cat, col in FILTER_COLUMNS.items()}


def filters_on(s) -> bool:
    return any(s[col] != "off" for col in FILTER_COLUMNS.values())


# Each filter has its own on/off command, so switching one off leaves the rest alone.
FILTER_COMMANDS = {
    "promo": "promo",
    "dmbait": "dmbait",
    "incest": "incest",
    "cuckold": "cuckold",
    "sexual": "sexual",
    "badwords": "badwords",
    "abuse": "gaali",
    "phone": "phone",
}


def message_text(msg) -> str:
    """Text the filters read: message, caption, file names and hidden link targets."""
    parts = [msg.text, msg.caption]
    for media in (msg.document, msg.video, msg.audio, msg.animation):
        parts.append(getattr(media, "file_name", None))
    entities = list(msg.entities or ()) + list(msg.caption_entities or ())
    parts += [e.url for e in entities if getattr(e, "url", None)]
    return "\n".join(p for p in parts if p)


def log_filter(chat_id, uid, name, category, rule, action, text="", source="") -> None:
    db.execute(
        "INSERT INTO filter_log(chat_id, user_id, name, category, rule, action, snippet, ts, source) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (chat_id, uid, name, category, rule, action, (text or "")[:160], time.time(), source),
    )


_chat_kinds: dict = {}  # username -> (kind, chat id, expires)


async def chat_kind(bot, username: str):
    """What a public @username is -> ('chat' | 'bot' | 'user', id). Cached for 6 hours."""
    hit = _chat_kinds.get(username)
    if hit and hit[2] > time.time():
        return hit[0], hit[1]
    try:
        chat = await bot.get_chat("@" + username)
        if chat.type == "private":
            kind = "bot" if username.endswith("bot") else "user"
        else:
            kind = "chat"
        result = (kind, chat.id)
    except TelegramError:  # private users can't be looked up; treat as a person
        result = ("user", 0)
    if len(_chat_kinds) > 5000:
        _chat_kinds.clear()
    _chat_kinds[username] = (*result, time.time() + 6 * 3600)
    return result


async def promo_signals(msg, context, text: str) -> list:
    """Promotion the text rules can't see: invite links and @mentions of other chats."""
    own = (msg.chat.username or "").lower()
    names = []
    for _, name in automod.invite_links(text, own):
        if name is None:
            return [automod.Hit("promo", automod.STRONG, "invite link")]
        names.append(name)
    me = (context.bot.username or "").lower()
    names += [m for m in automod.mentions(text) if m not in (own, me)]
    for name in list(dict.fromkeys(names))[:3]:
        kind, cid = await chat_kind(context.bot, name)
        if kind == "chat" and cid != msg.chat_id:
            return [automod.Hit("promo", automod.STRONG, "links another chat")]
    u = msg.from_user
    if u and automod.invite_links(u.full_name or ""):
        return [automod.Hit("promo", automod.STRONG, "invite link in name")]
    return []


async def punish(msg, context, uid: int, action: str, category: str, rule: str,
                 text: str = "", mute_for: int = AUTO_MUTE, extra_ids=(), why: str = "Matched",
                 by: str = "filter") -> bool:
    """Remove the message and apply the penalty. Returns False if nothing could be done."""
    bot, chat_id = context.bot, msg.chat_id
    removed = await delete(bot, chat_id, msg.message_id)
    if extra_ids:
        try:
            await bulk_delete(bot, chat_id, [i for i in extra_ids if i != msg.message_id])
        except TelegramError:
            pass
    if msg.sender_chat:  # a channel can't be warned or muted - removing the post is all we can do
        action = "delete"
    if not removed and action == "delete":
        return False
    label = category_label(category)
    outcome, markup = "Message removed.", None
    try:
        if action == "warn":
            count, limit, penalty = await apply_warn(bot, chat_id, uid, f"Auto: {label}")
            if penalty:
                outcome = f"Warning {count} of {limit} — user has been {WARN_ACTIONS[penalty]}."
                undo = {"ban": ("Lift ban", "unban"), "mute": ("Unmute", "unmute")}.get(penalty)
                markup = undo_button(*undo, uid) if undo else None
            else:
                outcome = f"Message removed · warning {count} of {limit}."
                markup = undo_button("Withdraw warning", "unwarn", uid)
        elif action == "mute":
            await do_mute(bot, chat_id, uid, mute_for)
            outcome = f"Message removed · muted for {fmt_duration(mute_for)}."
            markup = undo_button("Unmute", "unmute", uid)
        elif action == "ban":
            await do_ban(bot, chat_id, uid)
            outcome = "Message removed · banned."
            markup = undo_button("Lift ban", "unban", uid)
    except TelegramError as e:
        log.warning("auto-%s failed in %s: %s", action, chat_id, e)
        outcome += " <i>(Penalty not applied — check my admin rights.)</i>"
    name = msg.from_user.first_name if msg.from_user and not msg.sender_chat else msg.sender_chat.title
    log_filter(chat_id, uid, name, category, rule, action, text, by)
    log_action(msg, uid, action, category, rule, by, why)
    await notify(
        bot,
        chat_id,
        f"{ACTION_ICON[action]} <b>{html.escape(label)}</b> · {mention_of(msg)}\n"
        f"{outcome}\n<i>{why}: {html.escape(rule)}</i>",
        markup,
        ttl=long_ttl(chat_id) if markup else None,
    )
    return True


# Matches exact enough to act on without asking the AI: links to other chats, phone
# numbers and child-abuse ads. Every other filter match only flags the message for the AI.
SURE_RULES = {"invite link", "links another chat", "invite link in name",
              "child abuse material", "abuse material"}
# The AI allows swearing, so when it can't answer these word filters don't step in either.
NO_FALLBACK = {"badwords", "abuse"}


def ai_on(s) -> bool:
    return bool(s["ai"]) and ai_mod.enabled()


def sure_hits(hits: list) -> list:
    return [h for h in hits if h.rule in SURE_RULES
            or (h.category == "phone" and h.strength == automod.STRONG)]


def fallback_ok(hit) -> bool:
    """May a filter match act by itself when the AI couldn't give an answer?"""
    return hit.strength == automod.STRONG and hit.category not in NO_FALLBACK


def ai_text(msg) -> str:
    """Only what the person actually wrote - never file names (a GIF called "...mp4")."""
    return "\n".join(t for t in (msg.text, msg.caption) if t)


async def run_automod(msg, context, s, uid: int, reported: bool = False):
    """Run the filters. -> "done" when the bot acted, "ai" when the match was handed to
    the AI to decide (already decided for reported messages), None when nothing matched."""
    actions = filter_actions(s)
    if not any(a != "off" for a in actions.values()):
        return None
    text = message_text(msg)
    hits = automod.classify(text)
    if actions["promo"] != "off":
        hits += await promo_signals(msg, context, text)
    action, hit = automod.resolve(hits, actions)
    if not action:
        return None
    if ai_on(s):
        sure_action, sure_hit = automod.resolve(sure_hits(hits), actions)
        if sure_action:
            action, hit = sure_action, sure_hit
        else:
            # A word matched - the AI reads the message and decides what it means.
            if reported:
                acted = await ai_review(msg, context, s, uid, True, (action, hit))
                return "done" if acted else "ai"
            context.application.create_task(_ai_background(msg, context, s, uid, (action, hit)))
            return "ai"
    return "done" if await punish(msg, context, uid, action, hit.category, hit.rule, text) else None


async def ai_review(msg, context, s, uid: int, reported: bool = False, flagged=None) -> bool:
    """Let the AI judge a message. True when it acted.

    `flagged` is (action, hit) from a word filter that matched: such messages always go to
    the AI, and the filter only acts by itself if the AI gives no answer (down, busy or
    over its limit). Reported messages skip the "looks suspicious" pre-check. The chat's
    setting for the category the AI picks decides the punishment, capped at AI_MAX_ACTION
    (delete by default). The one exception: scam/promotion that Claude confirms with high
    confidence is banned (ai_mod.may_ban), so spam accounts can't come back.
    """
    if not ai_on(s):
        return False
    text = ai_text(msg)
    if not (reported or flagged or (text and ai_mod.worth_checking(text))):
        return False
    actions = filter_actions(s)
    if not any(a != "off" for a in actions.values()):
        return False
    verdict = None
    if text:
        u = msg.from_user
        replied = message_text(msg.reply_to_message) if msg.reply_to_message else ""
        verdict = await ai_mod.judge(text, u.full_name if u else "", replied)
    if verdict is None:
        if flagged and fallback_ok(flagged[1]):
            action, hit = flagged
            return await punish(msg, context, uid, action, hit.category, hit.rule, message_text(msg),
                                by="filter (AI gave no answer)")
        return False
    hit = verdict.hit(text)
    if not hit:
        return False
    action, hit = automod.resolve([hit], actions)
    if not action:
        return False
    action = "ban" if ai_mod.may_ban(verdict, hit.category) else _ai_cap(action)
    return await punish(msg, context, uid, action, hit.category, hit.rule, text, why="Reason",
                        by=AI_SOURCE.get(verdict.source, "AI"))


AI_SOURCE = {"local": "AI (local model)",
             "claude": "AI (confirmed by Claude)" if ai_mod.BACKEND == "both" else "AI (Claude)"}


def _ai_cap(action: str) -> str:
    """The AI may not punish harder than AI_MAX_ACTION (delete unless the owner changes it)."""
    cap = ai_mod.MAX_ACTION if ai_mod.MAX_ACTION in automod.ACTION_RANK else "delete"
    return action if automod.ACTION_RANK[action] <= automod.ACTION_RANK[cap] else cap


async def _ai_background(msg, context, s, uid: int, flagged=None) -> None:
    try:
        await ai_review(msg, context, s, uid, flagged=flagged)
    except Exception:
        log.exception("AI review failed")


_activity: dict = {}  # (chat, user) -> deque of (time, message id, kind, normalised text)


def flood_check(msg, uid: int):
    """-> (message ids, reason) when the sender is flooding, else None."""
    now = time.time()
    if len(_activity) > 20000:
        _activity.clear()
    dq = _activity.setdefault((msg.chat_id, uid), deque())
    kind = "sticker" if msg.sticker else "media" if is_media(msg) else "text"
    key = automod.normalize(msg.text or msg.caption or "")
    dq.append((now, msg.message_id, kind, key))
    while dq and now - dq[0][0] > 600:
        dq.popleft()
    if msg.sticker:
        recent = [mid for t, mid, k, _ in dq if k == "sticker" and now - t <= 20]
        if len(recent) >= 5:
            return recent, "sticker flood"
    burst = [mid for t, mid, *_ in dq if now - t <= 10]
    if len(burst) >= 8:
        return burst, "message burst"
    if len(key) >= 8:
        same = [mid for _, mid, _, k in dq if k == key]
        if len(same) >= 3:
            return same, "repeated message"
    return None


# ------------------------------------------------- explicit media & sticker packs
_pack_names: dict = {}  # set name -> adult-looking name?


async def pack_is_adult(bot, set_name: str) -> bool:
    if set_name not in _pack_names:
        try:
            title = (await bot.get_sticker_set(set_name)).title
        except TelegramError:
            title = ""
        if len(_pack_names) > 5000:
            _pack_names.clear()
        _pack_names[set_name] = automod.nsfw_pack_name(set_name, title)
    return _pack_names[set_name]


# bad_packs.source: 'auto' (learned by the bot), 'admin' (/blockpack) or 'allowed' - an
# admin vouched for the pack, so it is never blocked, learned or judged by its name again.
ALLOWED = "allowed"


def _pack_source(chat_id: int, set_name: str):
    row = db.execute(
        "SELECT source FROM bad_packs WHERE chat_id=? AND pack=?", (chat_id, set_name.lower())
    ).fetchone()
    return (row["source"] or "admin") if row else None


def pack_blocked(chat_id: int, set_name: str):
    """-> who blocked the pack ('auto' when the bot learned it, else 'admin'), or None."""
    source = _pack_source(chat_id, set_name)
    return None if source == ALLOWED else source


def pack_allowed(chat_id: int, set_name: str) -> bool:
    return _pack_source(chat_id, set_name) == ALLOWED


def allow_pack(chat_id: int, set_name: str) -> bool:
    """Mark a pack as safe for this chat. -> True if it was blocked before."""
    was = pack_blocked(chat_id, set_name) is not None
    db.execute(
        "INSERT OR REPLACE INTO bad_packs VALUES(?,?,?,?)",
        (chat_id, set_name.lower(), ALLOWED, time.time()),
    )
    _pack_names[set_name] = False
    return was


def pack_token(set_name: str) -> str:
    """Short id for a pack name, so it fits in a button (callback data is 64 bytes max)."""
    token = hashlib.sha1(set_name.lower().encode()).hexdigest()[:12]
    db.execute("INSERT OR IGNORE INTO pack_tokens VALUES(?,?)", (token, set_name.lower()))
    return token


async def media_verdict(msg, s, context, force: bool = False):
    """-> (kind, reason) when the media must go, else None. kind: nsfw | gore | drugs.

    `force` runs every check even when the chat has switched it off (used for /report).
    """
    checks = {k for k in MEDIA_KINDS if s[k] or force}
    sticker = msg.sticker
    if sticker and sticker.set_name and pack_allowed(msg.chat_id, sticker.set_name):
        checks.discard("nsfw")  # an admin allowed this pack: only gore/drug checks stay
    elif sticker and sticker.set_name:
        source = pack_blocked(msg.chat_id, sticker.set_name)
        if source:
            return "nsfw", LEARNED_PACK if source == "auto" else "blocked sticker pack"
        if "nsfw" in checks and await pack_is_adult(context.bot, sticker.set_name):
            return "nsfw", "adult sticker pack"
    if not checks:
        return None
    want = {"gore", "drugs"} & checks
    if "nsfw" in checks:
        want |= {"nudity", "explicit"}
    # Explicit photos/videos get a mosaic for the log channel (stickers show their pack link).
    preview = "nsfw" in checks and not sticker and bool(settings(msg.chat_id)["log_chat"])
    scores = await scan_media(msg, want, preview=preview)
    verdict = media_decision(scores, checks, drawn=bool(sticker))
    if not verdict:
        return None
    if len(_media_scores) > 500:
        _media_scores.clear()
    _media_scores[(msg.chat_id, msg.message_id)] = scores
    kind, reason, score = verdict
    if kind == "nsfw" and sticker and sticker.set_name:
        schedule_pack_audit(context.bot, msg.chat_id, sticker.set_name)
    return kind, reason


# ------------------------------------------------------------- pack audits
_pack_audits: dict = {}  # set name (lower) -> (time, blocked?, bad, checked)
_audits_running: set = set()
_audit_slot = asyncio.Semaphore(1)


def schedule_pack_audit(bot, chat_id: int, set_name: str) -> None:
    key = set_name.lower()
    done = _pack_audits.get(key)
    if key in _audits_running or pack_allowed(chat_id, set_name):
        return
    if done and time.time() - done[0] < PACK_AUDIT_TTL:
        if done[1]:
            _block_learned(chat_id, key)
        return
    _audits_running.add(key)
    asyncio.get_running_loop().create_task(_audit_pack(bot, chat_id, set_name))


def _block_learned(chat_id: int, key: str) -> None:
    db.execute("INSERT OR IGNORE INTO bad_packs VALUES(?,?,?,?)", (chat_id, key, "auto", time.time()))


def _sample(items: list, n: int) -> list:
    if len(items) <= n:
        return list(items)
    step = len(items) / n
    return [items[int(i * step)] for i in range(n)]


async def _audit_pack(bot, chat_id: int, set_name: str) -> None:
    """Scan a spread of the pack's stickers and block the pack only if many are explicit."""
    key = set_name.lower()
    try:
        async with _audit_slot:
            try:
                pack = await bot.get_sticker_set(set_name)
            except TelegramError as e:
                log.info("pack audit of %s: %s", set_name, e)
                return
            bad = checked = 0
            for st in _sample(list(pack.stickers), PACK_SAMPLE):
                scores = await scan_media(SimpleNamespace(photo=None, sticker=st), ("nudity", "explicit"))
                if not scores:
                    continue
                checked += 1
                if media_decision(scores, {"nsfw"}, drawn=True):
                    bad += 1
            blocked = checked > 0 and bad >= PACK_MIN_BAD and bad / checked >= PACK_BAD_SHARE
            if len(_pack_audits) > 2000:
                _pack_audits.clear()
            _pack_audits[key] = (time.time(), blocked, bad, checked)
            log.info("pack audit %s: %d of %d explicit -> %s", set_name, bad, checked,
                     "blocked" if blocked else "kept")
            if blocked and not pack_allowed(chat_id, set_name):
                _block_learned(chat_id, key)
                target = settings(chat_id)["log_chat"]
                if target:
                    name = html.escape(set_name)
                    _queue_log(chat_id, target,
                               f"🚫 <b>Sticker pack auto-blocked</b>\n"
                               f'📦 <a href="https://t.me/addstickers/{name}">{name}</a> · {html.escape(pack.title or '')}\n'
                               f"🔎 Checked {checked} stickers from the pack: {bad} explicit.\n"
                               "<i>Every sticker from it will now be removed (no strikes). Wrong? Tap below.</i>",
                               InlineKeyboardMarkup([[Btn("✅ Allow this sticker pack",
                                                          callback_data=f"lg:pack:{chat_id}:{pack_token(set_name)}")]]))
    except Exception:
        log.exception("pack audit of %s failed", set_name)
    finally:
        _audits_running.discard(key)


def confirmed_nudity(reason: str) -> bool:
    """Only NudeNet-confirmed nudity counts towards a ban; every other media hit is just deleted."""
    return reason.rsplit(" · ", 1)[-1] == "nudity"


_media_removals: dict = {}  # (chat, user) -> deque of removal times
_media_notices: dict = {}  # (chat, user) -> time of the last "media removed" notice


def media_spam(chat_id: int, uid: int, kind: str) -> int:
    """Count this removal; -> how many the user had in the spam window (0 when not counted)."""
    if not MEDIA_SPAM_LIMIT or kind not in MEDIA_SPAM_KINDS:
        return 0
    now = time.time()
    if len(_media_removals) > 20000:
        _media_removals.clear()
    dq = _media_removals.setdefault((chat_id, uid), deque())
    dq.append(now)
    while dq and now - dq[0] > MEDIA_SPAM_WINDOW:
        dq.popleft()
    return len(dq)


def notice_due(chat_id: int, uid: int) -> bool:
    """One "media removed" notice a minute per user, so a spammer can't flood the chat with them."""
    now = time.time()
    if len(_media_notices) > 20000:
        _media_notices.clear()
    if now - _media_notices.get((chat_id, uid), 0) < 60:
        return False
    _media_notices[(chat_id, uid)] = now
    return True


async def explicit_strike(msg, context, s, uid: int, verdict, admin: bool = False) -> None:
    """Remove harmful media. Only media NudeNet confirms as nudity gives a strike, and
    reaching the chat's strike limit (3 by default) within 24h means a ban. Posting
    MEDIA_SPAM_LIMIT explicit or gory items within 10 minutes is spam and also means a ban."""
    bot, chat_id = context.bot, msg.chat_id
    kind, reason = verdict
    notice = MEDIA_NOTICE.format(mention_of(msg), MEDIA_KINDS[kind])
    limit = s["nsfw_strikes"]
    if not (msg.sender_chat or admin):
        recent = media_spam(chat_id, uid, kind)
        if recent >= MEDIA_SPAM_LIMIT:
            _media_removals.pop((chat_id, uid), None)
            db.execute("DELETE FROM strikes WHERE chat_id=? AND user_id=?", (chat_id, uid))
            await punish(msg, context, uid, "ban", kind,
                         f"{reason} · {recent} removed posts in {MEDIA_SPAM_WINDOW // 60} min",
                         by=media_source(reason))
            return
    if msg.sender_chat or not limit or admin or not confirmed_nudity(reason):
        if await delete(bot, chat_id, msg.message_id) and notice_due(chat_id, uid):
            await notify(bot, chat_id, notice)
        log_filter(chat_id, uid, "", kind, reason, "delete", source=media_source(reason))
        log_action(msg, uid, "delete", kind, reason, media_source(reason))
        return
    now = time.time()
    db.execute("INSERT INTO strikes VALUES(?,?,?)", (chat_id, uid, now))
    count = db.execute(
        "SELECT COUNT(*) FROM strikes WHERE chat_id=? AND user_id=? AND ts>?",
        (chat_id, uid, now - STRIKE_WINDOW),
    ).fetchone()[0]
    if count >= limit:
        db.execute("DELETE FROM strikes WHERE chat_id=? AND user_id=?", (chat_id, uid))
        await punish(msg, context, uid, "ban", kind, f"{reason} · strike {count} of {limit}",
                     by=media_source(reason))
        return
    if await delete(bot, chat_id, msg.message_id):
        await notify(
            bot,
            chat_id,
            notice + f"\n<i>Strike {count} of {limit} — reaching {limit} within 24h means a ban.</i>",
        )
    log_filter(chat_id, uid, msg.from_user.first_name, kind, reason, "delete", source=media_source(reason))
    log_action(msg, uid, "delete", kind, f"{reason} · strike {count} of {limit}", media_source(reason))


def media_source(reason: str) -> str:
    return "sticker pack list" if "pack" in reason else "media scan"


# ------------------------------------------------------------------ log channel
# A chat can name a channel (/logchannel) that gets a record of every automatic action -
# who, what, why, which part of the bot decided, and the message itself - so admins can
# spot mistakes, plus a daily report.
LOG_TZ = timezone(timedelta(hours=5, minutes=30))  # India time for timestamps and the report
DAILY_REPORT_AT = dtime(23, 55, tzinfo=LOG_TZ)
_log_task = None
_log_queue = None  # asyncio.Queue of posts, sent one by one to stay under Telegram's limits
_log_dropped: dict = {}  # chat -> posts skipped because too many piled up at once
_media_scores: dict = {}  # (chat, message) -> media scan scores, kept for the log post
SCORE_LABELS = (("nudity", "NudeNet"), ("explicit", "porn classifier"), ("porn", "CLIP porn"),
                ("gore", "gore"), ("drugs", "drugs"))
PROOF_KINDS = {"drugs", "gore"}  # media re-posted (behind a spoiler) so admins can check it
PREVIEW_NOTE = "Pixelated preview · the original is never copied here"


def media_desc(msg) -> str:
    if msg.sticker:
        st = msg.sticker
        desc = f"sticker {st.emoji or ''}".strip()
        if st.set_name:
            desc += f' from <a href="https://t.me/addstickers/{st.set_name}">{html.escape(st.set_name)}</a>'
        return desc
    for attr, name in (("photo", "photo"), ("video", "video"), ("animation", "GIF"),
                       ("video_note", "video message"), ("voice", "voice message"),
                       ("audio", "audio"), ("document", "file")):
        if getattr(msg, attr, None):
            return name
    return ""


def _proof_media(msg):
    """(send method, file id, can blur) for media worth re-posting in the log, else None."""
    if msg.photo:
        return "send_photo", msg.photo[-1].file_id, True
    if msg.animation:
        return "send_animation", msg.animation.file_id, True
    if msg.video:
        return "send_video", msg.video.file_id, True
    if msg.sticker:
        return "send_sticker", msg.sticker.file_id, False
    return None


def log_action(msg, uid: int, action: str, category: str, rule: str, by: str, why: str = "Matched") -> None:
    """Queue a record of an automatic action for the chat's log channel (if it has one)."""
    target = settings(msg.chat_id)["log_chat"]
    scores = _media_scores.pop((msg.chat_id, msg.message_id), None)
    if not target:
        return
    u = msg.from_user
    who = mention_of(msg) + f" · <code>{uid}</code>"
    if u and u.username and not msg.sender_chat:
        who += f" · @{html.escape(u.username)}"
    when = datetime.now(LOG_TZ).strftime("%d %b %H:%M")
    lines = [
        f"{ACTION_ICON[action]} <b>{action.capitalize()}</b> · {html.escape(category_label(category))}",
        f"👤 {who}",
        f"🏠 {html.escape(msg.chat.title or str(msg.chat_id))} · {when}",
        f"🔎 Decided by: <b>{html.escape(by)}</b>",
        f"📌 {html.escape(why)}: {html.escape(rule)}",
    ]
    media = media_desc(msg)
    if media:
        lines.append(f"🖼 Media: {media}")
    if scores:
        shown = " · ".join(f"{label} {scores[k]:.2f}" for k, label in SCORE_LABELS if scores.get(k))
        if shown:
            lines.append(f"📊 Scores: {html.escape(shown)}")
    text = message_text(msg)
    if text:
        lines.append(f"💬 Message:\n<blockquote>{html.escape(text[:1200])}</blockquote>")
    r = msg.reply_to_message
    if r and message_text(r):
        lines.append(f"↩️ Replying to:\n<blockquote>{html.escape(message_text(r)[:300])}</blockquote>")
    buttons = []
    if action == "ban":
        buttons.append(Btn("Lift ban", callback_data=f"lg:unban:{msg.chat_id}:{uid}"))
    elif action == "mute":
        buttons.append(Btn("Unmute", callback_data=f"lg:unmute:{msg.chat_id}:{uid}"))
    st = msg.sticker
    if st and st.set_name and category == "nsfw":
        buttons.append(Btn("✅ Allow this sticker pack",
                           callback_data=f"lg:pack:{msg.chat_id}:{pack_token(st.set_name)}"))
    markup = InlineKeyboardMarkup([buttons]) if buttons else None
    # Explicit media is never copied: it could be illegal (minors). A coarse mosaic is
    # enough to spot a false alarm without passing the picture on.
    proof = _proof_media(msg) if category in PROOF_KINDS else None
    if category == "nsfw" and scores and scores.get("preview"):
        proof = ("send_photo", scores["preview"], True)
    _queue_log(msg.chat_id, target, "\n".join(lines), markup, proof)


def _queue_log(chat_id: int, target: int, text: str, markup=None, proof=None) -> None:
    global _log_queue
    if _log_queue is None:
        _log_queue = asyncio.Queue(maxsize=60)
    try:
        _log_queue.put_nowait((chat_id, target, text, markup, proof))
    except asyncio.QueueFull:  # a raid: keep the bot fast, the daily report still counts it
        _log_dropped[chat_id] = _log_dropped.get(chat_id, 0) + 1


def _seconds(value) -> float:
    return value.total_seconds() if hasattr(value, "total_seconds") else float(value)


async def log_worker(bot) -> None:
    """Posts queued log records one at a time (channels accept ~20 posts a minute)."""
    global _log_queue
    if _log_queue is None:
        _log_queue = asyncio.Queue(maxsize=60)
    while True:
        chat_id, target, text, markup, proof = await _log_queue.get()
        dropped = _log_dropped.pop(chat_id, 0)
        if dropped:
            text += f"\n\n<i>{dropped} more actions came too fast to post here — they're in the daily report.</i>"
        for _ in range(3):
            try:
                sent = await bot.send_message(target, text, parse_mode=ParseMode.HTML,
                                              disable_web_page_preview=True, reply_markup=markup)
                if proof:
                    method, file_id, blur = proof
                    extra = {"has_spoiler": True} if blur else {}
                    if isinstance(file_id, bytes):
                        extra["caption"] = PREVIEW_NOTE
                    await getattr(bot, method)(target, file_id, reply_to_message_id=sent.message_id, **extra)
                break
            except RetryAfter as e:
                await asyncio.sleep(_seconds(e.retry_after) + 1)
            except TelegramError as e:
                log.warning("log channel post for %s failed: %s", chat_id, e)
                break
            except Exception:
                log.exception("log channel post failed")
                break
        await asyncio.sleep(2.5)


def summary_text(chat_id: int, title: str, hours: int = 24) -> str:
    since = time.time() - hours * 3600
    rows = db.execute("SELECT * FROM filter_log WHERE chat_id=? AND ts>?", (chat_id, since)).fetchall()
    head = f"📊 <b>Report · {html.escape(title)}</b> · last {hours}h"
    if not rows:
        return head + "\n\nNo automatic actions."

    def tally(key):
        out = {}
        for r in rows:
            out[key(r)] = out.get(key(r), 0) + 1
        return sorted(out.items(), key=lambda kv: -kv[1])

    by_action = dict(tally(lambda r: r["action"]))
    lines = [head, f"\nTotal: <b>{len(rows)}</b> · " + " · ".join(
        f"{ACTION_ICON[a]} {a.capitalize()}s {by_action[a]}"
        for a in ("ban", "mute", "warn", "delete") if by_action.get(a))]
    lines.append("\n<b>Why</b>")
    lines += [f"  • {html.escape(category_label(c))}: {n}" for c, n in tally(lambda r: r["category"])]
    lines.append("\n<b>Decided by</b>")
    lines += [f"  • {html.escape(src or 'filter')}: {n}" for src, n in tally(lambda r: r["source"] or "")]
    bans = [r for r in rows if r["action"] == "ban"]
    if bans:
        lines.append("\n<b>Bans</b>")
        for r in bans[-15:]:
            lines.append(f"  • {link(r['user_id'], r['name'] or str(r['user_id']))} <code>{r['user_id']}</code> — "
                         f"{html.escape(category_label(r['category']))}: {html.escape((r['rule'] or '')[:80])}")
    top = [(u, n) for u, n in tally(lambda r: r["user_id"]) if n > 1][:5]
    if top:
        names = {r["user_id"]: r["name"] for r in rows if r["name"]}
        lines.append("\n<b>Most actions against</b>")
        lines += [f"  • {link(u, names.get(u) or str(u))} <code>{u}</code> ×{n}" for u, n in top]
    return "\n".join(lines)


async def daily_report(context: ContextTypes.DEFAULT_TYPE) -> None:
    for row in db.execute("SELECT chat_id, log_chat FROM chats WHERE log_chat != 0").fetchall():
        try:
            title = (await context.bot.get_chat(row["chat_id"])).title or str(row["chat_id"])
        except TelegramError:
            title = str(row["chat_id"])
        _queue_log(row["chat_id"], row["log_chat"], summary_text(row["chat_id"], title))


# --------------------------------------------------------- message handlers
async def track(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Remember usernames (for @username lookups), recent message IDs (for /purgeuser) and bans."""
    u = update.effective_user
    if u and u.username:
        db.execute(
            "INSERT OR REPLACE INTO users VALUES(?,?,?)", (u.username.lower(), u.id, u.first_name)
        )
    change = update.chat_member
    if change:  # somebody was banned or unbanned, by me, an admin or another bot
        who = change.new_chat_member.user
        if change.new_chat_member.status == ChatMemberStatus.BANNED:
            remember_ban(change.chat.id, who.id, who.first_name)
        elif change.old_chat_member.status == ChatMemberStatus.BANNED:
            forget_ban(change.chat.id, who.id)
    m = update.message
    if m and m.chat.type in ("group", "supergroup") and (m.sender_chat or m.from_user):
        uid = m.sender_chat.id if m.sender_chat else m.from_user.id
        db.execute(
            "INSERT OR REPLACE INTO msglog VALUES(?,?,?,?)", (m.chat_id, m.message_id, uid, time.time())
        )


_seen_edits: dict = {}


async def on_edit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.edited_message
    # Telegram also sends "edited" updates for reactions etc. - only real edits carry a new edit_date.
    if not msg or not msg.edit_date or msg.is_automatic_forward:
        return
    if msg.from_user and msg.from_user.is_bot and not msg.sender_chat:
        return
    key = (msg.chat_id, msg.message_id)
    if _seen_edits.get(key) == msg.edit_date:
        return
    if len(_seen_edits) > 5000:
        _seen_edits.clear()
    _seen_edits[key] = msg.edit_date

    s = settings(msg.chat_id)
    uid, admin = await sender_info(msg, context)
    trusted = is_authed(msg.chat_id, uid, "edit")
    # Scam text edited into an old message is punished like a new message would be.
    if not admin and not trusted and await run_automod(msg, context, s, uid):
        return
    if s["edit_on"] and not trusted and not (admin and s["edit_scope"] == "user"):
        mention = mention_of(msg)
        if s["edit_delay"] > 0:
            schedule(msg.chat_id, msg.message_id, s["edit_delay"], "edit", mention)
        elif await delete(context.bot, msg.chat_id, msg.message_id):
            await notify(context.bot, msg.chat_id, EDIT_NOTICE.format(mention))
        return
    # The edit is allowed to stay - make sure it didn't sneak in restricted content.
    if not admin and not trusted:
        await enforce_content(msg, s, context, blocked_terms(msg.chat_id))


def is_media(msg) -> bool:
    return bool(
        msg.photo or msg.video or msg.animation or msg.sticker or msg.document
        or msg.audio or msg.voice or msg.video_note
    )


async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or msg.is_automatic_forward:
        return
    s = settings(msg.chat_id)
    bot, chat_id = context.bot, msg.chat_id
    media = is_media(msg)
    terms = blocked_terms(chat_id)
    locks_on = any(s[column] for column, *_ in LOCKS.values())
    if not (locks_on or terms or filters_on(s) or s["antiflood"] or media):
        return

    if s["lock_channels"] and msg.sender_chat and msg.sender_chat.id != chat_id:
        if await delete(bot, chat_id, msg.message_id):
            await notify(bot, chat_id, LOCK_NOTICE.format(mention_of(msg), LOCKS["channels"][2]))
        return

    if msg.from_user and msg.from_user.is_bot and not msg.sender_chat:
        return
    uid, admin = await sender_info(msg, context)
    # Filters, flood control, locks and the blocklist apply to regular members only.
    if not admin and not is_authed(chat_id, uid, "edit"):
        filtered = await run_automod(msg, context, s, uid)
        if filtered == "done":
            return
        if s["antiflood"] and not msg.sender_chat:
            flood = flood_check(msg, uid)
            if flood:
                ids, reason = flood
                _activity.pop((chat_id, uid), None)
                await punish(msg, context, uid, "mute", "flood", reason,
                             mute_for=FLOOD_MUTE, extra_ids=ids, by="flood control")
                return
        if await enforce_content(msg, s, context, terms):
            return
        # The AI takes a second or two, so it runs alongside the rest of the bot.
        if filtered is None and ai_on(s):
            context.application.create_task(_ai_background(msg, context, s, uid))

    if not media or is_authed(chat_id, uid, "media"):
        return
    if not (admin and s["nsfw_scope"] == "user"):
        verdict = await media_verdict(msg, s, context)
        if verdict:
            await explicit_strike(msg, context, s, uid, verdict, admin)
            return
    if s["media_delay"] and not (admin and s["media_scope"] == "user"):
        schedule(chat_id, msg.message_id, s["media_delay"], "media")


def render_welcome(s, user, chat_title: str) -> str:
    text = html.escape(s["welcome_text"] or DEFAULT_WELCOME)
    return text.replace("{name}", link(user.id, user.first_name, user.username)).replace(
        "{group}", html.escape(chat_title or "the group")
    )


def rules_button(context, chat_id: int):
    url = f"https://t.me/{context.bot.username}?start=rules_{chat_id}"
    return InlineKeyboardMarkup([[Btn("📜 Group rules", url=url)]])


async def on_join(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    s = settings(msg.chat_id)
    for user in msg.new_chat_members:
        if user.id == context.bot.id:
            await notify(
                context.bot,
                msg.chat_id,
                "<b>Thanks for the invite.</b>\n"
                "To get started, promote me to admin with <i>Delete messages</i>, "
                "<i>Ban users</i> and <i>Pin messages</i>, then run /settings.",
                ttl=0,
            )
        elif s["welcome_on"] and not user.is_bot:
            markup = rules_button(context, msg.chat_id) if s["rules"] else None
            await notify(context.bot, msg.chat_id, render_welcome(s, user, msg.chat.title), markup)
    if s["clean_service"]:
        await delete(context.bot, msg.chat_id, msg.message_id)


async def on_leave(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if settings(msg.chat_id)["clean_service"]:
        await delete(context.bot, msg.chat_id, msg.message_id)


_last_prune = 0.0


async def sweep(context: ContextTypes.DEFAULT_TYPE):
    """Runs every few seconds: delete everything whose timer has expired."""
    global _last_prune
    now = time.time()
    rows = db.execute("SELECT * FROM pending WHERE due<=?", (now,)).fetchall()
    for r in rows:
        db.execute(
            "DELETE FROM pending WHERE chat_id=? AND message_id=?", (r["chat_id"], r["message_id"])
        )
        ok = await delete(context.bot, r["chat_id"], r["message_id"])
        if ok and r["kind"] == "edit":
            await notify(context.bot, r["chat_id"], EDIT_NOTICE.format(r["mention"]))
    if now - _last_prune > 3600:
        _last_prune = now
        db.execute("DELETE FROM msglog WHERE ts<?", (now - LOG_RETENTION,))
        db.execute("DELETE FROM strikes WHERE ts<?", (now - STRIKE_WINDOW,))
        db.execute("DELETE FROM filter_log WHERE ts<?", (now - 7 * 86400,))


# --------------------------------------------------------- command plumbing
def group_only(func):
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if update.effective_chat.type == "private":
            await reply(update.effective_message, "This command is meant for group chats.")
            return
        await func(update, context)

    return wrapper


def admin_only(func):
    @group_only
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        msg = update.effective_message
        _, admin = await sender_info(msg, context)
        if not admin and msg.from_user and not msg.sender_chat:
            admin = await is_admin(context, msg.chat_id, msg.from_user.id, fresh=True)
        if not admin:
            await reply(update.effective_message, "This command is reserved for chat admins.")
            return
        await func(update, context)

    return wrapper


def resolve_target(msg, args):
    """-> (user_id, name, remaining_args) from a reply, a numeric id or an @username."""
    args = list(args or ())
    r = msg.reply_to_message
    if r and not r.forum_topic_created:
        if r.sender_chat:
            return r.sender_chat.id, r.sender_chat.title, args
        return r.from_user.id, r.from_user.first_name, args
    if args:
        arg = args[0]
        if arg.lstrip("-").isdigit():
            return int(arg), arg, args[1:]
        row = db.execute(
            "SELECT * FROM users WHERE username=?", (arg.lstrip("@").lower(),)
        ).fetchone()
        if row:
            return row["user_id"], row["name"], args[1:]
    return None, None, args


NO_TARGET = (
    "<b>Who should this apply to?</b>\n"
    "Reply to one of their messages, or add their user ID or @username after the command.\n"
    "<i>Usernames resolve only for people I've already seen in a chat.</i>"
)


def take_duration(args):
    """Pull an optional leading duration off the args -> (seconds, rest)."""
    for n in (2, 1):
        if len(args) >= n:
            sec = parse_duration(" ".join(args[:n]))
            if sec:
                return min(sec, 366 * 86400), args[n:]
    return 0, args


async def fail(msg, error: TelegramError):
    await reply(
        msg,
        "<b>That didn't go through.</b>\n"
        f"Telegram said: <code>{html.escape(str(error))}</code>\n"
        "Usually this means I'm missing an admin permission for this action.",
    )


# ------------------------------------------------------- protection commands
def _delay_command(key: str, name: str, on_text: str, off_text: str):
    @admin_only
    async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
        msg = update.effective_message
        sec = parse_duration(" ".join(context.args)) if context.args else None
        if sec is None or sec > MAX_DELAY:
            await reply(
                msg,
                f"<b>How to use /{name}</b>\n"
                f"<code>/{name} 2m</code> — set a delay\n"
                f"<code>/{name} off</code> — remove the delay\n\n"
                "Time can be written as <code>30s</code>, <code>10m</code>, <code>1h 30m</code> "
                "and so on, up to 48 hours.",
            )
            return
        set_setting(msg.chat_id, key, sec)
        await reply(msg, on_text.format(fmt_duration(sec)) if sec else off_text)

    return handler


cmd_editdelay = _delay_command(
    "edit_delay",
    "editdelay",
    "<b>Edit delay updated.</b>\nEdited messages will now be removed <b>{}</b> after the edit.",
    "<b>Edit delay cleared.</b>\nEdited messages will now be removed immediately.",
)
cmd_mediadelay = _delay_command(
    "media_delay",
    "mediadelay",
    "<b>Media timer updated.</b>\nMedia will now disappear <b>{}</b> after it's posted.",
    "<b>Media timer switched off.</b>\nMedia will stay in the chat.",
)


def _auth_command(kind: str, grant: bool, text: str):
    @admin_only
    async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
        msg = update.effective_message
        uid, name, _ = resolve_target(msg, context.args)
        if uid is None:
            await reply(msg, NO_TARGET)
            return
        if grant:
            db.execute("INSERT OR REPLACE INTO auth VALUES(?,?,?,?)", (msg.chat_id, uid, kind, name))
        else:
            db.execute(
                "DELETE FROM auth WHERE chat_id=? AND user_id=? AND kind=?", (msg.chat_id, uid, kind)
            )
        await reply(msg, text.format(link(uid, name or str(uid))))

    return handler


@admin_only
async def cmd_allowlist(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    lines = ["<b>Exemptions in this chat</b>"]
    for kind, title in (("edit", "Can edit messages"), ("media", "Media is never removed")):
        rows = db.execute(
            "SELECT * FROM auth WHERE chat_id=? AND kind=?", (msg.chat_id, kind)
        ).fetchall()
        lines.append(f"\n<b>{title}</b>")
        lines += [
            f"  • {link(r['user_id'], r['name'])} · <code>{r['user_id']}</code>" for r in rows
        ] or ["  <i>nobody yet</i>"]
    await reply(msg, "\n".join(lines))


@admin_only
async def cmd_nsfw(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    arg = context.args[0].lower() if context.args else ""
    if arg not in ("on", "off"):
        state = "active" if settings(msg.chat_id)["nsfw"] else "inactive"
        await reply(
            msg,
            f"<b>Explicit-media filter is {state}.</b>\n"
            "Switch it with <code>/nsfw on</code> or <code>/nsfw off</code>.",
        )
        return
    set_setting(msg.chat_id, "nsfw", int(arg == "on"))
    await reply(
        msg,
        "<b>Explicit-media filter enabled.</b>\n"
        "I'll scan stickers, photos, videos and GIFs and remove anything explicit."
        if arg == "on"
        else "<b>Explicit-media filter disabled.</b>",
    )


def _media_toggle(key: str, name: str, title: str, what: str):
    @admin_only
    async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
        msg = update.effective_message
        arg = context.args[0].lower() if context.args else ""
        if arg in ("on", "off"):
            set_setting(msg.chat_id, key, int(arg == "on"))
            note = f"I'll remove {what}." if arg == "on" else "Other filters are unchanged."
            return await reply(msg, f"<b>{title} switched {arg}.</b>\n{note}")
        state = _state(settings(msg.chat_id)[key])
        await reply(
            msg,
            f"<b>{title} is {state}.</b>\nSwitch it with <code>/{name} on</code> or "
            f"<code>/{name} off</code>.",
        )

    return handler


cmd_gore = _media_toggle(
    "gore", "gore", "Gore filter", "photos, videos, GIFs and stickers showing graphic violence"
)
cmd_drugs = _media_toggle(
    "drugs", "drugs", "Drug filter", "photos, videos, GIFs and stickers showing illegal drugs"
)


def _bar(value: float, need: float) -> str:
    flag = " ⛔" if value >= need else ""
    return f"<code>{value * 100:5.1f}%</code>{flag}"


@admin_only
async def cmd_scan(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Show how the media filters score the replied media (nothing is removed)."""
    msg = update.effective_message
    target = msg.reply_to_message
    if not target or not is_media(target):
        return await reply(msg, "Reply to a photo, video, GIF or sticker with <code>/scan</code>.")
    note = await reply(msg, "🔎 Scanning…")
    scores = await scan_media(target)
    models = vision.available()
    s = settings(msg.chat_id)
    verdict = media_decision(
        scores, {k for k in MEDIA_KINDS if s[k]}, drawn=bool(target.sticker)) if scores else None
    lines = [f"<b>Media scan</b> · {scores.get('frames', 0)} frame(s)"]
    if models["nudity"]:
        lines.append(f"Nudity (NudeNet): {_bar(scores.get('nudity', 0), 0.01)}")
    if models["explicit"]:
        lines.append(f"Explicit (classifier): {_bar(scores.get('explicit', 0), MEDIA_MIN['explicit'])}")
    if models["clip"] and target.sticker:
        lines.append(f"Explicit (CLIP, stickers): {_bar(scores.get('porn', 0), STICKER_CLIP)}")
    if models["clip"]:
        lines += [
            f"Gore: {_bar(scores.get('gore', 0), MEDIA_MIN['gore'])}",
            f"Drugs: {_bar(scores.get('drugs', 0), MEDIA_MIN['drugs'])}",
        ]
    if not (models["explicit"] and models["clip"]):
        lines.append("<i>Some models aren't installed — rebuild with ./update.sh.</i>")
    if target.sticker and target.sticker.set_name:
        name = target.sticker.set_name
        source = _pack_source(msg.chat_id, name)
        if source == ALLOWED:
            state = "allowed by an admin"
        elif source:
            state = "auto-blocked (/unblockpack to allow)" if source == "auto" else "blocked"
        else:
            state = "adult name" if await pack_is_adult(context.bot, name) else "ok"
        lines.append(f"Sticker pack <code>{html.escape(name)}</code>: {state}")
    outcome = f"would be removed ({MEDIA_KINDS[verdict[0]]})" if verdict else "would stay"
    lines.append(f"\nResult with this chat's settings: <b>{outcome}</b>")
    lines.append("<i>⛔ marks a score over the limit.</i>")
    try:
        await note.edit_text("\n".join(lines), parse_mode=ParseMode.HTML)
    except TelegramError:
        await reply(msg, "\n".join(lines))


@admin_only
async def cmd_block(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    raw = (msg.text or "").split(None, 1)
    terms = [t.strip().casefold() for t in raw[1].split(",")] if len(raw) > 1 else []
    terms = [t[:80] for t in terms if len(t) >= 2]
    if not terms:
        return await reply(
            msg,
            "<b>How to use /block</b>\n"
            "<code>/block movie name, leaked, camrip</code>\n\n"
            "Separate several words or phrases with commas. I match them in messages, "
            "captions, file names and the names of channels a message was forwarded from.",
        )
    for term in terms:
        db.execute("INSERT OR IGNORE INTO blocklist VALUES(?,?)", (msg.chat_id, term))
    listed = ", ".join(f"<code>{html.escape(t)}</code>" for t in terms)
    await reply(msg, f"<b>Blocklist updated.</b>\nAdded: {listed}")


@admin_only
async def cmd_unblock(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    raw = (msg.text or "").split(None, 1)
    terms = [t.strip().casefold() for t in raw[1].split(",") if t.strip()] if len(raw) > 1 else []
    if not terms:
        return await reply(msg, "Tell me what to remove, e.g. <code>/unblock camrip</code>.")
    removed = 0
    for term in terms:
        removed += db.execute(
            "DELETE FROM blocklist WHERE chat_id=? AND term=?", (msg.chat_id, term)
        ).rowcount
    await reply(
        msg,
        f"<b>Blocklist updated.</b>\nRemoved {removed} entr{'y' if removed == 1 else 'ies'}."
        if removed
        else "None of those were on the blocklist.",
    )


@admin_only
async def cmd_blocklist(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    terms = sorted(blocked_terms(msg.chat_id))
    if not terms:
        return await reply(msg, "The blocklist is empty. Add entries with <code>/block</code>.")
    body = "\n".join(f"  • <code>{html.escape(t)}</code>" for t in terms)
    await reply(msg, f"<b>Blocklist · {len(terms)} entries</b>\n{body}")


def _lock_command(value: int):
    @admin_only
    async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
        msg = update.effective_message
        names = [a.lower() for a in context.args]
        if names == ["all"]:
            names = list(LOCKS)
        if not names or any(n not in LOCKS for n in names):
            options = ", ".join(f"<code>{n}</code>" for n in LOCKS)
            verb = "lock" if value else "unlock"
            return await reply(
                msg,
                f"<b>How to use /{verb}</b>\n"
                f"<code>/{verb} files videos</code> or <code>/{verb} all</code>\n\n"
                f"Available types: {options}",
            )
        for n in names:
            set_setting(msg.chat_id, LOCKS[n][0], value)
        listed = ", ".join(names)
        await reply(msg, f"<b>{'Locked' if value else 'Unlocked'}:</b> {listed}")

    return handler


@admin_only
async def cmd_locks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    s = settings(msg.chat_id)
    lines = [f"  {'🔒' if s[col] else '🔓'} {name}" for name, (col, *_) in LOCKS.items()]
    await reply(
        msg,
        "<b>Content locks</b>\n" + "\n".join(lines) + "\n\nChange with <code>/lock</code> "
        "and <code>/unlock</code>, or from /settings.",
    )


# ------------------------------------------------------- moderation commands
async def _mod_target(update, context):
    """Resolve and validate a moderation target -> (uid, name, rest) or None."""
    msg = update.effective_message
    uid, name, rest = resolve_target(msg, context.args)
    if uid is None:
        await reply(msg, NO_TARGET)
        return None
    if uid == context.bot.id:
        await reply(msg, "I'd rather not do that to myself.")
        return None
    if uid < 0 or await is_admin(context, msg.chat_id, uid):
        await reply(msg, "That account is an admin or a channel, so I'll leave it alone.")
        return None
    return uid, name, rest


async def do_mute(bot, chat_id, uid, seconds=0):
    until = int(time.time()) + seconds if seconds else None
    await bot.restrict_chat_member(chat_id, uid, ChatPermissions.no_permissions(), until_date=until)


async def do_unmute(bot, chat_id, uid):
    chat = await bot.get_chat(chat_id)
    perms = chat.permissions or ChatPermissions.all_permissions()
    await bot.restrict_chat_member(chat_id, uid, perms)


def remember_ban(chat_id: int, uid: int, name: str = None) -> None:
    """Bots can't ask Telegram who is banned, so /unbanall needs a list of its own."""
    db.execute(
        "INSERT INTO bans VALUES(?,?,?,?) ON CONFLICT(chat_id, user_id) "
        "DO UPDATE SET name=COALESCE(excluded.name, name), ts=excluded.ts",
        (chat_id, uid, name, time.time()),
    )


def forget_ban(chat_id: int, uid: int) -> None:
    db.execute("DELETE FROM bans WHERE chat_id=? AND user_id=?", (chat_id, uid))


async def do_ban(bot, chat_id, uid, until=None):
    await bot.ban_chat_member(chat_id, uid, until_date=until)
    remember_ban(chat_id, uid)


async def do_unban(bot, chat_id, uid):
    await bot.unban_chat_member(chat_id, uid, only_if_banned=True)
    forget_ban(chat_id, uid)


async def do_kick(bot, chat_id, uid):
    await do_ban(bot, chat_id, uid)
    await do_unban(bot, chat_id, uid)


def undo_button(label: str, action: str, uid: int):
    return InlineKeyboardMarkup([[Btn(label, callback_data=f"m:{action}:{uid}")]])


def _card(title: str, uid: int, name: str, rest, extra: str = "") -> str:
    """Uniform moderation notice."""
    lines = [f"<b>{title}</b>", f"User: {link(uid, name)} · <code>{uid}</code>"]
    if extra:
        lines.append(extra)
    if rest:
        lines.append(f"Reason: {html.escape(' '.join(rest))}")
    return "\n".join(lines)


async def _ban(update, context):
    msg = update.effective_message
    target = await _mod_target(update, context)
    if not target:
        return False
    uid, name, rest = target
    seconds, rest = take_duration(rest)
    try:
        until = int(time.time()) + seconds if seconds else None
        await do_ban(context.bot, msg.chat_id, uid, until)
    except TelegramError as e:
        await fail(msg, e)
        return False
    extra = f"Duration: {fmt_duration(seconds)}" if seconds else "Duration: permanent"
    await reply(msg, _card("🚫 Banned", uid, name, rest, extra), undo_button("Lift ban", "unban", uid))
    return True


async def _kick(update, context):
    msg = update.effective_message
    target = await _mod_target(update, context)
    if not target:
        return False
    uid, name, rest = target
    try:
        await do_kick(context.bot, msg.chat_id, uid)
    except TelegramError as e:
        await fail(msg, e)
        return False
    await reply(msg, _card("👢 Removed from the chat", uid, name, rest, "They can rejoin later."))
    return True


async def _mute(update, context):
    msg = update.effective_message
    target = await _mod_target(update, context)
    if not target:
        return False
    uid, name, rest = target
    seconds, rest = take_duration(rest)
    try:
        await do_mute(context.bot, msg.chat_id, uid, seconds)
    except TelegramError as e:
        await fail(msg, e)
        return False
    extra = f"Duration: {fmt_duration(seconds)}" if seconds else "Duration: until unmuted"
    await reply(msg, _card("🔇 Muted", uid, name, rest, extra), undo_button("Unmute", "unmute", uid))
    return True


WARN_ACTIONS = {"mute": "muted", "kick": "removed", "ban": "banned"}


async def apply_warn(bot, chat_id: int, uid: int, reason: str):
    """Record a warning -> (count, limit, penalty applied or None)."""
    s = settings(chat_id)
    db.execute("INSERT INTO warns VALUES(?,?,?,?)", (chat_id, uid, reason, time.time()))
    count = warn_count(chat_id, uid)
    if count < s["warn_limit"]:
        return count, s["warn_limit"], None
    action = s["warn_action"]
    if action == "ban":
        await do_ban(bot, chat_id, uid)
    elif action == "kick":
        await do_kick(bot, chat_id, uid)
    else:
        await do_mute(bot, chat_id, uid)
    db.execute("DELETE FROM warns WHERE chat_id=? AND user_id=?", (chat_id, uid))
    return count, s["warn_limit"], action


async def _warn(update, context):
    msg = update.effective_message
    target = await _mod_target(update, context)
    if not target:
        return False
    uid, name, rest = target
    try:
        count, limit, action = await apply_warn(context.bot, msg.chat_id, uid, " ".join(rest))
    except TelegramError as e:
        await fail(msg, e)
        return False
    if not action:
        await reply(
            msg,
            _card("⚠️ Warning issued", uid, name, rest, f"Count: {count} of {limit}"),
            undo_button("Withdraw warning", "unwarn", uid),
        )
        return True
    undo = {"ban": ("Lift ban", "unban"), "mute": ("Unmute", "unmute")}.get(action)
    await reply(
        msg,
        _card(
            "⛔ Warning limit reached",
            uid,
            name,
            rest,
            f"Count: {count} of {limit} — user has been {WARN_ACTIONS[action]}.",
        ),
        undo_button(undo[0], undo[1], uid) if undo else None,
    )
    return True


def _mod_command(action, also_delete: bool = False):
    """Wrap a moderation action; the 'd' variants also delete the replied message."""

    @admin_only
    async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
        msg = update.effective_message
        target = msg.reply_to_message
        if also_delete and (not target or target.forum_topic_created):
            return await reply(msg, "Reply to the offending message so I know what to delete.")
        if await action(update, context) and also_delete:
            await delete(context.bot, msg.chat_id, target.message_id)

    return handler


@admin_only
async def cmd_unban(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    if not msg.reply_to_message and [a.lower() for a in context.args or ()] == ["all"]:
        return await ask_unban_all(msg, context)
    uid, name, _ = resolve_target(msg, context.args)
    if uid is None:
        return await reply(msg, NO_TARGET)
    try:
        await do_unban(context.bot, msg.chat_id, uid)
    except TelegramError as e:
        return await fail(msg, e)
    await reply(msg, f"<b>Ban lifted.</b>\n{link(uid, name)} is free to rejoin.")


# ---- /unbanall: lift every ban in the chat
UNBAN_BATCH = 5       # people looked up at the same time
UNBAN_PAUSE = 0.35    # seconds a batch takes at least, to stay well below Telegram's limits
UNBAN_REFRESH = 5     # seconds between updates of the progress message
NO_BAN_RIGHT = "I need the \"Ban users\" admin permission for this."
_unban_runs: dict = {}  # chat_id -> state of the running /unbanall


async def can_ban(bot, chat_id: int, uid: int) -> bool:
    """Owner, or an admin with the "Ban users" permission."""
    m = await bot.get_chat_member(chat_id, uid)
    return m.status == ChatMemberStatus.OWNER or (
        m.status == ChatMemberStatus.ADMINISTRATOR and bool(m.can_restrict_members))


def unban_candidates(chat_id: int) -> dict:
    """-> {user id: name} of everybody who might be banned here, the recorded bans first."""
    found: dict = {}
    for sql, args in (
        ("SELECT user_id, name FROM bans WHERE chat_id=? ORDER BY ts DESC", (chat_id,)),
        ("SELECT user_id, name FROM filter_log WHERE chat_id=? AND action='ban'", (chat_id,)),
        ("SELECT user_id, name FROM filter_log WHERE chat_id=?", (chat_id,)),
        ("SELECT user_id, NULL AS name FROM msglog WHERE chat_id=?", (chat_id,)),
        ("SELECT user_id, NULL AS name FROM warns WHERE chat_id=?", (chat_id,)),
        ("SELECT user_id, name FROM users", ()),
    ):
        for r in db.execute(sql, args):
            if r["user_id"] and r["user_id"] > 0:  # channels have negative ids
                found[r["user_id"]] = found.get(r["user_id"]) or r["name"]
    return found


async def _patient(call):
    """Run a Telegram call; wait when told to slow down, retry when the network fails."""
    for attempt in range(4):
        try:
            return await call()
        except RetryAfter as e:
            await asyncio.sleep(_seconds(e.retry_after) + 1)
        except BadRequest:
            raise
        except NetworkError:
            await asyncio.sleep(1 + attempt)
    return await call()


async def ask_unban_all(msg, context) -> None:
    bot, chat_id = context.bot, msg.chat_id
    if chat_id in _unban_runs:
        return await reply(msg, "I'm already lifting the bans in this chat.")
    try:
        if not await can_ban(bot, chat_id, bot.id):
            return await reply(msg, NO_BAN_RIGHT)
        # An anonymous admin is checked when the button is pressed.
        if not msg.sender_chat and not await can_ban(bot, chat_id, msg.from_user.id):
            return await reply(msg, "Only admins who may ban members can lift all bans.")
    except TelegramError as e:
        return await fail(msg, e)
    people = len(unban_candidates(chat_id))
    known = db.execute("SELECT COUNT(*) FROM bans WHERE chat_id=?", (chat_id,)).fetchone()[0]
    await reply(
        msg,
        "<b>Lift every ban in this chat?</b>\n"
        f"Bans on my list: {known}\n"
        f"People I will check: {people}\n\n"
        "Spammers and scammers become free to rejoin too. Nobody is added back by this: "
        "everyone needs the group link again.",
        InlineKeyboardMarkup([[Btn("Lift all bans", callback_data="ub:go"),
                               Btn("Cancel", callback_data="ub:no")]]),
        ttl=long_ttl(chat_id),
    )


@admin_only
async def cmd_unbanall(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ask_unban_all(update.effective_message, context)


async def unban_all(bot, chat_id: int, message_id: int, admin: str, title: str = "") -> None:
    """Look up everybody I know and unban those who are banned; progress goes into the message."""
    run = _unban_runs[chat_id]
    stop = InlineKeyboardMarkup([[Btn("Stop", callback_data="ub:stop")]])
    lifted, failed, checked, problem = [], 0, 0, ""

    async def show(text, markup=None):
        try:
            await bot.edit_message_text(text, chat_id, message_id, parse_mode=ParseMode.HTML,
                                        disable_web_page_preview=True, reply_markup=markup)
            return True
        except TelegramError as e:
            log.info("unbanall: message not updated in %s: %s", chat_id, e)
            return False

    async def one(uid, name):
        """-> name when a ban was lifted, else None"""
        try:
            m = await _patient(lambda: bot.get_chat_member(chat_id, uid))
        except BadRequest as e:
            if any(w in str(e).lower() for w in ("inaccessible", "chat not found", "admin", "rights")):
                raise  # the chat is the problem, not this person
            return None  # Telegram doesn't know this person here, so there is no ban
        if m.status != ChatMemberStatus.BANNED:
            forget_ban(chat_id, uid)
            return None
        await _patient(lambda: do_unban(bot, chat_id, uid))
        return m.user.first_name or name or str(uid)

    try:
        people = list(unban_candidates(chat_id).items())
        shown = 0.0
        for i in range(0, len(people), UNBAN_BATCH):
            if run["stop"] or problem:
                break
            if time.monotonic() - shown >= UNBAN_REFRESH:
                shown = time.monotonic()
                await show(f"<b>Lifting bans</b>\nChecked: {checked} of {len(people)}\n"
                           f"Bans lifted: {len(lifted)}", stop)
            batch = people[i:i + UNBAN_BATCH]
            results = await asyncio.gather(*(one(*p) for p in batch), asyncio.sleep(UNBAN_PAUSE),
                                           return_exceptions=True)
            for (uid, _), res in zip(batch, results):
                checked += 1
                if isinstance(res, (Forbidden, BadRequest)):  # rights gone, or I was removed
                    failed, problem = failed + 1, str(res)
                elif isinstance(res, Exception):
                    failed += 1
                    log.warning("unbanall: %s in %s: %r", uid, chat_id, res)
                elif res:
                    lifted.append((uid, res))
        head = "Stopped" if run["stop"] else "That didn't go through" if problem else "All done"
        lines = [f"<b>{head}</b>", f"Bans lifted: {len(lifted)}",
                 f"People checked: {checked} of {len(people)}"]
        if failed:
            lines.append(f"Couldn't check or unban: {failed}. Run /unbanall again later.")
        if problem:
            lines.append(f"Telegram said: <code>{html.escape(problem)}</code>")
        if lifted:
            lines.append("They can rejoin with the group link.")
        text = "\n".join(lines) + f"\n\n<i>Started by {admin}</i>"
        if await show(text):
            if long_ttl(chat_id):
                schedule(chat_id, message_id, long_ttl(chat_id), "notice")
        else:
            await notify(bot, chat_id, text, ttl=long_ttl(chat_id))
        target = settings(chat_id)["log_chat"]
        if target and lifted:
            names = "\n".join(f"{html.escape(n[:40])} · <code>{uid}</code>" for uid, n in lifted[:40])
            more = f"\nAnd {len(lifted) - 40} more" if len(lifted) > 40 else ""
            _queue_log(chat_id, target, f"<b>All bans lifted</b> · {len(lifted)}\n"
                       f"{html.escape(title or str(chat_id))} · by {admin}\n\n{names}{more}")
    finally:
        _unban_runs.pop(chat_id, None)


async def on_unban_button(q, context, action: str) -> None:
    chat = q.message.chat
    if not await can_ban(context.bot, chat.id, q.from_user.id):
        return await q.answer("Only admins who may ban members can do that.", show_alert=True)
    if action == "stop":
        run = _unban_runs.get(chat.id)
        if run:
            run["stop"] = True
        else:  # I was restarted in the middle
            await _safe_edit(q, "<b>Stopped</b>\nSend /unbanall to start again.")
        return await q.answer("Stopping")
    if action == "no":
        await q.answer("Cancelled")
        await q.message.delete()
        return
    if chat.id in _unban_runs:
        return await q.answer("I'm already on it.")
    _unban_runs[chat.id] = {"stop": False}
    try:
        if not await can_ban(context.bot, chat.id, context.bot.id):
            _unban_runs.pop(chat.id, None)
            return await q.answer(NO_BAN_RIGHT, show_alert=True)
        await q.answer("Started")
    except TelegramError:
        _unban_runs.pop(chat.id, None)
        raise
    # The message must stay for as long as the work takes.
    db.execute("DELETE FROM pending WHERE chat_id=? AND message_id=?", (chat.id, q.message.message_id))
    who = link(q.from_user.id, q.from_user.first_name, q.from_user.username)
    context.application.create_task(
        unban_all(context.bot, chat.id, q.message.message_id, who, chat.title))


@admin_only
async def cmd_unmute(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    uid, name, _ = resolve_target(msg, context.args)
    if uid is None:
        return await reply(msg, NO_TARGET)
    try:
        await do_unmute(context.bot, msg.chat_id, uid)
    except TelegramError as e:
        return await fail(msg, e)
    await reply(msg, f"<b>Unmuted.</b>\n{link(uid, name)} can send messages again.")


def remove_last_warn(chat_id: int, uid: int) -> bool:
    row = db.execute(
        "SELECT rowid FROM warns WHERE chat_id=? AND user_id=? ORDER BY ts DESC LIMIT 1",
        (chat_id, uid),
    ).fetchone()
    if row:
        db.execute("DELETE FROM warns WHERE rowid=?", (row[0],))
    return row is not None


@admin_only
async def cmd_unwarn(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    uid, name, _ = resolve_target(msg, context.args)
    if uid is None:
        return await reply(msg, NO_TARGET)
    if remove_last_warn(msg.chat_id, uid):
        limit = settings(msg.chat_id)["warn_limit"]
        await reply(
            msg,
            f"<b>Warning withdrawn.</b>\n{link(uid, name)} is now at "
            f"{warn_count(msg.chat_id, uid)} of {limit}.",
        )
    else:
        await reply(msg, f"{link(uid, name)} has a clean record — nothing to withdraw.")


@admin_only
async def cmd_clearwarns(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    uid, name, _ = resolve_target(msg, context.args)
    if uid is None:
        return await reply(msg, NO_TARGET)
    db.execute("DELETE FROM warns WHERE chat_id=? AND user_id=?", (msg.chat_id, uid))
    await reply(msg, f"<b>Record cleared.</b>\n{link(uid, name)} starts fresh with zero warnings.")


@group_only
async def cmd_warns(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    uid, name, _ = resolve_target(msg, context.args)
    if uid is None:
        uid, name = msg.from_user.id, msg.from_user.first_name
    rows = db.execute(
        "SELECT reason FROM warns WHERE chat_id=? AND user_id=? ORDER BY ts", (msg.chat_id, uid)
    ).fetchall()
    limit = settings(msg.chat_id)["warn_limit"]
    if not rows:
        return await reply(msg, f"{link(uid, name)} has no warnings on record.")
    lines = [f"<b>Warnings for {link(uid, name)}</b> · {len(rows)} of {limit}"]
    lines += [f"  {i}. {html.escape(r['reason'] or 'no reason noted')}" for i, r in enumerate(rows, 1)]
    await reply(msg, "\n".join(lines))


@admin_only
async def cmd_del(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    if not msg.reply_to_message:
        return await reply(msg, "Reply to the message you'd like removed.")
    await delete(context.bot, msg.chat_id, msg.reply_to_message.message_id)
    await delete(context.bot, msg.chat_id, msg.message_id)


@admin_only
async def cmd_purge(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/purge (reply) = from that message down; /purge N = the last N messages."""
    msg = update.effective_message
    count = int(context.args[0]) if context.args and context.args[0].isdigit() else 0
    start = msg.reply_to_message.message_id if msg.reply_to_message else None
    if start is None and not count:
        return await reply(
            msg,
            "<b>How to use /purge</b>\n"
            "Reply to a message with <code>/purge</code> to clear everything from there down, "
            "or send <code>/purge 50</code> to clear the latest 50 messages.\n"
            "Up to 500 messages per run.",
        )
    count = min(count, 500)
    if start is None:
        ids = list(range(max(1, msg.message_id - count), msg.message_id + 1))
    else:
        end = start + count - 1 if count else msg.message_id
        ids = list(range(start, min(end, msg.message_id) + 1))[-500:]
        if msg.message_id not in ids:
            ids.append(msg.message_id)
    try:
        await bulk_delete(context.bot, msg.chat_id, ids)
    except TelegramError as e:
        return await fail(msg, e)
    await notify(context.bot, msg.chat_id, "🧹 Cleanup finished.")


@admin_only
async def cmd_purgeuser(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    uid, name, _ = resolve_target(msg, context.args)
    if uid is None:
        return await reply(msg, NO_TARGET)
    ids = [
        r["message_id"]
        for r in db.execute(
            "SELECT message_id FROM msglog WHERE chat_id=? AND user_id=? "
            "ORDER BY message_id DESC LIMIT 500",
            (msg.chat_id, uid),
        )
    ]
    if not ids:
        return await reply(msg, f"I have no recent messages from {link(uid, name)} on record.")
    try:
        await bulk_delete(context.bot, msg.chat_id, ids)
    except TelegramError as e:
        return await fail(msg, e)
    db.execute("DELETE FROM msglog WHERE chat_id=? AND user_id=?", (msg.chat_id, uid))
    await reply(
        msg,
        f"<b>Messages cleared.</b>\nRemoved {len(ids)} recent message"
        f"{'' if len(ids) == 1 else 's'} from {link(uid, name)}.",
    )


@admin_only
async def cmd_pin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    if not msg.reply_to_message:
        return await reply(msg, "Reply to the message you'd like pinned.")
    loud = bool(context.args) and context.args[0].lower() in ("loud", "notify")
    try:
        await msg.reply_to_message.pin(disable_notification=not loud)
    except TelegramError as e:
        await fail(msg, e)


@admin_only
async def cmd_unpin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    try:
        if msg.reply_to_message:
            await msg.reply_to_message.unpin()
        else:
            await context.bot.unpin_chat_message(msg.chat_id)
        await reply(msg, "<b>Unpinned.</b>")
    except TelegramError as e:
        await fail(msg, e)


# ------------------------------------------------ welcome / rules / reports
def _text_after_command(msg) -> str:
    """Text for /setwelcome and /setrules: the command's argument or the replied message."""
    parts = (msg.text or "").split(None, 1)
    if len(parts) > 1:
        return parts[1].strip()
    r = msg.reply_to_message
    return (r.text or r.caption or "").strip() if r else ""


@admin_only
async def cmd_setwelcome(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    text = _text_after_command(msg)
    if not text:
        return await reply(
            msg,
            "<b>How to use /setwelcome</b>\n"
            "<code>/setwelcome Hi {name}, welcome to {group}!</code>\n\n"
            "<code>{name}</code> becomes the new member's name and "
            "<code>{group}</code> the chat title.",
        )
    set_setting(msg.chat_id, "welcome_text", text[:1000])
    set_setting(msg.chat_id, "welcome_on", 1)
    preview = render_welcome(settings(msg.chat_id), msg.from_user, msg.chat.title)
    await reply(msg, f"<b>Greeting saved and switched on.</b> Here's how it looks:\n\n{preview}")


@admin_only
async def cmd_welcome(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    arg = context.args[0].lower() if context.args else ""
    if arg in ("on", "off"):
        set_setting(msg.chat_id, "welcome_on", int(arg == "on"))
        return await reply(msg, f"<b>Greetings switched {arg}.</b>")
    s = settings(msg.chat_id)
    await reply(
        msg,
        f"<b>Greetings are {'on' if s['welcome_on'] else 'off'}.</b> Current text:\n\n"
        f"{render_welcome(s, msg.from_user, msg.chat.title)}\n\n"
        "Toggle with <code>/welcome on|off</code>, edit with <code>/setwelcome</code>.",
    )


@admin_only
async def cmd_setrules(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    text = _text_after_command(msg)
    if not text:
        return await reply(
            msg,
            "Add the rules after the command, or reply to a message containing them "
            "with <code>/setrules</code>.",
        )
    set_setting(msg.chat_id, "rules", text[:3500])
    await reply(msg, "<b>Rules saved.</b>\nAnyone can read them with /rules.")


@group_only
async def cmd_rules(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    rules = settings(msg.chat_id)["rules"]
    if not rules:
        return await reply(msg, "This chat hasn't published any rules yet.")
    await reply(msg, f"<b>{html.escape(msg.chat.title or 'Chat')} · Rules</b>\n\n{html.escape(rules)}")


async def auto_review(target, context, uid: int) -> bool:
    """Check a reported message with the filters (and always scan its media).

    True when the bot dealt with it itself. Members with an exemption are left to the admins.
    """
    chat_id = target.chat_id
    s = settings(chat_id)
    if not is_authed(chat_id, uid, "edit"):
        filtered = await run_automod(target, context, s, uid, reported=True)
        if filtered == "done" or (
            filtered is None and await ai_review(target, context, s, uid, reported=True)
        ):
            return True
    if is_media(target) and not is_authed(chat_id, uid, "media"):
        verdict = await media_verdict(target, s, context, force=True)
        if verdict:
            await explicit_strike(target, context, s, uid, (verdict[0], f"reported · {verdict[1]}"))
            return True
    return False


@group_only
async def cmd_report(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    target = msg.reply_to_message
    if not target or target.forum_topic_created:
        return await reply(msg, "Reply to the message you want the admins to look at.")
    uid = target.sender_chat.id if target.sender_chat else target.from_user.id
    if target.sender_chat or await is_admin(context, msg.chat_id, uid):
        return await reply(msg, "That message is from an admin, so there's nothing to flag.")
    if await auto_review(target, context, uid):
        await delete(context.bot, msg.chat_id, msg.message_id)
        return await notify(
            context.bot,
            msg.chat_id,
            f"✅ Thanks, {mention_of(msg)} — I checked that message and took action.",
        )
    try:
        admins = await context.bot.get_chat_administrators(msg.chat_id)
    except TelegramError:
        admins = []
    ping = "".join(
        f'<a href="tg://user?id={a.user.id}">​</a>' for a in admins[:5] if not a.user.is_bot
    )
    mid = target.message_id
    markup = InlineKeyboardMarkup(
        [
            [
                Btn("Delete", callback_data=f"r:del:{mid}:{uid}"),
                Btn("Warn", callback_data=f"r:warn:{mid}:{uid}"),
            ],
            [
                Btn("Mute", callback_data=f"r:mute:{mid}:{uid}"),
                Btn("Ban", callback_data=f"r:ban:{mid}:{uid}"),
            ],
            [Btn("Ignore", callback_data=f"r:x:{mid}:{uid}")],
        ]
    )
    await target.reply_text(
        f"🚩 <b>Flagged for review</b>{ping}\n"
        f"Reported by {mention_of(msg)} · Author: {mention_of(target)}\n"
        "<i>My automatic check found nothing clear-cut. Admins: choose an action below.</i>",
        parse_mode=ParseMode.HTML,
        reply_markup=markup,
    )


@group_only
async def cmd_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    lines = [f"Chat · <code>{msg.chat_id}</code>"]
    r = msg.reply_to_message
    if r and not r.forum_topic_created and r.from_user:
        lines.append(f"{html.escape(r.from_user.first_name)} · <code>{r.from_user.id}</code>")
    else:
        lines.append(f"You · <code>{msg.from_user.id}</code>")
    await reply(msg, "\n".join(lines))


@admin_only
async def cmd_whois(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    uid, name, _ = resolve_target(msg, context.args)
    if uid is None:
        return await reply(msg, NO_TARGET)
    try:
        status = (await context.bot.get_chat_member(msg.chat_id, uid)).status
    except TelegramError:
        status = "unknown"
    limit = settings(msg.chat_id)["warn_limit"]
    mark = lambda v: "yes" if v else "no"  # noqa: E731
    await reply(
        msg,
        f"<b>Profile · {link(uid, name)}</b>\n"
        f"ID: <code>{uid}</code>\n"
        f"Role: {status}\n"
        f"Warnings: {warn_count(msg.chat_id, uid)} of {limit}\n"
        f"Edit exemption: {mark(is_authed(msg.chat_id, uid, 'edit'))}\n"
        f"Media exemption: {mark(is_authed(msg.chat_id, uid, 'media'))}",
    )


# ------------------------------------------------------ auto-moderation commands
@admin_only
async def cmd_automod(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    text, markup = panel_view(msg.chat_id, "auto", msg.chat.title)
    await reply(msg, text, markup, ttl=long_ttl(msg.chat_id))


FILTER_OUTCOME = {
    "delete": "Matching messages will be deleted.",
    "warn": "Matching messages will be deleted and the sender warned.",
    "mute": "Matching messages will be deleted and the sender muted for 24 hours.",
    "ban": "Matching messages will be deleted and the sender banned.",
}


def filter_card(chat_id: int, cat: str):
    """A filter's current action, with buttons to pick how offenders are punished."""
    label = automod.CATEGORIES[cat][0]
    current = settings(chat_id)[FILTER_COLUMNS[cat]]
    note = "Switched off. Other filters are unchanged." if current == "off" else FILTER_OUTCOME[current]
    text = (
        f"<b>{html.escape(label)}: {ACTION_LABEL[current]}</b>\n{note}\n\n"
        "<i>Choose what happens to people who break this rule:</i>"
    )

    def b(action, title):
        mark = "● " if current == action else ""
        return Btn(f"{mark}{title}", callback_data=f"f:{cat}:{action}")

    markup = InlineKeyboardMarkup([
        [b("delete", "🗑 Delete"), b("mute", "🔇 Mute"), b("ban", "🚫 Ban")],
        [b("warn", "⚠️ Warn"), b("off", "⚪️ Off")],
    ])
    return text, markup


def _filter_command(cat: str):
    default = automod.CATEGORIES[cat][1]

    @admin_only
    async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
        msg = update.effective_message
        arg = context.args[0].lower() if context.args else ""
        if arg == "on":
            arg = default if default != "off" else "delete"
        if arg in automod.ACTIONS:
            set_setting(msg.chat_id, FILTER_COLUMNS[cat], arg)
        text, markup = filter_card(msg.chat_id, cat)
        await reply(msg, text, markup, ttl=long_ttl(msg.chat_id))

    return handler


@admin_only
async def cmd_ai(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    arg = context.args[0].lower() if context.args else ""
    if arg in ("on", "off"):
        set_setting(msg.chat_id, "ai", int(arg == "on"))
        return await reply(msg, f"<b>AI moderation switched {arg}.</b> Other filters are unchanged.")
    if not ai_mod.enabled():
        return await reply(
            msg,
            "<b>AI moderation isn't set up on the server yet.</b>",
        )
    used, limit, waiting = ai_mod.usage()
    state = _state(settings(msg.chat_id)["ai"])
    await reply(
        msg,
        f"<b>AI moderation is {state}.</b>\n"
        f"{'Second opinions' if ai_mod.BACKEND == 'both' else 'Checks'} today: "
        f"{used}{f'/{limit}' if limit else ''} · waiting now: {waiting}\n"
        "It reads suspicious messages and decides. Word filters only flag a message for it; "
        "links to other chats, phone numbers and child-abuse ads are removed straight away. "
        "It only ever deletes, and it leaves gaali alone. "
        "Switch with <code>/ai on</code> or <code>/ai off</code>.",
    )


@admin_only
async def cmd_antiflood(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    arg = context.args[0].lower() if context.args else ""
    if arg in ("on", "off"):
        set_setting(msg.chat_id, "antiflood", int(arg == "on"))
        return await reply(msg, f"<b>Flood control switched {arg}.</b> Other filters are unchanged.")
    state = _state(settings(msg.chat_id)["antiflood"])
    await reply(
        msg,
        f"<b>Flood control is {state}.</b>\nSwitch it with <code>/antiflood on</code> or "
        "<code>/antiflood off</code>.",
    )


@admin_only
async def cmd_check(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Dry run: how would the filters treat this text?"""
    msg = update.effective_message
    parts = (msg.text or "").split(None, 1)
    r = msg.reply_to_message
    text = parts[1] if len(parts) > 1 else (message_text(r) if r else "")
    if not text:
        return await reply(
            msg,
            "<b>How to use /check</b>\n"
            "<code>/check any message text</code>, or reply to a message with /check.\n"
            "Nothing is deleted — I only show what the filters would do.",
        )
    s = settings(msg.chat_id)
    hits = automod.classify(text)
    hits += [automod.Hit("promo", automod.STRONG, "invite link")
             for _, name in automod.invite_links(text, msg.chat.username) if name is None][:1]
    actions = filter_actions(s)
    action, hit = automod.resolve(hits, actions)
    lines = ["<b>Filter check</b>"]
    for h in hits:
        strength = "strong" if h.strength == automod.STRONG else "borderline"
        lines.append(
            f"  • {html.escape(category_label(h.category))} — {html.escape(h.rule)} "
            f"<i>({strength}; set to {ACTION_LABEL[actions[h.category]].lower()})</i>"
        )
    if not hits:
        lines.append("  No filter matched.")
    sure_action, _ = automod.resolve(sure_hits(hits), actions)
    if ai_on(s) and not sure_action:
        flagged = (action, hit) if action else None
        v = await ai_mod.judge(text)
        if v:
            lines.append(f"  • Auto-review: <b>{html.escape(v.category)}</b> ({v.confidence}) — {html.escape(v.reason)}")
            ai_hit = v.hit(text)
            action = None
            if ai_hit:
                action, _ = automod.resolve([ai_hit], actions)
                if action:
                    action = _ai_cap(action)
            if flagged and not action:
                lines.append("  <i>The AI decided the filter match is harmless.</i>")
        elif flagged:
            if not fallback_ok(hit):
                action = None
            lines.append("  <i>Auto-review gave no answer — the filters decide.</i>")
    verdict = ACTION_LABEL[action] if action else "No action"
    lines.append(f"\nResult: <b>{verdict}</b>")
    await reply(msg, "\n".join(lines))


LOGCHANNEL_HELP = (
    "<b>Log channel</b> — I post every automatic ban, mute, warning and deletion there, with "
    "the reason, what decided it and the message itself, plus a daily report at 23:55 (IST).\n\n"
    "<b>Set up</b>\n"
    "1. Make a <b>private</b> channel and add me as an admin with <i>Post messages</i>.\n"
    "2. Here, send <code>/logchannel @channelname</code>, or <code>/logchannel -100…</code> (the "
    "channel id), or forward any post from the channel here and reply to it with /logchannel.\n"
    "Only an admin of the channel can link it. Stop with <code>/logchannel off</code>."
)


@admin_only
async def cmd_logchannel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    args = context.args or []
    bot = context.bot
    if args and args[0].lower() == "off":
        set_setting(msg.chat_id, "log_chat", 0)
        return await reply(msg, "<b>Log channel switched off.</b>")
    target = None
    r = msg.reply_to_message
    origin = r.forward_origin if r else None
    if origin is not None and getattr(origin, "type", "") == "channel":
        target = origin.chat.id
    elif args:
        arg = args[0].rsplit("/", 1)[-1]
        if re.fullmatch(r"-100\d{5,}", arg):
            target = int(arg)
        elif re.fullmatch(r"@?\w{4,32}", arg):
            target = "@" + arg.lstrip("@")
    if target is None:
        current = settings(msg.chat_id)["log_chat"]
        status = "Not set."
        if current:
            try:
                status = f"Posting to <b>{html.escape((await bot.get_chat(current)).title or str(current))}</b>."
            except TelegramError:
                status = f"Set to <code>{current}</code>, but I can't reach it — am I still an admin there?"
        return await reply(msg, f"{LOGCHANNEL_HELP}\n\nNow: {status}", ttl=long_ttl(msg.chat_id))
    try:
        channel = await bot.get_chat(target)
    except TelegramError:
        return await reply(msg, "I can't find that channel. Add me to it as an admin first, then try again.")
    if channel.type != "channel":
        return await reply(msg, "That isn't a channel.")
    if msg.sender_chat or not msg.from_user:
        return await reply(msg, "Send this from your own account (not anonymously), so I can check "
                                "that you're an admin of the channel.")
    try:
        member = await bot.get_chat_member(channel.id, msg.from_user.id)
        allowed = member.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)
    except TelegramError:
        return await reply(msg, "I can't check the channel's admins — make me an admin of the channel first.")
    if not allowed:
        return await reply(msg, "Only an admin of that channel can link it.")
    try:
        await bot.send_message(
            channel.id,
            f"✅ Linked to <b>{html.escape(msg.chat.title or str(msg.chat_id))}</b>.\n"
            "Every automatic ban, mute, warning and deletion will be posted here with its reason "
            "and the message, plus a daily report at 23:55 (IST).",
            parse_mode=ParseMode.HTML,
        )
    except TelegramError:
        return await reply(msg, "I can't post in that channel — give me the <i>Post messages</i> right.")
    set_setting(msg.chat_id, "log_chat", channel.id)
    await reply(msg, f"<b>Log channel set:</b> {html.escape(channel.title or str(channel.id))}.")


@admin_only
async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    hours = 24
    if context.args and context.args[0].rstrip("hd").isdigit():
        n = int(context.args[0].rstrip("hd"))
        hours = min(n * 24 if context.args[0].endswith("d") else n, 7 * 24) or 24
    await reply(msg, summary_text(msg.chat_id, msg.chat.title or "this chat", hours), ttl=long_ttl(msg.chat_id))


@admin_only
async def cmd_filterlog(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    rows = db.execute(
        "SELECT * FROM filter_log WHERE chat_id=? ORDER BY ts DESC LIMIT 15", (msg.chat_id,)
    ).fetchall()
    if not rows:
        return await reply(msg, "No automatic actions in the last 7 days.")
    lines = ["<b>Recent automatic actions</b>"]
    for r in rows:
        ago = fmt_duration(max(60, int(time.time() - r["ts"])) // 60 * 60)
        snippet = html.escape((r["snippet"] or "").replace("\n", " ")[:60])
        lines.append(
            f"\n{ACTION_ICON.get(r['action'], '•')} {link(r['user_id'], r['name'] or str(r['user_id']))} · "
            f"{html.escape(category_label(r['category']))} · {r['action']} · {ago} ago"
            + (f"\n   <i>{snippet}</i>" if snippet else "")
        )
    await reply(msg, "\n".join(lines), ttl=long_ttl(msg.chat_id))


def _pack_arg(msg, args):
    r = msg.reply_to_message
    if r and r.sticker and r.sticker.set_name:
        return r.sticker.set_name
    if args:
        name = args[0].rsplit("/", 1)[-1]  # accepts t.me/addstickers/<name>
        return name if re.fullmatch(r"\w{1,64}", name) else None
    return None


@admin_only
async def cmd_blockpack(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    name = _pack_arg(msg, context.args)
    if not name:
        return await reply(
            msg, "Reply to a sticker with <code>/blockpack</code> to block its whole pack."
        )
    db.execute(
        "INSERT OR REPLACE INTO bad_packs VALUES(?,?,?,?)",
        (msg.chat_id, name.lower(), "admin", time.time()),
    )
    if msg.reply_to_message:
        await delete(context.bot, msg.chat_id, msg.reply_to_message.message_id)
    await reply(
        msg,
        f"<b>Sticker pack blocked.</b>\n<code>{html.escape(name)}</code> — any sticker from it "
        "will be removed and count as an explicit-media strike.",
    )


@admin_only
async def cmd_unblockpack(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    name = _pack_arg(msg, context.args)
    if not name:
        return await reply(msg, "Reply to a sticker or give the pack name, e.g. <code>/unblockpack CuteCats</code>.")
    gone = allow_pack(msg.chat_id, name)  # an admin vouched for it
    await reply(
        msg,
        f"<b>Sticker pack allowed.</b>\n<code>{html.escape(name)}</code> can be used again."
        if gone
        else f"<code>{html.escape(name)}</code> wasn't blocked, but now I'll never block it or judge it by its name.",
    )


@admin_only
async def cmd_packs(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    rows = db.execute(
        "SELECT pack, source FROM bad_packs WHERE chat_id=? AND source!=? ORDER BY ts DESC LIMIT 50",
        (msg.chat_id, ALLOWED),
    ).fetchall()
    if not rows:
        return await reply(msg, "No sticker packs are blocked. Reply to a sticker with /blockpack.")
    body = "\n".join(
        f'  • <a href="https://t.me/addstickers/{html.escape(r["pack"])}">{html.escape(r["pack"])}</a>'
        f" <i>({'auto-detected' if r['source'] == 'auto' else 'by an admin'})</i>"
        for r in rows
    )
    await reply(msg, f"<b>Blocked sticker packs · {len(rows)}</b>\n{body}\n\nUnblock with /unblockpack.")


# ----------------------------------------------------------- settings panel
SCOPES = (("user", "Members"), ("all", "Everyone"))
CHOICES = {
    "edit_delay": ((0, "Now"), (30, "30s"), (60, "1m"), (120, "2m"), (300, "5m"), (600, "10m")),
    "media_delay": ((0, "Never"), (60, "1m"), (300, "5m"), (600, "10m"), (1800, "30m"), (3600, "1h")),
    "notice_ttl": ((0, "Never"), (60, "1m"), (120, "2m"), (300, "5m")),
    "warn_limit": ((2, "2"), (3, "3"), (4, "4"), (5, "5")),
    "warn_action": (("mute", "Mute"), ("kick", "Remove"), ("ban", "Ban")),
    "edit_scope": SCOPES,
    "nsfw_scope": SCOPES,
    "media_scope": SCOPES,
    "nsfw_strikes": ((0, "Off"), (2, "2"), (3, "3"), (5, "5")),
}
TOGGLES = {"edit_on", "nsfw", "gore", "drugs", "welcome_on", "clean_service", "antiflood"} | {
    col for col, *_ in LOCKS.values()
}
SCOPE_LABEL = dict(SCOPES)


def _state(on) -> str:
    return "on" if on else "off"


def _tbtn(panel, key, label, s):
    return Btn(f"{'🟢' if s[key] else '⚪️'} {label}", callback_data=f"t:{panel}:{key}")


def _label(text):
    return [Btn(f"— {text} —", callback_data="noop")]


def _choices(panel, key, s, per_row=3):
    buttons = [
        Btn(("● " if s[key] == value else "") + label, callback_data=f"v:{panel}:{key}:{value}")
        for value, label in CHOICES[key]
    ]
    return [buttons[i : i + per_row] for i in range(0, len(buttons), per_row)]


BACK = [Btn("‹ Overview", callback_data="s:main")]


def panel_view(chat_id: int, panel: str, title: str = ""):
    s = settings(chat_id)
    media = fmt_duration(s["media_delay"]) if s["media_delay"] else "off"
    active_locks = [name for name, (col, *_) in LOCKS.items() if s[col]]
    if panel == "edit":
        text = (
            "<b>Edit protection</b>\n"
            "When someone edits a message, I remove it and let them know why.\n\n"
            f"Removal: <b>{fmt_duration(s['edit_delay'])}</b>\n"
            "Need a different delay? <code>/editdelay 3m</code>\n"
            "Let someone edit freely: <code>/allowedit</code>"
        )
        rows = [
            [_tbtn(panel, "edit_on", "Edit protection", s)],
            _label("Remove after"),
            *_choices(panel, "edit_delay", s),
            _label("Enforce on"),
            *_choices(panel, "edit_scope", s),
            BACK,
        ]
    elif panel == "media":
        text = (
            "<b>Media timer</b>\n"
            "Photos, videos, stickers, GIFs, files and voice notes vanish after the time "
            "you choose. Plain text is left alone.\n\n"
            f"Timer: <b>{media}</b>\n"
            "Need a different time? <code>/mediadelay 15m</code>\n"
            "Keep someone's media: <code>/allowmedia</code>"
        )
        rows = [
            _label("Remove media after"),
            *_choices(panel, "media_delay", s),
            _label("Enforce on"),
            *_choices(panel, "media_scope", s),
            BACK,
        ]
    elif panel == "nsfw":
        text = (
            "<b>Media filters</b>\n"
            "Every photo, sticker, GIF and video is scanned on arrival — several frames for "
            "moving media. Explicit, gory and drug content is removed automatically.\n"
            "Check any media with <code>/scan</code> (reply to it).\n\n"
            "Stickers from packs with adult names, and every pack caught sending explicit "
            "stickers, are blocked outright (/packs).\n\n"
            "<b>Strikes:</b> each removal counts as a strike; reaching the limit within 24 hours "
            "means an automatic ban.\n"
            "Skip scanning for someone: <code>/allowmedia</code>"
        )
        rows = [
            [_tbtn(panel, "nsfw", "Explicit-media filter", s)],
            [_tbtn(panel, "gore", "Gore", s), _tbtn(panel, "drugs", "Drugs", s)],
            _label("Ban after strikes"),
            *_choices(panel, "nsfw_strikes", s, per_row=4),
            _label("Enforce on"),
            *_choices(panel, "nsfw_scope", s),
            BACK,
        ]
    elif panel == "locks":
        terms = len(blocked_terms(chat_id))
        text = (
            "<b>Content locks</b>\n"
            "Stop members from posting the kinds of content that put a group at risk — "
            "pirated files, movie and music uploads, spam links, channel reposts.\n\n"
            f"Blocklist: <b>{terms}</b> entr{'y' if terms == 1 else 'ies'} "
            "(<code>/block</code>, <code>/blocklist</code>)\n"
            "<i>Admins and /allowedit users are never restricted.</i>"
        )
        buttons = [_tbtn(panel, col, label, s) for col, label, *_ in LOCKS.values()]
        rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
        rows += [
            [Btn("Lock everything", callback_data="la:1"), Btn("Unlock everything", callback_data="la:0")],
            BACK,
        ]
    elif panel == "auto":
        text = (
            "<b>Auto-moderation</b>\n"
            "Each filter works on its own — switching one off leaves the others running. "
            "Tap a filter to cycle its action: off → delete → warn → mute → ban.\n\n"
            + "\n".join(
                f"<code>/{FILTER_COMMANDS[cat]} on|off</code> — {html.escape(label)}"
                for cat, (label, _) in automod.CATEGORIES.items()
            )
            + "\n<code>/antiflood on|off</code> — flood control (30 min mute for sticker spam, "
            "bursts, or the same text 3 times)\n\n"
            "<i>Borderline matches are only ever warned. Admins and /allowedit members are skipped.</i>\n"
            "Test a phrase: <code>/check text</code> · History: /filterlog"
        )
        rows = [
            [Btn(f"{label} · {ACTION_LABEL[s[FILTER_COLUMNS[cat]]]}", callback_data=f"c:{cat}")]
            for cat, (label, _) in automod.CATEGORIES.items()
        ]
        rows += [[_tbtn(panel, "antiflood", "Flood control", s)], BACK]
    elif panel == "warns":
        text = (
            "<b>Warning system</b>\n"
            "Each <code>/warn</code> adds to a member's record. Once they hit the limit, "
            "the penalty below is applied and their record resets."
        )
        rows = [
            _label("Limit"),
            *_choices(panel, "warn_limit", s, per_row=4),
            _label("Penalty"),
            *_choices(panel, "warn_action", s),
            BACK,
        ]
    elif panel == "welcome":
        text = (
            "<b>Greetings &amp; rules</b>\n\n"
            f"Greeting text:\n<i>{html.escape(s['welcome_text'] or DEFAULT_WELCOME)}</i>\n\n"
            f"Rules: <b>{'published' if s['rules'] else 'not set'}</b>\n\n"
            "Edit with <code>/setwelcome</code> and <code>/setrules</code>."
        )
        rows = [[_tbtn(panel, "welcome_on", "Greet new members", s)], BACK]
    elif panel == "clean":
        text = (
            "<b>Housekeeping</b>\n"
            "Keep the chat tidy by hiding join/leave notices and letting my own "
            "notices expire."
        )
        rows = [
            [_tbtn(panel, "clean_service", "Hide join/leave notices", s)],
            _label("Expire my notices after"),
            *_choices(panel, "notice_ttl", s, per_row=4),
            BACK,
        ]
    else:
        text = (
            f"<b>Control panel{' · ' + html.escape(title) if title else ''}</b>\n\n"
            f"Edit protection — <b>{_state(s['edit_on'])}</b>, removes {fmt_duration(s['edit_delay'])}, "
            f"{SCOPE_LABEL[s['edit_scope']].lower()}\n"
            f"Media timer — <b>{media}</b>, {SCOPE_LABEL[s['media_scope']].lower()}\n"
            f"Media filters — explicit <b>{_state(s['nsfw'])}</b>, gore <b>{_state(s['gore'])}</b>, "
            f"drugs <b>{_state(s['drugs'])}</b>, {SCOPE_LABEL[s['nsfw_scope']].lower()}\n"
            f"Auto-moderation — <b>{sum(s[c] != 'off' for c in FILTER_COLUMNS.values())} of "
            f"{len(FILTER_COLUMNS)}</b> filters on, flood control {_state(s['antiflood'])}\n"
            f"Content locks — <b>{', '.join(active_locks) or 'none'}</b>\n"
            f"Warnings — <b>{s['warn_limit']}</b> then {s['warn_action']}\n"
            f"Greetings — <b>{_state(s['welcome_on'])}</b>\n\n"
            "Select a module to configure."
        )
        rows = [
            [Btn("Edit protection", callback_data="s:edit"), Btn("Media timer", callback_data="s:media")],
            [Btn("Explicit filter", callback_data="s:nsfw"), Btn("Auto-moderation", callback_data="s:auto")],
            [Btn("Content locks", callback_data="s:locks"), Btn("Warnings", callback_data="s:warns")],
            [Btn("Greetings", callback_data="s:welcome"), Btn("Housekeeping", callback_data="s:clean")],
            [Btn("Close", callback_data="s:close")],
        ]
    return text, InlineKeyboardMarkup(rows)


@admin_only
async def cmd_settings(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    text, markup = panel_view(chat.id, "main", chat.title)
    await reply(update.effective_message, text, markup, ttl=long_ttl(chat.id))


# --------------------------------------------------------------------- help
HELP_SECTIONS = {
    "protect": (
        "Protection",
        "<b>Protection</b>\n\n"
        "/settings — open the control panel\n"
        "/editdelay <code>2m</code> — wait before removing an edited message\n"
        "/mediadelay <code>10m</code> — remove media after a set time\n"
        "/nsfw <code>on|off</code> — explicit-media filter\n"
        "/gore <code>on|off</code> — graphic-violence filter\n"
        "/drugs <code>on|off</code> — drug-content filter\n"
        "/scan — reply to media to see its scores\n\n"
        "<b>Exemptions</b>\n"
        "/allowedit — let a member edit their messages\n"
        "/revokeedit — take that back\n"
        "/allowmedia — never remove a member's media\n"
        "/revokemedia — take that back\n"
        "/allowlist — see everyone with an exemption",
    ),
    "auto": (
        "Auto-moderation",
        "<b>Auto-moderation</b>\n"
        "<i>Catches the usual trouble in large public groups, in Hindi, Hinglish and English.</i>\n\n"
        "• <b>Promotion &amp; scams</b> — invite links, \"join my group\", bio links, "
        "earning and job scams, paid services\n"
        "• <b>DM baiting</b> — \"girls DM me\", pulling members into private chats\n"
        "• <b>Incest</b> and <b>cuckold</b> content\n"
        "• <b>Sexual requests</b> and <b>dirty English words</b> (pussy, rape...)\n"
        "• <b>Hindi maa-behen gaali</b> — off unless you switch it on\n"
        "• <b>Phone numbers</b> — \"98765 43210 call me\" and similar\n"
        "• <b>Flood control</b> — sticker spam, bursts, copy-paste repeats\n"
        "• <b>Explicit media</b> — removed; 3 confirmed nude posts in 24h, or 4 explicit/gory posts in 10 min, mean a ban\n\n"
        "/automod — all filters in one panel\n"
        "/promo · /dmbait · /incest · /cuckold · /sexual · /badwords · /gaali · /phone · /antiflood "
        "— each takes <code>on</code> / <code>off</code> (or delete, warn, mute, ban)\n"
        "/ai — AI moderation on/off (reads what the filters miss)\n"
        "/check <code>text</code> — see how a message would be treated\n"
        "/filterlog — recent automatic actions\n"
        "/logchannel — post every automatic action (reason + message) to a channel, with a daily report\n"
        "/stats <code>[24h|7d]</code> — what the bot did and why\n"
        "/blockpack — block the replied sticker's pack\n"
        "/unblockpack — allow a pack again\n"
        "/packs — list blocked packs",
    ),
    "content": (
        "Content control",
        "<b>Content control</b>\n"
        "<i>Tools for keeping risky or infringing material out of the chat.</i>\n\n"
        "/lock <code>files videos</code> — stop members posting a content type\n"
        "/unlock <code>files</code> — allow it again\n"
        "/locks — see what's locked\n"
        "Types: links, forwards, files, videos, audio, channels, all\n\n"
        "/block <code>word, phrase</code> — remove messages matching these terms\n"
        "/unblock <code>word</code> — drop a term\n"
        "/blocklist — show all terms\n\n"
        "/del — delete the replied message\n"
        "/purge — clear from the replied message down, or <code>/purge 50</code>\n"
        "/purgeuser — clear a member's recent messages",
    ),
    "mod": (
        "Moderation",
        "<b>Moderation</b>\n"
        "<i>Reply to a member, or add their ID / @username. Time and reason are optional.</i>\n\n"
        "/ban <code>[time] [reason]</code> — ban\n"
        "/dban — ban and delete the replied message\n"
        "/unban — lift a ban\n"
        "/unbanall — lift every ban in the chat\n"
        "/kick · /dkick — remove from the chat\n"
        "/mute <code>[time] [reason]</code> · /dmute — silence\n"
        "/unmute — lift a mute\n"
        "/warn <code>[reason]</code> · /dwarn — add a warning\n"
        "/unwarn — withdraw the latest warning\n"
        "/clearwarns — reset a member's record\n"
        "/whois — member profile",
    ),
    "tools": (
        "Chat tools",
        "<b>Chat tools</b>\n\n"
        "/pin <code>[loud]</code> — pin the replied message\n"
        "/unpin — unpin it\n"
        "/setwelcome <code>&lt;text&gt;</code> — greeting for new members\n"
        "/welcome <code>on|off</code> — toggle the greeting\n"
        "/setrules <code>&lt;text&gt;</code> — publish chat rules\n\n"
        "<b>Open to everyone</b>\n"
        "/rules — read the rules\n"
        "/report — I check the replied message myself and act on scams, DM baiting or porn; anything else goes to the admins\n"
        "/warns — check a warning record\n"
        "/id — show chat and user IDs",
    ),
}


def help_home(context) -> str:
    name = html.escape(context.bot.first_name or "this bot")
    return (
        f"<b>{name}</b>\n"
        "Automated protection and moderation for Telegram groups.\n\n"
        "• Removes edited messages\n"
        "• Clears media on a timer and filters explicit content\n"
        "• Removes scams, promotion, DM baiting and abusive content\n"
        "• Locks risky content types and blocks chosen keywords\n"
        "• Full moderation suite with warnings and reports\n\n"
        "<b>Getting started</b>\n"
        "Add me to your group, promote me to admin, then run /settings.\n\n"
        "Browse the commands below."
    )


def help_markup(context, private: bool):
    keys = list(HELP_SECTIONS)
    rows = [
        [Btn(HELP_SECTIONS[k][0], callback_data=f"h:{k}") for k in keys[i : i + 2]]
        for i in range(0, len(keys), 2)
    ]
    if private:
        url = f"https://t.me/{context.bot.username}?startgroup=true"
        rows.append([Btn("Add to a group", url=url)])
    return InlineKeyboardMarkup(rows)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    private = update.effective_chat.type == "private"
    if private and context.args and context.args[0].startswith("rules_"):
        try:
            chat_id = int(context.args[0][6:])
        except ValueError:
            chat_id = 0
        rules = settings(chat_id)["rules"] if chat_id else None
        return await reply(
            msg,
            f"<b>Chat rules</b>\n\n{html.escape(rules)}" if rules else "No rules are published for that chat.",
        )
    ttl = 0 if private else long_ttl(msg.chat_id)
    await reply(msg, help_home(context), help_markup(context, private), ttl=ttl)


# ---------------------------------------------------------------- callbacks
def _without_button(markup, data: str):
    """The same keyboard minus the button that was just used (None when nothing is left)."""
    if not markup:
        return None
    rows = [[b for b in row if b.callback_data != data] for row in markup.inline_keyboard]
    rows = [r for r in rows if r]
    return InlineKeyboardMarkup(rows) if rows else None


async def _safe_edit(q, text, markup=None):
    try:
        await q.edit_message_text(
            text, parse_mode=ParseMode.HTML, reply_markup=markup, disable_web_page_preview=True
        )
    except BadRequest as e:
        if "not modified" not in str(e).lower():
            raise


async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    parts = q.data.split(":")
    kind = parts[0]
    chat = q.message.chat

    if kind == "noop":
        return await q.answer()

    if kind == "h":  # help pages are open to everyone
        if parts[1] == "home":
            await _safe_edit(q, help_home(context), help_markup(context, chat.type == "private"))
        elif parts[1] in HELP_SECTIONS:
            back = InlineKeyboardMarkup([[Btn("‹ All categories", callback_data="h:home")]])
            await _safe_edit(q, HELP_SECTIONS[parts[1]][1], back)
        return await q.answer()

    if kind == "lg":  # undo buttons in a log channel act on the group they came from
        action, gid = parts[1], int(parts[2])
        if settings(gid)["log_chat"] != chat.id:
            return await q.answer("This channel isn't linked to that group any more.", show_alert=True)
        if not await is_admin(context, gid, q.from_user.id, fresh=True):
            return await q.answer("Only admins of the group can do that.", show_alert=True)
        who = link(q.from_user.id, q.from_user.first_name, q.from_user.username)
        if action == "pack":
            row = db.execute("SELECT pack FROM pack_tokens WHERE token=?", (parts[3],)).fetchone()
            if not row:
                return await q.answer("I don't remember that pack any more - use /unblockpack.", show_alert=True)
            allow_pack(gid, row["pack"])
            await _safe_edit(q, f"{q.message.text_html}\n\n<i>✅ Pack <code>{html.escape(row['pack'])}</code> "
                                f"allowed by {who} - its stickers won't be removed again.</i>",
                             _without_button(q.message.reply_markup, q.data))
            return await q.answer("Pack allowed")
        uid = int(parts[3])
        try:
            if action == "unban":
                await do_unban(context.bot, gid, uid)
                done = "Ban lifted"
            else:
                await do_unmute(context.bot, gid, uid)
                done = "Unmuted"
        except TelegramError as e:
            return await q.answer(f"Couldn't do that: {e}", show_alert=True)
        await _safe_edit(q, f"{q.message.text_html}\n\n<i>{done} by {who}.</i>",
                         _without_button(q.message.reply_markup, q.data))
        return await q.answer(done)

    if not await is_admin(context, chat.id, q.from_user.id):
        return await q.answer("These controls are for chat admins.", show_alert=True)

    if kind == "s":
        if parts[1] == "close":
            await q.answer()
            return await q.message.delete()
        text, markup = panel_view(chat.id, parts[1], chat.title)
        await _safe_edit(q, text, markup)
        return await q.answer()

    if kind == "t" and parts[2] in TOGGLES:
        panel, key = parts[1], parts[2]
        new = 0 if settings(chat.id)[key] else 1
        set_setting(chat.id, key, new)
        text, markup = panel_view(chat.id, panel, chat.title)
        await _safe_edit(q, text, markup)
        return await q.answer("Switched on" if new else "Switched off")

    if kind == "f" and parts[1] in FILTER_COLUMNS and parts[2] in automod.ACTIONS:
        set_setting(chat.id, FILTER_COLUMNS[parts[1]], parts[2])  # punishment buttons
        text, markup = filter_card(chat.id, parts[1])
        await _safe_edit(q, text, markup)
        return await q.answer(f"{category_label(parts[1])}: {ACTION_LABEL[parts[2]]}")

    if kind == "c" and parts[1] in FILTER_COLUMNS:  # cycle a filter's action
        col = FILTER_COLUMNS[parts[1]]
        actions = automod.ACTIONS
        current = settings(chat.id)[col]
        new = actions[(actions.index(current) + 1) % len(actions)] if current in actions else "off"
        set_setting(chat.id, col, new)
        text, markup = panel_view(chat.id, "auto", chat.title)
        await _safe_edit(q, text, markup)
        return await q.answer(f"{category_label(parts[1])}: {ACTION_LABEL[new]}")

    if kind == "la":  # lock / unlock every content type
        value = int(parts[1] == "1")
        for column, *_ in LOCKS.values():
            set_setting(chat.id, column, value)
        text, markup = panel_view(chat.id, "locks", chat.title)
        await _safe_edit(q, text, markup)
        return await q.answer("All content types locked" if value else "All content types unlocked")

    if kind == "v" and parts[2] in CHOICES:
        panel, key, raw = parts[1], parts[2], parts[3]
        match = [(v, label) for v, label in CHOICES[key] if str(v) == raw]
        if not match:
            return await q.answer()
        set_setting(chat.id, key, match[0][0])
        text, markup = panel_view(chat.id, panel, chat.title)
        await _safe_edit(q, text, markup)
        return await q.answer("Saved")

    admin = link(q.from_user.id, q.from_user.first_name, q.from_user.username)
    try:
        if kind == "ub":
            return await on_unban_button(q, context, parts[1])

        if kind == "m":  # undo buttons under moderation notices
            action, uid = parts[1], int(parts[2])
            if action == "unban":
                await do_unban(context.bot, chat.id, uid)
                done = "Ban lifted"
            elif action == "unmute":
                await do_unmute(context.bot, chat.id, uid)
                done = "Unmuted"
            else:
                done = "Warning withdrawn" if remove_last_warn(chat.id, uid) else "No warnings left"
            await _safe_edit(q, f"{q.message.text_html}\n\n<i>{done} by {admin}.</i>")
            return await q.answer(done)

        if kind == "r":  # report actions
            action, mid, uid = parts[1], int(parts[2]), int(parts[3])
            if action == "x":
                await q.answer("Report closed")
                return await q.message.delete()
            if action in ("del", "mute", "ban"):
                await delete(context.bot, chat.id, mid)
            if action == "mute":
                await do_mute(context.bot, chat.id, uid)
            elif action == "ban":
                await do_ban(context.bot, chat.id, uid)
            elif action == "warn":
                db.execute(
                    "INSERT INTO warns VALUES(?,?,?,?)", (chat.id, uid, "Flagged message", time.time())
                )
            done = {
                "del": "message deleted",
                "mute": "author muted",
                "ban": "author banned",
                "warn": f"author warned ({warn_count(chat.id, uid)} of {settings(chat.id)['warn_limit']})",
            }[action]
            await _safe_edit(q, f"🚩 <b>Report resolved</b>\nOutcome: {done}\nHandled by {admin}")
            return await q.answer("Done")
    except TelegramError as e:
        return await q.answer(f"Couldn't complete that: {e}", show_alert=True)
    await q.answer()


# --------------------------------------------------------------------- main
ADMIN_COMMANDS = [
    ("settings", "Open the control panel"),
    ("editdelay", "Set the delay before edited messages are removed"),
    ("mediadelay", "Set the media auto-remove timer"),
    ("nsfw", "Toggle the explicit-media filter"),
    ("gore", "Toggle the gore filter"),
    ("drugs", "Toggle the drug-content filter"),
    ("scan", "Scan the replied media"),
    ("allowedit", "Let a member edit messages"),
    ("revokeedit", "Withdraw a member's edit exemption"),
    ("allowmedia", "Exempt a member's media from removal"),
    ("revokemedia", "Withdraw a member's media exemption"),
    ("allowlist", "List members with exemptions"),
    ("automod", "Auto-moderation panel"),
    ("promo", "Promotion & scam filter on/off"),
    ("dmbait", "DM-baiting filter on/off"),
    ("incest", "Incest filter on/off"),
    ("cuckold", "Cuckold filter on/off"),
    ("sexual", "Sexual-requests filter on/off"),
    ("badwords", "Dirty English words filter on/off"),
    ("gaali", "Hindi maa-behen gaali filter on/off"),
    ("phone", "Phone-number filter on/off"),
    ("antiflood", "Flood control on/off"),
    ("ai", "AI moderation on/off"),
    ("check", "Test how the filters treat a message"),
    ("filterlog", "Recent automatic actions"),
    ("logchannel", "Post every automatic action to a channel"),
    ("stats", "What the bot did in the last 24h"),
    ("blockpack", "Block the replied sticker's pack"),
    ("unblockpack", "Allow a sticker pack again"),
    ("packs", "List blocked sticker packs"),
    ("lock", "Lock a content type (files, videos, links...)"),
    ("unlock", "Unlock a content type"),
    ("locks", "Show content locks"),
    ("block", "Add words or phrases to the blocklist"),
    ("unblock", "Remove a blocklist entry"),
    ("blocklist", "Show the blocklist"),
    ("ban", "Ban a member"),
    ("dban", "Ban a member and delete their message"),
    ("unban", "Lift a ban"),
    ("unbanall", "Lift every ban in the chat"),
    ("kick", "Remove a member from the chat"),
    ("dkick", "Remove a member and delete their message"),
    ("mute", "Mute a member"),
    ("dmute", "Mute a member and delete their message"),
    ("unmute", "Lift a mute"),
    ("warn", "Warn a member"),
    ("dwarn", "Warn a member and delete their message"),
    ("unwarn", "Withdraw the latest warning"),
    ("clearwarns", "Reset a member's warnings"),
    ("warns", "Show a member's warnings"),
    ("whois", "Show a member's profile"),
    ("del", "Delete the replied message"),
    ("purge", "Bulk-delete recent messages"),
    ("purgeuser", "Delete a member's recent messages"),
    ("pin", "Pin the replied message"),
    ("unpin", "Unpin a message"),
    ("setwelcome", "Set the greeting for new members"),
    ("welcome", "Toggle the greeting"),
    ("setrules", "Publish chat rules"),
    ("rules", "Show chat rules"),
    ("id", "Show chat and user IDs"),
    ("help", "Browse all commands"),
]
MEMBER_COMMANDS = [
    ("rules", "Show chat rules"),
    ("report", "Flag a message for the admins"),
    ("warns", "Check your warnings"),
    ("id", "Show chat and user IDs"),
    ("help", "Browse all commands"),
]
PRIVATE_COMMANDS = [("start", "Get started"), ("help", "Browse all commands")]


async def post_init(app: Application):
    """Publish the '/' command menus: a full list for admins, a short one for members."""
    # Load the explicit-media model now, in the background, so the first scan isn't slow.
    asyncio.get_running_loop().run_in_executor(None, vision.load)
    global _log_task
    _log_task = asyncio.get_running_loop().create_task(log_worker(app.bot))
    as_commands = lambda items: [BotCommand(c, d) for c, d in items]  # noqa: E731
    bot = app.bot
    await bot.set_my_commands(as_commands(PRIVATE_COMMANDS), scope=BotCommandScopeAllPrivateChats())
    await bot.set_my_commands(as_commands(MEMBER_COMMANDS), scope=BotCommandScopeAllGroupChats())
    await bot.set_my_commands(
        as_commands(ADMIN_COMMANDS), scope=BotCommandScopeAllChatAdministrators()
    )


def main():
    token = os.environ.get("BOT_TOKEN")
    if not token:
        raise SystemExit("Set the BOT_TOKEN environment variable (get one from @BotFather).")
    # concurrent_updates: a slow media scan no longer holds up every other message.
    app = (
        Application.builder()
        .token(token)
        .post_init(post_init)
        .concurrent_updates(64)
        .build()
    )

    app.add_handler(TypeHandler(Update, track), group=-1)
    groups = filters.ChatType.GROUPS
    # Must be first: every edited message (including edited commands) goes here.
    app.add_handler(MessageHandler(filters.UpdateType.EDITED_MESSAGE & groups, on_edit))

    # First name in each tuple is the public one; the rest are legacy aliases.
    commands = {
        ("start", "help"): cmd_help,
        ("settings", "panel"): cmd_settings,
        ("editdelay", "set_delay", "setdelay"): cmd_editdelay,
        ("mediadelay", "set_delaymedia", "setdelaymedia"): cmd_mediadelay,
        ("nsfw",): cmd_nsfw,
        ("gore",): cmd_gore,
        ("drugs",): cmd_drugs,
        ("scan",): cmd_scan,
        ("allowedit", "auth"): _auth_command(
            "edit", True, "<b>Exemption granted.</b>\n{} can now edit messages freely."
        ),
        ("revokeedit", "unauth"): _auth_command(
            "edit", False, "<b>Exemption withdrawn.</b>\n{}'s edits will be removed again."
        ),
        ("allowmedia", "authmedia", "auth_media"): _auth_command(
            "media", True, "<b>Exemption granted.</b>\nI'll leave {}'s media untouched."
        ),
        ("revokemedia", "unauthmedia", "unauth_media"): _auth_command(
            "media", False, "<b>Exemption withdrawn.</b>\n{}'s media follows the chat rules again."
        ),
        ("allowlist", "authlist"): cmd_allowlist,
        ("automod", "filters"): cmd_automod,
        ("antiflood",): cmd_antiflood,
        ("ai",): cmd_ai,
        **{(FILTER_COMMANDS[cat],): _filter_command(cat) for cat in automod.CATEGORIES},
        ("check",): cmd_check,
        ("filterlog",): cmd_filterlog,
        ("logchannel", "setlog"): cmd_logchannel,
        ("stats", "summary"): cmd_stats,
        ("blockpack",): cmd_blockpack,
        ("unblockpack",): cmd_unblockpack,
        ("packs",): cmd_packs,
        ("lock",): _lock_command(1),
        ("unlock",): _lock_command(0),
        ("locks",): cmd_locks,
        ("block",): cmd_block,
        ("unblock",): cmd_unblock,
        ("blocklist",): cmd_blocklist,
        ("ban",): _mod_command(_ban),
        ("dban",): _mod_command(_ban, also_delete=True),
        ("unban",): cmd_unban,
        ("unbanall", "unban_all"): cmd_unbanall,
        ("kick",): _mod_command(_kick),
        ("dkick",): _mod_command(_kick, also_delete=True),
        ("mute",): _mod_command(_mute),
        ("dmute",): _mod_command(_mute, also_delete=True),
        ("unmute",): cmd_unmute,
        ("warn",): _mod_command(_warn),
        ("dwarn",): _mod_command(_warn, also_delete=True),
        ("unwarn",): cmd_unwarn,
        ("clearwarns", "resetwarns"): cmd_clearwarns,
        ("warns",): cmd_warns,
        ("whois", "info"): cmd_whois,
        ("del",): cmd_del,
        ("purge",): cmd_purge,
        ("purgeuser",): cmd_purgeuser,
        ("pin",): cmd_pin,
        ("unpin",): cmd_unpin,
        ("setwelcome",): cmd_setwelcome,
        ("welcome",): cmd_welcome,
        ("setrules",): cmd_setrules,
        ("rules",): cmd_rules,
        ("report",): cmd_report,
        ("id",): cmd_id,
    }
    for names, handler in commands.items():
        app.add_handler(CommandHandler(list(names), handler))
    app.add_handler(CallbackQueryHandler(on_button))

    app.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS & groups, on_join))
    app.add_handler(MessageHandler(filters.StatusUpdate.LEFT_CHAT_MEMBER & groups, on_leave))
    app.add_handler(
        MessageHandler(filters.UpdateType.MESSAGE & groups & ~filters.StatusUpdate.ALL, on_message)
    )

    app.job_queue.run_repeating(sweep, interval=3, first=3)
    app.job_queue.run_daily(daily_report, time=DAILY_REPORT_AT)
    log.info("Bot started")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
