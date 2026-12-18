import asyncio
import json
import secrets
import time
from contextlib import asynccontextmanager

import aiosqlite

from game import draw, require

SCHEMA = """
PRAGMA foreign_keys=ON;
PRAGMA journal_mode=WAL;
PRAGMA secure_delete=ON;
CREATE TABLE IF NOT EXISTS games (
 id INTEGER PRIMARY KEY AUTOINCREMENT, host INTEGER NOT NULL,
 title TEXT NOT NULL, budget TEXT NOT NULL, invite TEXT UNIQUE NOT NULL,
 phase TEXT NOT NULL DEFAULT 'open', revision INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS players (
 game INTEGER REFERENCES games ON DELETE CASCADE, uid INTEGER NOT NULL,
 name TEXT NOT NULL, name_key TEXT NOT NULL, wishes TEXT NOT NULL, avoid TEXT NOT NULL,
 bought INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(game,uid), UNIQUE(game,name_key)
);
CREATE INDEX IF NOT EXISTS by_user ON players(uid);
CREATE TABLE IF NOT EXISTS exclusions (
 game INTEGER, a INTEGER, b INTEGER, PRIMARY KEY(game,a,b), CHECK(a<b),
 FOREIGN KEY(game,a) REFERENCES players(game,uid) ON DELETE CASCADE,
 FOREIGN KEY(game,b) REFERENCES players(game,uid) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS pairs (
 game INTEGER, giver INTEGER, receiver INTEGER,
 PRIMARY KEY(game,giver), UNIQUE(game,receiver), CHECK(giver<>receiver),
 FOREIGN KEY(game,giver) REFERENCES players(game,uid) ON DELETE CASCADE,
 FOREIGN KEY(game,receiver) REFERENCES players(game,uid) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS queue (
 id INTEGER PRIMARY KEY AUTOINCREMENT, game INTEGER REFERENCES games ON DELETE CASCADE,
 uid INTEGER NOT NULL, kind TEXT NOT NULL, attempts INTEGER DEFAULT 0, due REAL DEFAULT 0,
 progress INTEGER NOT NULL DEFAULT 0,
 UNIQUE(game,uid,kind)
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value INTEGER);
INSERT OR IGNORE INTO settings VALUES ('paused',0);
"""


def token():
    return secrets.token_urlsafe(16)


