"""事项与来源、变更、资料以及跟进状态均在同一个 SQLite 事务中维护。"""

from datetime import datetime
import re
import unicodedata
from difflib import SequenceMatcher
from urllib.parse import urlsplit

from ..agenda import appointment, valid_interval

SCHEMA = """
CREATE TABLE IF NOT EXISTS task_events(id INTEGER PRIMARY KEY, task_id INTEGER NOT NULL REFERENCES todos ON DELETE CASCADE,
 mail_id INTEGER REFERENCES mail ON DELETE CASCADE, action TEXT NOT NULL, quote TEXT NOT NULL, due TEXT NOT NULL DEFAULT '',
 UNIQUE(task_id,mail_id,action));
CREATE TABLE IF NOT EXISTS task_candidates(mail_id INTEGER NOT NULL REFERENCES mail ON DELETE CASCADE,
 task_id INTEGER NOT NULL REFERENCES todos ON DELETE CASCADE, PRIMARY KEY(mail_id,task_id));
CREATE TABLE IF NOT EXISTS task_resources(id INTEGER PRIMARY KEY,task_id INTEGER NOT NULL REFERENCES todos ON DELETE CASCADE,
 kind TEXT NOT NULL, location TEXT NOT NULL, UNIQUE(task_id,kind,location));
CREATE TABLE IF NOT EXISTS sync_state(channel TEXT,account TEXT,kind TEXT,target TEXT,name TEXT,
 baseline REAL NOT NULL, anchor TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '', checked REAL NOT NULL DEFAULT 0,
 PRIMARY KEY(channel,account,kind,target));
CREATE TABLE IF NOT EXISTS scan_pages(channel TEXT,account TEXT,kind TEXT,target TEXT,upper REAL,newest TEXT,cursor INTEGER,
 PRIMARY KEY(channel,account,kind,target));
CREATE TABLE IF NOT EXISTS task_sequence(singleton INTEGER PRIMARY KEY CHECK(singleton=1),last_id INTEGER NOT NULL);
"""


def upgrade(db):
    db.executescript(SCHEMA)
    db.execute("INSERT OR IGNORE INTO task_sequence VALUES(1,(SELECT COALESCE(MAX(id),0) FROM todos))")
    for table, fields in {
        "mail": {
            "origin": "TEXT NOT NULL DEFAULT 'live'",
            "author": "TEXT NOT NULL DEFAULT ''",
            "retry_after": "REAL NOT NULL DEFAULT 0",
        },
        "task_candidates": {
            "remind": "TEXT NOT NULL DEFAULT ''",
            "state": "TEXT NOT NULL DEFAULT 'revised'",
            "quote": "TEXT NOT NULL DEFAULT ''",
            "due": "TEXT NOT NULL DEFAULT ''",
        },
        "todos": {
            "follow": "TEXT NOT NULL DEFAULT ''",
            "starts": "TEXT NOT NULL DEFAULT ''",
            "ends": "TEXT NOT NULL DEFAULT ''",
            "remind": "TEXT NOT NULL DEFAULT ''",
            "follow_origin": "TEXT NOT NULL DEFAULT ''",
            "follow_note": "TEXT NOT NULL DEFAULT ''",
            "follow_locked": "INTEGER NOT NULL DEFAULT 0",
        },
    }.items():
        cols = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
        for key, decl in fields.items():
            if key not in cols:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {key} {decl}")
    db.execute("""INSERT OR IGNORE INTO task_events(task_id,mail_id,action,quote,due)
                  SELECT id,mail_id,'创建',quote,due FROM todos""")


def next_task_id(db):
    # 用户清空邮箱后，旧对话中的来源链接不得重新指向后来创建的无关事项。
    return db.execute(
        "UPDATE task_sequence SET last_id=last_id+1 WHERE singleton=1 RETURNING last_id"
    ).fetchone()[0]


def links(db, tid, text):
    for url in re.findall(r'https?://[^\s<>"「」\u3000-\u9fff]+', text)[:16]:
        url = url.rstrip(".,;!?，。；！）)")
        if urlsplit(url).hostname:
            db.execute(
                "INSERT OR IGNORE INTO task_resources(task_id,kind,location) VALUES(?,?,?)",
                (tid, "网页", url),
            )


