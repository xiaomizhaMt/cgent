"use strict";

window.cgentConversation = function ({ $, make, call, run, panel, warn, addQuote }) {
  const preference = $("themeMode"), system = matchMedia("(prefers-color-scheme: dark)");
  function applyTheme() {
    const theme = preference.value === "system" ? (system.matches ? "dark" : "light") : preference.value;
    document.documentElement.dataset.theme = theme;
  }
  system.addEventListener("change", applyTheme);
  applyTheme();
  preference.onchange = async () => {
    preference.disabled = true;
    applyTheme();
    try { await run("theme", {value: preference.value}); }
    catch (e) { warn(e.message); }
    finally { preference.disabled = false; }
  };

  // 恢复长对话时先显示原文，接近可见区域的回复才排版，滚动回来复用现有节点。
  const waiting = new WeakMap(), pending = new Map();
  const visibleAnswers = new IntersectionObserver(entries => {
    for (const {target, isIntersecting} of entries) {
      const row = waiting.get(target);
      if (!row || !isIntersecting) continue;
      visibleAnswers.unobserve(target);
      waiting.delete(target);
      pending.set(target, row);
    }
    if (pending.size) flush();
  }, {root: $("timeline"), rootMargin: "420px 0px"});
  let formatting = false, streamTimer = 0, latest = null;
  async function flush() {
    if (formatting) return;
    formatting = true;
    try {
      while (pending.size) {
        const group = [...pending].slice(0, 10);
        for (const [node] of group) pending.delete(node);
        const rows = group.map(([,row]) => row);
        const result = await call("format_answers", {rows});
        const list = $("timeline");
        const nearEnd = list.scrollHeight - list.scrollTop - list.clientHeight < 75;
        for (const [node, {id, text}] of group) {
          if (!node.isConnected) continue;
          if (!result?.[id]) {
            if (!id) node.textContent = text;
            continue;
          }
          // 只有本地 Markdown 渲染器返回的受限标记可进入此模板。
          const parsed = make("template");
          parsed.innerHTML = result[id];
          for (const table of parsed.content.querySelectorAll("table")) {
            const scroll = make("div", undefined, "table-scroll");
            table.replaceWith(scroll);
            scroll.append(table);
          }
          if (id || !node.classList.contains("formatted")) {
            node.classList.add("formatted");
            node.replaceChildren(parsed.content);
            continue;
          }
          // 只替换仍在变化的段落。保留已排好表格的选区和横向阅读位置。
          const children = [...parsed.content.children];
          for (const [i, next] of children.entries()) {
            const prev = node.children[i];
            if (!prev) node.append(next);
            else if (!prev.isEqualNode(next)) {
              const left = prev.scrollLeft;
              prev.replaceWith(next);
              if (left) next.scrollLeft = left;
            }
          }
          while (node.children.length > children.length) node.lastElementChild.remove();
        }
        if (nearEnd) list.scrollTop = list.scrollHeight;
      }
    } catch {
      // 外部旧版宿主或缺少渲染依赖时仍可阅读和保存完整原文。
      if (latest?.node.isConnected) {
        latest.node.classList.remove("formatted");
        latest.node.textContent = latest.text;
      }
    } finally { formatting = false; }
  }
  const markdown = /(?:^|\n)\s*(?:>|#{1,6}\s|[-+*]\s|\d+[.)]\s|\||:?-+\s*\|)|\*{1,2}|\x60|~~|\$[^$]+\$|\\[\[(]|\]\(|\n\s*\n/;
  function format(node, row) {
    if (!node || !row.id || !markdown.test(row.text)) return;
    waiting.set(node, {id: row.id, text: row.text});
    visibleAnswers.observe(node);
  }
  // 合并流式帧，复用离线 Markdown 渲染器。纯文本与计时更新无需调用宿主。
  function stream(node, text) {
    if (!node) {
      clearTimeout(streamTimer);
      streamTimer = 0;
      latest = null;
      return;
    }
    if (latest?.node === node && latest.text === text) return;
    if (!node.classList.contains("formatted") && !markdown.test(text)) {
      node.textContent = text;
      return;
    }
    latest = {node, text};
    if (streamTimer) return;
    streamTimer = setTimeout(() => {
      streamTimer = 0;
      if (!latest?.node.isConnected) return;
      pending.set(latest.node, {id: 0, text: latest.text});
      flush();
    }, node.classList.contains("formatted") ? Math.min(1200, 300 + text.length / 40) : 0);
  }
  function unwatch(article) {
    const node = article.querySelector(".utterance");
    if (node && waiting.delete(node)) visibleAnswers.unobserve(node);
    pending.delete(node);
  }

  function popoverAt(box, rect) {
    if (!box.matches(":popover-open")) box.showPopover();
    const x = Math.min(rect.left, innerWidth - box.offsetWidth - 10);
    const y = rect.top >= box.offsetHeight + 12 ? rect.top - box.offsetHeight - 7 : rect.bottom + 6;
    box.style.left = Math.max(8, x) + "px";
    box.style.top = Math.max(8, Math.min(y, innerHeight - box.offsetHeight - 8)) + "px";
  }
  function timing(button, run) {
    button.tabIndex = 0;
    button.setAttribute("role", "button");
    button.setAttribute("aria-haspopup", "true");
    button.classList.add("measured");
    button.title = "查看推理耗时";
    button.onclick = () => {
      const box = $("timingPopover");
      box.replaceChildren(make("strong", "推理耗时"));
      const calls = [...(run.earlierTimings || []), run.timing];
      const details = make("section");
      if (calls.length > 1) {
        const selector = make("select");
        selector.setAttribute("aria-label", "查看各次推理");
        calls.forEach((c, i) => selector.add(new Option(
          (i === calls.length-1 ? "最近一次" : "第 " + (i+1) + " 次") + " · " + c.model, i)));
        selector.selectedIndex = calls.length - 1;
        selector.onchange = () => renderTimes(details, calls[selector.selectedIndex]);
        box.append(selector);
      }
      box.append(details);
      renderTimes(details, run.timing);
      box.append(make("small","首个 token 等待从开始推理计时，包含启动和输入处理。"));
      popoverAt(box, button.getBoundingClientRect());
    };
    button.onkeydown = ev => {
      if (ev.key === "Enter" || ev.key === " ") {
        ev.preventDefault();
        button.click();
      }
    };
  }
  function renderTimes(details, values) {
      details.replaceChildren();
      for (const [key, label] of [["queue","排队"],["load","模型启动"],["prompt","处理输入"],
                                  ["first","等待首个 token"],["decode","生成"]]) {
        const seconds = values[key];
        const line = make("div");
        const value = Number.isFinite(seconds) ? (seconds < 1 ? Math.round(seconds*1000) + " ms" : seconds.toFixed(2) + " 秒") : "未报告";
        line.append(make("span", label), make("b", value));
        details.append(line);
      }
  }
  function preview(p) {
    const root = $("detail");
    root.classList.toggle("file-diff", !!p.diff);
    if (!p.diff) { root.textContent = p.detail; return; }
    const fragment = document.createDocumentFragment();
    let before = 0, after = 0;
    for (const line of p.detail.split("\n")) {
      const match = line.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
      if (match) {
        before = Number(match[1]); after = Number(match[2]);
      }
      const kind = match || (!before && !after) || !line ? "header" :
        line.startsWith("+") ? "insert" : line.startsWith("-") ? "delete" : "same";
      const row = make("span", undefined, "diff-" + kind);
      if (kind !== "header") {
        row.append(make("i",kind === "insert" ? "" : before++), make("i",kind === "delete" ? "" : after++));
      }
      row.append(make("span",line));
      fragment.append(row);
    }
    root.replaceChildren(fragment);
  }

  const selection = $("selectionMenu");
  let quote = "";
  function selected(value, anchor, preview = false) {
    quote = value.trim();
    if (!quote) return;
    if (quote.length > 12000) return warn("请选择不超过 12000 个字符的内容。");
    $("selectionPreview").textContent = preview ? quote.slice(0,150) : "";
    popoverAt(selection, anchor);
  }
  window.cgentSelect = text => {
    panel("chat");
    if (text) selected(text, $("prompt").getBoundingClientRect(), true);
    else {
      $("prompt").focus();
      warn("当前应用没有提供可读取的选区。");
    }
  };
  function showSelection(event) {
    if (event.target.closest("textarea,input,select,#selectionMenu")) return;
    const range = window.getSelection();
    if (!range?.isCollapsed && range?.rangeCount) {
      const text = range.toString(), region = range.getRangeAt(0);
      const root = range.anchorNode.parentElement?.closest("#timeline,#workBody,#taskDialog,#inboxTodos,#mailMatches,#inbox,#scheduleEvents");
      if (!root || !root.contains(range.focusNode) || !text.trim()) return;
      const anchor = [...region.getClientRects()].find(r => r.width && r.bottom > 0) || region.getBoundingClientRect();
      (root.closest("dialog") || document.body).append(selection);
      selected(text, anchor);
    }
  }
  // 等选区拖拽产生的 click 结束，否则 WebView 会把刚打开的浮层当作外部点击关闭。
  document.addEventListener("mouseup", e => {
    if (e.button === 0 && !window.getSelection()?.isCollapsed)
      requestAnimationFrame(() => showSelection(e));
  });
  document.addEventListener("keyup", e => {
    if (e.shiftKey && e.key.startsWith("Arrow")) showSelection(e);
  });
  for (const button of selection.querySelectorAll("button")) {
    button.onclick = async () => {
      const text = quote;
      selection.hidePopover();
      if ($("taskDialog").open) $("taskDialog").close();
      panel("chat");
      if (button.id === "quoteSelection") {
        window.getSelection()?.removeAllRanges();
        addQuote(text);
        return;
      }
      try { await run("selection_help", {op:button.textContent, text}); }
      catch (e) { warn(e.message); }
    };
  }
  selection.addEventListener("toggle", () => {
    if (!selection.matches(":popover-open")) {
      quote = "";
      $("selectionPreview").textContent = "";
      $("chat").append(selection);
    }
  });

  let previousPlan = null;
  function plan(job) {
    if (previousPlan === job) return;
    const changed = previousPlan?.id !== job?.id;
    previousPlan = job;
    $("planProgress").hidden = !job;
    $("planProgress").dataset.status = job?.status || "";
    if (!job) return;
    if (changed) {
      $("planAdjust").hidden = true;
      $("planChange").value = "";
      $("planDetail").open = job.status === "running";
    }
    const running = job.status === "running";
    const stages = {other:"计划已暂停", paused:"计划已暂停", done:"计划已完成", failed:"计划待重试"};
    $("planStage").textContent = stages[job.status] || job.steps[job.completed] || "正在整理";
    $("planCount").textContent = job.steps.length ? job.completed + " / " + job.steps.length : "";
    $("planBar").max = job.steps.length || 1;
    $("planBar").value = job.completed || 0;
    $("planGoal").textContent = job.goal || "";
    $("planDetail").hidden = !job.goal;
    $("planNote").textContent = job.note;
    $("planSteps").replaceChildren(...job.steps.map((name,index) => {
      const item = make("li", name);
      item.dataset.state = index < job.completed ? "done" : index === job.completed && running ? "active" : "pending";
      if (index && job.reports[index] && index < job.steps.length-1)
        item.append(make("small", job.reports[index]));
      return item;
    }));
    const actions = $("planActions");
    actions.replaceChildren();
    function action(title, fn) {
      const b = make("button", title);
      b.onclick = async () => {
        b.disabled = true;
        try { await fn(); }
        catch (e) { warn(e.message); }
        finally { b.disabled = false; }
      };
      actions.append(b);
    }
    const control = op => run("work_control", {id:job.id, op});
    if (job.status === "done") {
      $("planDetail").open = false;
      if (job.deliver) action("核对提交", () => run("work_submit", {id:job.id}));
      action("收起", () => control("dismiss"));
      return;
    }
    if (job.status !== "other") {
      if (running) action("暂停", () => control("pause"));
      else action("继续", () => run("work_resume", {id:job.id}));
      action("调整", async () => {
        if (running) await control("pause");
        $("planAdjust").hidden = false;
        $("planChange").focus();
      });
    }
    action("结束", () => control("stop"));
  }
  $("planAdjust").onsubmit = async ev => {
    ev.preventDefault();
    const change = $("planChange").value.trim();
    if (!change || !previousPlan) return;
    $("planAdjust").hidden = true;
    try {
      await run("work_resume", {id:previousPlan.id, change});
      $("planChange").value = "";
    } catch (e) { $("planAdjust").hidden = false; warn(e.message); }
  };

  function update(s) {
    if (!preference.disabled) {
      preference.value = s.theme || "system";
      applyTheme();
    }
    $("selectionHint").textContent = s.shortcut ? "选中文字后按 Ctrl + Alt + 空格，可翻译、解释或总结。" :
      "在对话中选中文字即可翻译、解释或总结。";
    const q = s.inferenceQueue;
    $("queueState").textContent = q?.waiting ? "推理等待 " + q.waiting + " 项 · 后台 " + q.background + " 项" : "";
    plan(s.workPlan);
  }
  return {format, stream, unwatch, preview, timing, update};
};
