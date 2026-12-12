"""事项与来源、变更、资料以及跟进状态均在同一个 SQLite 事务中维护。"""

from datetime import datetime, timedelta
import re
import unicodedata
from difflib import SequenceMatcher
from urllib.parse import urlsplit

from ..agenda import appointment, deadline_value, valid_interval
from ..mail_materials import file_candidates
from .task_groups import GROUP_VERSION, MEMBERS, install as install_groups, snapshot as group_snapshot, apply_groups, source_info

SCHEMA = """
CREATE TABLE IF NOT EXISTS task_events(id INTEGER PRIMARY KEY, task_id INTEGER NOT NULL REFERENCES todos ON DELETE CASCADE,
 mail_id INTEGER REFERENCES mail ON DELETE CASCADE, action TEXT NOT NULL, quote TEXT NOT NULL, due TEXT NOT NULL DEFAULT '',
 UNIQUE(task_id,mail_id,action));
CREATE TABLE IF NOT EXISTS task_candidates(mail_id INTEGER NOT NULL REFERENCES mail ON DELETE CASCADE,
 task_id INTEGER NOT NULL REFERENCES todos ON DELETE CASCADE, PRIMARY KEY(mail_id,task_id));
CREATE TABLE IF NOT EXISTS task_resources(id INTEGER PRIMARY KEY,task_id INTEGER NOT NULL REFERENCES todos ON DELETE CASCADE,
 kind TEXT NOT NULL, location TEXT NOT NULL, UNIQUE(task_id,kind,location));
CREATE TABLE IF NOT EXISTS task_files(task_id INTEGER NOT NULL REFERENCES todos ON DELETE CASCADE,
 mail_id INTEGER NOT NULL REFERENCES mail ON DELETE CASCADE, name TEXT NOT NULL, kind TEXT NOT NULL,
 PRIMARY KEY(task_id,mail_id,name));
CREATE TABLE IF NOT EXISTS deadline_proposals(id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER NOT NULL REFERENCES todos ON DELETE CASCADE,
 mail_id INTEGER NOT NULL REFERENCES mail ON DELETE CASCADE, proposed TEXT NOT NULL, basis TEXT NOT NULL, quote TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'pending', UNIQUE(task_id,mail_id,proposed));
CREATE UNIQUE INDEX IF NOT EXISTS pending_deadline ON deadline_proposals(task_id) WHERE status='pending';
CREATE TABLE IF NOT EXISTS task_time_changes(id INTEGER PRIMARY KEY,task_id INTEGER NOT NULL REFERENCES todos ON DELETE CASCADE,
 mail_id INTEGER NOT NULL REFERENCES mail ON DELETE CASCADE,prior_source INTEGER NOT NULL REFERENCES mail ON DELETE CASCADE,
 prior_quote TEXT NOT NULL,new_quote TEXT NOT NULL,previous_time TEXT NOT NULL,announced_time TEXT NOT NULL,kind TEXT NOT NULL,
 UNIQUE(task_id,mail_id,prior_source,prior_quote));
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
            "sent_stamp": "REAL",
            "live_seen": "INTEGER NOT NULL DEFAULT 0",
            "file_names": "TEXT",
            "origin": "TEXT NOT NULL DEFAULT 'live'",
            "author": "TEXT NOT NULL DEFAULT ''",
            "retry_after": "REAL NOT NULL DEFAULT 0",
        },
        "task_candidates": {
            "deadline": "TEXT NOT NULL DEFAULT ''",
            "basis": "TEXT NOT NULL DEFAULT ''",
            "reviewed": "INTEGER NOT NULL DEFAULT 0",
            "remind": "TEXT NOT NULL DEFAULT ''",
            "state": "TEXT NOT NULL DEFAULT 'revised'",
            "quote": "TEXT NOT NULL DEFAULT ''",
            "due": "TEXT NOT NULL DEFAULT ''",
        },
        "todos": {
            "scheduled_for": "TEXT NOT NULL DEFAULT ''",
            "merged_into": "INTEGER REFERENCES todos(id)",
            "group_title": "TEXT NOT NULL DEFAULT ''",
            "deadline_at": "TEXT NOT NULL DEFAULT ''",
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
    install_groups(db)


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


def apply_change(db, task, r, quote, due, *, drop=False, reviewed=False):
    action = "取消" if drop else "变更"
    db.execute(
        "INSERT OR IGNORE INTO task_events(task_id,mail_id,action,quote,due) VALUES(?,?,?,?,?)",
        (task, r["id"], action, quote, due),
    )
    # 日期变更会撤销基于旧日期的提醒，无法解析的新时间留给主人核对。
    if reviewed and not drop and not due:
        return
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
    def ungrouped_batches(self, scopes):
        where, params = self.scope(scopes)
        with self.db() as db:
            keys = db.execute(
                f"""SELECT m.channel,m.account,m.kind,m.target FROM todos t JOIN mail m ON m.id=t.mail_id
                WHERE {where} AND t.merged_into IS NULL GROUP BY m.channel,m.account,m.kind,m.target
                HAVING count(*)>1 AND sum(t.status='open')>0
                AND NOT EXISTS (SELECT 1 FROM task_group_checks g WHERE (g.channel,g.account,g.kind,g.target)=
                (m.channel,m.account,m.kind,m.target) AND g.digest LIKE ?)""",
                (*params, GROUP_VERSION + "%"),
            ).fetchall()
            batches = []
            for key in map(tuple, keys):
                items, digest = group_snapshot(db, key)
                batches.append((key, items, digest))
            return batches

    def group_if_current(self, key, digest, groups):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            return apply_groups(db, key, digest, groups, self.apply_notice_change)

    def apply_notice_change(self, db, tid, change):
        task = db.execute(
            "SELECT t.*,m.channel,m.account,m.kind,m.target FROM todos t JOIN mail m ON m.id=t.mail_id WHERE t.id=? AND t.status='open'",
            (tid,),
        ).fetchone()
        if not task:
            raise ValueError("被修改的待办已变化。")
        key = tuple(task[k] for k in ("channel", "account", "kind", "target"))

        def original(mid):
            return db.execute(
                "SELECT * FROM mail WHERE id=? AND (channel,account,kind,target)=(?,?,?,?)", (mid, *key)
            ).fetchone()

        old, new = original(change["prior_source"]), original(change["source"])
        if (
            not old
            or not new
            or (new["stamp"], new["id"]) < (old["stamp"], old["id"])
            or not db.execute(
                "SELECT 1 FROM grouped_task_events WHERE task_id=? AND mail_id=?", (tid, old["id"])
            ).fetchone()
        ):
            raise ValueError("被改通知与当前待办不匹配。")
        if change["time_quote"] not in new["text"] or change["prior_quote"] not in old["text"]:
            raise ValueError("新旧通知的引文已变化。")
        at = deadline_value(change["at"])
        newest = db.execute(
            f"""SELECT m.stamp,m.id FROM task_time_changes c JOIN mail m ON m.id=c.mail_id
               WHERE c.task_id IN ({MEMBERS}) ORDER BY m.stamp DESC,m.id DESC LIMIT 1""",
            dict(tid=tid),
        ).fetchone()
        added = db.execute(
            """INSERT OR IGNORE INTO task_time_changes(task_id,mail_id,prior_source,prior_quote,new_quote,previous_time,announced_time,kind)
                VALUES(?,?,?,?,?,?,?,?)""",
            (
                tid,
                new["id"],
                old["id"],
                change["prior_quote"],
                change["time_quote"],
                task["scheduled_for"] or task["starts"] or task["due"],
                at,
                change["kind"],
            ),
        ).rowcount
        if not added or newest and (new["stamp"], new["id"]) < tuple(newest):
            return
        db.execute(
            "INSERT OR IGNORE INTO task_events(task_id,mail_id,action,quote,due) VALUES(?,?,'通知改期',?,?)",
            (tid, new["id"], change["time_quote"], at),
        )
        if change["kind"] == "deadline":
            self.propose_deadline(db, tid, new["id"], at, "发布人后续通知变更截止时间", change["time_quote"])
        else:
            db.execute(
                "UPDATE todos SET scheduled_for=?,group_title=?,due=? WHERE id=?",
                (at, change["title"], change["time_quote"], tid),
            )
            if not task["follow_locked"]:
                start = end = ""
                if "T" in at:
                    start = at
                    duration = (
                        datetime.fromisoformat(task["ends"]) - datetime.fromisoformat(task["starts"])
                        if task["starts"] and task["ends"]
                        else timedelta(hours=1)
                    )
                    end = (datetime.fromisoformat(start) + duration).isoformat(timespec="minutes")
                db.execute("UPDATE todos SET starts=?,ends=?,remind='' WHERE id=?", (start, end, tid))
            db.execute(
                f"""UPDATE deadline_proposals SET status='superseded' WHERE task_id IN ({MEMBERS})
                        AND status='pending' AND mail_id IN (:old,:new)""",
                dict(tid=tid, old=old["id"], new=new["id"]),
            )
        # 若原文同时发布了其他独立安排，模型逐项指出原话。保留每一项及其原来的日期。
        for retained in change["retained"]:
            if retained["quote"] not in old["text"]:
                raise ValueError("其他安排无法在被改原文中核对。")
            if db.execute(
                "SELECT 1 FROM todos WHERE mail_id=? AND quote=? AND id!=?",
                (old["id"], retained["quote"], tid),
            ).fetchone():
                continue
            rest = next_task_id(db)
            db.execute(
                """INSERT INTO todos(id,mail_id,title,quote,due,ownership,scheduled_for)
                       VALUES(?,?,?,?,?,?,?)""",
                (
                    rest,
                    old["id"],
                    retained["title"],
                    retained["quote"],
                    retained["time_quote"],
                    task["ownership"],
                    retained["at"],
                ),
            )
            db.execute(
                "INSERT INTO task_events(task_id,mail_id,action,quote,due) VALUES(?,?,'原通知保留安排',?,?)",
                (rest, old["id"], retained["quote"], retained["at"]),
            )
            if "T" in retained["at"]:
                end = (datetime.fromisoformat(retained["at"]) + timedelta(hours=1)).isoformat(
                    timespec="minutes"
                )
                db.execute("UPDATE todos SET starts=?,ends=? WHERE id=?", (retained["at"], end, rest))
        return True

    @staticmethod
    def propose_deadline(db, tid, mid, proposed, basis, quote):
        if db.execute(
            f"SELECT 1 FROM deadline_proposals WHERE task_id IN ({MEMBERS}) AND mail_id=:mid AND proposed=:proposed",
            dict(tid=tid, mid=mid, proposed=proposed),
        ).fetchone():
            return False
        if db.execute("SELECT 1 FROM todos WHERE id=? AND deadline_at=?", (tid, proposed)).fetchone():
            return False
        if db.execute(
            f"""SELECT 1 FROM deadline_proposals p JOIN mail newer ON newer.id=p.mail_id
                JOIN mail src ON src.id=:mid WHERE p.task_id IN ({MEMBERS}) AND (newer.stamp,newer.id)>(src.stamp,src.id)
                LIMIT 1""",
            dict(tid=tid, mid=mid),
        ).fetchone():
            return False
        db.execute(
            f"UPDATE deadline_proposals SET status='superseded' WHERE task_id IN ({MEMBERS}) AND status='pending'",
            dict(tid=tid),
        )
        db.execute(
            "INSERT INTO deadline_proposals(task_id,mail_id,proposed,basis,quote) VALUES(?,?,?,?,?)",
            (tid, mid, deadline_value(proposed), basis, quote),
        )
        return True

    def decide_deadline(self, scopes, tid, proposal, decision, value=""):
        if decision not in {"accept", "dismiss"}:
            raise ValueError("请选择确认或忽略建议。")
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            task = self._task(db, scopes, tid)
            tid = task["id"]
            p = db.execute(f"SELECT * FROM deadline_proposals WHERE task_id IN ({MEMBERS}) AND id=:proposal AND status='pending'",
                           dict(tid=tid,proposal=proposal)).fetchone()
            if not p or task["status"] != "open":
                raise ValueError("这项建议已变更，请重新打开事项。")
            if decision == "accept":
                when = deadline_value(value or p["proposed"])
                db.execute("UPDATE todos SET deadline_at=? WHERE id=?", (when, tid))
            db.execute("UPDATE deadline_proposals SET status=? WHERE id=?", (decision, proposal))

    @staticmethod
    def attach_source_file(db, tid, file):
        row = db.execute("""SELECT s.id,s.text,s.file_names FROM todos t JOIN mail m ON m.id=t.mail_id JOIN mail s ON
              (s.channel,s.account,s.kind,s.target)=(m.channel,m.account,m.kind,m.target)
              WHERE t.id=? AND s.id=?""", (tid, file["source"])).fetchone()
        if not row or file not in file_candidates([row]).values():
            raise ValueError("文件在此会话的原文中无法核实。")
        return db.execute("INSERT OR IGNORE INTO task_files(task_id,mail_id,name,kind) VALUES(?,?,?,?)",
                          (tid, row["id"], file["name"], file["kind"])).rowcount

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
                    "INSERT OR IGNORE INTO todos(id,mail_id,title,quote,due,ownership,follow,scheduled_for) VALUES(?,?,?,?,?,?,?,?)",
                    (next_task_id(db), rid, t["title"], t["quote"], t["due"], t["ownership"], "",t.get("scheduled_for","")),
                )
                if not cur.rowcount:
                    continue
                tid = cur.lastrowid
                db.execute(
                    "INSERT INTO task_events(task_id,mail_id,action,quote,due) VALUES(?,?,'创建',?,?)",
                    (tid, rid, t["quote"], t["due"]),
                )
                slot = (
                    appointment(t["due"] or t["quote"], r.get("sent_stamp") or r["stamp"])
                    if t.get("calendar", True) and (r["channel"] == "QQ" or re.search(r"20\d{2}[-/.年]", body))
                    else None
                )
                if slot:
                    db.execute("UPDATE todos SET starts=?,ends=? WHERE id=?", (*slot, tid))
                elif "T" in t.get("scheduled_for",""):
                    start=t["scheduled_for"]
                    db.execute("UPDATE todos SET starts=?,ends=? WHERE id=?",(start,(datetime.fromisoformat(start)+timedelta(hours=1)).isoformat(timespec="minutes"),tid))
                links(db, tid, body)

    @staticmethod
    def _related_work(db, task, events):
        """复用已读取的事项和来源，从同一会话寻找可选资料。"""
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
            tid = t["id"]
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
            FROM todos ref JOIN todos t ON t.id=coalesce(ref.merged_into,ref.id) JOIN mail m ON t.mail_id=m.id WHERE {where} AND ref.id=?""",
            (*params, tid),
        ).fetchone()
        if not row:
            raise ValueError("所选账号中没有这件事项。")
        return {**row,"title":row["group_title"] or row["title"]}

    def details(self, scopes, tid):
        with self.db() as db:
            row = self._task(db, scopes, tid)
            tid = row["id"]
            row["events"] = [
                dict(x)
                for x in db.execute(
                    """SELECT CASE WHEN e.action='创建' AND m.id<>? THEN '归并来源' ELSE e.action END AS action,e.quote,e.due,m.id,m.channel,m.account,
                m.kind,m.target,m.name,m.sender,m.author,m.remote_id,m.stamp,m.origin,m.direction,m.text
                    FROM grouped_task_events e JOIN mail m ON m.id=e.mail_id WHERE e.task_id=? ORDER BY m.stamp,m.id,e.id""",
                    (row["mail_id"],tid),
                )
            ]
            row["resources"] = [
                dict(x)
                for x in db.execute(f"SELECT min(id) AS id,:tid AS task_id,kind,location FROM task_resources WHERE task_id IN ({MEMBERS}) GROUP BY kind,location ORDER BY id", dict(tid=tid))
            ]
            row["files"] = [dict(x) for x in db.execute(
                f"SELECT DISTINCT mail_id,name,kind FROM task_files WHERE task_id IN ({MEMBERS}) ORDER BY mail_id,name", dict(tid=tid))]
            pending = db.execute(f"SELECT * FROM deadline_proposals WHERE task_id IN ({MEMBERS}) AND status='pending'", dict(tid=tid)).fetchone()
            row["deadline_proposal"] = dict(pending) if pending else None
            row["time_changes"] = [dict(r) for r in db.execute(f"""SELECT c.*,
                m.stamp,m.author,m.sender FROM task_time_changes c JOIN mail m ON m.id=c.mail_id
                WHERE c.task_id IN ({MEMBERS}) ORDER BY m.stamp,c.id""",dict(tid=tid))]
            row["suggested"] = self._related_work(db,row,{e["id"] for e in row["events"]})
            return row

    def candidates(self, scopes, *, connection=None):
        where, params = self.scope(scopes)
        with self.db(connection) as db:
            return [
                dict(r)
                for r in db.execute(
                    f"""SELECT c.mail_id,c.task_id,c.state,m.text,m.channel,m.account,m.target,m.name,coalesce(nullif(t.group_title,''),t.title) AS title
                   FROM task_candidates c CROSS JOIN mail m ON m.id=c.mail_id JOIN todos t ON t.id=c.task_id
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
                tid = task["id"]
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
                    reviewed=bool(plan["reviewed"]),
                )
                if plan["deadline"] and plan["state"] != "cancelled":
                    self.propose_deadline(db, tid, mid, plan["deadline"], plan["basis"], plan["quote"])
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
            tid = self._task(db, scopes, tid)["id"]
            db.execute(
                "UPDATE todos SET follow=?,starts=?,ends=?,remind=?,follow_origin='主人设置',follow_note='',follow_locked=1 WHERE id=?",
                (follow, starts, ends, remind, tid),
            )

    def resume_planning(self, scopes, tid):
        with self.db() as db:
            t = self._task(db, scopes, tid)
            tid = t["id"]
            db.execute("UPDATE todos SET follow_locked=0,follow_origin='',follow_note='' WHERE id=?", (tid,))
            last = db.execute(
                "SELECT m.id FROM grouped_task_events e JOIN mail m ON m.id=e.mail_id WHERE e.task_id=? ORDER BY m.stamp DESC,m.id DESC LIMIT 1",
                (tid,),
            ).fetchone()
            db.execute("UPDATE mail SET processed=0 WHERE id=?", (last[0] if last else t["mail_id"],))

    def conversation_files(self, r, *, name=None, before=None, connection=None):
        key = tuple(r[k] for k in ("channel", "account", "kind", "target"))
        where = ["(channel,account,kind,target)=(?,?,?,?)"]
        args = list(key)
        if before:
            where.append("(stamp,id)<(?,?)")
            where.append("processed<>2")
            args.extend(before)
        if name:
            where.append("instr(lower(text),lower(?))>0")
            args.append(name)
        with self.db(connection) as db:
            query = "SELECT id,text,file_names FROM mail WHERE " + " AND ".join(where) + " ORDER BY stamp DESC,id DESC"
            if not name:
                # 走会话时间索引。即使这个会话从未发过附件，每批也只检查最近一小页原文。
                query = ("SELECT id,text,file_names FROM (" + query + " LIMIT 80) WHERE text LIKE '%[file %' "
                         "OR text LIKE '%文件%' OR text LIKE '%[CQ:file,%' OR text LIKE '%.%' LIMIT 24")
            return [dict(x) for x in db.execute(query, args)]

    def supplement_task(self, scopes, tid, plans):
        changed = 0
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            task = self._task(db, scopes, tid)
            tid = task["id"]
            if task["status"] != "open":
                raise ValueError("这件事项已经结束。")
            for p in plans:
                evidence = db.execute("SELECT 1 FROM grouped_task_events WHERE task_id=? AND mail_id=?",
                                      (tid,p["source"])).fetchone()
                if p["for"] not in (0, tid) or not evidence or p["candidates"]:
                    continue
                for file in p["files"]:
                    changed += self.attach_source_file(db, tid, file)
                if p["deadline"]:
                    changed += self.propose_deadline(db, tid, p["source"], p["deadline"], p["basis"], p["quote"])
        return changed

    def follow_context(self, r, *, connection=None, focus=None):
        key = tuple(r[k] for k in ("channel", "account", "kind", "target"))
        with self.db(connection) as db:
            messages = [
                dict(x)
                for x in db.execute(
                    """SELECT id,direction,substr(text,1,500) AS text,file_names,author,sender,remote_id,stamp,sent_stamp
                       FROM mail WHERE (channel,account,kind,target)=(?,?,?,?) AND processed<>2
                       AND (stamp,id)<(?,?) ORDER BY stamp DESC,id DESC LIMIT 6""",
                    (*key, r["stamp"], r["id"]),
                )
            ][::-1]
            if focus is not None:
                # 手动核对只需要指定事项与此会话的附件，包含通知之后补发的文件。
                task = {k: focus[k] for k in ("id", "title", "quote", "follow", "deadline_at")}
                return {"tasks": [task], "messages": messages, "file_sources": self.conversation_files(r, connection=db)}
            tasks = [
                dict(x)
                for x in db.execute(
                    """SELECT t.id,coalesce(nullif(t.group_title,''),t.title) AS title,t.mail_id,t.quote,t.follow,t.due,t.follow_locked,t.scheduled_for,
                    m.text,m.stamp,m.sent_stamp,m.sender,m.author,m.remote_id,m.channel FROM todos t JOIN mail m ON m.id=t.mail_id WHERE
               (m.channel,m.account,m.kind,m.target)=(?,?,?,?) AND t.status='open' AND m.stamp<=? ORDER BY t.id DESC LIMIT 24""",
                    (*key, r["stamp"]),
                )
            ]
            for task in tasks:
                task["sources"] = [source_info(task,task["mail_id"],task["quote"])]
                for k in ("text","sent_stamp","sender","author","remote_id","channel","stamp"):
                    task.pop(k)
            if tasks:
                linked = {t["id"]:t["sources"] for t in tasks}
                marks=",".join("?" for _ in linked)
                for e in db.execute(f"""SELECT e.task_id,e.mail_id,e.quote,m.text,m.channel,m.remote_id,m.author,m.sender,m.stamp,m.sent_stamp
                        FROM grouped_task_events e JOIN mail m ON m.id=e.mail_id WHERE e.task_id IN ({marks})
                        AND (m.channel,m.account,m.kind,m.target)=(?,?,?,?) AND m.stamp<=? AND e.action!='关联资料'
                        ORDER BY m.stamp DESC,m.id DESC,e.id DESC""",(*linked,*key,r["stamp"])):
                    sources=linked[e["task_id"]]
                    if len(sources)<3 and not any(s["id"]==e["mail_id"] for s in sources):
                        sources.append(source_info(e,e["mail_id"],e["quote"]))
            return {"tasks": tasks, "messages": messages,
                    "file_sources": self.conversation_files(r, before=(r["stamp"], r["id"]), connection=db)}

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
                known = [x[0] for x in db.execute("""SELECT t.id FROM todos t JOIN mail m ON m.id=t.mail_id
                    WHERE (m.channel,m.account,m.kind,m.target)=(?,?,?,?) AND t.status='open' AND m.stamp<=?
                    ORDER BY t.id DESC LIMIT 24""", (*key, r["stamp"]))]
                allowed = set(choices or ([p["for"]] if p["for"] else []))
                possible = [tid for tid in known if tid in allowed]
                if not possible and not p["for"] and mode in ("revised", "cancelled"):
                    possible = known
                if len(possible) == 1 and p["for"] == possible[0] and mode != "review":
                    tid = possible[0]
                    locked = db.execute("SELECT follow_locked FROM todos WHERE id=?", (tid,)).fetchone()[0]
                    apply_change(db, tid, r, p["quote"], p["time_quote"], drop=mode == "cancelled",
                                 reviewed="deadline" in p)
                    if mode == "revised" and not locked and (p["remind_at"] or "deadline" not in p):
                        db.execute(
                            "UPDATE todos SET remind=?,follow_origin='本地模型',follow_note='依据本次变更重新安排提醒' WHERE id=?",
                            (p["remind_at"], tid),
                        )
                elif possible:
                    db.executemany(
                        "INSERT OR IGNORE INTO task_candidates(mail_id,task_id,state,quote,due,remind,deadline,basis,reviewed) VALUES(?,?,?,?,?,?,?,?,?)",
                        [
                            (r["id"], tid, mode, p["quote"], p["time_quote"], p["remind_at"],
                             p.get("deadline", ""), p.get("basis", ""), int("deadline" in p))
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
                note = ("依据原文约定安排" if exact_time else "模型安排的复查时间，聊天中没有约定这个时刻") if p["remind_at"] else ""
                remind = p["remind_at"] or (row["remind"] if row and "deadline" in p else "")
                db.execute("UPDATE todos SET follow=?,remind=?,follow_origin='本地模型',follow_note=? WHERE id=?",
                           (follow, remind, note, tid))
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
            tid = self._task(db, scopes, tid)["id"]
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