def apply_change(db, task, r, quote, due, *, drop=False):
    action = "取消" if drop else "变更"
    db.execute(
        "INSERT OR IGNORE INTO task_events(task_id,mail_id,action,quote,due) VALUES(?,?,?,?,?)",
        (task, r["id"], action, quote, due),
    )
    # 日期变更会撤销基于旧日期的提醒，无法解析的新时间留给主人核对。
    slot = (
        appointment(due or quote, r["stamp"])
        if r["channel"] == "QQ" or re.search(r"20\d{2}[-/.年]", quote)
        else None
    )
    db.execute(
        "UPDATE todos SET status=?,due=?,starts=?,ends=?,remind='' WHERE id=?",
        ("cancelled" if drop else "open", due or quote[:100], *(slot or ("", "")), task),
    )
    links(db, task, r["text"])


def subject_match(a, b):
    def words(s):
        s = unicodedata.normalize("NFKC", s).casefold()
        return re.sub(
            r"(?:上|本|这|下下|下)?(?:周|星期)[一二三四五六日天]|今天|明天|后天|上午|下午|晚上|\d+[:：]\d+|请你|麻烦|记得|需要|提交|发给我|交一下|时间|截止|星期|本次|下次|通知",
            " ",
            s,
        )

    a, b = words(a), words(b)
    blocks = SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks()
    return any(len(re.sub(r"[^a-z\u3400-\u9fff]", "", a[x.a : x.a + x.size])) >= 2 for x in blocks)