class Store:
    def __init__(self, path, owner=0):
        self.path = path
        self.owner = owner
        self.lock = asyncio.Lock()

    async def open(self):
        self.db = await aiosqlite.connect(self.path, isolation_level=None)
        self.db.row_factory = aiosqlite.Row
        await self.db.executescript(SCHEMA)

    async def close(self):
        await self.db.close()

    @asynccontextmanager
    async def transaction(self):
        async with self.lock:
            await self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
                await self.db.commit()
            except BaseException:
                await self.db.rollback()
                raise

    async def rows(self, sql, *args):
        async with self.db.execute(sql, args) as cur:
            return [dict(row) for row in await cur.fetchall()]

    async def one(self, sql, *args):
        rows = await self.rows(sql, *args)
        return rows[0] if rows else None

    async def _game(self, gid):
        g = await self.one("SELECT * FROM games WHERE id=?", gid)
        require(g, "Игра не найдена.")
        return g

    async def _host(self, gid, uid):
        g = await self._game(gid)
        require(g["host"] == uid)
        return g

    async def _touch(self, gid):
        await self.db.execute("UPDATE games SET revision=revision+1 WHERE id=?", (gid,))

    async def _paused(self):
        return (await self.one("SELECT value FROM settings WHERE key='paused'"))["value"]

    async def admin(self, uid, paused=None):
        require(uid == self.owner)
        async with self.transaction():
            if paused is not None:
                await self.db.execute("UPDATE settings SET value=? WHERE key='paused'", (int(paused),))
            return await self._paused()

    async def create(self, uid, title, budget):
        async with self.transaction():
            require(not await self._paused() or uid == self.owner, "Создание новых игр временно приостановлено.")
            cur = await self.db.execute(
                "INSERT INTO games(host,title,budget,invite) VALUES(?,?,?,?)", (uid, title, budget, token()))
            return cur.lastrowid

    async def games(self, uid, admin=False):
        async with self.lock:
            if admin:
                require(uid == self.owner)
                return await self.rows("SELECT id,title,phase FROM games ORDER BY id DESC")
            return await self.rows("""SELECT id,title,phase FROM games WHERE host=? OR
                id IN (SELECT game FROM players WHERE uid=?) ORDER BY id DESC""", uid, uid)

    async def by_link(self, code):
        async with self.lock:
            row = await self.one("SELECT id FROM games WHERE invite=?", code)
            require(row, "Ссылка устарела. Попросите организатора прислать новую.")
            return row["id"]

    async def view(self, gid, uid, code=None, admin=False):
        async with self.lock:
            g = await self._game(gid)
            if admin:
                require(uid == self.owner)
                return {k: g[k] for k in ("id", "title", "phase", "revision")}
            member = await self.one("SELECT * FROM players WHERE game=? AND uid=?", gid, uid)
            host = g["host"] == uid
            require(host or member or (code == g["invite"] and g["phase"] == "open"),
                    "Набор закрыт или ссылка устарела.")
            g.update(member=member, is_host=host)
            if host:
                g["players"] = await self.rows(
                    "SELECT uid,name,bought FROM players WHERE game=? ORDER BY rowid", gid)
                g["bans"] = [(r["a"], r["b"]) for r in await self.rows(
                    "SELECT a,b FROM exclusions WHERE game=?", gid)]
            return g

    async def register(self, gid, uid, code, name, wishes, avoid):
        async with self.transaction():
            g = await self._game(gid)
            current = await self.one("SELECT uid FROM players WHERE game=? AND uid=?", gid, uid)
            require(g["phase"] == "open" and (current or g["host"] == uid or code == g["invite"]),
                    "Набор закрыт или ссылка изменилась.")
            key = " ".join(name.casefold().split())
            require(key and len(name) <= 48, "Введите имя до 48 символов.")
            require(not await self.one("SELECT 1 FROM players WHERE game=? AND name_key=? AND uid<>?",
                                       gid, key, uid), "Имя занято. Добавьте фамилию или ник.")
            await self.db.execute("""INSERT INTO players(game,uid,name,name_key,wishes,avoid)
                VALUES(?,?,?,?,?,?) ON CONFLICT(game,uid) DO UPDATE SET name=excluded.name,
                name_key=excluded.name_key,wishes=excluded.wishes,avoid=excluded.avoid""",
                (gid, uid, name, key, json.dumps(wishes, ensure_ascii=False), avoid))
            await self._touch(gid)

    async def change(self, gid, uid, action, arg=None):
        async with self.transaction():
            g = await self._game(gid)
            require(g["phase"] in ("open", "closed"), "Состав уже зафиксирован.")
            if action != "leave":
                require(g["host"] == uid)
            if action in ("leave", "remove"):
                target = uid if action == "leave" else arg
                result = await self.db.execute("DELETE FROM players WHERE game=? AND uid=?", (gid, target))
                require(result.rowcount)
                if action == "remove":
                    await self.db.execute("UPDATE games SET invite=? WHERE id=?", (token(), gid))
            elif action == "exclude":
                a, b = sorted(arg)
                require(a != b)
                for u in (a, b):
                    require(await self.one("SELECT 1 FROM players WHERE game=? AND uid=?", gid, u))
                await self.db.execute("INSERT OR IGNORE INTO exclusions VALUES(?,?,?)", (gid, a, b))
            elif action == "allow":
                await self.db.execute("DELETE FROM exclusions WHERE game=? AND a=? AND b=?", (gid, *sorted(arg)))
            elif action in ("open", "closed"):
                await self.db.execute("UPDATE games SET phase=? WHERE id=?", (action, gid))
            elif action == "rotate":
                await self.db.execute("UPDATE games SET invite=? WHERE id=?", (token(), gid))
            elif action in ("budget", "title"):
                await self.db.execute(f"UPDATE games SET {action}=? WHERE id=?", (arg, gid))
            else:
                require(False)
            await self._touch(gid)

    async def distribute(self, gid, uid, revision):
        async with self.transaction():
            g = await self._host(gid, uid)
            require(g["phase"] in ("open", "closed"), "Жеребьёвка уже состоялась или игра закрыта.")
            require(g["revision"] == revision, "Состав или настройки изменились. Проверьте список ещё раз.")
            users = [p["uid"] for p in await self.rows("SELECT uid FROM players WHERE game=?", gid)]
            bans = [(r["a"], r["b"]) for r in await self.rows("SELECT a,b FROM exclusions WHERE game=?", gid)]
            pairs = await asyncio.to_thread(draw, users, bans)
            await self.db.executemany("INSERT INTO pairs VALUES(?,?,?)",
                                      [(gid, u, v) for u, v in pairs.items()])
            await self.db.executemany("INSERT INTO queue(game,uid,kind) VALUES(?,?,'result')",
                                      [(gid, u) for u in users])
            await self.db.execute("UPDATE games SET phase='drawn' WHERE id=?", (gid,))
            await self._touch(gid)

    async def result(self, gid, uid):
        async with self.lock:
            row = await self.one("""SELECT g.title,g.budget,p.name,p.wishes,p.avoid,s.bought
                FROM games g JOIN pairs x ON g.id=x.game
                JOIN players p ON p.game=g.id AND p.uid=x.receiver
                JOIN players s ON s.game=g.id AND s.uid=x.giver
                WHERE g.id=? AND x.giver=? AND g.phase='drawn'""", gid, uid)
            require(row, "У вас нет результата в этой игре.")
            return row

    async def purchase(self, gid, uid, value):
        async with self.transaction():
            result = await self.db.execute("""UPDATE players SET bought=? WHERE game=? AND uid=?
                AND game IN (SELECT id FROM games WHERE phase='drawn')""", (int(value), gid, uid))
            require(result.rowcount)

    async def end(self, gid, uid, revision, cancel=False, admin=False):
        async with self.transaction():
            g = await self._game(gid)
            require((admin and uid == self.owner and cancel) or g["host"] == uid)
            require(g["revision"] == revision and g["phase"] in ("open", "closed", "drawn"))
            require(cancel or g["phase"] == "drawn")
            if not cancel:
                require(not await self.one("SELECT 1 FROM queue WHERE game=?", gid),
                        "Рассылка ещё идёт. Дождитесь её окончания.")
            phase = "cancelled" if cancel else "finished"
            await self.db.execute("DELETE FROM queue WHERE game=?", (gid,))
            if cancel:
                await self.db.execute("""INSERT INTO queue(game,uid,kind)
                    SELECT game,uid,'cancel' FROM players WHERE game=? UNION SELECT id,host,'cancel'
                    FROM games WHERE id=?""", (gid, gid))
            await self.db.execute("DELETE FROM pairs WHERE game=?", (gid,))
            await self.db.execute("DELETE FROM exclusions WHERE game=?", (gid,))
            await self.db.execute("UPDATE players SET wishes='[]',avoid='' WHERE game=?", (gid,))
            await self.db.execute("UPDATE games SET phase=?,revision=revision+1 WHERE id=?", (phase, gid))

    async def next_job(self):
        async with self.lock:
            return await self.one("""SELECT q.*,g.title,g.host,p.name FROM queue q JOIN games g ON g.id=q.game
                LEFT JOIN players p ON p.game=q.game AND p.uid=q.uid
                WHERE q.due<=? ORDER BY q.id LIMIT 1""", time.time())

    async def finish_job(self, job, delay=None):
        async with self.lock:
            if delay is None:
                await self.db.execute("DELETE FROM queue WHERE id=?", (job["id"],))
            else:
                await self.db.execute("UPDATE queue SET due=?,attempts=attempts+1 WHERE id=?",
                                      (time.time() + delay, job["id"]))

    async def record_sent(self, job, progress):
        async with self.lock:
            cur = await self.db.execute("UPDATE queue SET progress=?,attempts=0 WHERE id=?",
                                        (progress, job["id"]))
            require(cur.rowcount)
            job["attempts"] = 0
            job["progress"] = progress
