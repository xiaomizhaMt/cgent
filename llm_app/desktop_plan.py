"""同一对话内只读查证和起草。仅在步骤完成后推进本地进度。"""

import asyncio
from datetime import datetime
import re
import secrets

from .activity import step
from .adapters.work_files import related_files
from .application.chat_sources import relevant_rows, select_target, choose_target
from .application.desktop_intent import plan_destination
from .application.work_plan import LABELS, compose, propose, supporting_terms
from .contracts import ChatTarget
from .memory_text import terms, SECRET


class WorkPlan:
    def __init__(self, app):
        self.app = app
        self.worker = None
        self.job = app.store.load("active-work", {})
        if self.job and self.job.get("status") == "running":
            self.job["status"] = "paused"
            self.job["note"] = "上次运行已中断，可继续未完成的步骤。"

    @property
    def active(self):
        return self.job.get("status") in {"running", "paused", "failed"}

    def scope(self):
        return dict(self.app.mail.scopes())

    def view(self):
        job = self.job
        if not job or job.get("hidden"):
            return None
        if job["scope"] != self.scope():
            return dict(id=job["id"], status="other", note="还原上次收件账号后可继续计划。", steps=[])
        return dict(id=job["id"], goal=job["goal"], status=job["status"], note=job["note"],
                    deliver=job["status"] == "done" and not job.get("submitted") and bool(plan_destination(job["goal"])),
                    completed=len(job["done"]), steps=[LABELS[k] for k in job["steps"]],
                    reports=list(job["done"]))

    def preview_delivery(self, key):
        self.check(key)
        job = self.job
        target = plan_destination(job["goal"])
        if job["status"] != "done" or not target or job.get("submitted"):
            raise ValueError("没有待确认的提交。")
        channel, kind, recipient = target
        rid = job["result_id"]
        body = self.app.journal.entry(rid)["text"]
        if channel == "qq":
            box = self.app.session.outbox
            if not box:
                raise ValueError("请先连接指定的 QQ 账号。")
            draft = box.prepare(kind, recipient, body)
            destination = f"QQ {draft.account} → {'群聊' if kind == 'group' else '私聊'} {recipient}"
        else:
            wx = self.app.tools.wechat
            if wx.target != recipient or not wx.window:
                raise ValueError("请先绑定指名的微信会话。")
            generation = wx.generation
            destination = f"微信 {self.app.mail.wx_profile} → {recipient}"

        async def submit():
            self.check(key)
            if job.get("submitted") or job["result_id"] != rid:
                raise ValueError("草稿已变化或已提交，请重新核对。")
            if channel == "qq" and box is not self.app.session.outbox:
                raise ValueError("QQ 连接已变化。")
            if channel == "wechat" and (wx.generation != generation or wx.target != recipient):
                raise ValueError("微信会话已变化。")
            job.update(submitted=True, note="已尝试提交，请核对回执。")
            self.save()
            if channel == "qq":
                receipt = await box.confirm(draft)
            else:
                receipt = "仅预览，未发送" if self.app.cfg.DRY_RUN else await wx.send(recipient, body)
            job["note"] = destination + " · " + str(receipt)
            self.save()
            return job["note"]

        return self.app.tools.plan("核对并提交正文", destination + "\n\n" + body, submit)

    def save(self):
        self.app.store.save("active-work", self.job)
        self.app.rev += 1

    def clear(self):
        if self.job:
            self.job = {}
            self.save()

    def check(self, key):
        if not self.job or self.job.get("id") != key:
            raise ValueError("计划已经变化。")
        if self.job["scope"] != self.scope():
            raise ValueError("当前收件账号已变化，计划已暂停。")

    async def control(self, op, key):
        if op not in {"pause", "stop", "dismiss"} or not self.job or key != self.job["id"]:
            raise ValueError("计划已变化，请刷新。")
        if self.worker and not self.worker.done():
            self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)
        if op == "dismiss" and self.job.get("status") == "done":
            self.job["hidden"] = True
            self.save()
        elif op != "pause":
            self.clear()
        return self.view()

    def previous_draft(self, text):
        job = self.job
        if not job or job.get("status") != "done" or job.get("scope") != self.scope():
            return None
        if not re.search(r"刚才的?(?:草稿|结果|回答|报告)|(?:这份|上述|上面|继续|再|请|帮我)(?:把|将|给)?(?:改写|润色|补上|补充|完善|精简|改短|展开|修改|核对)|^改成", text):
            return None
        last = next((m for m in reversed(self.app.history) if m["kind"] == "answer"), None)
        return last if last and last["id"] == job.get("result_id") else None

    async def revise(self, request, previous):
        window, output = self.budget()
        payload = dict(goal=request, sources=[dict(text=previous["text"], history=previous["id"])],
                       notes=self.app.mail.preferences())
        answer = await compose(self.app.mail.model(), payload, "draft", window, output)
        self.check(self.job["id"])
        self.job["result_id"] = self.app.add("answer", answer, contextual=False)
        self.app.latest_draft = answer
        self.save()
        return {"message": answer}

    def budget(self):
        return self.app.session.external_context or (self.app.cfg.NUM_CTX, self.app.cfg.NUM_PREDICT)

    async def start(self, goal, source, before):
        if self.active:
            raise ValueError("已有未完成的计划，可以调整、继续或结束它。")
        if SECRET.search(goal):
            raise ValueError("请移除计划里的密钥或密码。")
        previous = []
        if self.app.memory_enabled and self.app.prefs.get("use_long_memory", True):
            previous = await asyncio.to_thread(self.app.journal.relevant, goal, before, limit=3)
        context = [dict(history=r["id"], text=r["excerpt"]) for r in previous]
        if source and not SECRET.search(source.text):
            context.append(dict(file=source.title, text=source.text[:3200]))
        self.job = dict(id=secrets.token_hex(12), goal=goal, scope=self.scope(), status="running",
                        note="", steps=["plan"], done=[], sources=context)
        return await self.run(self.job["id"])

    async def messages(self):
        app, job = self.app, self.job
        mail = app.mail
        keys = supporting_terms(job["goal"], job["keywords"])
        keywords = " ".join(job["keywords"])
        scopes = mail.scopes()
        exclude = set(re.findall(r"(?:别|不(?:要|用|需)?)(?:查|看|读|搜索|查看|读取)(?:我的)?(微信|QQ)", job["goal"].upper()))
        only = re.search(r"(?:仅|只)(?:查|看|用|参考|查看)(?:我的)?(微信|QQ)", job["goal"].upper())
        selected = [(c, a) for c, a in scopes if c not in exclude and (not only or c == only[1])]
        evidence = []
        chats = mail.db.conversations(selected)
        runtime = app.session.qq
        for channel, account in selected:
            if not account:
                continue
            available = [c for c in chats if c["channel"] == channel]
            chat = select_target(available, job["goal"], keywords)
            connected = channel == "QQ" and mail.qq_connected() and mail.collect
            if connected and not chat and not app.session.demo:
                targets, _ = await app.recovery.reader.targets(runtime.gateway, runtime.chat.policy)
                known = {(c["kind"], c["target"], c["name"]) for c in available}
                for target, name in targets:
                    key = (target.kind, str(target.number), name)
                    if name and key not in known:
                        known.add(key)
                        available.append(dict(channel=channel, account=account, kind=target.kind, name=name,
                                              target=str(target.number)))
            if not chat and keys:
                candidates = [c for c in available if keys.intersection(terms(c["name"]))]
                chat = await choose_target(mail.model(), candidates, job["goal"], keywords)
            self.check(job["id"])
            if not chat:
                continue
            if connected:
                connected = runtime.chat.policy.allows(ChatTarget(chat["kind"], chat["target"]))
            rows, note = await mail._chat_rows(chat, scopes, runtime if connected else None)
            self.check(job["id"])
            matches = relevant_rows(rows, job["goal"], keywords, limit=8)
            for r in matches:
                if SECRET.search(r["text"]):
                    continue
                published = r["stamp"] if channel == "QQ" else r.get("sent_stamp")
                evidence.append(dict(channel=channel, chat=chat["name"], message=r["id"],
                                     author=r.get("author") or r.get("sender", ""),
                                     time=datetime.fromtimestamp(published or r["stamp"]).isoformat(timespec="minutes"),
                                     clock="发布时间" if published else "读取时间",
                                     text=r["text"][:420]))
            if not rows:
                evidence.append(dict(channel=channel, status=note))
        task_count = 0
        for task in mail.todos:
            if not keys:
                break
            if (task["channel"], str(task["account"])) not in selected:
                continue
            if keys.intersection(terms(task["title"] + " " + task["name"] + " " + task["quote"])) and not SECRET.search(task["quote"]):
                evidence.append(dict(task=task["id"], chat=task["name"], title=task["title"],
                                     deadline=task["deadline_at"], scheduled=task["scheduled_for"],
                                     proposed=task["suggested_deadline"], quote=task["quote"][:260]))
                task_count += 1
                if task_count == 5:
                    break
        job["sources"].extend(evidence)
        return f"已核对 {sum('message' in e for e in evidence)} 条消息、{task_count} 项待办"

    async def run(self, key, change=""):
        self.check(key)
        job = self.job
        if self.worker or not self.active:
            raise ValueError("当前计划不可重复运行。")
        if change:
            if not isinstance(change, str) or len(change) > 1000 or SECRET.search(change):
                raise ValueError("调整内容限 1000 字，请移除敏感凭据。")
            goal = job["goal"] + "\n主人补充要求：" + change
            if len(goal) > 6000:
                raise ValueError("计划内容过长，请精简补充。")
            job.update(goal=goal, steps=["plan"], done=[], checked="", sources=job["sources"][:job["initial"]])
            self.app.add("user", change, contextual=False)
        job.setdefault("initial", len(job["sources"]))
        self.worker = asyncio.current_task()
        if self.app.live_run:
            self.app.live_run.is_plan = True
        job.update(status="running", note="", notes=self.app.mail.preferences())
        try:
            self.save()
            model = self.app.mail.model()
            while len(job["done"]) < len(job["steps"]):
                self.check(key)
                stage = job["steps"][len(job["done"])]
                with step(LABELS[stage]) as report:
                    if stage == "plan":
                        stages, words = await propose(model, job["goal"], str(job["sources"]))
                        job.update(steps=["plan", *stages], keywords=words)
                        result = " → ".join(LABELS[k] for k in stages)
                    elif stage == "messages":
                        result = await self.messages()
                    elif stage == "files":
                        docs, partial = await related_files(self.app.tools, job["keywords"])
                        job["sources"].extend(docs)
                        result = "、".join(d["file"] for d in docs) or "未找到匹配的可读文件"
                        if partial:
                            result += "（部分位置未查完或不可读）"
                    else:
                        result = await compose(model, job, stage, *self.budget())
                        if stage == "check":
                            job["checked"] = result
                    self.check(key)
                    sources = [s["message"] for s in job["sources"] if s.get("message", 0)>0] if stage == "messages" else []
                    report(LABELS[stage], result[:600] if stage != "draft" else "结果已生成，等待你核对。", sources=sources)
                    job["done"].append(result[:400] if stage != "draft" else "结果已生成，等待你核对。")
                    if stage != "draft":
                        self.save()
            job.update(status="done", note="已生成草稿，核对后可保存。", sources=[], checked="", notes=[])
            job["result_id"] = self.app.add("answer", result, contextual=False)
            self.app.latest_draft = result
            self.save()
            return {"message": result}
        except asyncio.CancelledError:
            job.update(status="paused", note="已暂停，可继续或补充要求。")
            self.save()
            raise
        except Exception as exc:
            job.update(status="failed", note="本步未完成，可重试或调整要求。")
            self.save()
            raise ValueError(job["note"] + " " + str(exc)[:160]) from exc
        finally:
            self.worker = None
