"use strict";
window.cgentMail = function ({
  $,
  make,
  activity,
  call,
  run,
  clicks,
  warn,
  panel,
  openFile,
  openPage,
}) {
  let state = {}, archive = [], alertSig = "";
  const btn = (label, action) => {
    const b = make("button", label);
    b.onclick = async () => {
      try {
        await action();
      } catch (e) {
        warn(e.message);
      }
    };
    return b;
  };
  const note = (s) => make("p", s, "note");
  function field(label, el) {
    const wrap = make("label", label + " ");
    wrap.append(el);
    return wrap;
  }
  function opt(label, value) {
    const o = make("option", label);
    o.value = value;
    return o;
  }
  function stamp(v) {
    return new Date(v * 1000).toLocaleString("zh-CN", { hour12: false });
  }
  function highlight(text, quote) {
    const pre = make("pre"),
      i = quote ? text.indexOf(quote) : -1;
    if (i < 0) pre.textContent = text;
    else
      pre.append(
        document.createTextNode(text.slice(0, i)),
        make("mark", quote),
        document.createTextNode(text.slice(i + quote.length)),
      );
    return pre;
  }
  function source(parent, e, quote) {
    const name =
      e.author ||
      e.sender ||
      (e.direction === "outgoing" ? "本人" : "客户端未提供");
    parent.append(
      note(
        e.channel +
          " · 账号 " +
          e.account +
          " · " +
          (e.name || e.target) +
          (e.name && e.name !== e.target ? "（" + e.target + "）" : "") +
          " · 发送者 " +
          name,
      ),
      note(
        (e.channel === "微信" ? "读取于 " : "发送于 ") +
          stamp(e.stamp) +
          " · " +
          (e.origin === "history" ? "历史补收" : e.origin === "replay" ? "连接前回放" : "实时记录") +
          " · 消息标识 " +
          e.remote_id,
      ),
    );
    if (e.channel === "QQ") {
      const jump = make("a", undefined, "qq-original"), hint = note("");
      jump.href = "#qq-source-" + e.id;
      jump.title = "在 QQ 中打开这条原文所属的会话";
      jump.append(highlight(e.text, quote), make("span", "在 QQ 中打开会话 ↗", "source-link"));
      jump.onclick = async (event) => {
        event.preventDefault();
        if (window.getSelection()?.toString()) return;
        if (jump.getAttribute("aria-busy") === "true") return;
        jump.setAttribute("aria-busy", "true");
        hint.textContent = "正在 QQ 中定位会话…";
        try { hint.textContent = await call("mail_open_qq", { id: e.id }); }
        catch (error) { hint.textContent = error.message; }
        finally { jump.removeAttribute("aria-busy"); }
      };
      hint.setAttribute("role", "status");
      parent.append(jump, hint);
    } else parent.append(highlight(e.text, quote));
  }
  function modal(title) {
    $("taskTitle").textContent = title;
    $("taskContent").replaceChildren();
    if (!$("taskDialog").open) $("taskDialog").showModal();
    return $("taskContent");
  }
  clicks("closeTask", () => {
    $("taskDialog").close();
  });
  let beforeMail = 0,
    mailQuery = "",
    searchVersion = 0;
  async function searchMail(more) {
    const version = ++searchVersion;
    if (!more) {
      beforeMail = 0;
      mailQuery = $("mailQuery").value.trim();
      $("mailMatches").replaceChildren();
    }
    const rows = await call("mail_search", {
      query: mailQuery,
      before: beforeMail,
    });
    if (version !== searchVersion) return;
    if (!rows.length && !more)
      $("mailMatches").append(note("没有找到符合条件的已收录原文。"));
    for (const r of rows)
      $("mailMatches").append(
        btn(
          stamp(r.stamp) +
            " · " +
            r.channel +
            " · " +
            (r.name || r.target) +
            " · " +
            r.preview,
          async () =>
            source(
              modal("聊天原文 #" + r.id),
              await call("mail_source", { id: r.id }),
              mailQuery,
            ),
        ),
      );
    if (rows.length) beforeMail = rows[rows.length - 1].id;
    $("olderMail").hidden = rows.length < 40;
  }
  clicks("searchMail", () => searchMail(false));
  $("mailArchive").addEventListener("toggle", () => {
    if ($("mailArchive").open) searchMail(false).catch((e) => warn(e.message));
  });
  clicks("olderMail", () => searchMail(true));
  async function open(id) {
    detail(await call("task_detail", { id }));
  }
  function deadline(parent, t) {
    if (t.deadline_at) parent.append(note("已确认截止 · " + t.deadline_at.replace("T", " ")));
    const p = t.deadline_proposal;
    if (!p || t.status !== "open") return;
    const box = make("section", undefined, "deadline-card"), input = make("input");
    input.type = p.proposed.length === 10 ? "date" : "datetime-local";
    input.value = p.proposed;
    input.required = true;
    const decide = async (decision) => {
      if (decision === "accept" && !input.reportValidity()) return;
      detail(await run("task_deadline", { id: t.id, proposal: p.id, decision, value: input.value }));
    };
    const heading = make("div", undefined, "deadline-heading");
    const sourceButton = btn("原文 #" + p.mail_id, async () => source(modal("聊天原文 #" + p.mail_id),
      await call("mail_source", { id: p.mail_id }), p.quote));
    sourceButton.className = "source-link";
    heading.append(make("strong", "截止时间待确认"), sourceButton);
    box.append(heading, note(p.basis));
    const actions = make("div", undefined, "resource-actions");
    input.setAttribute("aria-label", "建议截止");
    const accept = btn("确认截止时间", () => decide("accept"));
    accept.className = "primary";
    actions.append(input, accept, btn("忽略建议", () => decide("dismiss")));
    box.append(actions);
    parent.append(box);
  }
  const closedLabel = { done: "已完成", cancelled: "已取消" };
  function detail(t) {
    const root = modal(t.title),
      headline = make(
        "p",
        [t.channel, t.name || t.target, "事项 #" + t.id, closedLabel[t.status]].filter(Boolean).join(" · "),
      );
    root.append(headline);
    if (t.scheduled_for) root.append(make("strong","通知安排 · " + t.scheduled_for.replace("T"," ")));
    if (t.follow_locked && t.starts && t.scheduled_for && t.starts !== t.scheduled_for)
      root.append(note("手动日程 · " + t.starts.replace("T"," ")));
    for (const change of t.time_changes || []) {
      const label = change.kind === "deadline" ? "截止建议" : "安排变更";
      root.append(note(label + " · " + (change.author || change.sender || t.channel) + " · " + stamp(change.stamp)),
        make("blockquote", "原通知：“" + change.prior_quote + "”\n后续通知：“" + change.new_quote +
          "”\n" + change.announced_time.replace("T"," ")));
    }
    deadline(root, t);
    root.append(make("h4", "来源与变更记录"));
    if (t.follow_origin)
      root.append(
        note(
          [t.follow_origin, t.follow, t.remind, t.follow_note]
            .filter(Boolean)
            .join(" · "),
        ),
      );
    const events = new Map();
    for (const e of t.events) {
      if (!events.has(e.id)) events.set(e.id, []);
      events.get(e.id).push(e);
    }
    for (const group of events.values()) {
      const e = group[0];
      const wrapper = make("section", undefined, "source-event");
      wrapper.append(make("strong", group.map(x => x.action).join(" / ") + " · 原文 #" + e.id));
      for (const time of new Set(group.map(x => x.due).filter(Boolean))) wrapper.append(note("当时记录 · " + time));
      source(wrapper, e, e.quote);
      root.append(wrapper);
    }
    root.append(make("h4", "关联资料"));
    for (const f of t.files || []) {
      const line = make("div", undefined, "linked-file");
      line.append(make("strong", f.name), note(f.kind),
        btn("原文 #" + f.mail_id, async () => source(modal("聊天原文 #" + f.mail_id),
          await call("mail_source", { id: f.mail_id }), f.name)));
      root.append(line);
    }
    if (t.status === "open") root.append(btn("让模型核对资料和期限", async () =>
      detail(await run("task_check_materials", { id: t.id }))));
    if (t.reviewNote) root.append(note(t.reviewNote));
    if (t.fileChoices?.length) {
      root.append(note("请选择这件事项使用的文件。"));
      for (const f of t.fileChoices) root.append(btn(f.label, async () => detail(f.key
        ? await run("task_link_hit", { id: t.id, key: f.key })
        : await run("task_attach_named", { id: t.id, query: t.fileQuery, source: f.source }))));
    }
    for (const suggestion of t.suggested || [])
      root.append(
        btn("关联会话中的资料 · " + suggestion.text, async () =>
          detail(
            await run("task_link_mail", { id: t.id, mail: suggestion.id }),
          ),
        ),
      );
    for (const r of t.resources) {
      root.append(
        btn(
          (r.kind === "网页" ? "网页 · " : "文件 · ") + r.location,
          async () => {
            const v = await run("task_open_resource", {
              id: t.id,
              resource: r.id,
            });
            $("taskDialog").close();
            if (v.openedFile) openFile(v.openedFile);
            if (v.page) openPage(v.page);
          },
        ),
      );
    }
    const bar = make("div", undefined, "resource-actions"),
      url = make("input");
    url.placeholder = "粘贴参考网址";
    url.setAttribute("aria-label", "参考网址");
    bar.append(
      btn("关联本地文件", async () => {
        const v = await run("pick_task_file", { id: t.id });
        if (v) detail(v);
      }),
      btn("关联正在编辑的文件", async () =>
        detail(await run("task_opened", { id: t.id })),
      ),
    );
    const manual = make("details", undefined, "resource-manual panel-fold"), manualFields = make("div", undefined, "fold-body");
    manualFields.append(bar);
    manual.append(activity.disclosure("手动关联资料", "file"), manualFields);
    root.append(manual);
    const linkRow = make("div", undefined, "resource-input-row");
    linkRow.append(url, btn("关联网址", async () =>
      detail(await run("task_url", { id: t.id, url: url.value }))
    ));
    manualFields.append(linkRow);
    const find = make("input"),
      hits = make("div");
    find.placeholder = "例如 操作系统 或 实验模板";
    find.setAttribute("aria-label", "本机资料关键词");
    const searchRow = make("div", undefined, "resource-input-row");
    searchRow.append(
      find,
      btn("查找可关联的本机资料", async () => {
        const found = await call("matched_resources", {
          id: t.id,
          query: find.value.trim(),
        });
        hits.replaceChildren(
          note(
            "匹配 " +
              found.total +
              " 份" +
              (found.partial ? "，有目录未查完。" : "。"),
          ),
        );
        for (const hit of found.items)
          hits.append(
            btn("关联 " + hit.path, async () =>
              detail(await run("task_link_hit", { id: t.id, key: hit.key })),
            ),
          );
      }),
    );
    manualFields.append(searchRow, hits);
    if (t.status !== "open") {
      root.append(
        note(t.status === "done" ? "已标记完成。" : "已取消，保留原文。"),
      );
      return;
    }
    if (t.follow_locked)
      root.append(
        btn("恢复本地模型跟进", async () => {
          detail(await run("task_auto", { id: t.id }));
          warn("已重新排入本地整理队列。");
        }),
      );
    root.append(
      make("h4", "跟进与日程"),
      note(
        "本地模型会安排跟进，下面的字段可用于纠正。日程缺少结束时间时先预留 1 小时。提醒在运行或下次打开时显示。",
      ),
    );
    const f = make("select");
    for (const name of ["", "待我回复", "等对方回复"])
      f.append(opt(name || "普通待办", name));
    f.value = t.follow;
    const fields = {};
    const form = make("div", undefined, "agenda-edit");
    form.append(field("跟进", f));
    for (const [key, label] of [
      ["starts", "开始"],
      ["ends", "结束"],
      ["remind", "提醒我"],
    ]) {
      const el = make("input");
      el.type = "datetime-local";
      el.value = t[key] || "";
      fields[key] = el;
      form.append(field(label, el));
    }
    root.append(
      form,
      btn("保存跟进与时间", async () => {
        detail(
          await run("task_edit", {
            id: t.id,
            follow: f.value,
            starts: fields.starts.value,
            ends: fields.ends.value,
            remind: fields.remind.value,
          }),
        );
        warn("已保存");
      }),
      btn("导出 .ics 日历", async () => {
        $("taskDialog").close();
        await run("pick_ics", { id: t.id });
      }),
    );
  }
  function listing() {
    const filter = $("taskFilter").value,
      items =
        filter === "已完成／已取消"
          ? archive.filter((t) => t.status !== "open")
          : (state.todos || []).filter(
              (t) => filter === "全部未完成" || t.follow === filter,
            );
    const root = $("inboxTodos");
    root.replaceChildren();
    if (!items.length) root.append(note("当前筛选下没有已整理的事项。"));
    for (const t of items) {
      const box = make("div", undefined, "mail-task");
      const active = t.status === "open";
      const info = make("div");
      info.append(
        make("strong", t.title),
        note(
          [
            t.channel,
            t.name || t.target,
            t.source_count > 1 ? t.source_count + " 条原文" : "",
            t.scheduled_for ? "安排 " + t.scheduled_for.replace("T"," ") : "",
            closedLabel[t.status] || t.follow || (t.ownership === "mine" ? "我的待办" : "待核对"),
            t.deadline_at ? "截止 " + t.deadline_at.replace("T", " ") : t.due && !t.scheduled_for ? "原文时间 " + t.due : "",
            active && t.suggested_deadline ? "截止待确认 " + t.suggested_deadline.replace("T", " ") : "",
            active && t.remind ? "提醒 " + t.remind.replace("T", " ") : "",
            active && t.follow_note?.includes("待核对") ? "跟进待核对" : "",
          ]
            .filter(Boolean)
            .join(" · "),
        ),
        make("blockquote", t.scheduled_for && t.due ? t.due : t.quote),
      );
      const bar = make("div", undefined, "bar");
      bar.append(btn("查看原文与资料", () => open(t.id)));
      if (active) {
        const close = async action => {
          done.disabled = cancel.disabled = true;
          try { await run(action, { id: t.id }); }
          catch (e) { done.disabled = cancel.disabled = false; throw e; }
        };
        const done = btn("标记完成", () => close("complete_task"));
        const cancel = btn("标记取消", () => close("cancel_task"));
        bar.append(done, cancel);
      }
      box.append(info, bar);
      root.append(box);
    }
  }
  $("taskFilter").onchange = async () => {
    try {
      if ($("taskFilter").value === "已完成／已取消") {
        const {account, wxProfile} = state;
        const rows = await call("task_listing");
        if (account !== state.account || wxProfile !== state.wxProfile) return;
        archive = rows;
      }
      listing();
    } catch (e) {
      warn(e.message);
    }
  };
  function alerts() {
    const tasks = state.todos || [], now = Date.now();
    const due = tasks.filter(
      (t) => t.remind && new Date(t.remind).getTime() <= now,
    );
    const cs = state.agenda?.conflicts || [],
      ids = cs.length ? new Map(tasks.map(t => [t.id, t.title])) : null,
      sig = JSON.stringify([due.map(t => [t.id, t.title]), cs.map(([a,b]) => [a, ids.get(a), b, ids.get(b)])]);
    if (sig === alertSig) return;
    alertSig = sig;
    const root = $("agendaAlerts");
    root.replaceChildren();
    for (const t of due)
      root.append(btn("到时提醒 · " + t.title, () => open(t.id)));
    for (const [a, b] of cs) {
      const p = make("div", undefined, "bar");
      p.append(
        make("strong", "日程冲突"),
        btn(ids.get(a) || "#" + a, () => open(a)),
        btn(ids.get(b) || "#" + b, () => open(b)),
      );
      root.append(p);
    }
    $("reminderBadge").hidden = !due.length;
    $("reminderBadge").textContent = due.length + " 项待办提醒 · 查看原文";
    $("reminderBadge").onclick = () => {
      panel("messages");
      open(due[0].id).catch((e) => warn(e.message));
    };
  }
  setInterval(alerts, 15000);
  function clearHistory() {
    $("taskDialog").close();
    $("taskContent").replaceChildren();
    $("taskFilter").selectedIndex = 0;
    $("mailQuery").value = "";
    archive = [];
    beforeMail = 0;
    searchVersion++;
    $("mailMatches").replaceChildren();
    $("olderMail").hidden = true;
    $("mailArchive").open = false;
  }
  function update(s) {
    const prior = state;
    state = s;
    if (prior.reviewBatches !== s.reviewBatches) {
      const list = $("reviewBatches");
      const opened = new Set([...list.querySelectorAll("details[open]")].map(d => d.dataset.part));
      $("reviewDetails").hidden = !s.reviewBatches?.length;
      list.replaceChildren(...(s.reviewBatches || []).slice().reverse().map(entry => {
        const view = activity.recordView(entry);
        if (opened.has(view.dataset.part)) view.open = true;
        return view;
      }));
    }
    const switched = prior.account !== undefined &&
      (s.account !== prior.account || s.wxProfile !== prior.wxProfile);
    if (switched) clearHistory();
    // 增量更新会复用未变的字段。补收进度变化时保留待办列表和键盘焦点。
    if (switched || prior.todos !== s.todos) listing();
    if (switched || prior.todos !== s.todos || prior.agenda !== s.agenda) alerts();
    if (prior.recoveryNotes !== s.recoveryNotes)
      $("recoveryNotes").textContent = (s.recoveryNotes || []).join("　");
    if (prior.coverage !== s.coverage) renderCoverage(s.coverage || []);
    if (prior.candidates !== s.candidates) renderCandidates(s.candidates || []);
  }
  function renderCoverage(rows) {
    const coverage = $("syncCoverage");
    coverage.replaceChildren();
    for (const c of rows)
      coverage.append(
        note(
          c.channel +
            " " +
            c.account +
            " · " +
            (c.name || c.target) +
            "（" +
            c.target +
            "） · " +
            c.note +
            (c.latest
              ? " · 最新已收录 #" +
                (c.channel === "微信" ? c.latest.slice(0, 12) : c.latest)
              : "") +
            (c.anchor
              ? " · 核对锚点 #" +
                (c.channel === "微信" ? c.anchor.slice(0, 12) : c.anchor)
              : ""),
        ),
      );
  }
  function renderCandidates(rows) {
    const groups = new Map();
    for (const c of rows) {
      if (!groups.has(c.mail_id)) groups.set(c.mail_id, []);
      groups.get(c.mail_id).push(c);
    }
    const q = $("pendingChanges");
    q.replaceChildren();
    for (const [mid, options] of groups) {
      const block = make("div", undefined, "mail-task");
      block.append(
        make("strong", "这条变更指的是哪件事？"),
        make("blockquote", options[0].text),
        btn("查看这条原文", async () =>
          source(modal("变更来源"), await call("mail_source", { id: mid }), ""),
        ),
      );
      for (const c of options)
        block.append(
          btn(c.title, () =>
            run("resolve_change", { mail: mid, task: c.task_id }),
          ),
        );
      block.append(
        btn("作为独立事项", () =>
          run("resolve_change", { mail: mid, task: null }),
        ),
      );
      q.append(block);
    }
  }
  clicks("retrySync", async () => warn(await run("retry_sync")));
  return {
    update,
    clearHistory,
    detail,
    async original(id) {
      source(modal("聊天原文 #" + id), await call("mail_source", { id }), "");
    },
    filter: (name) => {
      $("taskFilter").value = name;
      listing();
    },
  };
};
