"""Plays /unbanall against a pretend Telegram: python test_unban.py"""
import asyncio
import json
import os
import tempfile
import time

os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test.db")

import bot as guard  # noqa: E402
from telegram import Update  # noqa: E402
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, TypeHandler  # noqa: E402
from telegram.request import BaseRequest  # noqa: E402

CHAT, OWNER, HELPER, MEMBER, BOT = -100500, 1, 2, 3, 99
RIGHTS = dict.fromkeys(
    ("can_be_edited is_anonymous can_manage_chat can_delete_messages can_manage_video_chats "
     "can_promote_members can_change_info can_invite_users can_post_stories can_edit_stories "
     "can_delete_stories").split(), False)


class Telegram(BaseRequest):
    """Answers like the Bot API and remembers what was asked."""
    read_timeout = 5

    def __init__(self):
        self.calls, self.banned, self.rights, self.busy, self.sent = [], set(), {BOT}, 0, 100
        self.lost, self.offline = False, 0

    async def initialize(self): pass
    async def shutdown(self): pass

    def member(self, uid):
        user = {"id": uid, "is_bot": uid == BOT, "first_name": f"P{uid}"}
        if uid == OWNER:
            return {"status": "creator", "user": user, "is_anonymous": False}
        if uid in (HELPER, BOT):
            return {"status": "administrator", "user": user, **RIGHTS,
                    "can_restrict_members": uid in self.rights}
        if uid in self.banned:
            return {"status": "kicked", "user": user, "until_date": 0}
        return {"status": "left" if uid > 50 else "member", "user": user}

    async def do_request(self, url, method, request_data=None, **_):
        name, p = url.rsplit("/", 1)[1], request_data.parameters if request_data else {}
        self.calls.append((name, p))
        bad = lambda code, text, **x: (code, json.dumps(  # noqa: E731
            {"ok": False, "error_code": code, "description": text, **x}).encode())
        res = True
        if name == "getMe":
            res = {"id": BOT, "is_bot": True, "first_name": "Guard", "username": "guard_bot"}
        elif name == "getChatAdministrators":
            res = [self.member(OWNER), self.member(HELPER), self.member(BOT)]
        elif name == "getChatMember":
            uid = p["user_id"]
            if uid == 777:
                return bad(400, "Bad Request: PARTICIPANT_ID_INVALID")
            if uid > 1000 and self.lost:
                return bad(400, "Bad Request: member list is inaccessible")
            if uid > 1000 and self.busy:
                self.busy -= 1
                return bad(429, "Too Many Requests", parameters={"retry_after": 0})
            if uid > 1000 and self.offline:
                self.offline -= 1
                raise guard.NetworkError("no connection")
            res = self.member(uid)
        elif name == "unbanChatMember":
            assert p["only_if_banned"], "without this, members would be thrown out"
            self.banned.discard(p["user_id"])
        elif name == "banChatMember":
            self.banned.add(p["user_id"])
        elif name in ("sendMessage", "editMessageText"):
            self.sent += name == "sendMessage"
            res = {"message_id": p.get("message_id") or self.sent, "date": 1, "text": p["text"],
                   "chat": {"id": CHAT, "type": "supergroup", "title": "Test"}}
        return 200, json.dumps({"ok": True, "result": res}).encode()

    def named(self, name):
        return [p for n, p in self.calls if n == name]


