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
    foldRail: '<path d="M18.2 4.5v15m-7-13L6 12l5.2 5.5"/>',
    unfoldRail: '<path d="M5.8 4.5v15m7-13L18 12l-5.2 5.5"/>',
    power: '<path d="M12 2.8v9.1M7 5.2a8.8 8.8 0 1 0 10 0"/>',
    rail: '<rect x="3" y="4.3" width="18" height="15.4" rx="3"/><path d="M9.3 4.5v15M13 8.5h4.5"/>',
    tools: '<path d="M12 5v14M5 12h14"/>',
    chat: '<path d="M4.5 16.4A8 8 0 0 1 2.8 11.5C2.8 6.7 7 3 12 3s9.2 3.7 9.2 8.5S17 20 12 20a10 10 0 0 1-3.8-.7L3 21z"/>',
    file: '<path d="M3.4 9V7.1a2.4 2.4 0 0 1 2.4-2.4h3.8c.8 0 1.2.3 1.7.9l1.2 1.3h5.8a2.3 2.3 0 0 1 2.3 2.3v1"/><path d="M4 9.6h15.5c.9 0 1.5.7 1.4 1.5l-1 6.2a2.4 2.4 0 0 1-2.4 2H6.1a2.4 2.4 0 0 1-2.4-2.1l-.9-6.1A1.3 1.3 0 0 1 4 9.6Z"/>',
    doc: '<path d="M7 3.5h6.3l4.8 4.8v10a2.3 2.3 0 0 1-2.3 2.3H7a2.3 2.3 0 0 1-2.3-2.3V5.8A2.3 2.3 0 0 1 7 3.5Z"/><path d="M13 3.8v3.3a1.4 1.4 0 0 0 1.4 1.4h3.3M8.5 12.3h5.9m-5.9 3.1h4"/>',
    desktop:
      '<rect x="3.2" y="6.3" width="15.8" height="13.4" rx="2.7"/><path d="M7.4 3.8h10.9a2.6 2.6 0 0 1 2.6 2.6v9.1M3.8 10.4h14.5"/>',
    messages:
      '<rect x="3.1" y="5.3" width="17.8" height="13.4" rx="3.1"/><path d="m4.8 7.3 5.8 4.8a2.3 2.3 0 0 0 2.8 0l5.8-4.8"/>',
    schedules:
      '<rect x="3" y="4.8" width="18" height="16" rx="3.4"/><path d="M7.5 2.5v4.7m9-4.7v4.7M3 10h18"/>',
    settings:
      '<path d="M10.7 2.8h2.6l.8 2.1 1.4.6 2-.9 1.9 1.9-.9 2 .6 1.4 2.1.8v2.6l-2.1.8-.6 1.4.9 2-1.9 1.9-2-.9-1.4.6-.8 2.1h-2.6l-.8-2.1-1.4-.6-2 .9-1.9-1.9.9-2-.6-1.4-2.1-.8v-2.6l2.1-.8.6-1.4-.9-2 1.9-1.9 2 .9 1.4-.6z"/><circle cx="12" cy="12" r="3.25"/>',
    image:
      '<rect x="3.3" y="4.4" width="17.4" height="15.2" rx="3.3"/><circle cx="8.4" cy="9.2" r="1.3"/><path d="m5 17 4.3-4.2 2.4 2 4.4-4.2 3.8 3.8"/>',
    paper:
      '<path d="m8.3 12.4 6.1-6.2a3.1 3.1 0 0 1 4.4 4.4l-8 8a4.4 4.4 0 0 1-6.2-6.2l8-8m2 4.5-6.5 6.5a1.3 1.3 0 0 1-1.8-1.8l5.3-5.3"/>',
    up: '<path d="M12 18.9V5.4m-5.5 5.4 5.1-5.1a.6.6 0 0 1 .8 0l5.1 5.1"/>',
    pause: '<rect x="5.5" y="5.5" width="13" height="13" rx="2" fill="currentColor" stroke="none"/>',
    resume: '<path d="m8 5 11 7-11 7z" fill="currentColor" stroke="none"/>',
    dock: '<rect x="3.6" y="4.6" width="16.8" height="14.8" rx="3"/><rect x="11.6" y="11.3" width="6.2" height="5.3" rx="1.2"/>',
    expand:
      '<path d="M5.2 10V6.4c0-.7.5-1.2 1.2-1.2H10m4 13.6h3.6c.7 0 1.2-.5 1.2-1.2V14M6 6l4.8 4.8m7.2 7.2-4.8-4.8"/>',
    min: '<path d="M6.5 13h11"/>',
    close: '<path d="m7.2 7.2 9.6 9.6m0-9.6-9.6 9.6"/>',
    terminal:
      '<rect x="3.2" y="4.8" width="17.6" height="14.4" rx="3"/><path d="m7.5 9.4 2.5 2.5-2.5 2.5m5.3 0h3.6"/>',
    thought:
      '<path d="m5 15 9.5-9.5a2 2 0 0 1 2.8 0l1.2 1.2a2 2 0 0 1 0 2.8L9 19l-5 1zM13.4 6.8l3.8 3.8"/>',
    caret: '<path d="m9 6 6 6-6 6"/>',
    queue: '<path d="M5 5v11a2 2 0 0 0 2 2h8m-3-3 3 3-3 3M10 6h9m-9 4h6"/>',
    steer: '<path d="M4 6v4a3 3 0 0 0 3 3h12m-5-5 5 5-5 5"/>',
    trash: '<path d="M4.5 7.5h15m-12.7.3.8 11a1.5 1.5 0 0 0 1.5 1.3h5.8a1.5 1.5 0 0 0 1.5-1.3l.8-11M9 7V5.5A1.5 1.5 0 0 1 10.5 4h3A1.5 1.5 0 0 1 15 5.5V7m-4.5 4v5m3-5v5"/>',
    more: '<circle cx="5" cy="12" r="1" fill="currentColor"/><circle cx="12" cy="12" r="1" fill="currentColor"/><circle cx="19" cy="12" r="1" fill="currentColor"/>',
  };
  function svg(k) {
    return (
      '<svg aria-hidden="true" focusable="false" viewBox="0 0 24 24">' +
      icon[k] +
      "</svg>"
    );
  }
  const glyphs = new Map();
  function iconNode(k, cls = "") {
    if (!glyphs.has(k)) {
      const template = make("template");
      template.innerHTML = svg(k);
      glyphs.set(k, template.content.firstElementChild);
    }
    const el = glyphs.get(k).cloneNode(true);
    if (cls) el.setAttribute("class", cls);
    return el;
  }
  for (const [id, key] of [
    ["layoutBtn", "dock"],
    ["attachBtn", "image"],
    ["attachFile", "paper"],
    ["minBtn", "min"],
    ["closeBtn", "close"],
    ["sendBtn", "up"],
  ])
    $(id).innerHTML = svg(key);
  $("power").prepend(iconNode("power"));
  const names = {
    chat: "对话",
    messages: "消息",
    schedules: "定时任务",
    settings: "设置",
  };
  let state = null,
    area = "chat",
    navRevision = 0,
    cacheHist = null,
    cacheBox = null,
    cacheAccounts = "",
    page = null,
    pics = [],
    quotes = [],
    toc = 0,
    planToken = null,
    lastSource = "",
    sending = false,
    pendingQuestion = null;
  const narrow = window.matchMedia("(max-width: 700px)");
  let layoutMode = "full",
    layoutPending = false,
    sidebarCollapsed = false,
    sidebarPending = false;

  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  let lastRailOpen = null,
    railMotion = null,
    titleMotion = null,
    iconMotion = null;
  function stopRailMotion() {
    for (const a of [railMotion, titleMotion, iconMotion]) a?.cancel();
    railMotion = titleMotion = iconMotion = null;
    $("rail").classList.remove("rail-leaving");
  }
  reducedMotion.addEventListener("change", () => {
    if (reducedMotion.matches) stopRailMotion();
  });
  function updateMenu() {
    const button = $("menu"),
      focused = document.activeElement === button;
    const open = narrow.matches
      ? document.body.classList.contains("menu-open")
      : !sidebarCollapsed;
    const changed = lastRailOpen !== null && lastRailOpen !== open;
    const animate =
      changed && !reducedMotion.matches && Boolean(button.animate);
    const title = $("titleGroup"),
      rail = $("rail");
    const from = animate ? title.getBoundingClientRect().left : 0;
    const fromButton = animate ? button.getBoundingClientRect().left : 0;
    if (changed) stopRailMotion();
    if (animate && !open) rail.classList.add("rail-leaving");
    const slot = open ? $("railToggleSlot") : $("headerToggleSlot");
    const moved = button.parentElement !== slot,
      previous = button.dataset.glyph;
    if (moved) slot.append(button);
    document.body.classList.toggle("sidebar-collapsed", sidebarCollapsed);
    $("rail").inert = !open;
    $("rail").setAttribute("aria-hidden", String(!open));
    const label = open ? "收起菜单栏" : "展开菜单栏";
    button.title = label;
    button.setAttribute("aria-label", label);
    button.setAttribute("aria-expanded", String(open));
    const glyph = open ? "foldRail" : "unfoldRail";
    if (previous !== glyph) {
      button.innerHTML = svg(glyph);
      button.dataset.glyph = glyph;
    }
    if (moved && focused) button.focus({ preventScroll: true });
    lastRailOpen = open;
    if (animate) {
      const timing = {
        duration: open ? 180 : 155,
        easing: "cubic-bezier(.2,.72,.3,1)",
      };
      // 先完成最终的排版，再在合成层补偿前后坐标。标题跟随侧栏边缘，避免和品牌文字相叠。
      const width = rail.getBoundingClientRect().width;
      const offset = from - title.getBoundingClientRect().left;
      const glyphOffset = narrow.matches
        ? 0
        : fromButton - button.getBoundingClientRect().left + (open ? width : 0);
      titleMotion = title.animate(
        [
          { transform: "translateX(" + offset + "px)", opacity: 0.87 },
          { transform: "none", opacity: 1 },
        ],
        timing,
      );
      iconMotion = button.animate(
        [
          {
            opacity: 0.8,
            transform: "translateX(" + glyphOffset + "px)",
          },
          { opacity: 1, transform: "none" },
        ],
        timing,
      );
      const anim = rail.animate(
        open
          ? [
              { opacity: 0.6, transform: "translateX(-100%)" },
              { opacity: 1, transform: "none" },
            ]
          : [
              { opacity: 1, transform: "none" },
              { opacity: 0.2, transform: "translateX(-100%)" },
            ],
        timing,
      );
      railMotion = anim;
      anim.onfinish = () => {
        if (railMotion === anim) {
          rail.classList.remove("rail-leaving");
          railMotion = null;
        }
      };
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

  const splitter = $("railResize"), rail = $("rail");
  let railDrag = null, railSave = 0, preferredWidth;
  const maxRail = () => Math.min(336, Math.floor(innerWidth * .32));
  function sizeRail(width) {
    if (width == null) rail.style.removeProperty("--rail-width");
    else rail.style.setProperty("--rail-width", width + "px");
  }
  new ResizeObserver(() => {
    if (!rail.offsetWidth || narrow.matches) return;
    splitter.setAttribute("aria-valuemax", maxRail());
    splitter.setAttribute("aria-valuenow", rail.offsetWidth);
  }).observe(rail);
  function saveRail(width) {
    sizeRail(width);
    clearTimeout(railSave);
    railSave = setTimeout(async () => {
      try {
        await call("sidebar", {width, ackOnly: true});
        preferredWidth = width;
      } catch (e) {
        if (!railDrag) sizeRail(preferredWidth);
        warn(e.message);
      }
    }, 150);
  }
  splitter.onpointerdown = e => {
    if (e.button || !e.isPrimary || narrow.matches) return;
    stopRailMotion();
    railDrag = {id: e.pointerId, start: e.clientX, width: rail.offsetWidth};
    splitter.setPointerCapture(e.pointerId);
    document.body.classList.add("resizing-rail");
  };
  splitter.onpointermove = e => {
    if (railDrag?.id !== e.pointerId) return;
    const width = Math.round(railDrag.width + e.clientX - railDrag.start);
    sizeRail(Math.max(172, Math.min(maxRail(), width)));
  };
  function finishResize(save) {
    if (!railDrag) return;
    const {id, width} = railDrag;
    railDrag = null;
    document.body.classList.remove("resizing-rail");
    if (splitter.hasPointerCapture(id)) splitter.releasePointerCapture(id);
    if (save && !narrow.matches && rail.offsetWidth !== width) saveRail(rail.offsetWidth);
    else sizeRail(preferredWidth);
  }
  splitter.onpointerup = e => finishResize(e.pointerId === railDrag?.id);
  splitter.onlostpointercapture = () => finishResize(false);
  splitter.ondblclick = () => saveRail(null);
  splitter.onkeydown = e => {
    if (e.key === "Escape") return finishResize(false);
    if (e.key === "Enter") return saveRail(null);
    const step = e.shiftKey ? 32 : 8;
    const width = {ArrowLeft: rail.offsetWidth - step, ArrowRight: rail.offsetWidth + step,
      Home: 172, End: maxRail()}[e.key];
    if (width != null) {
      e.preventDefault();
      saveRail(Math.max(172, Math.min(maxRail(), width)));
    }
  };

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
    b.innerHTML = svg(id);
    b.append(document.createTextNode(label));
    b.dataset.page = id;
    b.onclick = () => panel(id);
    $("nav").append(b);
  }
  function panel(id) {
    if (!names[id]) return;
    if (area !== id) {
      navRevision++;
      clearTimeout(toc);
      $("toast").hidden = true;
    }
    area = id;
    document
      .querySelectorAll(".pane")
      .forEach((p) => p.classList.toggle("selected", p.id === id));
    document
      .querySelectorAll(".navbtn")
      .forEach((p) => {
        const selected = p.dataset.page === id;
        p.classList.toggle("active", selected);
        if (selected) p.setAttribute("aria-current", "page");
        else p.removeAttribute("aria-current");
      });
    $("heading").textContent = names[id];
    document.body.classList.remove("menu-open");
    updateMenu();
    if (id !== "chat" && !$("workTray").hidden) work.hide(false);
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
    conversation.preview(p);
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
    const navigation = navRevision,
      origin = area;
    const id = planToken;
    planToken = null;
    $("dialog").close();
    if (!id) return;
    const ans = await run("confirm", { token: id });
    if ($("memoryDialog").open && ans === "记忆已更新。") {
      $("memoryInstruction").value = "";
      $("memoryEditStatus").textContent = ans;
    }
    if (ans?.page && navigation === navRevision && origin === "chat")
      work.web(ans.page);
    else if (typeof ans === "string" && navigation === navRevision) warn(ans);
  });
  function addQuote(text) {
    if (!text || quotes.includes(text)) return $("prompt").focus();
    if (quotes.length >= 8 || quotes.join("").length + text.length > 12000)
      return warn("最多引用 8 段文字，合计不超过 12000 个字符。");
    if (!$("workTray").hidden) work.hide(false);
    quotes.push(text);
    chips();
    $("prompt").focus();
  }
  function chips() {
    const e = $("contextRow");
    e.replaceChildren();
    for (const text of quotes) {
      const chip = make("span", undefined, "chip source-chip quote-chip");
      const label = make("span", text, "source-name"), remove = make("button", undefined, "chip-remove");
      label.title = text;
      remove.setAttribute("aria-label", "移除引用 " + text.slice(0, 30));
      remove.append(iconNode("close"));
      remove.onclick = () => {
        quotes = quotes.filter(q => q !== text);
        chips();
        $("prompt").focus();
      };
      chip.append(label, remove);
      e.append(chip);
    }
    if (lastSource) {
      const c = make("span", undefined, "chip source-chip");
      c.append(iconNode("doc"), make("span", lastSource, "source-name"));
      const remove = make("button", undefined, "chip-remove");
      remove.append(iconNode("close"));
      remove.type = "button";
      remove.title = "移除对话材料";
      remove.setAttribute("aria-label", "移除对话材料 " + lastSource);
      remove.onclick = async () => {
        try {
          await run("detach");
        } catch (e) {
          warn(e.message);
        }
      };
      c.append(remove);
      e.append(c);
      if (state?.sourceFile && work.hasFile()) {
        const edit = make("button", "编辑正文", "chip chip-edit");
        edit.onclick = () => work.editor();
        e.append(edit);
      }
    }
    pics.forEach((p, i) => {
      const c = make("span", undefined, "chip"), remove = make("button", undefined, "chip-remove");
      remove.append(iconNode("close"));
      c.append(activity.imageButton(p), document.createTextNode(p.name), remove);
      remove.setAttribute("aria-label", "移除图片 " + p.name);
      remove.onclick = async () => {
        if (submitting || imageReads) return;
        imageReads++;
        updateSendButton();
        try {
          await call("remove_image", { index: i });
          activity.forgetImage(p.key);
          pics.splice(i, 1);
          chips();
        } catch (e) {
          warn(e.message);
        } finally {
          imageReads--;
          updateSendButton();
        }
      };
      e.append(c);
    });
    updateBudget(state);
    paintBudget();
  }
  const conversation = window.cgentConversation({$, make, call, run, panel, warn, addQuote});
  const activity = window.cgentActivity({
    make,
    iconNode,
    stream: conversation.stream,
    timeline: () => $("timeline"),
    openSource: (id) => board.original(id).catch((e) => warn(e.message)),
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
  const renderedRows = new Map();
  function history(items) {
    if (items === cacheHist) return;
    cacheHist = items;
    $("chat").classList.toggle("fresh-chat", items.length === 0);
    const root = $("timeline");
    const near = root.scrollHeight - root.clientHeight - root.scrollTop < 90;
    if (!items.length) {
      for (const {node} of renderedRows.values()) conversation.unwatch(node);
      renderedRows.clear();
      if (root.firstElementChild?.classList.contains("empty")) return;
      root.replaceChildren();
      const box = make("div", undefined, "empty");
      const mark = make("div", undefined, "welcome-mark");
      mark.append(iconNode("chat"));
      box.append(
        mark,
        make("h1", "有什么想一起处理的？"),
        make(
          "p",
          "从一句话开始。文件、网页和电脑操作都可以在这里继续。",
          "welcome-intro",
        ),
      );
      const samples = make("div", undefined, "samples");
      for (const [label, glyph, fn] of [
        ["查找文件", "file", () => work.seed("帮我找 ")],
        ["读取网页", "desktop", () => work.request("read")],
        ["查看待办", "schedules", () => work.seed("今天有什么待办")],
      ]) {
        const b = make("button");
        b.append(
          iconNode(glyph, "suggest-icon"),
          document.createTextNode(label),
        );
        b.onclick = () => Promise.resolve(fn()).catch((e) => warn(e.message));
        samples.append(b);
      }
      box.append(samples);
      root.append(box);
      return;
    }
    root.querySelector(":scope > .empty")?.remove();
    const keep = new Set(items.map(m => m.id ?? "draft"));
    for (const [id, old] of renderedRows) {
      if (!keep.has(id)) {
        conversation.unwatch(old.node);
        old.node.remove();
        renderedRows.delete(id);
      }
    }
    let next = root.firstElementChild;
    function place(node) {
      if (next !== node) root.insertBefore(node, next);
      next = node.nextElementSibling;
    }
    items.forEach((m) => {
      const key = m.id ?? "draft", old = renderedRows.get(key);
      if (old?.message === m) {
        place(old.node);
        return;
      }
      const opened = new Set(old ? [...old.node.querySelectorAll("details[open]")].map(d => d.dataset.part) : []);
      if (old) {
        conversation.unwatch(old.node);
        if (next === old.node) next = next.nextElementSibling;
        old.node.remove();
      }
      const line = make("article", undefined, "turn " + m.kind);
      line.dataset.entry = String(m.id ?? "draft");
      const who =
        m.kind === "user" ? "你" : m.kind === "tool" ? "工具" : "助手";
      line.setAttribute("aria-label", who);
      const col = make("div", undefined, "turn-content");
      if (m.kind === "user") {
        for (const text of m.run?.quotes || []) {
          const q = make("blockquote", text, "turn-quote");
          q.title = text;
          col.append(q);
        }
      }
      if (m.run) {
        const result =
          m.kind === "tool" && m.run.steps?.length && m.text === m.run.label
            ? ""
            : m.text;
        activity.pieces(col, m.run, result, false, m.kind);
      } else if (m.kind === "tool" && !/^(?:定时任务|启动补查) ·/.test(m.text)) {
        activity.legacyTool(col, m.text);
      } else col.append(make("div", m.text, "utterance"));
      for (const d of col.querySelectorAll("details")) {
        if (opened.has(d.dataset.part)) d.open = true;
      }
      if (m.kind === "tool")
        sourceLinks(
          col.querySelector(".utterance") ||
            col.querySelector(".fold-body pre"),
          m.text,
        );
      if (m.kind === "answer" && m.run?.references?.length) {
        const refs = make("div", undefined, "run-meta");
        refs.append(document.createTextNode("历史依据 "));
        for (const r of m.run.references) {
          const b = make("button", "原文 #" + r.id, "source-link");
          b.onclick = () =>
            personal.original(r.id).catch((e) => warn(e.message));
          refs.append(b);
        }
        col.append(refs);
      }
      if (m.kind === "answer") {
        conversation.format(col.querySelector(".utterance"), m);
        const meta = col.querySelector(".run-meta");
        if (meta && m.run?.timing) conversation.timing(meta, m.run);
        const bar = make("div", undefined, "toolsline");
        const save = make("button", "保存文档");
        save.prepend(iconNode("doc"));
        save.onclick = () => run("pick_save", { text: m.text, edit: false }).catch(e => warn(e.message));
        bar.append(save);
        col.append(bar);
      }
      line.append(col);
      work.mountFile(m.id, col);
      renderedRows.set(key, { message: m, node: line });
      place(line);
    });
    if (near || sending) root.scrollTop = root.scrollHeight;
  }
  let chosenMail = null,
    savedPreset = null,
    savedSystemPrompt = null,
    storedWX = null;
  const putPrompt = (value) => {
    panel("chat");
    $("prompt").value = value;
    $("prompt").focus();
    $("prompt").setSelectionRange(value.length, value.length);
  };
  const work = window.cgentWork({
    $,
    make,
    iconNode,
    run,
    call,
    warn,
    panel,
    putPrompt,
    onFile: chips,
    attachShot: async (preview) => {
      if (submitting) return;
      imageReads++;
      updateSendButton();
      try {
        pics.push(activity.rememberImage(await call("image", { name: "窗口截图.jpg", data: preview.split(",")[1] }), preview));
        chips();
      } finally {
        imageReads--;
        updateSendButton();
      }
    },
  });
  $("workMenu").innerHTML = svg("tools");
  $("closeWork").innerHTML = svg("close");
  clicks("workMenu", () => work.menu(state || {}));
  const personal = window.cgentPreferences({
    $,
    make,
    run,
    call,
    clicks,
    warn,
    showOriginal: (r) => work.original(r),
  });
  const board = window.cgentMail({
    $,
    make,
    activity,
    call,
    run,
    clicks,
    warn,
    panel,
    openFile: (v) => {
      panel("chat");
      work.file(v, true);
    },
    openPage: (v) => {
      panel("chat");
      work.web(v);
    },
  });
  activity.decorate(document.querySelectorAll(".toolpane details, #memoryDialog details"));
  function inbox(items) {
    if (items === cacheBox) return;
    cacheBox = items;
    const list = $("inbox");
    list.replaceChildren();
    if (!items.some((m) => m.id === chosenMail)) chosenMail = null;
    $("readSelectedMail").disabled = chosenMail == null;
    if (!items.length) list.append(make("p", "尚未收集到消息。", "note"));
    for (const m of items.slice().reverse()) {
      const b = make("button");
      const status = m.direction === "unknown" ? "（方向待核对）" : m.direction === "outgoing" ? "（已发）" : "";
      b.append(make("span", m.channel, "mail-channel"),
        make("span", (m.name || m.target) + status, "mail-name"), make("span", m.text, "mail-preview"));
      if (m.id === chosenMail) b.setAttribute("aria-current", "true");
      b.onclick = () => {
        chosenMail = m.id;
        $("readSelectedMail").disabled = false;
        for (const it of list.children) it.removeAttribute("aria-current");
        b.setAttribute("aria-current", "true");
      };
      list.append(b);
    }
  }
  function updateSendButton() {
    const offlineRequest = /修复|修好|自检|检查|诊断|排查|恢复|处理/.test($("prompt").value);
    const hasDraft = !!$("prompt").value.trim() || pics.length > 0;
    const running = sending || queue.running;
    const action = !hasDraft && queue.paused ? "resume" : !hasDraft && running ? "pause" : "send";
    const b = $("sendBtn");
    const label = action === "pause" ? "暂停本轮和队列" : action === "resume" ? "继续队列"
      : running || queue.items.length || queue.paused ? (queue.mode === "steer" && queue.target ? "插入本轮"
        : queue.mode === "interrupt" && !queue.paused ? "停止本轮，优先发送" : "加入队列") : "发送提问";
    if (b.dataset.action !== action) {
      b.replaceChildren(iconNode(action === "send" ? "up" : action));
      b.dataset.action = action;
    }
    b.title = label;
    b.setAttribute("aria-label", label);
    b.disabled = submitting || imageReads > 0 || (action === "send" && (!hasDraft || (!state?.started && !offlineRequest)));
  }
  const hardwareNames = { vram: "显存", memory: "内存", gpu: "GPU", cpu: "CPU" };
  const hardwareInputs = {}, hardwareItems = {};
  let hardwarePrefs = null, sampling = false, hardwareDue = 0, savingHardware = false;
  for (const [key, name] of Object.entries(hardwareNames)) {
    const label = make("label"), input = make("input");
    input.type = "checkbox";
    input.onchange = () => saveHardware(key, input.checked);
    label.append(input, document.createTextNode(" " + name));
    $("hardwareOptions").append(label);
    hardwareInputs[key] = input;
    const item = make("span", undefined, "hardware-item");
    item.append(make("span", name), make("b", "—"));
    $("headerResources").append(item);
    hardwareItems[key] = item;
  }
  $("hardwareEnabled").onchange = () => saveHardware("enabled", $("hardwareEnabled").checked);
  function renderHardware(prefs) {
    if (!prefs) return;
    hardwarePrefs = prefs;
    $("hardwareEnabled").checked = prefs.enabled;
    $("hardwareEnabled").disabled = savingHardware;
    $("hardwareOptions").hidden = !prefs.enabled;
    $("headerResources").hidden = !prefs.enabled || !Object.keys(hardwareNames).some(k => prefs[k]);
    for (const key of Object.keys(hardwareNames)) {
      hardwareInputs[key].checked = prefs[key];
      hardwareInputs[key].disabled = savingHardware;
      hardwareItems[key].hidden = !prefs[key];
    }
  }
  async function saveHardware(key, value) {
    if (savingHardware) return;
    savingHardware = true;
    const prior = hardwarePrefs;
    renderHardware({ ...prior, [key]: value });
    try {
      hardwarePrefs = await call("hardware_options", { key, value });
      if (state) state.headerResources = hardwarePrefs;
    } catch (e) { hardwarePrefs = prior; warn(e.message); }
    finally { savingHardware = false; renderHardware(hardwarePrefs); hardwareDue = 0; sampleHardware(); }
  }
  async function sampleHardware() {
    if (!hardwarePrefs?.enabled || $("headerResources").hidden || document.hidden || sampling ||
        savingHardware || performance.now() < hardwareDue) return;
    sampling = true;
    const prefs = hardwarePrefs;
    try {
      const data = await call("hardware_sample");
      if (prefs !== hardwarePrefs) return;
      for (const [key, item] of Object.entries(hardwareItems)) {
        if (!prefs[key]) continue;
        const value = data[key], memory = key === "vram" || key === "memory";
        let display = "—", info = "等待读数或设备未提供";
        if (memory && Array.isArray(value) && value[1] > 0) {
          const [used, total] = value.map(n => (n / 2 ** 30).toFixed(1));
          display = used + "/" + total + " GiB";
          info = used + " / " + total + " GiB · " + Math.round(100 * value[0] / value[1]) + "%";
        } else if (!memory && Number.isFinite(value)) {
          display = info = value + "%";
        }
        if (item.lastChild.textContent !== display) item.lastChild.textContent = display;
        item.title = (["gpu","vram"].includes(key) && data.adapter ? data.adapter + " · " : "本机 · ") +
          hardwareNames[key] + " " + info;
      }
    } catch { for (const item of Object.values(hardwareItems)) { item.lastChild.textContent = "—"; item.title = "暂时无法采样"; } }
    finally { sampling = false; hardwareDue = performance.now() + 2000; }
  }
  document.addEventListener("visibilitychange", () => { if (!document.hidden) { hardwareDue = 0; sampleHardware(); } });
  const contextBox = $("contextUsage"), contextButton = $("contextGauge"), tokenEncoder = new TextEncoder();
  let budgetKey = "", budget = null, actualUsage = "", pinnedBudget = false, budgetTimer = null;
  function paintBudget() {
    if (!budget) return;
    const used = budget.base + tokenEncoder.encode(quotes.join("\n") + $("prompt").value).length;
    const left = Math.max(0,budget.window-used), pct = Math.min(100,Math.round(used*100/budget.window));
    const fmt = n => n.toLocaleString("zh-CN");
    const percent = used>0 && 100*used<budget.window ? "<1%" : pct + "%";
    $("contextPercent").textContent = percent;
    $("contextArc").setAttribute("stroke-dasharray", pct + " 100");
    $("contextLeft").textContent = "剩余约 " + fmt(left) + " token";
    $("contextUsed").textContent = "已用约 " + fmt(used) + " / " + fmt(budget.window) + " token";
    if (contextBox.matches(":popover-open")) {
      const sections = {...budget.sections, draft: used - budget.base};
      const labels = {system:"系统与格式", history:"历史对话", tools:"工具记录", summary:"摘要", material:"文件与网页", draft:"当前输入"};
      $("contextParts").replaceChildren(...Object.entries(sections).map(([key, size]) => {
        const part = make("span");
        part.append(make("span", labels[key]), make("b", fmt(size)));
        return part;
      }));
    }
    $("contextReserve").textContent = "预留输出 " + fmt(budget.output) + "，可继续输入约 " + fmt(Math.max(0,left-budget.output));
    const compact = state?.provider?.active==="api" && !budget.vision ? "API 历史按预算裁剪" :
      !state?.memory?.enabled ? "自动压缩已关闭" : state.memory.strategy==="classic" ? "自动压缩 · 按轮数与长度" : "自动压缩 · 按历史预算";
    $("contextMethod").textContent = (budget.vision ? "文本估算 · 图像 token 尚未计入" : "草稿按 UTF-8 估算，检索材料另计") + " · " + compact;
    $("contextActual").textContent = actualUsage;
    contextButton.setAttribute("aria-label","查看上下文窗口，估算已用 " + percent);
  }
  function updateBudget(s) {
    if (!s) return;
    const vision = pics.length>0;
    const key = JSON.stringify([vision,s.model,s.modelDefaults?.saved?.NUM_CTX,s.modelDefaults?.saved?.NUM_PREDICT,
      s.provider?.active,s.provider?.context,s.provider?.limit,s.source,s.history.at(-1)?.id,s.memory?.strategy,
      s.memory?.enabled,s.memory?.covered,s.systemPrompt]);
    if (key===budgetKey) return;
    budgetKey=key;
    const last = [...s.history].reverse().map(r=>r.run).find(r=>r?.contextUsage);
    actualUsage = "";
    clearTimeout(budgetTimer);
    budgetTimer=setTimeout(async () => {
      try {
        const next=await call("context_preview",{vision});
        if (key!==budgetKey || !next?.window) return;
        budget=next;
        const a=last?.contextUsage;
        if (a && last.model===next.model && a.window===next.window && !vision)
          actualUsage="上次请求实计 " + (a.input+a.output).toLocaleString("zh-CN") + " token（含生成）";
        paintBudget();
      } catch {
        if (key===budgetKey) { budget=null; budgetKey=""; $("contextPercent").textContent="—"; $("contextLeft").textContent="暂时无法读取上下文"; for(const id of ["contextUsed","contextParts","contextReserve","contextMethod","contextActual"]) $(id).textContent=""; }
      }
    },100);
  }
  function showBudget() {
    updateBudget(state);
    if (!contextBox.matches(":popover-open")) contextBox.showPopover();
    paintBudget();
    const r=contextButton.getBoundingClientRect();
    contextBox.style.left=Math.max(6,Math.min(innerWidth-contextBox.offsetWidth-6,r.right-contextBox.offsetWidth))+"px";
    contextBox.style.top=Math.max(4,r.top-contextBox.offsetHeight-8)+"px";
    contextButton.setAttribute("aria-expanded","true");
  }
  function hideBudget() {
    pinnedBudget=false; contextBox.hidePopover(); contextButton.setAttribute("aria-expanded","false");
  }
  contextButton.onmouseenter=showBudget;
  contextButton.onmouseleave=()=>{ if(!pinnedBudget) hideBudget(); };
  contextButton.onfocus=showBudget;
  contextButton.onblur=()=>{ if(!pinnedBudget) hideBudget(); };
  contextButton.onclick=()=>{ if(pinnedBudget) hideBudget(); else { pinnedBudget=true; showBudget(); } };
  document.addEventListener("pointerdown",e=>{ if(contextBox.matches(":popover-open") && !contextBox.contains(e.target) && !contextButton.contains(e.target)) hideBudget(); });
  document.addEventListener("keydown",e=>{ if(e.key==="Escape" && contextBox.matches(":popover-open")) hideBudget(); });
  window.addEventListener("resize",()=>{ if(contextBox.matches(":popover-open")) showBudget(); });
  $("prompt").addEventListener("input",paintBudget);
  const checkStatus = $("startupCheck");
  checkStatus.prepend(iconNode("messages", "fold-icon"));
  let hideCheck;
  function renderCheck(check) {
    clearTimeout(hideCheck);
    checkStatus.hidden = !check?.text;
    checkStatus.lastElementChild.textContent = check?.text || "";
    checkStatus.classList.toggle("in-progress", !!check?.running);
    if (check?.text && !check.running)
      hideCheck = setTimeout(() => { checkStatus.hidden = true; }, 12000);
  }
  function render(s) {
    if (state && Number.isInteger(s.rev) && s.rev < state.rev) return;
    if (s.startupCheck !== state?.startupCheck) renderCheck(s.startupCheck);
    state = s;
    conversation.update(s);
    updateBudget(s);
    if (!savingHardware) renderHardware(s.headerResources);
    renderQueue(s.chatQueue);
    if (!formProfile.MODEL_FILE && s.modelDefaults?.saved) {
      const defaults = s.modelDefaults;
      formProfile = defaults.saved;
      fillParams(formProfile, true);
      if (!modelEdits.has("MODELS_DIR"))
        catalog({ folder: formProfile.MODELS_DIR, models: [formProfile.MODEL_FILE] }, formProfile.MODEL_FILE);
      if (!modelEdits.has("sync")) $("syncLlama").checked = defaults.sync;
    }
    work.computer(s.computerTask || null);
    if (s.schedules) renderSchedules(s.schedules);
    if (s.provider) renderProvider(s.provider);
    if (!sidebarPending) sidebarCollapsed = s.sidebarCollapsed === true;
    if (preferredWidth === undefined) {
      preferredWidth = Number.isInteger(s.sidebarWidth) ? s.sidebarWidth : null;
      sizeRail(preferredWidth);
    }
    updateMenu();
    if (!layoutPending) updateLayout(s.mode);
    $("lamp").className = s.started ? "on" : "";
    $("localState").textContent = s.started ? "本机在线" : "已停止";
    const modelName = s.started ? s.model.replace(/^本次启动 |^复用 /, "") : "";
    const shortName = modelName.replace(/-UD-.*|-Q[0-9]_.*|\.gguf$/i, "");
    $("modelSmall").textContent = shortName || "本机模型";
    $("topModel").textContent = shortName;
    $("modelSmall").title = $("topModel").title = modelName;
    $("statePill").textContent = s.started
      ? s.provider?.active === "api"
        ? "● API 已选"
        : "● 本机就绪"
      : "○ 已停止";
    $("statePill").classList.toggle("local-ready", s.started && s.provider?.active !== "api");
    $("powerLabel").textContent = $("power2").textContent = s.started
      ? "停止服务"
      : "启动服务";
    updateSendButton();
    $("qqState").textContent = [s.qq, s.qqReplyActivity].filter(Boolean).join("　");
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
      $("adjustMemory").disabled = !s.started || !!s.busy;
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
    personal.update(s);
    const key = JSON.stringify([s.accounts, s.accountIndex, s.qqPinned]);
    if (key !== cacheAccounts) {
      cacheAccounts = key;
      const sel = $("qqAccount");
      sel.replaceChildren(new Option("自动识别已登录账号", "auto"));
      s.accounts.forEach((a, i) =>
        sel.add(
          new Option("固定使用 " + a.account + " · " + a.port, String(i)),
        ),
      );
      sel.value = s.qqPinned ? String(s.accountIndex) : "auto";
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
    queueMicrotask(drainQueue);
  }
  let cursor = -1, instance = "", refreshing = null;
  async function readState() {
    const last = state?.liveRun;
    const update = await call("state", { since: cursor, instance, runId: last?.id,
      coverage: area === "messages" && $("syncInfo").open,
      runVersion: last?.version, runSecond: Math.floor(last?.seconds ?? -1) });
    if (!update) {
      queueMicrotask(drainQueue);
      return;
    }
    if (!update.instance) return render(update);
    if (state && (!instance || update.instance === instance) && update.rev < state.rev) return;
    const changes = update.changes || {};
    if (update.historyDelta) {
      const rows = new Map(state.history.map(m => [m.id, m]));
      for (const m of update.historyDelta.rows) rows.set(m.id, m);
      changes.history = update.historyDelta.ids.map(id => rows.get(id));
    }
    let live = update.full ? null : state?.liveRun;
    if ("liveRun" in update) live = update.liveRun;
    else if (update.liveDelta && live && live.id === last?.id && live.version === last.version) {
      const { textAppend, thoughtAppend, ...delta } = update.liveDelta;
      live = { ...live, ...delta };
      if (textAppend) live.text += textAppend;
      if (thoughtAppend) live.thought += thoughtAppend;
    }
    cursor = update.cursor;
    instance = update.instance;
    if (update.full) state = null;
    if (!state || Object.keys(changes).length) render({ ...state, ...changes, liveRun: live });
    else {
      state.liveRun = live;
      liveView(live);
      queueMicrotask(drainQueue);
    }
  }
  function sync() {
    if (!refreshing) refreshing = readState().finally(() => { refreshing = null; });
    return refreshing;
  }
  $("syncInfo").addEventListener("toggle", () => {
    if ($("syncInfo").open) sync().catch(e => warn(e.message));
  });
  let pollTimer = null;
  function schedulePoll(delay) {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(async () => {
      sampleHardware();
      try { await sync(); } catch { /* 暂时断开时在下一轮重试。 */ }
      schedulePoll(sending || state?.liveRun ? 220 : 750);
    }, delay);
  }
  let queue = { rev: -1, items: [], paused: false, mode: "queue" };
  let submitting = false, imageReads = 0, nextQueueCheck = 0;
  let editingQueuedId = "", dispatchId = "";
  async function queueAction(op, extra = {}) {
    renderQueue(await call("queue_action", { op, ...extra }));
    await sync();
  }
  function renderQueue(q) {
    if (!q || q === queue || q.rev < queue.rev) return;
    queue = q;
    $("sendMode").value = q.mode;
    $("turnQueue").hidden = !q.items.length && !q.paused;
    $("resumeQueue").hidden = !q.paused;
    $("queueTitle").textContent = (q.paused ? "队列已暂停" : "待发送") + (q.items.length ? " · " + q.items.length : "");
    updateSendButton();
    const list = $("queueItems");
    list.replaceChildren();
    for (const item of q.items) {
      const row = make("div", undefined, "queued-turn");
      const value = make("span", item.text, "queued-text");
      value.title = [item.text, ...(item.quotes || []), ...item.images, item.source].filter(Boolean).join("\n");
      const action = (glyph, label, title = label) => {
        const b = make("button", undefined, "queue-action");
        b.type = "button";
        b.title = title;
        b.setAttribute("aria-label", label);
        b.append(iconNode(glyph));
        return b;
      };
      const insert = !!q.target && !item.resumeReview;
      const guide = action("steer", insert ? "插入" : "移到队首",
        !insert ? "安排为下一条消息" : item.canGuide ? "插入当前回复，保留已完成的工具步骤"
        : q.reviewing ? "先处理这条消息，再继续整理收件" : "下一步优先处理，保留当前工具的进度");
      guide.append(document.createTextNode(insert ? item.inserted ? "已插入" : "插入" : "下一条"));
      guide.disabled = insert ? item.inserted : item.id === q.items[0].id;
      guide.onclick = () => queueAction(insert ? "insert" : "first", { id: item.id, target: q.target }).catch(e => warn(e.message));
      const remove = action("trash", "移除排队消息");
      remove.onclick = () => queueAction("remove", { id: item.id }).catch(e => warn(e.message));
      const more = action("more", "更多操作");
      more.setAttribute("aria-haspopup", "true");
      more.setAttribute("aria-controls", "queueMenu");
      more.onclick = () => {
        editingQueuedId = item.id;
        const menu = $("queueMenu");
        menu.showPopover();
        const at = more.getBoundingClientRect();
        menu.style.left = Math.max(6, Math.min(innerWidth - menu.offsetWidth - 6, at.right - menu.offsetWidth)) + "px";
        menu.style.top = (at.bottom + menu.offsetHeight + 6 < innerHeight ? at.bottom + 3 : at.top - menu.offsetHeight - 3) + "px";
        $("queueFirst").disabled = q.items[0].id === item.id;
        ($("queueFirst").disabled ? $("queueEdit") : $("queueFirst")).focus();
      };
      row.append(iconNode("queue", "queue-mark"), value);
      if (item.quotes?.length) row.append(make("small", item.quotes.length + " 段引用", "note"));
      if (item.images.length) row.append(make("small", item.images.length + " 张图", "note"));
      if (!item.resumeReview) row.append(guide);
      row.append(remove);
      if (!item.resumeReview) row.append(more);
      list.append(row);
    }
  }
  $("sendMode").onchange = () => queueAction("mode", { mode: $("sendMode").value }).catch(e => warn(e.message));
  clicks("resumeQueue", () => queueAction("resume"));
  clicks("queueFirst", async () => {
    $("queueMenu").hidePopover();
    await queueAction("first", { id: editingQueuedId });
  });
  clicks("queueEdit", () => {
    $("queueMenu").hidePopover();
    const item = queue.items.find(i => i.id === editingQueuedId);
    if (!item) return;
    $("queueEditText").value = item.text;
    $("queueEditDialog").showModal();
    $("queueEditText").focus();
  });
  clicks("queueEditCancel", () => $("queueEditDialog").close());
  clicks("queueEditSave", async () => {
    await queueAction("edit", { id: editingQueuedId, text: $("queueEditText").value });
    $("queueEditDialog").close();
  });
  async function send(fromKeyboard = false) {
    if (submitting || imageReads) return;
    $("toast").hidden = true;
    const text =
      $("prompt").value.trim() || (pics.length ? "请描述这些图片。" : "");
    if (!text) {
      if (!fromKeyboard && ["pause", "resume"].includes($("sendBtn").dataset.action))
        await queueAction($("sendBtn").dataset.action, { active: queue.active || dispatchId });
      return;
    }
    const draft = $("prompt").value, attached = [...quotes];
    submitting = true;
    updateSendButton();
    try {
      const q = await call("queue_submit", { id: crypto.getRandomValues(new Uint32Array(4)).join("-"), text, quotes: attached });
      if ($("prompt").value === draft) $("prompt").value = "";
      quotes = quotes.filter(q => !attached.includes(q));
      pics = [];
      chips();
      renderQueue(q);
    } finally {
      submitting = false;
      updateSendButton();
    }
    await drainQueue();
  }
  async function drainQueue() {
    if (submitting || sending || queue.paused || queue.active || !queue.items.length || state?.activeAction
        || document.querySelector("#dialog[open], #resetDialog[open], #queueEditDialog[open], #queueMenu:popover-open") || performance.now() < nextQueueCheck) return;
    const item = queue.items[0];
    const text = item.text;
    dispatchId = item.id;
    sending = true;
    schedulePoll(0);
    pendingQuestion = item.resumeReview ? null : {
      kind: "user",
      text,
      run: { quotes: item.quotes },
      base: state?.history?.at(-1)?.id || 0,
    };
    if (pendingQuestion) history([...(state?.history || []), pendingQuestion]);
    updateSendButton();
    try {
      const value = await run("turn", { queued: item.id });
      if (value?.queueWaiting) { nextQueueCheck = performance.now() + 500; return; }
      if (value?.cancelled) return;
      await work.handle(value);
      if (value?.openedFile) chips();
      if (value?.panel) panel(value.panel);
      if (value?.task) board.detail(value.task);
      if (value?.taskFilter) board.filter(value.taskFilter);
    } catch (e) {
      warn(e.message);
    } finally {
      sending = false;
      dispatchId = "";
      pendingQuestion = null;
      // 最后一帧可能已在 run() 内同步，空增量不会再次触发 render()。
      updateSendButton();
      await sync();
    }
  }
  clicks("sendBtn", () => send());
  $("prompt").addEventListener("input", updateSendButton);
  $("prompt").addEventListener("keydown", (e) => {
    if (
      e.key === "Enter" &&
      !e.shiftKey &&
      !e.isComposing &&
      e.keyCode !== 229
    ) {
      e.preventDefault();
      send(true).catch((x) => warn(x.message));
    }
  });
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
      await run("sidebar", { collapsed: sidebarCollapsed, ackOnly: true });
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
      await run("stop", {ackOnly: true});
      pics = [];
      quotes = [];
      work.reset();
      chips();
    } else {
      await run("start", {ackOnly: true});
    }
  }
  clicks("power", power);
  clicks("power2", power);
  let logTimer = null, logGeneration = 0, lastLogCases = "";
  function renderLogCases(cases) {
    const signature = JSON.stringify(cases);
    if (signature === lastLogCases) return;
    lastLogCases = signature;
    const stages = { queued: "待诊断", waiting_model: "等待本地模型", diagnosing: "诊断中", testing: "验证中",
      applying: "正在应用", installed: "等待重启核验", booting: "试启动", healthy: "启动已核验",
      reported: "待复查", rolling_back: "正在回退", rolled_back: "已回退", conflict: "存在后续编辑" };
    const list = $("repairCases");
    list.replaceChildren();
    if (!cases.length) list.textContent = "暂无源码修复记录";
    for (const item of cases) {
      const row = document.createElement("div");
      row.className = "log-case";
      const title = document.createElement("strong");
      title.textContent = (stages[item.stage] || item.stage) + (item.file ? " · " + item.file : "");
      const detail = document.createElement("div");
      detail.textContent = item.note;
      const link = document.createElement("button");
      link.className = "log-link";
      link.textContent = "打开档案";
      link.setAttribute("aria-label", "打开修复档案 " + item.id);
      link.onclick = () => call("open_repair_folder", { id: item.id }).catch(e => warn(e.message));
      const time = document.createElement("time");
      time.dateTime = item.time;
      time.textContent = new Date(item.time).toLocaleString();
      row.append(title, detail, time, link);
      list.append(row);
    }
  }
  async function readLogs() {
    const view = await call("repair_log");
    renderLogCases(view.cases);
    $("maintenanceLogs").textContent = view.maintenance.map(r => r.time + " · " + r.component + " · " + r.result).join("\n") || "暂无维护记录";
    $("logs").textContent = view.runtime.join("\n") || "暂无运行日志";
  }
  clicks("openLogs", async () => {
    await readLogs();
    if (area !== "settings" || $("logDialog").open) return;
    $("logDialog").showModal();
    const generation = ++logGeneration;
    const refresh = async () => {
      if (!$("logDialog").open) return;
      try { await readLogs(); } catch (e) { warn(e.message); }
      if ($("logDialog").open && generation === logGeneration) logTimer = setTimeout(refresh, 3000);
    };
    logTimer = setTimeout(refresh, 3000);
  });
  clicks("closeLogs", () => $("logDialog").close());
  $("logDialog").addEventListener("close", () => { logGeneration++; clearTimeout(logTimer); $("openLogs").focus(); });
  clicks("attachBtn", () => $("imageFile").click());
  clicks("attachFile", async () => {
    const v = await run("pick_file");
    if (v) {
      work.file(v);
      chips();
    }
  });
  async function addImages(files) {
    if (submitting) return;
    imageReads++;
    updateSendButton();
    try {
      for (const file of files) {
        if (!["image/png", "image/jpeg", "image/webp"].includes(file.type) || file.size > 12 * 1024 * 1024)
          throw Error("请选择不超过 12 MB 的 PNG、JPEG 或 WebP 图片。");
        const data = await new Promise((res, rej) => {
          const r = new FileReader();
          r.onload = () => res(r.result.split(",")[1]);
          r.onerror = rej;
          r.readAsDataURL(file);
        });
        pics.push(activity.rememberImage(await call("image", { name: file.name, data }), file));
        chips();
      }
    } finally {
      imageReads--;
      updateSendButton();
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
  clicks("useQQ", async () => {
    const v = $("qqAccount").value;
    const result = await run(
      "switch_account",
      v === "auto" ? { automatic: true } : { index: Number(v) },
    );
    warn(result || "已指定账号，正在验证登录状态。");
  });
  clicks("qqRetry", async () => warn(await run("qq_retry")));
  $("qqIndicator").append(iconNode("caret", "fold-caret"));
  clicks("qqIndicator", () => {
    panel("messages");
    $("qqRetry").focus();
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
    const button = $("saveReplyPreset"), field = $("messageReplyPreset"), text = field.value;
    button.disabled = true;
    try {
      await run("message_preset", { text });
      if (field.value.trim() === text.trim())
        $("replyPresetState").textContent = "已保存，下次拟稿或自动回复时生效";
    } finally {
      button.disabled = false;
    }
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
  clicks("resetTasks", () => run("reset_tasks"));
  $("qqReply").onchange = async () => {
    const input = $("qqReply"), prior = !!state?.autoReply;
    input.disabled = true;
    try {
      const value = await call("auto_reply", { enabled: input.checked, account: state.account });
      input.checked = value;
      if (state) state.autoReply = value;
      await sync();
    } catch (e) {
      input.checked = prior;
      warn(e.message);
      await sync();
    } finally { input.disabled = false; }
  };
  clicks("wxRefresh", async () => {
    const v = await call("wx_windows");
    opts($("wxWindows"), v);
    $("wxBind").disabled = !v.length;
    if (!v.length) warn("未发现已打开的微信独立聊天窗口。");
  });
  clicks("wxBind", () =>
    run("wx_bind", {
      index: $("wxWindows").selectedIndex,
      profile: $("wxProfileName").value,
    }),
  );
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
    if ($("memoryDialog").open) $("memoryDialog").close();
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
    const before = state.memory.batches;
    const m = await run("memory_compact");
    $("memoryEditStatus").textContent = m.warning || (m.batches > before ? "已更新对话摘要，原文保存在本机。" : "当前没有需要压缩的早期对话。");
  });
  function clearConversationView() {
    archiveCursor = archiveId = null;
    archiveQuery = archiveSelection = "";
    $("archiveList").replaceChildren();
    $("historyQuery").value = "";
    $("archiveDetail").hidden = true;
    $("archiveText").textContent = "";
    $("olderRecords").hidden = true;
    activity.clearImages();
    pics = [];
    quotes = [];
    chips();
  }
  clicks("clear", async () => {
    if (!confirm("清空本机聊天原文和滚动摘要？单独保存的长期记忆保留。清空后无法恢复。")) return;
    await run("clear");
    clearConversationView();
  });
  const resetDialog = $("resetDialog");
  let resetTicket = null, resetting = false;
  clicks("resetSoftware", () => {
    $("resetTitle").textContent = "重置软件";
    $("resetScope").hidden = $("resetNext").hidden = false;
    $("resetWarning").hidden = $("resetConfirm").hidden = true;
    resetDialog.showModal();
  });
  clicks("resetNext", async () => {
    $("resetNext").disabled = true;
    try {
      resetTicket = await call("reset_software", {op: "prepare"});
      if (!resetDialog.open) return cancelReset();
      $("resetTitle").textContent = "确认重置 Cgent？";
      $("resetScope").hidden = $("resetNext").hidden = true;
      $("resetWarning").hidden = $("resetConfirm").hidden = false;
      $("resetCancel").focus();
    } catch (e) {
      resetDialog.close();
      throw e;
    } finally { $("resetNext").disabled = false; }
  });
  function cancelReset() {
    const key = resetTicket;
    resetTicket = null;
    if (key) call("reset_software", {op: "cancel", token: key}).catch(() => {});
  }
  resetDialog.oncancel = e => { if (resetting) e.preventDefault(); };
  resetDialog.onclose = cancelReset;
  clicks("resetCancel", () => resetDialog.close());
  clicks("resetConfirm", async () => {
    if (!resetTicket || resetting) return;
    const key = resetTicket;
    resetTicket = null;
    resetting = $("resetCancel").disabled = $("resetConfirm").disabled = true;
    $("resetConfirm").textContent = "正在重置…";
    try {
      const message = await call("reset_software", {op: "confirm", token: key});
      if (refreshing) await refreshing.catch(() => {});
      pendingQuestion = null;
      for (const id of ["prompt", "queueEditText", "memoryInstruction", "scheduleText", "planChange"])
        $(id).value = "";
      $("memoryEditStatus").textContent = $("scheduleStatus").textContent = "";
      work.reset();
      board.clearHistory();
      clearConversationView();
      await sync();
      panel("chat");
      warn(message);
    } finally {
      resetting = $("resetCancel").disabled = $("resetConfirm").disabled = false;
      $("resetConfirm").textContent = "确认重置";
      resetDialog.close();
    }
  });
  const fields = {
    NUM_CTX: ["上下文 token", "一次推理能容纳的输入与输出总量。"],
    NUM_PREDICT: ["输出上限 token", "每次回答最多生成的 token 数。"],
    TEMPERATURE: ["温度", "调低更稳定，调高则更有变化。"],
    TOP_P: ["Top P", "累计概率阈值，调低会缩小候选范围。"],
    TOP_K: ["Top K", "保留概率最高的 K 个 token，0 表示关闭筛选。"],
    MIN_P: ["Min P", "过滤概率低于最高概率 × 此值的 token。"],
    GPU_LAYERS: ["GPU 层数", "交给 GPU 的层数，越多越占显存。"],
    CPU_THREADS: ["CPU 线程数", "生成文本时使用的 CPU 线程数。"],
    FLASH_ATTN: ["Flash Attention", "优化注意力计算，可减少显存占用。"],
    THINK: ["本地思考", "让支持推理的模型先思考再回答。"],
    BOT_THINK: ["QQ 思考", "让模型在生成 QQ 回复前先思考。"],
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
    if (input.hasAttribute("aria-describedby"))
      chooser.setAttribute("aria-describedby", input.getAttribute("aria-describedby"));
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
  for (const [k, [title, description]] of Object.entries(fields)) {
    const group = make("div", undefined, "model-param");
    const label = make("label", title);
    const bool = ["THINK", "BOT_THINK"].includes(k);
    const input = make(bool || k === "FLASH_ATTN" ? "select" : "input");
    input.id = "pref" + k;
    label.htmlFor = presets[k] ? input.id + "Choices" : input.id;
    const help = make("small", description, "param-help");
    help.id = input.id + "Help";
    input.setAttribute("aria-describedby", help.id);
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
    group.append(label, input, help);
    if (presets[k]) presetSelect(input, presets[k], title);
    $("modelFields").append(group);
  }
  function fillParams(p, keepEdits = false) {
    for (const [k, v] of Object.entries(p)) {
      const e = $("pref" + k);
      if (e && !(keepEdits && modelEdits.has(k))) {
        e.value = v === null ? "" : String(v);
        e.syncChoice?.();
      }
    }
    if (p.MODEL_FILE) $("modelFields").hidden = false;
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
    const light = $("lightModel"), previous = light.value;
    light.replaceChildren(new Option("仅使用主模型",""), ...v.models.map(m => new Option(m,m)));
    light.value = v.models.includes(previous) ? previous : "";
  }
  $("lightModel").onchange = () => edited("light");
  $("idleModel").onchange = () => edited("idle");
  clicks("recommendModel", async () => {
    if (catalogRead) await catalogRead;
    const model = $("modelsSelect").value, usage = $("adviceUsage").value;
    const result = await call("model_recommend", {model, usage});
    if (model !== $("modelsSelect").value || usage !== $("adviceUsage").value) return;
    fillParams(result.values);
    for (const key of Object.keys(result.values)) edited(key);
    $("modelAdvice").textContent = result.note + " 已填入建议值，保存并应用后生效。";
  });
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
    if (!modelEdits.has("light")) {
      $("lightModel").value = s.models.includes(s.light) ? s.light : "";
    }
    if (!modelEdits.has("idle")) {
      const idle = String(s.idle ?? 60);
      if (![...$("idleModel").options].some(o => o.value === idle))
        $("idleModel").add(new Option(idle + " 秒", idle));
      $("idleModel").value = idle;
    }
    $("routingHint").textContent = s.external ? "当前复用外部模型服务。分工和空闲设置在本机独立启动时生效。" :
      "轻量模型只处理会话识别、工具选择和联网判断。切换模型会释放上一份权重。";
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
      light: $("lightModel").value,
      idle: Number($("idleModel").value),
      sync: $("syncLlama").checked,
    };
    for (const k of Object.keys(fields)) {
      const v = $("pref" + k).value;
      if (v === "" && k !== "CPU_THREADS")
        throw Error("请填写" + fields[k][0] + "，或选择一个常用值。");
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
  let lastSchedules = null;
  const timeLabel = (seconds) =>
    seconds
      ? new Date(seconds * 1000).toLocaleString("zh-CN", { hour12: false })
      : "—";
  function renderSchedules(data) {
    if (data === lastSchedules) return;
    lastSchedules = data;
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
      const info = make("div");
      info.append(make("strong", j.title));
      if (j.instruction !== j.title) info.append(make("p", j.instruction, "note"));
      info.append(
        make(
          "p",
          (j.running ? labels.running : labels[j.status]) +
            " · " +
            (labels[j.repeat] || "每 " + j.minutes + " 分钟") +
            (j.times?.length ? " " + j.times.join("、") : "") +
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
      card.append(info, bar);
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
      await run("start", {ackOnly: true});
    } catch (e) {
      warn(e.message);
      await sync();
    }
    schedulePoll(220);
  }
  panel("chat");
  history([]);
  window.addEventListener("pywebviewready", boot);
  if (window.pywebview?.api) boot();
})();
