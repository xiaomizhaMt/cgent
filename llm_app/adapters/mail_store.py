"""来信及其待办的本地存储。账号、通道和目标均参与去重，避免跨账号串线。"""

from contextlib import closing, contextmanager
from pathlib import Path
import json
import sqlite3
import time
from .task_ledger import TaskLedger, upgrade

FIRST_REVIEW_SECONDS = 24 * 60 * 60
REVIEW_LABELS = {
    "mine": "待我处理", "theirs": "等对方", "review": "待核对", "done": "检查完成状态",
    "revised": "检查变更", "cancelled": "检查取消", "link": "匹配资料", "supplement": "补充同一事项",
}


def _rows(cursor):
    # 宽表按位置读取，避免 sqlite3.Row 为每个字段反复查找列名。
    columns = tuple(column[0] for column in cursor.description)
    return [dict(zip(columns, row)) for row in cursor]


class MailStore(TaskLedger):
    def __init__(self, root):
        Path(root).mkdir(parents=True, exist_ok=True)
        self.file = Path(root) / "messages.sqlite3"
        with self.db() as db:
            db.executescript("""
              CREATE TABLE IF NOT EXISTS mail(
                id INTEGER PRIMARY KEY AUTOINCREMENT, channel TEXT NOT NULL, account TEXT NOT NULL, kind TEXT NOT NULL,
                target TEXT NOT NULL, name TEXT NOT NULL, sender TEXT NOT NULL, remote_id TEXT NOT NULL,
                text TEXT NOT NULL, stamp REAL NOT NULL, direction TEXT NOT NULL, addressed INTEGER NOT NULL,
                processed INTEGER NOT NULL DEFAULT 0, UNIQUE(channel,account,kind,target,remote_id));
              CREATE INDEX IF NOT EXISTS by_profile ON mail(channel,account,id);
              CREATE INDEX IF NOT EXISTS by_profile_stamp ON mail(channel,account,stamp,id);
              CREATE INDEX IF NOT EXISTS by_conversation ON mail(channel,account,kind,target,stamp,id);
              CREATE INDEX IF NOT EXISTS by_target_name ON mail(channel,account,kind,target,name);
              CREATE INDEX IF NOT EXISTS incoming_by_stamp ON mail(channel,account,stamp,id) WHERE direction='incoming';
              CREATE INDEX IF NOT EXISTS pending_by_stamp ON mail(channel,account,stamp,id,direction) WHERE processed=0;
              DROP INDEX IF EXISTS awaiting;
              CREATE TABLE IF NOT EXISTS review_scope(channel TEXT NOT NULL,account TEXT NOT NULL,
                since REAL NOT NULL,PRIMARY KEY(channel,account));
              CREATE TABLE IF NOT EXISTS inbox_reset(singleton INTEGER PRIMARY KEY CHECK(singleton=1), since REAL NOT NULL);
              CREATE TABLE IF NOT EXISTS todos(
                id INTEGER PRIMARY KEY, mail_id INTEGER NOT NULL REFERENCES mail(id) ON DELETE CASCADE,
                title TEXT NOT NULL, quote TEXT NOT NULL, due TEXT NOT NULL, ownership TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open', UNIQUE(mail_id,title,quote));""")
            upgrade(db)
            self.reset_at = db.execute("SELECT coalesce(max(since),0) FROM inbox_reset").fetchone()[0]

    @contextmanager
    def db(self, connection=None):
        if connection is not None:
            yield connection
            return
        with closing(sqlite3.connect(self.file, timeout=4)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                yield db

    @staticmethod
    def _accounts(scopes):
        return sorted({(channel, str(account)) for channel, account in scopes if account})

    @classmethod
    def scope(cls, scopes):
        accounts = cls._accounts(scopes)
        clauses = " OR ".join(["(channel=? AND account=?)"] * len(accounts))
        return "(" + (clauses or "0") + ")", [v for pair in accounts for v in pair]

    def append(
        self,
        channel,
        account,
        kind,
        target,
        name,
        sender,
        remote_id,
        text,
        stamp,
        direction,
        addressed,
        *,
        origin="live",
        author="",
        file_names=None,
        live_event=False,
        reviewable=True,
        sent_stamp=None,
        connection=None,
    ):
        if direction not in {"incoming", "outgoing", "unknown"} or not text.strip() or not account:
            return None
        effective = sent_stamp if sent_stamp is not None else stamp
        # 重置前的补收和重放事件连归档也不保留。微信须能核对发送时间或确认在新锚点之后。
        if self.reset_at and (effective < self.reset_at or
                (channel == "微信" and origin == "history" and sent_stamp is None and not reviewable)):
            return None
        with self.db(connection) as db:
            boundary = db.execute("SELECT since FROM review_scope WHERE channel=? AND account=?",
                                  (channel, str(account))).fetchone()
            # 2 表示只归档、没有经过模型整理，不能当成已经核对的消息。
            processed = 2 if not reviewable or boundary and effective < boundary[0] else 0
            c = db.execute(
                """INSERT OR IGNORE INTO mail(channel,account,kind,target,name,sender,remote_id,text,
                  stamp,direction,addressed,processed,origin,author,file_names,live_seen,sent_stamp) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    channel,
                    str(account),
                    kind,
                    str(target),
                    name or "",
                    str(sender),
                    str(remote_id),
                    text,
                    stamp,
                    direction,
                    int(bool(addressed)),
                    processed,
                    origin,
                    author,
                    json.dumps(file_names, ensure_ascii=False) if file_names is not None else None,
                    int(live_event), sent_stamp,
                ),
            )
            if c.rowcount:
                return c.lastrowid
            key = (channel, str(account), kind, str(target), str(remote_id))
            if live_event:
                # 补收和实时推送可能倒序抵达。只允许第一条真正的实时事件继续进入回复队列。
                claimed = db.execute("""UPDATE mail SET live_seen=1 WHERE (channel,account,kind,target,remote_id)=(?,?,?,?,?)
                                     AND origin='history' AND live_seen=0 RETURNING id""", key).fetchone()
                if claimed:
                    return claimed[0]
            if channel=="微信" and not processed and sent_stamp is not None:
                promoted = db.execute("""UPDATE mail SET processed=0,sent_stamp=? WHERE (channel,account,kind,target,remote_id)=(?,?,?,?,?)
                                         AND processed=2 RETURNING id""", (sent_stamp,*key)).fetchone()
                if promoted:
                    return promoted[0]
            return None

    def _list(self, scopes, tail, limit, *extra):
        where, params = self.scope(scopes)
        with self.db() as db:
            return _rows(db.execute(
                f"SELECT * FROM mail WHERE {where} {tail} ORDER BY id DESC LIMIT ?",
                (*params, *extra, limit),
            ))

    @staticmethod
    def _latest(db, accounts, columns, limit, filters="", args=()):
        if not accounts or not limit:
            return []
        # 各账号先沿时间索引取一页编号，只对候选页做跨账号排序和正文读取。
        recent_ids = f"""id IN (SELECT id FROM mail WHERE channel=? AND account=? {filters}
                             ORDER BY stamp DESC,id DESC LIMIT ?)"""
        where = " OR ".join([recent_ids] * len(accounts))
        params = [value for pair in accounts for value in (*pair, *args, limit)]
        rows = db.execute(
            f"SELECT {columns} FROM mail WHERE {where} ORDER BY stamp DESC,id DESC LIMIT ?",
            (*params, limit),
        )
        return _rows(rows)

    def recent(self, scopes, *, preview=False, connection=None):
        accounts = self._accounts(scopes)
        columns = "id,channel,name,target,direction,substr(text,1,600) AS text" if preview else "*"
        with self.db(connection) as db:
            return self._latest(db, accounts, columns, 80)[::-1]

    def review_window(self, scopes, until, *, retry=False):
        """保存启动前的收件边界，补收后仍能定位本次新增和上次未整理的原文。"""
        where, params = self.scope(scopes)
        with self.db() as db:
            db.execute("BEGIN")
            last = db.execute("SELECT coalesce(max(id), 0) FROM mail").fetchone()[0]
            pending = [r[0] for r in db.execute(f"SELECT id FROM mail WHERE {where} AND processed=0", params)]
            if pending and retry:
                self.retry_pending(scopes, connection=db)
        return last, pending, until

    def inbox_lookup(self, scopes, interval, *, tasks, incoming, mine, follow, limit=12, window=None):
        # 时间按来源消息而非入库编号。改期也可以由当日的原文找回同一待办。
        accounts = self._accounts(scopes)
        filters, args = "", []
        if interval:
            filters += " AND stamp>=? AND stamp<?"
            args.extend(interval)
        if incoming:
            filters += " AND direction='incoming'"
        source_filters = filters
        if window is not None:
            last, pending_ids, until = window
            # 新收件与启动前的积压编号互不重叠。先用主键定位新行，再按原文编号查待办事件。
            ids = """SELECT id FROM mail WHERE id>? AND (coalesce(sent_stamp,stamp)<=?
                     OR (channel='微信' AND sent_stamp IS NULL AND origin='history'))
                     UNION ALL SELECT value FROM json_each(?)"""
            filters += f" AND id IN ({ids})"
            source_filters += f" AND e.mail_id IN ({ids})"
            args.extend((last, until, json.dumps(pending_ids)))
        with self.db() as db:
            # 分开统计，让总量和积压量各用自己的索引，并与本页结果处于同一读事务。
            db.execute("BEGIN")
            total = pending = 0
            count_sql = f"SELECT count(*) FROM mail WHERE channel=? AND account=? {filters}"
            for pair in accounts:
                params = (*pair, *args)
                total += db.execute(count_sql, params).fetchone()[0]
                pending += db.execute(count_sql + " AND processed=0", params).fetchone()[0]
            if not limit or not total:
                return total, pending, []
            if not tasks:
                columns = "id,name,target,author,channel,stamp,direction,substr(text,1,100) AS preview"
                rows = self._latest(db, accounts, columns, limit, filters, args)
                for row in rows:
                    row["matches"] = total
                return total, pending, rows

            where, params = self.scope(accounts)
            where += source_filters
            params.extend(args)
            if follow:
                where += " AND t.follow=?"
                params.append(follow)
            if mine:
                where += " AND t.follow!='等对方回复'"
            # 从有待办的事件查原文，避免 SQLite 遍历所有无关聊天。
            sql = f"""WITH matches AS (
                    SELECT t.id,coalesce(nullif(t.group_title,''),t.title) AS title,t.ownership,t.follow,t.due,t.deadline_at,t.scheduled_for,m.channel,m.name,m.target,m.stamp,
                    e.quote,m.id AS source_id,row_number() OVER(PARTITION BY t.id
                    ORDER BY m.stamp DESC,m.id DESC,e.id DESC) AS pos
                    FROM grouped_task_events e JOIN todos t ON t.id=e.task_id CROSS JOIN mail m ON m.id=e.mail_id
                    WHERE t.status='open' AND {where})
                    SELECT *,count(*) OVER() AS matches FROM matches WHERE pos=1 ORDER BY stamp DESC,id DESC LIMIT ?"""
            rows = _rows(db.execute(sql, (*params, limit)))
        return total, pending, rows

    def begin_review(self, scopes, *, now=None):
        """每个账号只建一次起点；重开、补收和失败重试均使用相同的起点。"""
        initial = max(self.reset_at, (time.time() if now is None else now) - FIRST_REVIEW_SECONDS)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            for channel, account in scopes:
                if not account:
                    continue
                key = (channel, str(account))
                if db.execute("SELECT 1 FROM review_scope WHERE channel=? AND account=?", key).fetchone():
                    continue
                # 已用旧版整理过的账号承接其未完成队列，包括很久以前失败的原文。
                reviewed = db.execute("SELECT 1 FROM mail WHERE channel=? AND account=? AND (processed=1 OR retry_after>0) LIMIT 1", key).fetchone()
                since = initial
                if reviewed:
                    earliest = db.execute("SELECT min(stamp) FROM mail WHERE channel=? AND account=?", key).fetchone()[0]
                    checkpoint = db.execute("SELECT min(baseline) FROM sync_state WHERE channel=? AND account=? AND baseline>0", key).fetchone()[0]
                    since = min(initial, earliest, checkpoint if checkpoint is not None else initial)
                db.execute("INSERT INTO review_scope VALUES(?,?,?)", (*key, since))
                db.execute("UPDATE mail SET processed=2 WHERE channel=? AND account=? AND processed=0 AND stamp<?", (*key, since))
                if channel=="微信" and not reviewed:
                    db.execute("""UPDATE mail SET processed=2 WHERE channel=? AND account=? AND processed=0
                                  AND origin='history' AND (sent_stamp IS NULL OR sent_stamp<?)""", (*key,since))

    def review_floor(self, channel, account, *, connection=None):
        with self.db(connection) as db:
            row = db.execute("SELECT since FROM review_scope WHERE channel=? AND account=?", (channel,str(account))).fetchone()
        return row[0] if row else self.reset_at or None

    def reset_tasks(self, scopes, *, now=None):
        """只清理所选账号的派生待办，保留原文、实时收件去重标记和递增的事项编号。"""
        cutoff = max(self.reset_at, (time.time() if now is None else now) - FIRST_REVIEW_SECONDS)
        where,params=self.scope(scopes)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            removed=db.execute(f"DELETE FROM todos WHERE mail_id IN (SELECT id FROM mail WHERE {where})",params).rowcount
            db.execute(f"DELETE FROM task_group_checks WHERE {where}",params)
            db.executemany("INSERT OR REPLACE INTO review_scope(channel,account,since) VALUES(?,?,?)",
                           [(c,str(a),cutoff) for c,a in scopes if a])
            db.execute(f"""UPDATE mail SET retry_after=0,processed=CASE
                 WHEN coalesce(sent_stamp,stamp)>=? AND (channel!='微信' OR sent_stamp IS NOT NULL OR origin='live')
                 THEN 0 ELSE 2 END WHERE {where}""",(cutoff,*params))
            db.execute(f"DELETE FROM scan_pages WHERE {where} AND upper<?",(*params,cutoff))
            pending=db.execute(f"SELECT count(*) FROM mail WHERE {where} AND processed=0",params).fetchone()[0]
            return dict(removed=removed,pending=pending,since=cutoff)

    def review_ids(self, scopes, *, retry=False):
        where, params = self.scope(scopes)
        with self.db() as db:
            if retry:
                self.retry_pending(scopes, connection=db)
            return [r[0] for r in db.execute(f"SELECT id FROM mail WHERE {where} AND processed=0 ORDER BY stamp,id", params)]

    def pending(self, scopes, size=4, *, ids=None, connection=None):
        where, params = self.scope(scopes)
        if ids is not None:
            where += " AND id IN (" + ",".join("?" for _ in ids) + ")"
            params.extend(ids)
        with self.db(connection) as db:
            return _rows(db.execute(
                f"SELECT * FROM mail WHERE {where} AND processed=0 AND retry_after<=? ORDER BY stamp,id LIMIT ?",
                (*params, time.time(), size),
            ))

    def unprocessed_count(self, scopes, *, connection=None):
        where, params = self.scope(scopes)
        with self.db(connection) as db:
            return db.execute(f"SELECT count(*) FROM mail WHERE {where} AND processed=0", params).fetchone()[
                0
            ]

    def defer(self, *entry_ids, connection=None):
        retry = time.time() + 90
        with self.db(connection) as db:
            db.executemany("UPDATE mail SET retry_after=? WHERE id=? AND processed=0",
                           ((retry, rid) for rid in entry_ids))

    def retry_pending(self, scopes, *, connection=None):
        where, params = self.scope(scopes)
        with self.db(connection) as db:
            db.execute(
                f"UPDATE mail SET retry_after=0 WHERE {where} AND processed=0 AND retry_after>0", params
            )

    def commit(self, rows, tasks, followups=None):
        with self.db() as db:
            if followups is not None:
                linked = [p for p in followups if p["for"] or p.get("candidates")]
                tasks = [
                    t
                    for t in tasks
                    if not any(
                        p["source"] == t["source"] and (p["quote"] in t["quote"] or t["quote"] in p["quote"])
                        for p in linked
                    )
                ]
            self.ingest(db, rows, tasks)
            if followups is not None:
                for r in rows:
                    if db.execute("SELECT processed FROM mail WHERE id=?", (r["id"],)).fetchone()[0] == 0:
                        self.apply_followups(db, r, followups)
            db.executemany("UPDATE mail SET processed=1 WHERE id=?", ((r["id"],) for r in rows))

    def tasks(self, scopes, limit=80, active=True, *, connection=None, ids=None):
        where, params = self.scope(scopes)
        if ids is not None:
            where += " AND t.id IN (SELECT value FROM json_each(?))"
            params.append(json.dumps(list(ids)))
        # 主事项编号已在外层读取，只有归并成员需要再次查表。
        members = "SELECT t.id UNION ALL SELECT id FROM todos WHERE merged_into=t.id"
        with self.db(connection) as db:
            rows = _rows(db.execute(
                f"""SELECT t.*,m.channel,m.account,m.kind,m.target,m.name,m.sender,m.stamp,m.remote_id,
                (SELECT proposed FROM deadline_proposals WHERE task_id IN ({members}) AND status='pending') AS suggested_deadline,
                (SELECT count(DISTINCT e.mail_id) FROM task_events e WHERE e.task_id IN ({members})
                    AND e.action!='关联资料') AS source_count
                FROM todos t JOIN mail m ON t.mail_id=m.id WHERE {where} AND t.merged_into IS NULL AND {("t.status='open'" if active else "1")}
                ORDER BY t.id DESC LIMIT ?""",
                (*params, limit),
            ))
        for row in rows:
            row["title"] = row["group_title"] or row["title"]
        return rows

    def commit_review(self, rows, plans, *, connection=None):
        """按原文顺序原子提交一批结果，后面的变更可引用本批刚建的事项。"""
        outcomes = []
        by_source = {}
        for plan in plans:
            by_source.setdefault(plan["source"], []).append(plan)
        with self.db(connection) as db:
            db.execute("BEGIN IMMEDIATE")
            for r in rows:
                rid = r["id"]
                actions = by_source.get(rid, ())
                if actions and not db.execute("SELECT 1 FROM mail WHERE id=? AND processed=0", (rid,)).fetchone():
                    continue
                notes = []
                for plan in actions:
                    p = dict(plan)
                    tid = p["for"]
                    if p["previous"]:
                        refs = db.execute("""SELECT DISTINCT t.id,coalesce(nullif(t.group_title,''),t.title) AS title
                                          FROM grouped_task_events e JOIN todos t ON t.id=e.task_id
                                          WHERE e.mail_id=? AND t.status='open' AND e.action!='关联资料'""",
                                          (p["previous"],)).fetchall()
                        exact = [t for t in refs if t["title"] == p["title"]]
                        options = exact or refs
                        if len(options) != 1:
                            raise ValueError("未能唯一定位本批引用的事项。")
                        tid = p["for"] = options[0]["id"]
                    mode = p["state"]
                    if tid:
                        key = tuple(r[k] for k in ("channel","account","kind","target"))
                        if not db.execute("""SELECT 1 FROM todos t JOIN mail m ON m.id=t.mail_id WHERE t.id=?
                                AND (m.channel,m.account,m.kind,m.target)=(?,?,?,?) AND t.status='open'""",
                                          (tid, *key)).fetchone():
                            raise ValueError("所引用的事项已变更。")
                    if not tid and not p["candidates"]:
                        self.ingest(db, [r], [dict(source=rid, title=p["title"], quote=p["quote"],
                                    due=p["time_quote"], calendar=bool(p["time_quote"]),scheduled_for=p.get("scheduled_for",""),
                                    ownership="uncertain" if mode == "review" else "mine")])
                        tid = db.execute("SELECT coalesce(merged_into,id) FROM todos WHERE mail_id=? AND title=? AND quote=?",
                                         (rid, p["title"], p["quote"])).fetchone()[0]
                        p["for"] = tid
                    if p.get("change"):
                        self.apply_notice_change(db,tid,p["change"])
                    elif mode == "supplement":
                        db.execute("INSERT OR IGNORE INTO task_events(task_id,mail_id,action,quote) VALUES(?,?,'补充要求',?)",
                                   (tid,rid,p["quote"]))
                        db.execute("UPDATE todos SET group_title=? WHERE id=? AND scheduled_for=''", (p["title"],tid))
                    elif mode != "link":
                        self.apply_followups(db, r, [p])
                    if p["candidates"] or not tid:
                        notes.append("待核对所指事项 · " + p["title"])
                        continue
                    if not db.execute("SELECT 1 FROM grouped_task_events WHERE task_id=? AND mail_id=? AND quote=?",
                                      (tid,rid,p["quote"])).fetchone():
                        db.execute("INSERT OR IGNORE INTO task_events(task_id,mail_id,action,quote) VALUES(?,?,?,?)",
                                   (tid,rid,"关联资料" if mode=="link" else "关联来信",p["quote"]))
                    notes.append(f"{REVIEW_LABELS[mode]} · {p['title']}（事项 #{tid}）")
                    for file in p["files"]:
                        if self.attach_source_file(db, tid, file):
                            notes.append("关联" + file["kind"] + " · " + file["name"])
                    if p["deadline"] and not p.get("change") and mode not in {"done", "cancelled", "link"} and self.propose_deadline(
                            db, tid, rid, p["deadline"], p["basis"], p["quote"]):
                        notes.append("截止待确认 · " + p["deadline"])
                if db.execute("UPDATE mail SET processed=1,retry_after=0 WHERE id=? AND processed=0", (rid,)).rowcount:
                    outcomes.append(dict(source=rid, text="\n".join(notes) or "已核对，无需新增或变更事项"))
        return outcomes

    def complete(self, scopes, task_id):
        self._close_task(scopes, task_id, "done")

    def cancel(self, scopes, task_id):
        self._close_task(scopes, task_id, "cancelled")

    def _close_task(self, scopes, task_id, status):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            # 在同一事务内按当前账号解析归并后的主事项，只允许未结束的待办变更。
            task_id = self._task(db, scopes, task_id)["id"]
            changed = db.execute(
                "UPDATE todos SET status=?,remind='' WHERE status='open' AND id=?", (status, task_id)
            )
            if not changed.rowcount:
                raise ValueError("这项待办已完成或已取消。")

    def source(self, scopes, entry_id):
        rows = self._list(scopes, "AND id=?", 1, entry_id)
        if not rows:
            raise ValueError("当前账号没有这条来信。")
        return rows[0]

    def target_history(self, scopes, channel, kind, target):
        return self._list(
            scopes,
            "AND channel=? AND kind=? AND target=? AND direction!='outgoing'",
            5,
            channel,
            kind,
            str(target),
        )[::-1]

    def session_tail(self, channel, account, kind, target, limit=240):
        return self._list([(channel, account)], "AND kind=? AND target=?", limit, kind, str(target))[
            ::-1
        ]

    def targets_named(self, scopes, name):
        where, params = self.scope(scopes)
        with self.db() as db:
            return [
                dict(r)
                for r in db.execute(
                    f"""SELECT DISTINCT channel,kind,target FROM mail WHERE {where}
                     AND (name=? COLLATE NOCASE OR target=?) LIMIT 12""",
                    (*params, name, name),
                )
            ]

    def conversations(self, scopes):
        # 按账号单独分组，可直接遍历按会话和名称排列的覆盖索引。
        sql = """SELECT channel,account,kind,target,max(name) AS name FROM (
                     SELECT channel,account,kind,target,name FROM sync_state WHERE channel=? AND account=?
                     UNION ALL SELECT channel,account,kind,target,max(name) AS name FROM mail
                     WHERE channel=? AND account=? GROUP BY channel,account,kind,target)
                 GROUP BY channel,account,kind,target ORDER BY kind,target"""
        with self.db() as db:
            return [dict(r) for pair in self._accounts(scopes) for r in db.execute(sql, (*pair, *pair))]

    def evidence_rows(self, chat, limit=300, *, before=None):
        bounds = " AND (stamp,id)<(?,?)" if before else ""
        with self.db() as db:
            return [dict(r) for r in db.execute(f"""SELECT id,remote_id,stamp,author,sender,sent_stamp,substr(text,1,1800) AS text FROM mail
                WHERE (channel,account,kind,target)=(?,?,?,?){bounds} ORDER BY stamp DESC,id DESC LIMIT ?""",
                (*(chat[k] for k in ("channel","account","kind","target")),*(before or ()),limit))][::-1]

    def clear(self, scopes):
        where, params = self.scope(scopes)
        with self.db() as db:
            db.execute("PRAGMA secure_delete=ON")
            db.execute(f"DELETE FROM mail WHERE {where}", params)
            db.execute(f"DELETE FROM sync_state WHERE {where}", params)
            db.execute(f"DELETE FROM scan_pages WHERE {where}", params)
            db.execute(f"DELETE FROM review_scope WHERE {where}", params)
            db.execute(f"DELETE FROM task_group_checks WHERE {where}", params)

    def reset_all(self, scopes, since):
        """重置所有账号的本机副本，保留单调递增的编号，避免旧链接指向新消息。"""
        with self.db() as db:
            db.execute("PRAGMA secure_delete=ON")
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM mail")  # 级联清除待办、来源、附件关联和截止建议。
            db.execute("DELETE FROM sync_state")
            db.execute("DELETE FROM scan_pages")
            db.execute("DELETE FROM task_group_checks")
            db.execute("DELETE FROM review_scope")
            db.execute("INSERT OR REPLACE INTO inbox_reset VALUES(1,?)", (since,))
            db.executemany("INSERT INTO review_scope VALUES(?,?,?)",
                           [(channel, account, since) for channel, account in self._accounts(scopes)])
        self.reset_at = since

    def search_mail(self, scopes, query="", before=0, limit=40):
        where, params = self.scope(scopes)
        if not isinstance(query, str) or len(query) > 200 or type(before) is not int or before < 0:
            raise ValueError("查询参数无效。")
        with self.db() as db:
            return [
                dict(r)
                for r in db.execute(
                    f"""SELECT id,channel,account,kind,target,name,author,stamp,origin,direction,
                   substr(text,1,180) AS preview FROM mail WHERE {where} AND (?=0 OR id<?)
                   AND (instr(text,?) OR instr(name,?) OR target=?) ORDER BY id DESC LIMIT ?""",
                    (*params, before, before, query, query, query, limit),
                )
            ]

    def scan_page(self, key, *, connection=None):
        with self.db(connection) as db:
            row = db.execute(
                "SELECT * FROM scan_pages WHERE channel=? AND account=? AND kind=? AND target=?", key
            ).fetchone()
            return dict(row) if row else None

    def finish_scan(self, key, name, baseline, anchor, note, page, *, connection=None):
        with self.db(connection) as db:
            self.progress(*key, name, baseline, anchor, note, connection=db)
            if page:
                db.execute("INSERT OR REPLACE INTO scan_pages VALUES(?,?,?,?,?,?,?)", (*key, *page))
            else:
                db.execute(
                    "DELETE FROM scan_pages WHERE channel=? AND account=? AND kind=? AND target=?", key
                )

    def cursor(self, channel, account, kind, target, *, connection=None):
        with self.db(connection) as db:
            row = db.execute(
                "SELECT * FROM sync_state WHERE channel=? AND account=? AND kind=? AND target=?",
                (channel, str(account), kind, str(target)),
            ).fetchone()
            return dict(row) if row else None

    def progress(self, channel, account, kind, target, name, baseline, anchor, note, *, connection=None):
        with self.db(connection) as db:
            db.execute(
                """INSERT INTO sync_state VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(channel,account,kind,target)
                 DO UPDATE SET name=excluded.name,baseline=excluded.baseline,anchor=excluded.anchor,note=excluded.note,checked=excluded.checked""",
                (channel, str(account), kind, str(target), name, baseline, str(anchor), note, time.time()),
            )

    def coverage(self, scopes):
        where, params = self.scope(scopes)
        with self.db() as db:
            return _rows(db.execute(
                f"""SELECT s.*,(SELECT remote_id FROM mail m WHERE
                (m.channel,m.account,m.kind,m.target)=(s.channel,s.account,s.kind,s.target) ORDER BY m.stamp DESC,m.id DESC LIMIT 1) AS latest
                FROM sync_state s WHERE {where} ORDER BY checked DESC,target""",
                params,
            ))

    def match_contacts(self, scopes, who):
        where, params = self.scope(scopes)
        with self.db() as db:
            fields = "channel,account,kind,target,name"
            return [
                dict(r)
                for r in db.execute(
                    f"""SELECT {fields} FROM sync_state WHERE {where} AND (target=? OR name=? COLLATE NOCASE)
                UNION SELECT {fields} FROM mail WHERE {where} AND (target=? OR name=? COLLATE NOCASE)""",
                    (*params, who, who, *params, who, who),
                )
            ]
