"use strict";
(() => {
  const token = "__SESSION_TOKEN__",
    $ = (s) => document.getElementById(s);
  const make = (tag, txt, cl) => {
    const e = document.createElement(tag);
    if (txt !== undefined) e.textContent = txt;
    if (cl) e.className = cl;
    return e;
  };
  // 24px 原生矢量图标，中文名称与键盘操作独立保留。
  const icon = {
    chat: '<path d="M7.3 4.8h9.4a4.1 4.1 0 0 1 4.1 4.1v4.9a4.1 4.1 0 0 1-4.1 4.1H10l-4.3 2.7.6-3a4 4 0 0 1-3.1-3.9V8.9a4.1 4.1 0 0 1 4.1-4.1Z"/><path d="M8 10h8m-8 3h5"/>',
    file: '<path d="M3.4 9V7.1a2.4 2.4 0 0 1 2.4-2.4h3.8c.8 0 1.2.3 1.7.9l1.2 1.3h5.8a2.3 2.3 0 0 1 2.3 2.3v1"/><path d="M4 9.6h15.5c.9 0 1.5.7 1.4 1.5l-1 6.2a2.4 2.4 0 0 1-2.4 2H6.1a2.4 2.4 0 0 1-2.4-2.1l-.9-6.1A1.3 1.3 0 0 1 4 9.6Z"/>',
    doc: '<path d="M7 3.5h6.3l4.8 4.8v10a2.3 2.3 0 0 1-2.3 2.3H7a2.3 2.3 0 0 1-2.3-2.3V5.8A2.3 2.3 0 0 1 7 3.5Z"/><path d="M13 3.8v3.3a1.4 1.4 0 0 0 1.4 1.4h3.3M8.5 12.3h5.9m-5.9 3.1h4"/>',
    desktop:
      '<rect x="3.2" y="6.3" width="15.8" height="13.4" rx="2.7"/><path d="M7.4 3.8h10.9a2.6 2.6 0 0 1 2.6 2.6v9.1M3.8 10.4h14.5"/>',
    messages:
      '<rect x="3.1" y="5.3" width="17.8" height="13.4" rx="3.1"/><path d="m4.8 7.3 5.8 4.8a2.3 2.3 0 0 0 2.8 0l5.8-4.8"/>',
    schedules:
      '<circle cx="12" cy="12" r="8.4"/><path d="M12 7.2v4.2c0 .5.2.8.6 1.1l2.7 1.7"/>',
    settings:
      '<path d="M3.6 7.7h3m5.6 0h8.2m-16.8 8.6h8.1m5.7 0h3"/><circle cx="9.4" cy="7.7" r="2.6"/><circle cx="14.6" cy="16.3" r="2.6"/>',
    image:
      '<rect x="3.3" y="4.4" width="17.4" height="15.2" rx="3.3"/><circle cx="8.4" cy="9.2" r="1.3"/><path d="m5 17 4.3-4.2 2.4 2 4.4-4.2 3.8 3.8"/>',
    paper:
      '<path d="m8.3 12.4 6.1-6.2a3.1 3.1 0 0 1 4.4 4.4l-8 8a4.4 4.4 0 0 1-6.2-6.2l8-8m2 4.5-6.5 6.5a1.3 1.3 0 0 1-1.8-1.8l5.3-5.3"/>',
    up: '<path d="M12 18.9V5.4m-5.5 5.4 5.1-5.1a.6.6 0 0 1 .8 0l5.1 5.1"/>',
    dock: '<rect x="3.6" y="4.6" width="16.8" height="14.8" rx="3"/><rect x="11.6" y="11.3" width="6.2" height="5.3" rx="1.2"/>',
    expand:
      '<path d="M5.2 10V6.4c0-.7.5-1.2 1.2-1.2H10m4 13.6h3.6c.7 0 1.2-.5 1.2-1.2V14M6 6l4.8 4.8m7.2 7.2-4.8-4.8"/>',
    rail: '<rect x="3.1" y="4.8" width="17.8" height="14.4" rx="3"/><path d="M9.1 5.2v13.6m6.3-9.5L13 12l2.4 2.7"/>',
    railOpen:
      '<rect x="3.1" y="4.8" width="17.8" height="14.4" rx="3"/><path d="M9.1 5.2v13.6m4.1-9.5 2.4 2.7-2.4 2.7"/>',
    menu: '<path d="M4.8 6.8h14.4M4.8 12h11.6m-11.6 5.2h14.4"/>',
    min: '<path d="M6.5 13h11"/>',
    close: '<path d="m7.2 7.2 9.6 9.6m0-9.6-9.6 9.6"/>',
    terminal:
      '<rect x="3.2" y="4.8" width="17.6" height="14.4" rx="3"/><path d="m7.5 9.4 2.5 2.5-2.5 2.5m5.3 0h3.6"/>',
    thought:
      '<path d="m5 15 9.5-9.5a2 2 0 0 1 2.8 0l1.2 1.2a2 2 0 0 1 0 2.8L9 19l-5 1zM13.4 6.8l3.8 3.8"/>',
    caret: '<path d="m9 6 6 6-6 6"/>',
  };
  function svg(k) {
    return (
      '<svg aria-hidden="true" focusable="false" viewBox="0 0 24 24">' +
      icon[k] +
      "</svg>"
    );
  }
  function iconNode(k, cls = "") {
    const t = make("template");
    t.innerHTML = svg(k);
    const el = t.content.firstElementChild;
    if (cls) el.setAttribute("class", cls);
    return el;
  }
  for (const [id, key] of [
    ["menu", "menu"],
    ["layoutBtn", "dock"],
    ["attachBtn", "image"],
    ["attachFile", "paper"],
    ["minBtn", "min"],
    ["closeBtn", "close"],
    ["sendBtn", "up"],
  ])
    $(id).innerHTML = svg(key);
  const names = {
    chat: "对话",
    files: "文件",
    desktop: "窗口",
    messages: "消息",
    schedules: "定时任务",
    settings: "设置",
  };
  let state = null,
    area = "chat",
    cacheHist = "",
    cacheBox = "",
    cacheAccounts = "",
    page = null,
    fstate = null,
    opened = null,
    pics = [],
    selectedSetting = [],
    toc = 0,
    lastDraft = "",
    onlineBusy = false,
    localBusy = false,
    planToken = null,
    lastSource = "",
    sending = false,
    pendingQuestion = null;
  const narrow = window.matchMedia("(max-width: 700px)");
  let layoutMode = "full",
    layoutPending = false,
    sidebarCollapsed = false,
    sidebarPending = false;

  function updateMenu() {
    document.body.classList.toggle("sidebar-collapsed", sidebarCollapsed);
    const open = narrow.matches
      ? document.body.classList.contains("menu-open")
      : !sidebarCollapsed;
    const label = open ? "收起菜单栏" : "展开菜单栏";
    const button = $("menu");
    button.title = label;
    button.setAttribute("aria-label", label);
    button.setAttribute("aria-expanded", String(open));
    const glyph = narrow.matches ? "menu" : open ? "rail" : "railOpen";
    if (button.dataset.glyph !== glyph) {
      button.innerHTML = svg(glyph);
      button.dataset.glyph = glyph;
    }
  }
  function updateLayout(mode) {
    layoutMode = mode === "dock" ? "dock" : "full";
    const docked = layoutMode === "dock",
      button = $("layoutBtn");
    const label = docked ? "展开工作台" : "吸附到最近的屏幕角落";
    if (button.dataset.mode !== layoutMode) {
      button.title = label;
      button.setAttribute("aria-label", label);
      button.innerHTML = svg(docked ? "expand" : "dock");
      button.dataset.mode = layoutMode;
    }
  }
  narrow.addEventListener("change", () => {
    document.body.classList.remove("menu-open");
    updateMenu();
  });

  const clicks = (id, fn) => {
    $(id).onclick = async () => {
      try {
        await fn();
      } catch (e) {
        warn(e.message || String(e));
      }
    };
  };
  for (const [id, label] of Object.entries(names)) {
    const b = make("button");
    b.className = "navbtn";
    b.innerHTML = svg(id === "files" ? "file" : id);
    b.append(document.createTextNode(label));
    b.dataset.page = id;
    b.onclick = () => panel(id);
    $("nav").append(b);
  }
  function panel(id) {
    if (!names[id]) return;
    if (area !== id) {
      clearTimeout(toc);
      $("toast").hidden = true;
    }
    area = id;
    document
      .querySelectorAll(".pane")
      .forEach((p) => p.classList.toggle("selected", p.id === id));
    document
      .querySelectorAll(".navbtn")
      .forEach((p) => p.classList.toggle("active", p.dataset.page === id));
    $("heading").textContent = names[id];
    document.body.classList.remove("menu-open");
    updateMenu();
    if (id === "files" && state?.started)
      driveChoices().catch((e) => warn(e.message));
  }
  function warn(s) {
    $("toast").textContent = s;
    $("toast").hidden = false;
    clearTimeout(toc);
    toc = setTimeout(() => ($("toast").hidden = true), 6500);
  }
  async function call(name, data = {}) {
    const result = await window.pywebview.api.call(token, name, data);
    if (!result || !result.ok) throw Error(result?.error || "本机服务未响应");
    return result.value;
  }
  async function run(name, data = {}) {
    const v = await call(name, data);
    if (v?.plan) preview(v);
    await sync();
    return v;
  }
  function opts(el, items) {
    el.replaceChildren(
      ...items.map((s, i) => {
        const o = make("option", s);
        o.value = i;
        return o;
      }),
    );
    if (items.length) el.selectedIndex = 0;
  }
  function preview(p) {
    planToken = p.plan;
    $("dialogTitle").textContent = p.title;
    $("detail").textContent = p.detail;
    $("dialog").showModal();
    $("dismiss").focus();
  }
  clicks("dismiss", async () => {
    planToken = null;
    $("dialog").close();
    await call("cancel_plan");
  });
  $("dialog").addEventListener("cancel", () => {
    planToken = null;
    call("cancel_plan").catch(() => {});
  });
  clicks("approve", async () => {
    const id = planToken;
    planToken = null;
    $("dialog").close();
    if (!id) return;
    const ans = await run("confirm", { token: id });
    if (ans?.page) renderPage(ans.page);
    else if (typeof ans === "string") warn(ans);
    if (area === "settings") await settingsRead();
    if (area === "files" && fstate) await files(fstate.folder, fstate.offset);
  });
  function chips() {
    const e = $("contextRow");
    e.replaceChildren();
    if (lastSource) {
      const c = make("button", undefined, "chip");
      c.append(
        iconNode("doc"),
        document.createTextNode(lastSource),
        iconNode("close"),
      );
      c.title = "移除对话材料";
      c.onclick = async () => {
        await run("detach");
      };
      e.append(c);
    }
    pics.forEach((p, i) => {
      const c = make("button", undefined, "chip");
      const image = make("img");
      image.src = p.preview;
      image.alt = p.name;
      c.append(image, document.createTextNode(p.name), iconNode("close"));
      c.setAttribute("aria-label", "移除图片 " + p.name);
      c.onclick = async () => {
        try {
          await call("remove_image", { index: i });
          pics.splice(i, 1);
          chips();
        } catch (e) {
          warn(e.message);
        }
      };
      e.append(c);
    });
  }
  const activity = window.cgentActivity({
    make,
    iconNode,
    timeline: () => $("timeline"),
  });
  const { disclosure, liveView } = activity;
  function sourceLinks(node, text) {
    if (!node || !/查看(?:事项|消息) #\d+ 原文/.test(text)) return;
    const fragment = document.createDocumentFragment();
    let pos = 0;
    for (const mark of text.matchAll(
      /查看(事项|消息) #(\d+) 原文(?=[^\S\n]*(?:\n|$))/g,
    )) {
      fragment.append(document.createTextNode(text.slice(pos, mark.index)));
      const b = make("button", "原文 #" + mark[2], "source-link");
      b.setAttribute("aria-label", mark[0]);
      b.onclick = async () => {
        try {
          if (mark[1] === "消息") await board.original(Number(mark[2]));
          else board.detail(await call("task_detail", { id: Number(mark[2]) }));
        } catch (e) {
          warn(e.message);
        }
      };
      fragment.append(b);
      pos = mark.index + mark[0].length;
    }
    if (pos) {
      fragment.append(document.createTextNode(text.slice(pos)));
      node.replaceChildren(fragment);
    }
  }
  function history(items) {
    const signature = JSON.stringify(items);
    if (signature === cacheHist) return;
    cacheHist = signature;
    const root = $("timeline");
    const near = root.scrollHeight - root.clientHeight - root.scrollTop < 90;
    const live = $("liveTurn");
    const openRows = new Set(
      [...root.querySelectorAll("article[data-entry] details[open]")].map(
        (d) => d.closest("article").dataset.entry + ":" + d.dataset.part,
      ),
    );
    root.replaceChildren();
    lastDraft = "";
    if (!items.length) {
      const box = make("div", undefined, "empty");
      box.append(make("div", "›_", "cursor"), make("h1", "你想做什么？"));
      const samples = make("div", undefined, "samples");
      for (const [name, fn] of [
        [
          "浏览文件",
          () => {
            panel("files");
            $("fileQuery").focus();
          },
        ],
        [
          "读取网页",
          () => {
            panel("desktop");
            $("winRefresh").click();
          },
        ],
        ["添加图片", () => $("imageFile").click()],
      ]) {
        let b = make("button", name);
        b.onclick = fn;
        samples.append(b);
      }
      box.append(samples);
      root.append(box);
      return;
    }
    items.forEach((m) => {
      const line = make("article", undefined, "turn " + m.kind);
      line.dataset.entry = String(m.id ?? "draft");
      const who =
        m.kind === "user" ? "你" : m.kind === "tool" ? "工具" : "助手";
      line.setAttribute("aria-label", who);
      const col = make("div", undefined, "turn-content");
      if (m.run) {
        const result =
          m.kind === "tool" && m.run.steps?.length && m.text === m.run.label
            ? ""
            : m.text;
        activity.pieces(col, m.run, result, false, m.kind);
      } else if (m.kind === "tool" && !m.text.startsWith("定时任务 ·")) {
        activity.legacyTool(col, m.text);
      } else col.append(make("div", m.text, "utterance"));
      for (const d of col.querySelectorAll("details")) {
        if (openRows.has(line.dataset.entry + ":" + d.dataset.part))
          d.open = true;
      }
      if (m.kind === "tool")
        sourceLinks(
          col.querySelector(".utterance") ||
            col.querySelector(".fold-body pre"),
          m.text,
        );
      if (m.kind === "answer") {
        lastDraft = m.text;
        const bar = make("div", undefined, "toolsline");
        for (const [label, fn] of [
          ["保存文档", () => run("pick_save", { text: m.text, edit: false })],
          [
            "拟为消息",
            () => {
              panel("messages");
              $("outgoing").value = m.text;
            },
          ],
        ]) {
          const b = make("button", label);
          b.onclick = async () => {
            try {
              await fn();
            } catch (e) {
              warn(e.message);
            }
          };
          bar.append(b);
        }
        col.append(bar);
      }
      line.append(col);
      root.append(line);
    });
    if (live && sending) root.append(live);
    if (near || sending) root.scrollTop = root.scrollHeight;
  }
  let chosenMail = null,
    savedPreset = null,
    savedSystemPrompt = null,
    storedWX = null;
  const board = window.cgentMail({
    $,
    make,
    call,
    run,
    clicks,
    warn,
    panel,
    openFile: (v) => {
      setFile(v);
      panel("files");
    },
    openPage: (v) => {
      renderPage(v);
      panel("desktop");
    },
  });
  activity.decorate(document.querySelectorAll(".toolpane details"));
  function inbox(items) {
    const sig = JSON.stringify(items);
    if (sig === cacheBox) return;
    cacheBox = sig;
    const list = $("inbox");
    list.replaceChildren();
    if (!items.some((m) => m.id === chosenMail)) chosenMail = null;
    $("readSelectedMail").disabled = chosenMail == null;
    if (!items.length) list.append(make("p", "尚未收集到消息。", "note"));
    [...items].reverse().forEach((m) => {
      const b = make(
        "button",
        m.channel +
          "  " +
          (m.name || m.target) +
          (m.direction === "unknown"
            ? "（方向待核对）"
            : m.direction === "outgoing"
              ? "（已发）"
              : "") +
          " · " +
          m.text,
      );
      b.onclick = () => {
        chosenMail = m.id;
        $("readSelectedMail").disabled = false;
        for (const it of list.children) it.removeAttribute("aria-current");
        b.setAttribute("aria-current", "true");
        $("channel").value = m.channel === "微信" ? "wechat" : m.kind;
        $("target").value = m.target;
        $("outgoing").value = "";
      };
      list.append(b);
    });
  }
  function render(s) {
    if (state && Number.isInteger(s.rev) && s.rev < state.rev) return;
    state = s;
    if (s.schedules) renderSchedules(s.schedules);
    if (s.provider) renderProvider(s.provider);
    if (!sidebarPending) sidebarCollapsed = s.sidebarCollapsed === true;
    updateMenu();
    if (!layoutPending) updateLayout(s.mode);
    onlineBusy = !!s.busy;
    $("lamp").className = s.started ? "on" : "";
    $("localState").textContent = s.started ? "本机在线" : "已停止";
    $("modelSmall").textContent = s.started
      ? s.model.replace(/^本次启动 |^复用 /, "")
      : "本机模型";
    $("statePill").textContent = s.started
      ? s.provider?.active === "api"
        ? "● API 已选"
        : "● 本机就绪"
      : "○ 已停止";
    $("power").textContent = $("power2").textContent = s.started
      ? "停止服务"
      : "启动服务";
    $("actionState").textContent =
      s.busy ||
      (s.provider?.active === "api" ? "第三方文本 API" : "本地推理") +
        (s.vision ? " · 本机识图" : "");
    $("cancelBtn").hidden = !s.busy;
    $("sendBtn").disabled = !s.started || !!s.busy || sending;
    $("topModel").textContent = s.started
      ? s.model
          .replace(/^本次启动 |^复用 /, "")
          .replace(/-UD-.*|-Q[0-9]_.*|\.gguf$/i, "")
      : "";
    $("qqState").textContent = s.qq;
    $("qqIndicatorText").textContent = !s.qqEnabled
      ? "QQ 未启用"
      : s.qqConnected
        ? "QQ 已连接"
        : "QQ 未连接";
    $("qqIndicator").dataset.online = String(!!s.qqConnected);
    $("wxState").textContent = s.wx
      ? "已绑定 · " + s.wx
      : "请在微信中双击联系人，打开独立聊天窗口。";
    $("serviceInfo").textContent = "模型 · " + s.model + "    QQ · " + s.qq;
    $("qqReply").checked = s.autoReply;
    $("wxReply").checked = !!s.wxAutoReply;
    $("wxReply").disabled = !s.wx;
    $("autoTriage").checked = !!s.autoTriage;
    $("collectMail").checked = !!s.collectMail;
    if (storedWX !== s.wxProfile) {
      storedWX = s.wxProfile;
      $("wxProfileName").value = storedWX || "本机微信";
    }
    if (savedPreset !== s.messageReplyPreset) {
      const field = $("messageReplyPreset");
      if (savedPreset === null || field.value === savedPreset)
        field.value = s.messageReplyPreset || "";
      savedPreset = s.messageReplyPreset || "";
    }
    if (savedSystemPrompt !== s.systemPrompt) {
      const field = $("systemPrompt");
      if (savedSystemPrompt === null || field.value === savedSystemPrompt)
        field.value = s.systemPrompt || "";
      savedSystemPrompt = s.systemPrompt || "";
    }
    $("triageState").textContent =
      "待整理 " +
      (s.pendingMail || 0) +
      " 条 · " +
      (s.triageStatus || "仅在本机提取待办");
    board.update(s);
    if (s.memory) {
      const m = s.memory;
      $("memoryEnabled").checked = m.enabled;
      $("compactMemory").disabled = !s.started || !m.enabled || !!s.busy;
      $("memoryStatus").textContent =
        "本机已保存 " +
        m.total +
        " 条原文，摘要已覆盖 " +
        m.covered +
        " 条" +
        (m.partial ? "，另有一条正在分段整理。" : "。") +
        (m.warning || "");
      $("memoryNotes").textContent =
        m.summary || "暂时没有摘要。短对话直接保留原文。";
    }
    $("logs").textContent = s.logs.join("\n");
    const key = JSON.stringify(s.accounts);
    if (key !== cacheAccounts) {
      cacheAccounts = key;
      opts(
        $("qqAccount"),
        s.accounts.map((x) => x.account + "  ·  " + x.port),
      );
      $("qqAccount").selectedIndex = s.accountIndex;
    }
    if (lastSource !== s.source) {
      lastSource = s.source;
      chips();
    }
    if (
      pendingQuestion &&
      s.history.some(
        (m) =>
          m.id > pendingQuestion.base &&
          m.kind === "user" &&
          m.text === pendingQuestion.text,
      )
    )
      pendingQuestion = null;
    history(
      pendingQuestion && sending ? [...s.history, pendingQuestion] : s.history,
    );
    liveView(s.liveRun);
    inbox(s.inbox);
  }
  let refreshing = false;
  async function sync() {
    if (refreshing) return;
    refreshing = true;
    try {
      render(await call("state"));
    } finally {
      refreshing = false;
    }
  }
  async function send() {
    if (sending || onlineBusy) return;
    const text =
      $("prompt").value.trim() || (pics.length ? "请描述这些图片。" : "");
    if (!text) return;
    sending = true;
    pendingQuestion = {
      kind: "user",
      text,
      base: state?.history?.at(-1)?.id || 0,
    };
    history([...(state?.history || []), pendingQuestion]);
    $("sendBtn").disabled = true;
    $("prompt").value = "";
    try {
      const value = await run("turn", { text });
      if (value?.fileLookup) renderFound(value.fileLookup);
      if (value?.openedFile) {
        setFile(value.openedFile);
        panel("chat");
      }
      if (value?.imagesConsumed) {
        pics = [];
        chips();
      }
      if (value?.page) {
        panel("desktop");
        renderPage(value.page);
      }
      if (value?.panel) panel(value.panel);
      if (value?.task) board.detail(value.task);
      if (value?.taskFilter) board.filter(value.taskFilter);
      if (value?.delivery)
        board.delivery(value.delivery, value.who, value.query);
    } catch (e) {
      warn(e.message);
      if (!$("prompt").value) $("prompt").value = text;
    } finally {
      sending = false;
      pendingQuestion = null;
      await sync();
    }
  }
  clicks("sendBtn", send);
  $("prompt").addEventListener("keydown", (e) => {
    if (
      e.key === "Enter" &&
      !e.shiftKey &&
      !e.isComposing &&
      e.keyCode !== 229
    ) {
      e.preventDefault();
      send().catch((x) => warn(x.message));
    }
  });
  clicks("cancelBtn", () => call("cancel_job"));
  clicks("menu", async () => {
    if (narrow.matches) {
      document.body.classList.toggle("menu-open");
      updateMenu();
      return;
    }
    if (sidebarPending) return;
    sidebarPending = true;
    const was = sidebarCollapsed;
    sidebarCollapsed = !was;
    updateMenu();
    try {
      render(await call("sidebar", { collapsed: sidebarCollapsed }));
    } catch (error) {
      sidebarCollapsed = was;
      updateMenu();
      throw error;
    } finally {
      sidebarPending = false;
    }
  });
  document.addEventListener("pointerdown", (event) => {
    if (
      document.body.classList.contains("menu-open") &&
      !event.target.closest("#rail,#menu")
    ) {
      document.body.classList.remove("menu-open");
      updateMenu();
    }
  });
  document.addEventListener("keydown", (event) => {
    if (
      event.key === "Escape" &&
      document.body.classList.contains("menu-open")
    ) {
      document.body.classList.remove("menu-open");
      updateMenu();
      $("menu").focus();
    }
  });
  clicks("layoutBtn", async () => {
    if (layoutPending) return;
    layoutPending = true;
    try {
      updateLayout(await call("window", { mode: "toggle" }));
    } finally {
      layoutPending = false;
    }
  });
  // WebView2 负责实际拖动。小窗拖动结束才吸附，点击标题、按钮和展开窗口的拖动不触发。
  let dragStart = null;
  for (const handle of document.querySelectorAll(".pywebview-drag-region")) {
    // 指针即使在标题栏外松开，也能收到对应的 mouseup。
    handle.addEventListener("pointerdown", (event) => {
      if (
        layoutMode === "dock" &&
        event.isPrimary &&
        event.button === 0 &&
        !event.target.closest("button,input,textarea,select,a")
      ) {
        handle.setPointerCapture(event.pointerId);
      }
    });
    handle.addEventListener("mousedown", (event) => {
      if (event.target.closest("button,input,textarea,select,a")) {
        event.stopPropagation();
      } else if (event.button === 0 && layoutMode === "dock") {
        dragStart = [event.screenX, event.screenY];
      }
    });
  }
  window.addEventListener("blur", () => {
    dragStart = null;
  });
  window.addEventListener("mouseup", (event) => {
    const start = dragStart;
    dragStart = null;
    if (
      start &&
      event.button === 0 &&
      layoutMode === "dock" &&
      Math.hypot(event.screenX - start[0], event.screenY - start[1]) >= 4
    ) {
      call("window", { mode: "snap" }).catch((error) => warn(error.message));
    }
  });
  clicks("minBtn", () => call("window", { mode: "minimize" }));
  clicks("closeBtn", () => call("quit"));
  async function power() {
    if (state?.started) {
      await run("stop");
      pics = [];
      chips();
    } else {
      await run("start");
    }
  }
  clicks("power", power);
  clicks("power2", power);
  clicks("attachBtn", () => $("imageFile").click());
  clicks("attachFile", async () => {
    const v = await run("pick_file");
    if (v) {
      setFile(v);
      panel("chat");
    }
  });
  async function addImages(files) {
    for (const file of files) {
      if (
        !["image/png", "image/jpeg", "image/webp"].includes(file.type) ||
        file.size > 12 * 1024 * 1024
      )
        throw Error("请选择不超过 12 MB 的 PNG、JPEG 或 WebP 图片。");
      const data = await new Promise((res, rej) => {
        const r = new FileReader();
        r.onload = () => res(r.result.split(",")[1]);
        r.onerror = rej;
        r.readAsDataURL(file);
      });
      pics.push(await call("image", { name: file.name, data }));
      chips();
    }
  }
  $("imageFile").onchange = async (e) => {
    try {
      await addImages(e.target.files);
    } catch (x) {
      warn(x.message);
    }
    e.target.value = "";
  };
  document.addEventListener("dragover", (e) => {
    e.preventDefault();
    if (e.dataTransfer.types.includes("Files"))
      document.body.classList.add("dragover");
  });
  document.addEventListener("dragleave", () =>
    document.body.classList.remove("dragover"),
  );
  document.addEventListener("drop", async (e) => {
    e.preventDefault();
    document.body.classList.remove("dragover");
    if (e.dataTransfer.files.length)
      try {
        panel("chat");
        await addImages(e.dataTransfer.files);
      } catch (x) {
        warn(x.message);
      }
  });
  $("prompt").addEventListener("paste", async (e) => {
    let imgs = Array.from(e.clipboardData?.files || []);
    if (imgs.length) {
      e.preventDefault();
      try {
        await addImages(imgs);
      } catch (x) {
        warn(x.message);
      }
    }
  });
  function setFile(v) {
    opened = v;
    $("editBox").hidden = false;
    $("editName").textContent = v.path || v.name;
    $("editor").value = v.text;
    $("paragraph").hidden = !v.word;
    $("editor").readOnly = v.word;
    opts(
      $("paragraph"),
      v.word
        ? ["选择正文段落…", ...v.paragraphs.map((s, i) => i + 1 + ". " + s)]
        : [],
    );
  }
  function fileList(v) {
    fstate = v;
    $("pathLabel").textContent =
      v.root + " / " + v.folder + "   ·   " + v.total + " 项";
    const box = $("entries");
    box.replaceChildren();
    v.entries.forEach((e) => {
      const b = make("button");
      b.append(
        iconNode(e.dir ? "file" : "doc", "entry-icon"),
        document.createTextNode(e.name),
      );
      b.disabled = !e.dir && !e.editable;
      b.onclick = async () => {
        try {
          if (e.dir) await files(e.path);
          else setFile(await run("open_file", { rel: e.path }));
        } catch (x) {
          warn(x.message);
        }
      };
      box.append(b);
    });
    const pg = $("pagination");
    pg.replaceChildren();
    for (const [l, n] of [
      ["上一页", v.offset - 150],
      ["下一页", v.offset + 150],
    ])
      if (n >= 0 && n < v.total) {
        const b = make("button", l);
        b.onclick = () => files(v.folder, n);
        pg.append(b);
      }
  }
  async function files(rel, offset = 0) {
    fileList(await call("files", { rel, offset }));
  }
  async function driveChoices() {
    const el = $("findScope");
    for (const drive of await call("find_locations")) {
      const value = "drive:" + drive;
      if (!Array.from(el.options).some((o) => o.value === value)) {
        const o = make("option", drive + " 盘");
        o.value = value;
        el.append(o);
      }
    }
  }
  function renderFound(r) {
    $("fileQuery").value = r.query;
    if (Array.from($("findScope").options).some((o) => o.value === r.scope))
      $("findScope").value = r.scope;
    $("foundInfo").textContent =
      r.locations.join("、") +
      " · 已找到 " +
      r.total +
      " 个，显示 " +
      r.items.length +
      (r.partial ? "。达到本轮查找上限，可缩小范围继续" : "") +
      (r.unreadable ? "。部分位置不可访问" : "");
    const list = $("foundFiles");
    list.replaceChildren();
    for (const item of r.items) {
      const b = make(
        "button",
        item.name + "　" + item.path + (item.readable ? "" : "（仅定位）"),
      );
      b.title = item.path;
      b.disabled = !item.readable;
      b.onclick = async () => {
        try {
          setFile(await run("open_hit", { key: item.key }));
        } catch (e) {
          warn(e.message);
        }
      };
      list.append(b);
    }
  }
  $("fileSearch").onsubmit = async (e) => {
    e.preventDefault();
    const query = $("fileQuery").value.trim();
    if (!query) {
      $("fileQuery").focus();
      return;
    }
    $("findBtn").disabled = true;
    $("foundFiles").replaceChildren();
    $("foundInfo").textContent = "正在按文件名查找…";
    try {
      const result = await run("find_files", {
        query,
        scope: $("findScope").value,
      });
      renderFound(result);
    } catch (error) {
      $("foundInfo").textContent = error.message;
    } finally {
      $("findBtn").disabled = false;
    }
  };
  clicks("folderBtn", async () => {
    const f = await call("pick_root");
    if (f) fileList(f);
  });
  clicks("fileBtn", async () => {
    const v = await run("pick_file");
    if (v) setFile(v);
  });
  clicks("upBtn", () => {
    if (fstate) {
      const parts = fstate.folder.split(/[\\/]/).filter((p) => p && p !== ".");
      parts.pop();
      return files(parts.join("/"));
    }
  });
  $("paragraph").onchange = async () => {
    let i = $("paragraph").selectedIndex - 1;
    if (i < 0) return;
    try {
      $("editor").value = await run("paragraph", { index: i });
      $("editor").readOnly = false;
    } catch (e) {
      warn(e.message);
    }
  };
  clicks("rewrite", async () => {
    if ($("editor").readOnly) throw Error("请先选择一个 Word 段落。");
    $("editor").value = await run("edit_draft", {
      text: $("editor").value,
      instruction: $("editInstruction").value,
    });
  });
  clicks("writeBtn", () => run("write", { text: $("editor").value }));
  clicks("copyBtn", () =>
    run("pick_save", {
      text: $("editor").value,
      edit: true,
      filename: opened?.name.replace(/(\.[^.]+)$/, "-副本$1"),
    }),
  );
  clicks("useFile", () => {
    panel("chat");
    $("prompt").focus();
  });
  clicks("useQQ", async () => {
    await run("switch_account", { index: $("qqAccount").selectedIndex });
    warn("已记住所选账号，正在连接。");
  });
  $("qqIndicator").append(iconNode("caret", "fold-caret"));
  clicks("qqIndicator", () => {
    panel("messages");
    $("qqAccount").focus();
  });
  $("messageReplyPreset").oninput = () => {
    $("replyPresetState").textContent = "尚未保存";
  };
  clicks("readSelectedMail", () => board.original(chosenMail));
  $("systemPrompt").oninput = () => {
    $("systemPromptState").textContent = "尚未保存";
  };
  clicks("saveSystemPrompt", async () => {
    $("systemPromptState").textContent = await run("system_preset", {
      text: $("systemPrompt").value,
    });
    $("systemPrompt").value = savedSystemPrompt =
      $("systemPrompt").value.trim();
  });
  clicks("goReplyPreset", () => {
    panel("messages");
    $("messageReplyPreset").focus();
  });
  clicks("saveReplyPreset", async () => {
    await run("message_preset", { text: $("messageReplyPreset").value });
    $("replyPresetState").textContent = "已保存，下次拟稿或自动回复时生效";
  });
  for (const [id, act] of [
    ["collectMail", "collect_mail"],
    ["autoTriage", "auto_tasks"],
    ["wxReply", "wx_auto"],
  ]) {
    $(id).onchange = async () => {
      try {
        await run(act, { enabled: $(id).checked });
      } catch (e) {
        warn(e.message);
        await sync();
      }
    };
  }
  clicks("triageNow", async () => {
    const result = await run("review_tasks");
    warn(result.note);
  });
  clicks("clearMail", () => run("clear_mail"));
  clicks("draftIncoming", async () => {
    if (chosenMail == null) throw Error("请先选择要回复的来信。");
    const source = chosenMail,
      draft = await run("mail_draft", { id: source });
    if (chosenMail !== source) throw Error("所选来信已变化，请重新拟稿。");
    $("outgoing").value = draft;
    warn("草稿已生成，尚未发送。");
  });
  $("qqReply").onchange = async () => {
    try {
      await run("auto_reply", { enabled: $("qqReply").checked });
    } catch (e) {
      warn(e.message);
      await sync();
    }
  };
  clicks("wxRefresh", async () => {
    const v = await call("wx_windows");
    opts($("wxWindows"), v);
    if (!v.length) warn("未发现已打开的微信独立聊天窗口。");
  });
  clicks("wxBind", () =>
    run("wx_bind", {
      index: $("wxWindows").selectedIndex,
      profile: $("wxProfileName").value,
    }),
  );
  clicks("previewSend", () =>
    run($("channel").value === "wechat" ? "wx_preview" : "qq_preview", {
      kind: $("channel").value,
      target: $("target").value,
      text: $("outgoing").value,
    }),
  );
  clicks("winRefresh", async () => {
    opts($("winSelect"), await call("windows"));
    opts($("controls"), []);
  });
  let shot = null,
    point = null;
  $("winSelect").onchange = () => {
    opts($("controls"), []);
    shot = point = null;
    $("shotBox").hidden = true;
  };
  clicks("shotBtn", async () => {
    shot = await run("screenshot", { index: $("winSelect").selectedIndex });
    point = null;
    $("shot").src = shot.preview;
    $("shotBox").hidden = false;
    $("pointLabel").textContent = "点图选坐标";
  });
  $("shot").onclick = (e) => {
    if (!shot) return;
    const r = e.currentTarget.getBoundingClientRect();
    point = {
      x: (e.clientX - r.left) / r.width,
      y: (e.clientY - r.top) / r.height,
    };
    $("pointLabel").textContent =
      Math.floor(point.x * shot.width) +
      ", " +
      Math.floor(point.y * shot.height);
  };
  clicks("pointerBtn", () => {
    if (!shot || !point) throw Error("请先点击截图选择位置。");
    return run("pointer", {
      token: shot.token,
      ...point,
      action: $("pointerMode").value,
    });
  });
  clicks("askShot", async () => {
    if (!shot) return;
    pics.push(
      await call("image", {
        name: "窗口截图.jpg",
        data: shot.preview.split(",")[1],
      }),
    );
    chips();
    panel("chat");
  });
  clicks("readCurrent", async () => {
    await run("capture", { index: $("winSelect").selectedIndex });
    panel("chat");
  });
  clicks("inspectWin", async () =>
    opts(
      $("controls"),
      await call("controls", { index: $("winSelect").selectedIndex }),
    ),
  );
  clicks("suggestBtn", async () => {
    $("controls").selectedIndex = await run("suggest", {
      instruction: $("controlAsk").value,
    });
  });
  clicks("actBtn", () =>
    run("act", {
      index: $("controls").selectedIndex,
      value: $("controlValue").value,
    }),
  );
  function renderPage(p) {
    if (!p) return;
    page = p;
    opts($("browserTabs"), p.tabs);
    $("browserTabs").selectedIndex = p.active;
    opts($("webControls"), p.controls);
  }
  clicks("openUrl", async () =>
    renderPage(await run("browser_open", { url: $("url").value })),
  );
  clicks("switchTab", async () =>
    renderPage(
      await run("browser_switch", { index: $("browserTabs").selectedIndex }),
    ),
  );
  clicks("refreshPage", async () => renderPage(await run("browser_tabs")));
  clicks("usePage", async () => {
    await run("page_source");
    panel("chat");
  });
  clicks("webAct", () =>
    run("browser_act", {
      index: $("webControls").selectedIndex,
      value: $("webValue").value,
    }),
  );
  async function settingsRead() {
    selectedSetting = await call("settings_read");
    opts(
      $("settingKey"),
      selectedSetting.map((s) => s.name + " · " + s.value),
    );
    changeSetting();
  }
  function changeSetting() {
    const item = selectedSetting[$("settingKey").selectedIndex];
    if (item) {
      $("settingValue").min = item.min;
      $("settingValue").max = item.max;
      $("settingValue").value = item.value;
    }
  }
  $("settingKey").onchange = changeSetting;
  clicks("refreshSettings", settingsRead);
  clicks("setWin", () => {
    const item = selectedSetting[$("settingKey").selectedIndex];
    if (!item) throw Error("请先读取当前设置。");
    return run("setting", {
      key: item.key,
      value: Number($("settingValue").value),
    });
  });
  let archiveCursor = null,
    archiveQuery = "",
    archiveId = null,
    archiveSelection = "";
  document.addEventListener("selectionchange", () => {
    const sel = window.getSelection(),
      node = $("archiveText");
    if (sel && node.contains(sel.anchorNode) && node.contains(sel.focusNode))
      archiveSelection = sel.toString();
  });
  async function findHistory(more) {
    if (!more) {
      archiveQuery = $("historyQuery").value;
      archiveCursor = null;
      archiveId = null;
      archiveSelection = "";
      $("archiveList").replaceChildren();
      $("archiveDetail").hidden = true;
    }
    const result = await call("archive", {
      query: archiveQuery,
      before: archiveCursor,
    });
    if (!more && !result.items.length)
      $("archiveList").append(make("p", "没有匹配的记录。", "note"));
    for (const row of result.items) {
      const who = { user: "你", answer: "助手", tool: "工具" }[row.kind];
      const b = make("button", row.time + " · " + who + " · " + row.excerpt);
      b.onclick = async () => {
        try {
          const full = await call("archive_entry", { id: row.id });
          archiveId = full.id;
          archiveSelection = "";
          $("archiveTitle").textContent = full.time + " · " + who;
          $("archiveText").textContent = full.text;
          $("archiveDetail").hidden = false;
          $("archiveDetail").open = true;
        } catch (e) {
          warn(e.message);
        }
      };
      $("archiveList").append(b);
    }
    archiveCursor = result.next;
    $("olderRecords").hidden = !archiveCursor;
  }
  clicks("searchArchive", () => findHistory(false));
  clicks("useArchive", async () => {
    if (archiveId === null) return;
    await run("archive_use", { id: archiveId, selection: archiveSelection });
    panel("chat");
    $("prompt").focus();
  });
  clicks("olderRecords", () => findHistory(true));
  $("historyQuery").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.isComposing)
      findHistory(false).catch((err) => warn(err.message));
  });
  $("memoryEnabled").onchange = async () => {
    try {
      await run("memory_toggle", { enabled: $("memoryEnabled").checked });
    } catch (e) {
      warn(e.message);
      await sync();
    }
  };
  clicks("compactMemory", async () => {
    const m = await run("memory_compact");
    warn(m.warning || "已检查旧对话，最近一轮保留原文。");
  });
  clicks("clear", async () => {
    if (
      confirm(
        "清空这个助手在本机保存的全部聊天原文和记忆摘要？清空后无法恢复。",
      )
    ) {
      await run("clear");
      archiveCursor = null;
      archiveQuery = "";
      archiveId = null;
      archiveSelection = "";
      $("archiveList").replaceChildren();
      $("historyQuery").value = "";
      $("archiveDetail").hidden = true;
      $("archiveText").textContent = "";
      $("olderRecords").hidden = true;
      pics = [];
      chips();
    }
  });
  const fields = {
    NUM_CTX: "上下文 token",
    NUM_PREDICT: "输出上限 token",
    TEMPERATURE: "温度",
    TOP_P: "Top P",
    TOP_K: "Top K",
    MIN_P: "Min P",
    GPU_LAYERS: "GPU 层数",
    CPU_THREADS: "CPU 线程数",
    FLASH_ATTN: "Flash Attention",
    THINK: "本地思考",
    BOT_THINK: "QQ 思考",
  };
  let formProfile = {},
    selectedFolder = "";
  let catalogRead = null,
    editSerial = 0;
  const modelEdits = new Map();
  const edited = (k) => modelEdits.set(k, ++editSerial);
  const markField = (e) => {
    const id = e.target.id;
    if (id?.startsWith("pref")) edited(id.slice(4).replace(/Choices$/, ""));
  };
  $("modelFields").addEventListener("input", markField);
  $("modelFields").addEventListener("change", markField);
  $("modelsSelect").addEventListener("change", () => edited("MODEL_FILE"));
  $("syncLlama").addEventListener("change", () => edited("sync"));
  const tokenWindows = [
    2048, 4096, 8192, 16384, 32768, 65536, 98304, 131072, 262144, 524288,
    1048576,
  ];
  const tokenOutputs = [
    128, 256, 512, 1024, 2048, 4096, 8192, 16384, 24576, 32768, 65536, 131072,
  ];
  const presets = {
    NUM_CTX: tokenWindows,
    NUM_PREDICT: tokenOutputs,
    TEMPERATURE: [0, 0.2, 0.5, 0.7, 0.8, 1, 1.2, 1.5, 2],
    TOP_P: [0.5, 0.8, 0.9, 0.95, 1],
    TOP_K: [0, 10, 20, 40, 64, 100],
    MIN_P: [0, 0.02, 0.05, 0.1, 0.2],
    GPU_LAYERS: ["auto", 0, 8, 16, 32, 64],
    CPU_THREADS: ["", 1, 2, 4, 8, 12, 16, 24, 32],
  };
  function presetSelect(input, values, label) {
    const chooser = make("select");
    chooser.id = input.id + "Choices";
    chooser.setAttribute("aria-label", label + "常用值");
    input.setAttribute("aria-label", label + "自定义值");
    for (const v of values)
      chooser.add(
        new Option(v === "" || v === "auto" ? "自动" : String(v), String(v)),
      );
    chooser.add(new Option("自定义…", "custom"));
    input.before(chooser);
    chooser.onchange = () => {
      input.hidden = chooser.value !== "custom";
      if (input.hidden) input.value = chooser.value;
      else {
        input.focus();
        input.select();
      }
    };
    input.syncChoice = () => {
      chooser.value = values.some((v) => String(v) === input.value)
        ? input.value
        : "custom";
      input.hidden = chooser.value !== "custom";
    };
    input.syncChoice();
  }
  for (const [k, title] of Object.entries(fields)) {
    const label = make("label", title);
    const bool = ["THINK", "BOT_THINK"].includes(k);
    const input = make(bool || k === "FLASH_ATTN" ? "select" : "input");
    input.id = "pref" + k;
    if (bool) {
      for (const [v, n] of [
        ["true", "开启"],
        ["false", "关闭"],
      ]) {
        const o = make("option", n);
        o.value = v;
        input.append(o);
      }
    } else if (k === "FLASH_ATTN") {
      for (const v of ["auto", "on", "off"]) {
        const o = make("option", v);
        o.value = v;
        input.append(o);
      }
    } else if (k === "CPU_THREADS") {
      input.placeholder = "自动";
    } else if (k !== "GPU_LAYERS") {
      input.type = "number";
      input.step = "any";
    }
    label.append(input);
    if (presets[k]) presetSelect(input, presets[k], title);
    $("modelFields").append(label);
  }
  function fillParams(p, keepEdits = false) {
    for (const [k, v] of Object.entries(p)) {
      const e = $("pref" + k);
      if (e && !(keepEdits && modelEdits.has(k))) {
        e.value = v === null ? "" : String(v);
        e.syncChoice?.();
      }
    }
  }
  function catalog(v, which) {
    selectedFolder = v.folder;
    $("modelsPath").textContent = v.folder;
    const sel = $("modelsSelect");
    sel.replaceChildren(
      ...v.models.map((m) => {
        const o = make("option", m);
        o.value = m;
        return o;
      }),
    );
    if (v.models.includes(which)) sel.value = which;
  }
  function modelsRead() {
    if (!catalogRead)
      catalogRead = loadModelForm().finally(() => {
        catalogRead = null;
      });
    return catalogRead;
  }
  async function loadModelForm() {
    const s = await call("model_view");
    formProfile = s.saved;
    if (!modelEdits.has("MODELS_DIR"))
      catalog(
        s,
        modelEdits.has("MODEL_FILE")
          ? $("modelsSelect").value
          : s.saved.MODEL_FILE,
      );
    fillParams(s.saved, true);
    if (!modelEdits.has("sync")) $("syncLlama").checked = s.sync;
    if (s.vision && !modelEdits.has("MODELS_DIR"))
      $("modelsPath").textContent = s.folder + "    ·    图片模型 " + s.vision;
    const r = s.runtime;
    $("modelApplied").textContent = r
      ? "实际运行 · " +
        r.MODEL_FILE +
        " · 上下文 " +
        r.NUM_CTX +
        " · 输出 " +
        r.NUM_PREDICT +
        " · 温度 " +
        r.TEMPERATURE +
        " · " +
        r.executable
      : (s.external ? "外部服务未报告完整启动参数。" : "模型服务目前已停止。") +
        " 默认后端 " +
        s.executable;
  }
  clicks("modelsRefresh", () => {
    modelEdits.clear();
    return modelsRead();
  });
  clicks("modelsFolder", async () => {
    const s = await call("pick_models");
    if (s) {
      edited("MODELS_DIR");
      edited("MODEL_FILE");
      catalog(s, formProfile.MODEL_FILE);
    }
  });
  clicks("readLlama", async () => {
    const v = await call("model_read_ui", { model: $("modelsSelect").value });
    fillParams(v);
    for (const k of Object.keys(v)) edited(k);
    warn(
      Object.keys(v).length
        ? "已读入 Llama App 中已设置的参数。"
        : "此模型没有外部预设。",
    );
  });
  clicks("applyModel", async () => {
    if (catalogRead) await catalogRead;
    if (!formProfile.MODEL_FILE) await modelsRead();
    const submitted = new Map(modelEdits);
    const p = {
      ...formProfile,
      MODELS_DIR: selectedFolder,
      MODEL_FILE: $("modelsSelect").value,
      sync: $("syncLlama").checked,
    };
    for (const k of Object.keys(fields)) {
      const v = $("pref" + k).value;
      if (v === "" && k !== "CPU_THREADS")
        throw Error("请填写" + fields[k] + "，或选择一个常用值。");
      p[k] = ["THINK", "BOT_THINK"].includes(k)
        ? v === "true"
        : k === "FLASH_ATTN" || (k === "GPU_LAYERS" && v === "auto")
          ? v
          : k === "CPU_THREADS" && v === ""
            ? null
            : Number(v);
    }
    const s = await run("model_apply", p);
    for (const [k, rev] of submitted)
      if (modelEdits.get(k) === rev) modelEdits.delete(k);
    await modelsRead();
    warn(s);
  });
  document
    .querySelector('[data-page="settings"]')
    .addEventListener("click", () =>
      modelsRead().catch((e) => warn(e.message)),
    );
  let scheduleSignature = "";
  const timeLabel = (seconds) =>
    seconds
      ? new Date(seconds * 1000).toLocaleString("zh-CN", { hour12: false })
      : "—";
  function renderSchedules(data) {
    const sig = JSON.stringify(data);
    if (sig === scheduleSignature) return;
    scheduleSignature = sig;
    const jobs = $("scheduleJobs"),
      events = $("scheduleEvents");
    jobs.replaceChildren();
    events.replaceChildren();
    const labels = {
      active: "正在跟踪",
      running: "检查中",
      paused: "已暂停",
      done: "已完成",
      failed: "失败",
      unchanged: "无变化",
      once: "仅一次",
      daily: "每天",
      weekdays: "工作日",
      weekly: "每周",
    };
    if (!data.jobs.length) jobs.append(make("p", "还没有定时任务。", "note"));
    for (const j of data.jobs) {
      const card = make("div", undefined, "mail-task");
      card.append(
        make("strong", j.title),
        make("p", j.instruction, "note"),
        make(
          "p",
          (j.running ? labels.running : labels[j.status]) +
            " · " +
            (labels[j.repeat] || "每 " + j.minutes + " 分钟") +
            (j.status === "active" ? " · 下次 " + timeLabel(j.next) : ""),
          "note",
        ),
      );
      const bar = make("div", undefined, "bar");
      for (const [op, label] of [
        ["now", "立即检查"],
        [
          j.status === "active" ? "pause" : "resume",
          j.status === "active" ? "暂停" : "恢复",
        ],
        ["delete", "移除"],
      ]) {
        const b = make("button", label);
        b.onclick = async () => {
          if (op === "delete" && !confirm("移除这个定时任务？")) return;
          try {
            await run("schedule_action", { id: j.id, op });
          } catch (e) {
            warn(e.message);
          }
        };
        bar.append(b);
      }
      card.append(bar);
      jobs.append(card);
    }
    if (!data.events.length)
      events.append(make("p", "首次运行后会在这里显示结果。", "note"));
    const today = new Date(),
      yesterday = new Date();
    yesterday.setDate(today.getDate() - 1);
    let lastDay = "";
    for (const e of data.events) {
      const day = new Date(e.time * 1000).toLocaleDateString("zh-CN");
      if (day !== lastDay) {
        const caption =
          day === today.toLocaleDateString("zh-CN")
            ? "今天"
            : day === yesterday.toLocaleDateString("zh-CN")
              ? "昨天"
              : day;
        events.append(make("div", caption, "event-day"));
        lastDay = day;
      }
      const d = make("details", undefined, "mail-task run-steps");
      const body = make("div", undefined, "fold-body");
      body.append(make("small", timeLabel(e.time)), make("pre", e.result));
      d.append(
        disclosure(e.title + " · " + (labels[e.state] || e.state), "schedule"),
        body,
      );
      events.append(d);
      if (e.more)
        d.ontoggle = async () => {
          if (!d.open || d.dataset.loaded) return;
          try {
            d.querySelector("pre").textContent = await call("schedule_result", {
              id: e.id,
              time: e.time,
            });
            d.dataset.loaded = "1";
          } catch (err) {
            warn(err.message);
          }
        };
    }
  }
  clicks("scheduleCreate", async () => {
    const box = $("scheduleText"),
      btn = $("scheduleCreate"),
      status = $("scheduleStatus");
    if (!box.value.trim()) throw Error("请填写要跟踪的事和时间。");
    btn.disabled = true;
    status.textContent = "本地模型正在安排…";
    try {
      const j = await run("schedule_create", { text: box.value });
      box.value = "";
      status.textContent = "已安排 · " + timeLabel(j.next);
    } catch (e) {
      status.textContent = "未创建";
      throw e;
    } finally {
      btn.disabled = false;
    }
  });
  let connected = false;
  let providerSignature = "";
  presetSelect($("providerCtx"), tokenWindows, "API 上下文");
  presetSelect($("providerLimit"), tokenOutputs, "API 输出上限");
  function renderProvider(p) {
    const sig = JSON.stringify(p);
    if (sig === providerSignature) return;
    providerSignature = sig;
    $("providerMode").value = p.active;
    $("providerFields").hidden = p.active !== "api";
    $("providerBase").value = p.base;
    $("providerModel").value = p.model;
    $("providerCtx").value = p.context;
    $("providerLimit").value = p.limit;
    $("providerCtx").syncChoice();
    $("providerLimit").syncChoice();
    $("providerPrivate").checked = p.private;
    $("providerKey").value = "";
    $("providerState").textContent =
      p.issue ||
      (p.active === "api"
        ? "当前使用第三方 API · " + p.model
        : "当前使用本地模型") + (p.hasKey ? " · 密钥已加密保存" : "");
  }
  $("providerMode").onchange = () => {
    $("providerFields").hidden = $("providerMode").value !== "api";
  };
  clicks("saveProvider", async () => {
    await run("provider_save", {
      active: $("providerMode").value,
      base: $("providerBase").value.trim(),
      model: $("providerModel").value.trim(),
      key: $("providerKey").value,
      context: Number($("providerCtx").value),
      limit: Number($("providerLimit").value),
      private: $("providerPrivate").checked,
    });
    $("providerKey").value = "";
    warn("模型来源已保存。");
  });
  clicks("testProvider", async () => warn(await run("provider_test")));
  clicks("forgetProvider", async () => {
    if (confirm("移除本机保存的第三方 API 配置和密钥？")) {
      await run("provider_save", { active: "local", forget: true });
      $("providerKey").value = "";
    }
  });
  async function boot() {
    if (connected || !window.pywebview?.api) return;
    connected = true;
    try {
      await run("start");
      await sync();
    } catch (e) {
      warn(e.message);
      await sync();
    }
    setInterval(() => sync().catch(() => {}), 750);
    let polling = false;
    setInterval(async () => {
      if (!sending || polling) return;
      polling = true;
      try {
        const r = await call("run_progress");
        if (sending && r) liveView(r);
      } catch {
      } finally {
        polling = false;
      }
    }, 220);
  }
  panel("chat");
  history([]);
  window.addEventListener("pywebviewready", boot);
  if (window.pywebview?.api) boot();
})();
