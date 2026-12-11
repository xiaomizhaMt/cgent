"""用稳定的主事项编号组织原始条目。来源、附件和旧链接都可以回溯。"""

import hashlib
from ..mail_materials import source_fields
import json


GROUP_SCHEMA = """
CREATE INDEX IF NOT EXISTS todo_parent ON todos(merged_into);
CREATE INDEX IF NOT EXISTS task_event_source ON task_events(mail_id,task_id);
CREATE TABLE IF NOT EXISTS task_group_checks(channel TEXT,account TEXT,kind TEXT,target TEXT,digest TEXT NOT NULL,
 PRIMARY KEY(channel,account,kind,target));
CREATE VIEW IF NOT EXISTS grouped_task_events AS
 SELECT e.id,coalesce(t.merged_into,t.id) AS task_id,e.mail_id,e.action,e.quote,e.due
 FROM task_events e JOIN todos t ON t.id=e.task_id;
"""

GROUP_VERSION = "3:"
# 再次归并时成员直接指向最新主项，旧链接不用逐层追踪。
MEMBERS = "SELECT id FROM todos WHERE id=:tid OR merged_into=:tid"


def install(db):
    db.executescript(GROUP_SCHEMA)
    for table, event, which in (
        ("todos", "INSERT", "NEW"),
        ("todos", "UPDATE", "NEW"),
        ("todos", "DELETE", "OLD"),
        ("task_events", "INSERT", "NEW"),
        ("task_events", "UPDATE", "NEW"),
        ("task_events", "DELETE", "OLD"),
    ):
        parent = (
            f"{which}.mail_id"
            if table == "todos"
            else f"(SELECT mail_id FROM todos WHERE id={which}.task_id)"
        )
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS invalidate_group_{table}_{event} AFTER {event} ON {table}
            BEGIN DELETE FROM task_group_checks WHERE (channel,account,kind,target)=
            (SELECT channel,account,kind,target FROM mail WHERE id={parent}); END""")


def _excerpt(body, quote, limit=460):
    if len(body) <= limit:
        return body
    start = max(0, body.find(quote) - 60)
    return body[start : start + limit]


def source_info(row, mid, quote):
    return dict(id=mid, **source_fields(row), quote=_excerpt(row["text"], quote))


def snapshot(db, key):
    tasks = {}
    for row in db.execute(
        """SELECT t.id,t.status,coalesce(nullif(t.group_title,''),t.title) AS title,
            t.mail_id,t.quote,t.scheduled_for,t.deadline_at,t.follow_locked,t.follow,t.starts,t.ends,t.remind,t.due,t.ownership,m.stamp,m.text,m.sent_stamp,m.sender,m.author,m.remote_id,m.channel,m.name
            FROM todos t JOIN mail m ON m.id=t.mail_id WHERE t.status IN ('open','done','cancelled') AND t.merged_into IS NULL
            AND (m.channel,m.account,m.kind,m.target)=(?,?,?,?) ORDER BY m.stamp,t.id""",
        key,
    ):
        t = dict(row)
        t["sources"] = [source_info(row, t["mail_id"], t["quote"])]
        t.pop("text")
        t["chat"] = dict(channel=key[0], account=key[1], kind=key[2], target=key[3], name=t["name"])
        tasks[t["id"]] = t
    earliest = min((t["stamp"] for t in tasks.values() if t["status"] == "open"), default=float("inf"))
    # 已结束条目只提供后续通知证据，不作为主事项、不恢复为待办。
    closed = [t["id"] for t in tasks.values() if t["status"] != "open" and t["stamp"] >= earliest][-16:]
    tasks = {i: t for i, t in tasks.items() if t["status"] == "open" or i in closed}
    if len(tasks) > 1:
        for e in db.execute(
            """SELECT e.task_id,e.mail_id,m.stamp,e.quote,m.text,m.sent_stamp,m.sender,m.author,m.remote_id,m.channel FROM grouped_task_events e
                JOIN mail m ON m.id=e.mail_id WHERE (m.channel,m.account,m.kind,m.target)=(?,?,?,?)
                AND e.action!='关联资料' ORDER BY m.stamp DESC,e.id DESC""",
            key,
        ):
            t = tasks.get(e["task_id"])
            if (
                t
                and e["quote"]
                and len(t["sources"]) < 5
                and not any(s["id"] == e["mail_id"] for s in t["sources"])
            ):
                t["sources"].append(source_info(e, e["mail_id"], e["quote"]))
    items = list(tasks.values())
    signature = (
        GROUP_VERSION
        + hashlib.sha256(json.dumps(items, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    )
    return items, signature


def apply_groups(db, key, expected, groups, apply_notice):
    """比较并交换整个模型输入，避免把等待推理期间已经变化的待办错误归并。"""
    live, digest = snapshot(db, key)
    if digest != expected:
        return None
    by_id = {t["id"]: t for t in live}
    merged = 0
    used = set()
    for group in groups:
        title, ids, changes = group["title"], group["members"], group.get("changes", [])
        if len(set(ids)) != len(ids) or len(ids) < 2 or not set(ids) <= by_id.keys() or set(ids) & used:
            raise ValueError("待办归并范围已变化。")
        used.update(ids)
        rows = [by_id[i] for i in ids if by_id[i]["status"] == "open"]
        if not rows or rows[0]["id"] != ids[0]:
            raise ValueError("已结束事项不能作为被修改的待办。")
        confirmed = {r["deadline_at"] for r in rows if r["deadline_at"]}
        locked = [r for r in rows if r["follow_locked"]]
        settings = {(r["follow"], r["starts"], r["ends"], r["remind"]) for r in locked}
        slots = {(r["starts"], r["ends"]) for r in rows if r["starts"]}
        directions = {r["follow"] for r in rows if r["follow"]}
        if len(confirmed) > 1 or len(settings) > 1:
            continue
        root = by_id[ids[0]]
        tid = root["id"]
        protected = locked[0] if locked else root
        for other in (r["id"] for r in rows):
            if other == tid:
                continue
            db.execute("UPDATE todos SET merged_into=? WHERE merged_into=?", (tid, other))
            db.execute("UPDATE todos SET merged_into=?,status='merged' WHERE id=?", (tid, other))
            db.execute(
                """INSERT OR IGNORE INTO task_candidates(mail_id,task_id,remind,state,quote,due,deadline,basis,reviewed)
                SELECT mail_id,?,remind,state,quote,due,deadline,basis,reviewed FROM task_candidates WHERE task_id=?""",
                (tid, other),
            )
            db.execute("DELETE FROM task_candidates WHERE task_id=?", (other,))
            merged += 1
        # 人工确认过的日期、跟进或提醒优先；原条目的历史字段仍留在成员记录中。
        start, end = (protected["starts"], protected["ends"]) if locked else (root["starts"], root["ends"])
        if not start and len(slots) == 1 and not locked:
            start, end = next(iter(slots))
        remind = (
            protected["remind"] if locked else min((r["remind"] for r in rows if r["remind"]), default="")
        )
        follow = protected["follow"] or (directions.pop() if len(directions) == 1 else "")
        db.execute(
            "UPDATE todos SET group_title=?,deadline_at=?,starts=?,ends=?,remind=?,follow=?,follow_locked=? WHERE id=?",
            (title, next(iter(confirmed), ""), start, end, remind, follow, int(bool(locked)), tid),
        )
        proposals = db.execute(
            f"""SELECT p.id,p.proposed,p.status FROM deadline_proposals p JOIN mail m ON m.id=p.mail_id
                WHERE p.task_id IN ({MEMBERS}) ORDER BY m.stamp DESC,m.id DESC,p.id DESC""",
            dict(tid=tid),
        ).fetchall()
        if proposals:
            newest = proposals[0]
            keep = (
                newest["id"] if newest["status"] == "pending" and newest["proposed"] not in confirmed else -1
            )
            db.execute(
                f"UPDATE deadline_proposals SET status='superseded' WHERE task_id IN ({MEMBERS}) AND status='pending' AND id<>:keep",
                dict(tid=tid, keep=keep),
            )
        for change in sorted(
            changes,
            key=lambda c: db.execute("SELECT stamp FROM mail WHERE id=?", (c["source"],)).fetchone()[0],
        ):
            written = apply_notice(db, tid, change)
            if written and len(rows) == 1:
                merged += 1
    after = snapshot(db, key)[1] if groups else digest
    if not any(group.get("partial") for group in groups):
        db.execute("INSERT OR REPLACE INTO task_group_checks VALUES(?,?,?,?,?)", (*key, after))
    return merged
