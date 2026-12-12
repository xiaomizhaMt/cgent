"""单一桌面对话的 SQLite 原文档案。提交摘要和推进游标在同一个事务中完成。"""

from contextlib import closing, contextmanager
from pathlib import Path
import json
import sqlite3

from ..conversation_types import Checkpoint, Fragment
from .long_memory import LongMemory


class ConversationJournal(LongMemory):
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "conversation.sqlite3"
        self.legacy = self.root / "conversation.json"
        with self._db() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, text TEXT NOT NULL, time TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS memory (singleton INTEGER PRIMARY KEY CHECK(singleton=1), next_id INTEGER NOT NULL, offset INTEGER NOT NULL, notes TEXT NOT NULL, revision INTEGER NOT NULL, batches INTEGER NOT NULL)"
            )
            db.execute("CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY)")
            db.execute(
                "CREATE TABLE IF NOT EXISTS display_runs (message_id INTEGER PRIMARY KEY, summary TEXT NOT NULL)"
            )
            db.execute("INSERT OR IGNORE INTO memory VALUES(1,1,0,'',0,0)")
            if not db.execute("SELECT 1 FROM metadata WHERE key='legacy_imported'").fetchone():
                # 先校验旧的原文，再一次性提交导入标记；重启不会重复导入。
                old = json.loads(self.legacy.read_text(encoding="utf-8-sig")) if self.legacy.exists() else []
                if not isinstance(old, list) or any(
                    not isinstance(m, dict)
                    or m.get("kind") not in ("user", "answer", "tool")
                    or not isinstance(m.get("text"), str)
                    or not isinstance(m.get("time", ""), str)
                    for m in old
                ):
                    raise ValueError("旧 conversation.json 格式异常，原文件已保留。")
                db.executemany(
                    "INSERT INTO messages(kind,text,time) VALUES(?,?,?)",
                    ((m["kind"], m["text"], m.get("time", "")) for m in old),
                )
                db.execute("INSERT INTO metadata VALUES('legacy_imported')")
            self.setup_long_memory(db)

    @contextmanager
    def _db(self):
        # GUI 与后台循环可能在不同线程进入。连接只属于本次操作，不跨线程共享。
        with closing(sqlite3.connect(self.path, timeout=4)) as db:
            db.row_factory = sqlite3.Row
            with db:
                yield db

    def append(self, kind, text, stamp, *, contextual=True):
        if kind not in ("user", "answer", "tool") or not isinstance(text, str):
            raise ValueError("无效的对话记录。")
        with self._db() as db:
            rid = db.execute(
                "INSERT INTO messages(kind,text,time,contextual) VALUES(?,?,?,?)",
                (kind, text, stamp, int(contextual)),
            ).lastrowid
            if contextual and kind in {"user", "answer"}:
                self.index_source(db, rid, text)
            return rid

    def latest(self, limit=120):
        with self._db() as db:
            rows = db.execute(
                "SELECT id,kind,text,time,summary FROM messages LEFT JOIN display_runs ON message_id=id ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [
                dict(
                    id=r["id"],
                    kind=r["kind"],
                    text=r["text"],
                    time=r["time"],
                    **({"run": json.loads(r["summary"])} if r["summary"] else {}),
                )
                for r in reversed(rows)
            ]

    def save_run(self, message_id, meta):
        # 只存执行摘要和计量；流式草稿和思考文字不写入档案。
        with self._db() as db:
            db.execute(
                "INSERT OR REPLACE INTO display_runs VALUES(?,?)",
                (message_id, json.dumps(meta, ensure_ascii=False)),
            )

    def checkpoint(self):
        with self._db() as db:
            row = db.execute(
                "SELECT next_id,offset,notes,revision,batches FROM memory WHERE singleton=1"
            ).fetchone()
            return Checkpoint(*row)

    def history_size(self, cp, before):
        with self._db() as db:
            row = db.execute(
                """SELECT coalesce(sum(length(CAST(CASE WHEN id=? THEN substr(text,?+1)
                ELSE text END AS BLOB))+12),0), count(*) FROM messages WHERE contextual=1 AND id>=? AND id<?""",
                (cp.next_id, cp.offset, cp.next_id, before),
            ).fetchone()
            return row[0], row[1]

    def recent_bytes(self, cp, before, budget):
        rows = []
        with self._db() as db:
            for kind, value in db.execute(
                """SELECT kind,CASE WHEN id=? THEN substr(text,?+1) ELSE text END
                FROM messages WHERE contextual=1 AND id>=? AND id<? ORDER BY id DESC""",
                (cp.next_id, cp.offset, cp.next_id, before),
            ):
                budget -= 12
                if budget <= 0:
                    break
                raw = value.encode("utf8")
                if len(raw) > budget:
                    mark = " …〔原文可查〕… "
                    left = max(0, budget - len(mark.encode("utf8")))
                    if left > 6:
                        rows.append(
                            (
                                kind,
                                raw[: left // 2].decode("utf8", "ignore")
                                + mark
                                + raw[-(left - left // 2) :].decode("utf8", "ignore"),
                            )
                        )
                    break
                rows.append((kind, value))
                budget -= len(raw)
        return rows[::-1]

    def pending(self, cp, before, keep_turns, char_budget):
        """给最近的完整用户轮次留空间；过长的单条消息仍可按偏移量分批整理。"""
        with self._db() as db:
            bounds = (cp.next_id, before)
            turns, chars, entries = db.execute(
                "SELECT COALESCE(SUM(kind='user'),0), COALESCE(SUM(length(text)),0), COUNT(*) FROM messages WHERE contextual=1 AND id>=? AND id<?",
                bounds,
            ).fetchone()
            chars = max(0, chars - cp.offset)
            start, used, kept = before, 0, 0
            for rid, kind, size in db.execute(
                "SELECT id,kind,length(text) FROM messages WHERE contextual=1 AND id>=? AND id<? ORDER BY id DESC",
                bounds,
            ):
                used += size - (cp.offset if rid == cp.next_id else 0)
                if used > char_budget:
                    break
                if kind == "user":
                    kept += 1
                    start = rid
                    if kept >= keep_turns:
                        break
            return turns, chars, entries, start

    def fragments(self, cp, until, limit):
        # 把各片段的总读取量限制住，大附件/很长的回答不会整块载入摘要请求。
        left = limit
        rows = []
        with self._db() as db:
            for rid, kind, size in db.execute(
                "SELECT id,kind,length(text) FROM messages WHERE contextual=1 AND id>=? AND id<? ORDER BY id LIMIT 64",
                (cp.next_id, until),
            ):
                off = cp.offset if rid == cp.next_id else 0
                take = max(0, min(size - off, left))
                text = db.execute(
                    "SELECT substr(text,?,?) FROM messages WHERE id=?", (off + 1, take, rid)
                ).fetchone()[0]
                rows.append(Fragment(rid, kind, text, size, off))
                left -= take
                if left <= 0:
                    break
        return rows

    def advance(self, cp, next_id, offset, notes):
        with self._db() as db:
            return (
                db.execute(
                    "UPDATE memory SET next_id=?,offset=?,notes=?,revision=revision+1,batches=batches+1 WHERE singleton=1 AND revision=?",
                    (next_id, offset, notes, cp.revision),
                ).rowcount
                == 1
            )

    def recent(self, cp, before, char_budget, limit):
        rows = []
        available = char_budget
        with self._db() as db:
            for rid, kind, length in db.execute(
                "SELECT id,kind,length(text) FROM messages WHERE contextual=1 AND id>=? AND id<? ORDER BY id DESC LIMIT ?",
                (cp.next_id, before, limit),
            ):
                if available < 32:
                    break
                off = cp.offset if rid == cp.next_id else 0
                count = max(0, length - off)
                if count <= available:
                    snippet = db.execute(
                        "SELECT substr(text,?) FROM messages WHERE id=?", (off + 1, rid)
                    ).fetchone()[0]
                else:
                    mark = " …〔中间省略，原文可查〕… "
                    first = (available - len(mark)) // 2
                    last = available - len(mark) - first
                    a, b = db.execute(
                        "SELECT substr(text,?,?), substr(text,-?) FROM messages WHERE id=?",
                        (off + 1, first, last, rid),
                    ).fetchone()
                    snippet = a + mark + b
                if snippet:
                    rows.append((kind, snippet))
                    available -= len(snippet)
        return rows[::-1]

    def info(self):
        with self._db() as db:
            count, covered, offset, batches, notes = db.execute(
                """SELECT (SELECT count(*) FROM messages), (SELECT count(*) FROM messages WHERE id<next_id),
                          offset,batches,notes FROM memory WHERE singleton=1"""
            ).fetchone()
        return dict(total=count, covered=covered, partial=bool(offset), batches=batches, summary=notes)

    def search(self, query="", before=None):
        if (
            not isinstance(query, str)
            or len(query) > 400
            or (before is not None and (type(before) is not int or before < 1))
        ):
            raise ValueError("无效的历史查询。")
        boundary = "id<? AND " if before is not None else ""
        params = (query, before, query) if before is not None else (query, query)
        with self._db() as db:
            rows = db.execute(
                f"""SELECT id,kind,time,substr(text,max(1,instr(lower(text),lower(?))-35),180) AS excerpt
                    FROM messages WHERE {boundary}instr(lower(text),lower(?))>0
                    ORDER BY id DESC LIMIT 21""",
                params,
            ).fetchall()
            return {
                "items": [dict(row) for row in rows[:20]],
                "next": rows[19]["id"] if len(rows) > 20 else None,
            }

    def entry(self, rid):
        if type(rid) is not int or rid < 1:
            raise ValueError("无效的记录编号。")
        with self._db() as db:
            row = db.execute("SELECT id,kind,text,time FROM messages WHERE id=?", (rid,)).fetchone()
            if row is None:
                raise ValueError("原记录不存在或已清空。")
            return dict(row)

    def clear(self, *, forget_notes=False):
        # 老版本留在磁盘上的副本也应在用户明确清空时清除。
        if self.legacy.exists():
            self.legacy.unlink()
        with self._db() as db:
            db.execute("PRAGMA secure_delete=ON")
            db.execute("DELETE FROM messages")
            if self.fts:
                db.execute("DELETE FROM recall_index")
                # FTS5 的普通删除会保留旧分词段。从已清空的内容表重建空索引。
                db.execute("INSERT INTO recall_index(recall_index) VALUES('rebuild')")
            if forget_notes:
                db.execute("DELETE FROM saved_notes")
            else:
                db.execute("UPDATE saved_notes SET source_id=NULL")
            db.execute("DELETE FROM display_runs")
            db.execute(
                "UPDATE memory SET next_id=1,offset=0,notes='',revision=revision+1,batches=0 WHERE singleton=1"
            )