async def main():
    tg, n = Telegram(), 0
    app = Application.builder().token("1:x").request(tg).get_updates_request(tg).build()
    app.add_handler(TypeHandler(Update, guard.track), group=-1)
    app.add_handler(CommandHandler(["unbanall"], guard.cmd_unbanall))
    app.add_handler(CommandHandler(["unban"], guard.cmd_unban))
    app.add_handler(CommandHandler(["ban"], guard._mod_command(guard._ban)))
    app.add_handler(CallbackQueryHandler(guard.on_button))
    await app.initialize()
    chat = {"id": CHAT, "type": "supergroup", "title": "Test"}
    person = lambda uid: {"id": uid, "is_bot": False, "first_name": f"P{uid}"}  # noqa: E731

    async def feed(**kw):
        nonlocal n
        n += 1
        await app.process_update(Update.de_json({"update_id": n, **kw}, app.bot))

    async def say(uid, text, **kw):
        cmd = text.split()[0]
        await feed(message={"message_id": n + 1, "date": 1, "chat": chat, "from": person(uid), "text": text,
                            "entities": [{"type": "bot_command", "offset": 0, "length": len(cmd)}], **kw})
        return tg.named("sendMessage")[-1]["text"]

    async def press(uid, data, mid=None):
        await feed(callback_query={"id": "1", "from": person(uid), "chat_instance": "1", "data": data,
                                   "message": {"message_id": mid or tg.sent, "date": 1, "chat": chat, "text": "x"}})
        return tg.named("answerCallbackQuery")[-1].get("text")

    async def finished():
        for _ in range(400):
            if not guard._unban_runs:
                return tg.named("editMessageText")[-1]["text"]
            await asyncio.sleep(0.02)
        raise AssertionError("never finished")

    async def status(uid, old, new):
        full = lambda st: {"status": st, "user": person(uid), **({"until_date": 0} if st == "kicked" else {})}  # noqa: E731
        await feed(chat_member={"chat": chat, "from": person(OWNER), "date": 1,
                                "old_chat_member": full(old), "new_chat_member": full(new)})

    listed = lambda: {r["user_id"] for r in guard.db.execute("SELECT user_id FROM bans")}  # noqa: E731
    guard.UNBAN_PAUSE = 0.01

    # Bans by anybody are remembered, unbans are forgotten.
    await status(2001, "member", "kicked")
    await status(2002, "member", "kicked")
    await status(2002, "kicked", "left")
    assert listed() == {2001}
    await say(OWNER, "/ban 2003 spam")
    assert listed() == {2001, 2003}
    await say(OWNER, "/unban 2003")
    assert listed() == {2001} and 2003 not in tg.banned

    # Old bans, made before there was a list, are found among the people I know.
    guard.db.execute("INSERT INTO users VALUES('old', 3001, 'Old')")
    guard.db.execute("INSERT INTO users VALUES('gone', 777, 'Gone')")
    guard.log_filter(CHAT, 3002, "Logged", "nsfw", "x", "ban")
    guard.db.executemany("INSERT INTO msglog VALUES(?,?,?,?)", [(CHAT, 9000 + i, 5000 + i, 1) for i in range(23)])
    tg.banned = {2001, 3001, 3002, 5004}

    # Who may do it.
    assert "reserved for chat admins" in await say(MEMBER, "/unbanall")
    assert "Only admins who may ban" in await say(HELPER, "/unbanall")
    tg.rights.discard(BOT)
    assert "Ban users" in await say(OWNER, "/unbanall")
    tg.rights.add(BOT)
    ask = await say(OWNER, "/unbanall")
    assert "Lift every ban" in ask and "Bans on my list: 1" in ask, ask
    assert "Lift every ban" in await say(OWNER, "/unban all")
    assert "chat admins" in await press(MEMBER, "ub:go")
    assert "may ban members" in await press(HELPER, "ub:go")
    assert len(tg.banned) == 4, "nothing may happen before the button"

    # The whole run, with Telegram asking to slow down and the network failing once.
    tg.busy, tg.offline = 2, 1
    guard.set_setting(CHAT, "log_chat", -100900)
    mid = tg.sent
    assert guard.db.execute("SELECT 1 FROM pending WHERE message_id=?", (mid,)).fetchone()
    assert await press(OWNER, "ub:go") == "Started"
    assert not guard.db.execute("SELECT 1 FROM pending WHERE message_id=?", (mid,)).fetchone()
    assert "already" in await press(OWNER, "ub:go", mid)
    end = await finished()
    assert "All done" in end and "Bans lifted: 4" in end and "Couldn't" not in end, end
    assert not tg.banned and not listed()
    assert {p["user_id"] for p in tg.named("unbanChatMember")} == {2003, 2001, 3001, 3002, 5004}
    assert guard.db.execute("SELECT 1 FROM pending WHERE message_id=?", (mid,)).fetchone()
    log = guard._log_queue.get_nowait()
    assert log[1] == -100900 and "All bans lifted" in log[2] and "3001" in log[2]

    # Rights lost in the middle: say so and keep the list.
    tg.banned = {2001}
    guard.remember_ban(CHAT, 2001, "A")
    await say(OWNER, "/unbanall")
    tg.lost = True
    await press(OWNER, "ub:go")
    end = await finished()
    assert "didn't go through" in end and "inaccessible" in end and listed() == {2001}, end
    tg.lost = False

    # Stop.
    guard.UNBAN_PAUSE = 0.2
    await say(OWNER, "/unbanall")
    await press(OWNER, "ub:go")
    await press(OWNER, "ub:stop")
    end = await finished()
    assert "Stopped" in end and tg.banned == {2001}, end

    # Cancel leaves everything as it is.
    tg.banned = {2001}
    await say(OWNER, "/unbanall")
    await press(OWNER, "ub:no")
    assert tg.named("deleteMessage") and tg.banned == {2001} and not guard._unban_runs

    # An anonymous admin gets the question; the person pressing the button is checked.
    assert "Lift every ban" in await say(1087968824, "/unbanall", sender_chat=chat)
    print("unban all: everything passed")


if __name__ == "__main__":
    start = time.time()
    asyncio.run(main())
    print(f"{time.time() - start:.1f}s")
