"use strict";
window.cgentMail = function ({
  $,
  make,
  call,
  run,
  clicks,
  warn,
  panel,
  openFile,
  openPage,
}) {
  let state = {},
    signature = "",
    archive = [],
    chosenBatch = "",
    openId = null,
    alertSig = "";
  $("messages").append($("deliveryTemplate").content.cloneNode(true));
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
          (e.origin === "history" ? "历史补收" : "实时记录") +
          " · 消息标识 " +
          e.remote_id,
      ),
      highlight(e.text, quote),
    );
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
  function detail(t) {
    openId = t.id;
    const root = modal(t.title),
      headline = make(
        "p",
        t.channel + " · " + (t.name || t.target) + " · 事项 #" + t.id,
      );
    root.append(headline, make("h4", "来源与变更记录"));
    if (t.follow_origin)
      root.append(
        note(
          [t.follow_origin, t.follow, t.remind, t.follow_note]
            .filter(Boolean)
            .join(" · "),
        ),
      );
    for (const e of t.events) {
      const wrapper = make("section", undefined, "source-event");
      wrapper.append(make("strong", e.action + " · 原文 #" + e.id));
      if (e.due) wrapper.append(note("当时记录 · " + e.due));
      source(wrapper, e, e.quote);
      root.append(wrapper);
    }
    root.append(make("h4", "关联资料"));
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
    const bar = make("div", undefined, "bar"),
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
      url,
      btn("关联网址", async () =>
        detail(await run("task_url", { id: t.id, url: url.value })),
      ),
    );
    root.append(bar);
    const find = make("input"),
      hits = make("div");
    find.placeholder = "例如 操作系统 或 实验模板";
    find.setAttribute("aria-label", "本机资料关键词");
    root.append(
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
      hits,
    );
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
      box.append(
        make("strong", t.title),
        note(
          [
            t.channel,
            t.name || t.target,
            t.follow || (t.ownership === "mine" ? "我的待办" : "待核对"),
            t.due,
            t.remind ? "提醒 " + t.remind.replace("T", " ") : "",
            t.follow_note?.includes("待核对") ? "跟进待核对" : "",
          ]
            .filter(Boolean)
            .join(" · "),
        ),
        make("blockquote", t.quote),
        btn("查看原文与资料", () => open(t.id)),
      );
      if (t.status === "open")
        box.append(btn("标记完成", () => run("complete_task", { id: t.id })));
      root.append(box);
    }
  }
  $("taskFilter").onchange = async () => {
    try {
      if ($("taskFilter").value === "已完成／已取消")
        archive = await call("task_listing");
      listing();
    } catch (e) {
      warn(e.message);
    }
  };
  function alerts() {
    const tasks = state.todos || [],
      ids = new Map(tasks.map((t) => [t.id, t])),
      now = Date.now();
    const due = tasks.filter(
      (t) => t.remind && new Date(t.remind).getTime() <= now,
    );
    const cs = state.agenda?.conflicts || [],
      sig = JSON.stringify([
        cs,
        due.map((t) => t.id),
        tasks.map((t) => t.title),
      ]);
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
        btn(ids.get(a)?.title || "#" + a, () => open(a)),
        btn(ids.get(b)?.title || "#" + b, () => open(b)),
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
  function update(s) {
    const oldAccount = state.account,
      oldWx = state.wxProfile;
    state = s;
    if (
      oldAccount !== undefined &&
      (s.account !== oldAccount || s.wxProfile !== oldWx)
    ) {
      $("taskDialog").close();
      openId = null;
      archive = [];
      chosenBatch = "";
      beforeMail = 0;
      searchVersion++;
      $("mailMatches").replaceChildren();
      $("olderMail").hidden = true;
      $("deliverPeople").replaceChildren();
      $("deliverFiles").replaceChildren();
    }
    const sig = JSON.stringify([
      s.todos,
      s.candidates,
      s.coverage,
      s.recoveryNotes,
      s.agenda,
    ]);
    if (sig === signature) return;
    signature = sig;
    listing();
    alerts();
    $("recoveryNotes").textContent = (s.recoveryNotes || []).join("　");
    const coverage = $("syncCoverage");
    coverage.replaceChildren();
    for (const c of s.coverage || [])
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
    const groups = new Map();
    for (const c of s.candidates || []) {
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
  function delivery(v, who, query) {
    $("deliveryBox").open = true;
    if (who) $("deliverWho").value = who;
    if (query) $("deliverQuery").value = query;
    chosenBatch = v.batch;
    const people = $("deliverPeople"),
      files = $("deliverFiles");
    people.replaceChildren();
    files.replaceChildren();
    for (const [i, p] of v.people.entries())
      people.append(
        opt(
          p.channel +
            " " +
            p.account +
            " → " +
            (p.name || p.target) +
            "（" +
            p.target +
            "）",
          i,
        ),
      );
    for (const [i, f] of v.files.entries())
      files.append(
        opt(f.path + " · " + f.modified + " · " + f.size + " 字节", i),
      );
    people.selectedIndex = v.people.length === 1 ? 0 : -1;
    files.selectedIndex = v.files.length === 1 ? 0 : -1;
    $("deliverNote").textContent =
      "找到 " +
      v.people.length +
      " 个发件账号／收件人组合、" +
      v.files.length +
      " 个文件。多个候选请自行选定。" +
      (v.partial ? "有位置未搜完，可直接选文件。" : "");
  }
  for (const [id, action] of [
    ["deliverFind", "delivery_find"],
    ["deliverPick", "pick_delivery"],
  ])
    clicks(id, async () => {
      const v = await run(action, {
        who: $("deliverWho").value.trim(),
        query: $("deliverQuery").value.trim(),
      });
      if (v) delivery(v);
    });
  clicks("deliverPreview", async () => {
    const person = $("deliverPeople").selectedIndex,
      file = $("deliverFiles").selectedIndex;
    if (person < 0 || file < 0) throw Error("请先选择发件账号、收件人和附件。");
    await run("delivery_preview", { batch: chosenBatch, person, file });
  });
  return {
    update,
    detail,
    async original(id) {
      source(modal("聊天原文 #" + id), await call("mail_source", { id }), "");
    },
    delivery,
    filter: (name) => {
      $("taskFilter").value = name;
      listing();
    },
  };
};