class TaskLedger:
    def ingest(self, db, rows, tasks):
        for r in sorted(rows, key=lambda item: (item["stamp"], item["id"])):
            rid, body = r["id"], r["text"]
            if db.execute("SELECT processed FROM mail WHERE id=?", (rid,)).fetchone()[0]:
                continue
            found = [t for t in tasks if t["source"] == rid]
            for t in found:
                if not t["quote"] or t["quote"] not in body or (t["due"] and t["due"] not in body):
                    continue
                cur = db.execute(
                    "INSERT OR IGNORE INTO todos(id,mail_id,title,quote,due,ownership,follow) VALUES(?,?,?,?,?,?,?)",
                    (next_task_id(db), rid, t["title"], t["quote"], t["due"], t["ownership"], ""),
                )
                if not cur.rowcount:
                    continue
                tid = cur.lastrowid
                db.execute(
                    "INSERT INTO task_events(task_id,mail_id,action,quote,due) VALUES(?,?,'创建',?,?)",
                    (tid, rid, t["quote"], t["due"]),
                )
                slot = (
                    appointment(t["due"] or t["quote"], r["stamp"])
                    if r["channel"] == "QQ" or re.search(r"20\d{2}[-/.年]", body)
                    else None
                )
                if slot:
                    db.execute("UPDATE todos SET starts=?,ends=? WHERE id=?", (*slot, tid))
                links(db, tid, body)

    def related_work(self, scopes, tid):
        """从同一会话寻找有明确主题重叠的文件消息及链接，只作为可选关联。"""
        with self.db() as db:
            task = self._task(db, scopes, tid)
            events = {r[0] for r in db.execute("SELECT mail_id FROM task_events WHERE task_id=?", (tid,))}
            result = []
            for r in db.execute(
                """SELECT id,text FROM mail WHERE channel=? AND account=? AND kind=? AND target=?
                    ORDER BY id DESC LIMIT 250""",
                tuple(task[k] for k in ("channel", "account", "kind", "target")),
            ):
                if (
                    r["id"] not in events
                    and (
                        "http" in r["text"]
                        or re.search(r"\[file|模板|\.docx?|\.pdf|参考资料|\.xlsx?", r["text"], re.I)
                    )
                    and subject_match(task["title"] + " " + task["quote"], r["text"])
                ):
                    result.append({"id": r["id"], "text": r["text"][:180]})
            return result

    def link_source(self, scopes, tid, mid):
        r = self.source(scopes, mid)
        with self.db() as db:
            t = self._task(db, scopes, tid)
            if (r["channel"], r["account"]) != (t["channel"], t["account"]):
                raise ValueError("资料与事项来自不同账号。")
            db.execute(
                "INSERT OR IGNORE INTO task_events(task_id,mail_id,action,quote) VALUES(?,?,'关联资料',?)",
                (tid, mid, r["text"][:200]),
            )
            links(db, tid, r["text"])

    def _task(self, db, scopes, tid):
        where, params = self.scope(scopes)
        row = db.execute(
            f"""SELECT t.*,m.channel,m.account,m.kind,m.target,m.name,m.sender,m.remote_id
            FROM todos t JOIN mail m ON t.mail_id=m.id WHERE {where} AND t.id=?""",
            (*params, tid),
        ).fetchone()
        if not row:
            raise ValueError("所选账号中没有这件事项。")
        return dict(row)

    def details(self, scopes, tid):
        with self.db() as db:
            row = self._task(db, scopes, tid)
            row["events"] = [
                dict(x)
                for x in db.execute(
                    """SELECT e.action,e.quote,e.due,m.id,m.channel,m.account,
                m.kind,m.target,m.name,m.sender,m.author,m.remote_id,m.stamp,m.origin,m.direction,m.text
                FROM task_events e JOIN mail m ON m.id=e.mail_id WHERE e.task_id=? ORDER BY m.stamp,m.id""",
                    (tid,),
                )
            ]
            row["resources"] = [
                dict(x)
                for x in db.execute("SELECT * FROM task_resources WHERE task_id=? ORDER BY id", (tid,))
            ]
            row["suggested"] = self.related_work(scopes, tid)
            return row

    def candidates(self, scopes):
        where, params = self.scope(scopes)
        with self.db() as db:
            return [
                dict(r)
                for r in db.execute(
                    f"""SELECT c.mail_id,c.task_id,c.state,m.text,m.channel,m.account,m.target,m.name,t.title
                   FROM task_candidates c JOIN mail m ON m.id=c.mail_id JOIN todos t ON t.id=c.task_id
                   WHERE {where} ORDER BY c.mail_id,c.task_id""",
                    params,
                )
            ]

    def resolve_change(self, scopes, mid, tid):
        r = self.source(scopes, mid)
        with self.db() as db:
            choices = [
                x[0] for x in db.execute("SELECT task_id FROM task_candidates WHERE mail_id=?", (mid,))
            ]
            if not choices:
                raise ValueError("这条变更已经处理。")
            if tid is not None:
                task = self._task(db, scopes, tid)
                if tid not in choices:
                    raise ValueError("这件事项不在候选列表中。")
                plan = db.execute(
                    "SELECT * FROM task_candidates WHERE mail_id=? AND task_id=?", (mid, tid)
                ).fetchone()
                apply_change(
                    db,
                    tid,
                    r,
                    plan["quote"] or r["text"][:550],
                    plan["due"],
                    drop=plan["state"] == "cancelled",
                )
                if plan["state"] == "revised" and not task["follow_locked"] and plan["remind"]:
                    db.execute(
                        "UPDATE todos SET remind=?,follow_origin='本地模型',follow_note='已核对所指事项，模型重新安排提醒' WHERE id=?",
                        (plan["remind"], tid),
                    )
            else:
                cur = db.execute(
                    "INSERT INTO todos(id,mail_id,title,quote,due,ownership) VALUES(?,?,?,?,'','uncertain')",
                    (next_task_id(db), mid, r["text"][:100], r["text"][:240]),
                )
                db.execute(
                    "INSERT INTO task_events(task_id,mail_id,action,quote) VALUES(?,?,'创建',?)",
                    (cur.lastrowid, mid, r["text"][:240]),
                )
            db.execute("DELETE FROM task_candidates WHERE mail_id=?", (mid,))

    def edit_task(self, scopes, tid, *, follow, starts, ends, remind):
        if follow not in ("", "待我回复", "等对方回复"):
            raise ValueError("未知跟进状态。")
        if starts or ends:
            starts, ends = valid_interval(starts, ends)
        if remind:
            try:
                parsed = datetime.fromisoformat(remind)
                if parsed.tzinfo is not None:
                    raise ValueError()
                remind = parsed.isoformat(timespec="minutes")
            except (ValueError, TypeError):
                raise ValueError("提醒时间无效。") from None
        with self.db() as db:
            self._task(db, scopes, tid)
            db.execute(
                "UPDATE todos SET follow=?,starts=?,ends=?,remind=?,follow_origin='主人设置',follow_note='',follow_locked=1 WHERE id=?",
                (follow, starts, ends, remind, tid),
            )

    def resume_planning(self, scopes, tid):
        with self.db() as db:
            t = self._task(db, scopes, tid)
            db.execute("UPDATE todos SET follow_locked=0,follow_origin='',follow_note='' WHERE id=?", (tid,))
            last = db.execute(
                "SELECT m.id FROM task_events e JOIN mail m ON m.id=e.mail_id WHERE e.task_id=? ORDER BY m.stamp DESC,m.id DESC LIMIT 1",
                (tid,),
            ).fetchone()
            db.execute("UPDATE mail SET processed=0 WHERE id=?", (last[0] if last else t["mail_id"],))

    def follow_context(self, r):
        key = tuple(r[k] for k in ("channel", "account", "kind", "target"))
        with self.db() as db:
            tasks = [
                dict(x)
                for x in db.execute(
                    """SELECT t.id,t.title,t.quote,t.follow,t.due,t.follow_locked FROM todos t JOIN mail m ON m.id=t.mail_id WHERE
               (m.channel,m.account,m.kind,m.target)=(?,?,?,?) AND t.status='open' AND m.stamp<=? ORDER BY t.id DESC LIMIT 24""",
                    (*key, r["stamp"]),
                )
            ]
            messages = [
                dict(x)
                for x in db.execute(
                    """SELECT direction,substr(text,1,500) AS text FROM mail WHERE
                (channel,account,kind,target)=(?,?,?,?) AND (stamp<? OR stamp=? AND id<?) ORDER BY stamp DESC,id DESC LIMIT 6""",
                    (*key, r["stamp"], r["stamp"], r["id"]),
                )
            ][::-1]
            return {"tasks": tasks, "messages": messages}

    def apply_followups(self, db, r, plans):
        for p in plans:
            if p["source"] != r["id"] or not p["quote"] or p["quote"] not in r["text"]:
                continue
            if db.execute("SELECT 1 FROM task_candidates WHERE mail_id=? LIMIT 1", (r["id"],)).fetchone():
                continue
            mode = p["state"]
            key = tuple(r[k] for k in ("channel", "account", "kind", "target"))
            choices = p.get("candidates", [])
            if mode in ("revised", "cancelled") or (mode == "review" and choices):
                possible = [
                    x["id"]
                    for x in self.follow_context(r)["tasks"]
                    if x["id"] in set(choices or ([p["for"]] if p["for"] else []))
                ]
                if not possible and not p["for"] and mode in ("revised", "cancelled"):
                    possible = [x["id"] for x in self.follow_context(r)["tasks"]]
                if len(possible) == 1 and p["for"] == possible[0] and mode != "review":
                    tid = possible[0]
                    locked = db.execute("SELECT follow_locked FROM todos WHERE id=?", (tid,)).fetchone()[0]
                    apply_change(db, tid, r, p["quote"], p["time_quote"], drop=mode == "cancelled")
                    if mode == "revised" and not locked:
                        db.execute(
                            "UPDATE todos SET remind=?,follow_origin='本地模型',follow_note='依据本次变更重新安排提醒' WHERE id=?",
                            (p["remind_at"], tid),
                        )
                elif possible:
                    db.executemany(
                        "INSERT OR IGNORE INTO task_candidates(mail_id,task_id,state,quote,due,remind) VALUES(?,?,?,?,?,?)",
                        [
                            (r["id"], tid, mode, p["quote"], p["time_quote"], p["remind_at"])
                            for tid in possible
                        ],
                    )
                else:
                    mode = "review"
                if possible:
                    continue
            revised = db.execute(
                "SELECT task_id FROM task_events WHERE mail_id=? AND action IN ('变更','取消') LIMIT 1",
                (r["id"],),
            ).fetchone()
            if revised:
                if p["for"] not in (0, revised[0]):
                    continue
                p = {**p, "for": revised[0]}
            if p["for"]:
                row = db.execute(
                    """SELECT t.* FROM todos t JOIN mail m ON m.id=t.mail_id WHERE t.id=? AND
                   (m.channel,m.account,m.kind,m.target)=(?,?,?,?) AND m.stamp<=? AND t.status='open'""",
                    (p["for"], *key, r["stamp"]),
                ).fetchone()
                if not row:
                    continue
                tid = row["id"]
            else:
                if mode == "done":
                    continue
                existing = db.execute(
                    "SELECT * FROM todos WHERE mail_id=? AND status='open'", (r["id"],)
                ).fetchall()
                exact = [x for x in existing if x["title"] == p["title"] or x["quote"] == p["quote"]]
                row = (exact or existing)[0] if len(exact) == 1 or len(existing) == 1 else None
                if row:
                    tid = row["id"]
                else:
                    cur = db.execute(
                        "INSERT OR IGNORE INTO todos(id,mail_id,title,quote,due,ownership) VALUES(?,?,?,?,'',?)",
                        (
                            next_task_id(db),
                            r["id"],
                            p["title"],
                            p["quote"],
                            "uncertain" if mode == "review" else "mine",
                        ),
                    )
                    if not cur.rowcount:
                        continue
                    tid = cur.lastrowid
                    db.execute(
                        "INSERT INTO task_events(task_id,mail_id,action,quote) VALUES(?,?,'创建',?)",
                        (tid, r["id"], p["quote"]),
                    )
            if row and row["follow_locked"]:
                continue
            if mode == "done" and row:
                # 指向多个对象时只提示核对，群会话还要核对来源身份。
                ambiguous = any(candidate != tid for candidate in choices)
                owner = db.execute("SELECT sender FROM mail WHERE id=?", (row["mail_id"],)).fetchone()[0]
                if ambiguous or (
                    r["kind"] == "group" and r["direction"] != "outgoing" and owner != r["sender"]
                ):
                    mode = "review"
            if mode == "review":
                note = "归属或后续状态待核对，保留原提醒。"
                db.execute("UPDATE todos SET follow_origin='本地模型',follow_note=? WHERE id=?", (note, tid))
                action = "跟进待核对"
            elif mode == "done":
                db.execute(
                    "UPDATE todos SET status='done',remind='',follow_origin='本地模型',follow_note='后续消息明确已经办妥。' WHERE id=?",
                    (tid,),
                )
                action = "模型确认已办妥"
            else:
                follow = "待我回复" if mode == "mine" else "等对方回复"
                exact_time = bool(
                    p["time_quote"]
                    and (r["channel"] == "QQ" or re.search(r"20\d{2}[-/.年]", r["text"]))
                    and appointment(p["time_quote"], r["stamp"])
                )
                note = "依据原文约定安排" if exact_time else "模型安排的复查时间，聊天中没有约定这个时刻"
                db.execute(
                    "UPDATE todos SET follow=?,remind=?,follow_origin='本地模型',follow_note=? WHERE id=?",
                    (follow, p["remind_at"], note, tid),
                )
                action = "模型安排" + follow
            db.execute(
                "INSERT OR IGNORE INTO task_events(task_id,mail_id,action,quote,due) VALUES(?,?,?,?,?)",
                (
                    tid,
                    r["id"],
                    action,
                    p["quote"],
                    p.get("remind_at", "") if mode in ("mine", "theirs") else "",
                ),
            )

    def resource(self, scopes, tid, kind, location):
        if kind == "网页":
            u = urlsplit(location)
            if u.scheme not in {"http", "https"} or not u.hostname or u.username or u.password:
                raise ValueError("请填写网页地址。")
        elif kind == "文件":
            from .file_finder import FileFinder

            location = str(FileFinder.explicit_file(location))
        else:
            raise ValueError("资料类型无效。")
        with self.db() as db:
            self._task(db, scopes, tid)
            db.execute(
                "INSERT OR IGNORE INTO task_resources(task_id,kind,location) VALUES(?,?,?)",
                (tid, kind, location),
            )

    def agenda(self, scopes, *, active=None):
        if active is None:
            active = self.tasks(scopes, limit=-1)
        conflicts = []
        upcoming = []
        scheduled = sorted((r for r in active if r["starts"] and r["ends"]), key=lambda r: r["starts"])
        for i, a in enumerate(scheduled):
            for j in range(i + 1, len(scheduled)):
                b = scheduled[j]
                if b["starts"] >= a["ends"]:
                    break
                conflicts.append([a["id"], b["id"]])
        now = datetime.now().isoformat(timespec="minutes")
        for t in active:
            if t["remind"] and t["remind"] <= now:
                upcoming.append(t["id"])
        return dict(conflicts=conflicts, reminders=upcoming)
