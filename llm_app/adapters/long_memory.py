"""可管理的长期条目与有出处的原文检索，和桌面档案共用事务。"""

import re
import sqlite3
from ..memory_text import terms, SECRET


class LongMemory:
    def setup_long_memory(self, db):
        if "contextual" not in {r[1] for r in db.execute("PRAGMA table_info(messages)")}:
            db.execute("ALTER TABLE messages ADD COLUMN contextual INTEGER NOT NULL DEFAULT 1")
        db.execute("""CREATE TABLE IF NOT EXISTS saved_notes(id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL COLLATE NOCASE UNIQUE, body TEXT NOT NULL, source_id INTEGER,
            changed TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
        index_existed = bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='recall_index'").fetchone())
        try:
            db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS recall_index USING fts5(terms)")
            self.fts = True
        except sqlite3.OperationalError:
            self.fts = False
        if self.fts and (not index_existed or not db.execute("SELECT 1 FROM metadata WHERE key='recall-v1'").fetchone()):
            db.execute("DELETE FROM recall_index")
            for rid, text in db.execute(
                "SELECT id,text FROM messages WHERE kind IN ('user','answer') AND contextual=1"
            ):
                self.index_source(db, rid, text)
            db.execute("INSERT INTO recall_index(recall_index) VALUES('integrity-check')")
            db.execute("INSERT OR IGNORE INTO metadata VALUES('recall-v1')")

    @staticmethod
    def _index_terms(text):
        if SECRET.search(text):
            return ""
        return " ".join(terms(text[:16000] + (" " + text[-4000:] if len(text) > 16000 else "")))

    def index_source(self, db, rid, text):
        if self.fts and (value := self._index_terms(text)):
            db.execute("INSERT INTO recall_index(rowid,terms) VALUES(?,?)", (rid, value))

    def check_recall_index(self, *, repair=False, cancelled=None):
        if not self.fts:
            raise ValueError("当前 SQLite 未提供 FTS5，记忆检索使用备用查询。")
        with self._db() as db:
            if cancelled is not None:
                db.set_progress_handler(cancelled.is_set, 1000)
            db.execute("BEGIN IMMEDIATE" if repair else "BEGIN")
            db.execute("CREATE TEMP TABLE expected(id INTEGER PRIMARY KEY, terms TEXT NOT NULL)")
            rows = db.execute("SELECT id,text FROM messages WHERE contextual=1 AND kind IN ('user','answer')")
            db.executemany("INSERT INTO expected VALUES(?,?)", (
                (row[0], value) for row in rows if (value := self._index_terms(row[1]))
            ))
            extra = "SELECT rowid,terms FROM recall_index EXCEPT SELECT id,terms FROM expected"
            missing = "SELECT id,terms FROM expected EXCEPT SELECT rowid,terms FROM recall_index"

            def difference():
                return sum(db.execute(f"SELECT count(*) FROM ({query})").fetchone()[0] for query in (extra, missing))

            count = difference()
            if not count:
                db.execute("INSERT INTO recall_index(recall_index) VALUES('integrity-check')")
            if count and repair:
                db.execute("DELETE FROM recall_index")
                db.execute("INSERT INTO recall_index(rowid,terms) SELECT id,terms FROM expected")
                if difference():
                    raise sqlite3.DatabaseError("重建后的检索索引与原文不一致。")
                db.execute("INSERT INTO recall_index(recall_index) VALUES('integrity-check')")
            if cancelled is not None and cancelled.is_set():
                raise sqlite3.OperationalError("索引检查已取消。")
            return count

    def notes(self):
        with self._db() as db:
            return [dict(r) for r in db.execute("SELECT * FROM saved_notes ORDER BY changed DESC,id DESC")]

    def save_note(self, title, body, source=None, replace_only=False):
        if not all(isinstance(s, str) for s in (title, body)):
            raise ValueError("请填写记忆名称和内容。")
        title, body = title.strip(), body.strip()
        if not 1 <= len(title) <= 80 or not 1 <= len(body) <= 1500:
            raise ValueError("名称限 80 字，内容限 1500 字。")
        if SECRET.search(title + " " + body):
            raise ValueError("请不要把密码、令牌或密钥存为长期记忆。")
        with self._db() as db:
            match = db.execute("SELECT id FROM saved_notes WHERE title=?", (title,)).fetchone()
            if replace_only and not match:
                raise ValueError("没有这个名称的长期记忆。")
            db.execute(
                """INSERT INTO saved_notes(title,body,source_id) VALUES(?,?,?)
              ON CONFLICT(title) DO UPDATE SET body=excluded.body,source_id=excluded.source_id,changed=CURRENT_TIMESTAMP""",
                (title, body, source),
            )
            return dict(db.execute("SELECT * FROM saved_notes WHERE title=?", (title,)).fetchone())

    def forget_note(self, which):
        with self._db() as db:
            numeric = isinstance(which, int) or (isinstance(which, str) and re.fullmatch(r"#\d+", which))
            col, val = ("id", int(str(which).lstrip("#"))) if numeric else ("title", which)
            db.execute("PRAGMA secure_delete=ON")
            return db.execute(f"DELETE FROM saved_notes WHERE {col}=?", (val,)).rowcount == 1

    def apply_memory_edit(self, before, changes, checkpoint, summary):
        expected = {r["id"]: r for r in before}
        try:
            with self._db() as db:
                db.execute("PRAGMA secure_delete=ON")
                db.execute("BEGIN IMMEDIATE")
                for change in changes:
                    if change["op"] == "add":
                        continue
                    row = db.execute("SELECT * FROM saved_notes WHERE id=?", (change["id"],)).fetchone()
                    if row is None or dict(row) != expected.get(change["id"]):
                        raise ValueError("记忆在预览后已变化，请重新生成调整方案。")
                for change in changes:
                    if change["op"] == "forget":
                        db.execute("DELETE FROM saved_notes WHERE id=?", (change["id"],))
                for change in changes:
                    if change["op"] == "update":
                        db.execute("UPDATE saved_notes SET title=?,body=?,changed=CURRENT_TIMESTAMP WHERE id=?",
                                   (change["title"], change["body"], change["id"]))
                    elif change["op"] == "add":
                        db.execute("INSERT INTO saved_notes(title,body) VALUES(?,?)", (change["title"], change["body"]))
                if summary is not None and not db.execute(
                    "UPDATE memory SET notes=?,revision=revision+1 WHERE singleton=1 AND revision=?",
                    (summary, checkpoint.revision)
                ).rowcount:
                    raise ValueError("摘要在预览后已变化，请重新生成调整方案。")
        except sqlite3.IntegrityError:
            raise ValueError("调整后的记忆名称重复，请重新核对。") from None

    def relevant(self, query, before, recent=(), limit=4):
        keys = terms(query)[:36]
        if not keys or SECRET.search(query):
            return []
        with self._db() as db:
            if self.fts:
                q = " OR ".join('"' + t + '"' for t in keys)
                sql = """SELECT m.id,m.kind,m.text,m.time FROM recall_index JOIN messages m ON m.id=recall_index.rowid
                     WHERE recall_index MATCH ? AND m.id<? AND m.contextual=1 """
                rows = list(db.execute(sql + "ORDER BY rank LIMIT 32", (q, before)))
                rows.extend(db.execute(sql + "ORDER BY m.id DESC LIMIT 12", (q, before)))
            else:
                cond = " OR ".join("instr(lower(text),?)" for _ in keys)
                rows = list(
                    db.execute(
                        "SELECT id,kind,text,time FROM messages WHERE contextual=1 AND kind IN ('user','answer') AND id<? AND ("
                        + cond
                        + ") ORDER BY id DESC LIMIT 48",
                        (before, *keys),
                    )
                )
        picked = {}
        for r in rows:
            text = r["text"]
            if (
                r["id"] in picked
                or SECRET.search(text)
                or any(text and text in item.get("content", "") for item in recent)
            ):
                continue
            matched = set(keys) & set(terms(text[:16000] + (" " + text[-4000:] if len(text) > 16000 else "")))
            if not matched:
                continue
            strongest = max(matched, key=lambda x: (any(c.isdigit() for c in x), len(x)))
            score = sum(7 if any(c.isdigit() for c in s) else 2 if len(s) > 2 else 1 for s in matched)
            if score < 2 and not (len(keys) <= 2 and len(strongest) >= 2):
                continue
            idx = max(0, text.casefold().find(strongest) - 90)
            excerpt = text if len(text) <= 380 else ("…" if idx else "") + text[idx : idx + 370] + "…"
            picked[r["id"]] = (score, dict(id=r["id"], kind=r["kind"], time=r["time"], excerpt=excerpt))
        ranked = sorted(
            picked.values(), key=lambda x: (x[0], x[1]["kind"] == "user", x[1]["id"]), reverse=True
        )
        # 同一事项的新更正与较早证据并列，保留时间顺序。
        if ranked and limit > 1:
            newest = max(
                (r for r in ranked if r[1]["kind"] == "user" and r[0] >= max(2, ranked[0][0] // 3)),
                key=lambda r: r[1]["id"],
                default=None,
            )
            chosen = ranked[:limit]
            if newest and newest not in chosen:
                chosen[-1] = newest
        else:
            chosen = ranked[:limit]
        return sorted((r for _, r in chosen), key=lambda r: r["id"])
