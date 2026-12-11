"use strict";
// 展示记录只消费已有事件，任何展开、收起或预览操作都不会重新执行工具。
window.cgentActivity = function ({ make, iconNode, timeline }) {
  const flags = {
    running: "运行中",
    done: "完成",
    cancelled: "已取消",
    failed: "失败",
  };
  const clock = (s) =>
    s < 60
      ? (s < 10 ? s.toFixed(1) : Math.round(s)) + " 秒"
      : Math.floor(s / 60) + " 分 " + Math.floor(s % 60) + " 秒";
  function disclosure(label, glyph = "terminal") {
    const s = make("summary", undefined, "fold-toggle");
    s.append(
      iconNode(glyph === "schedule" ? "schedules" : glyph, "fold-icon"),
      make("span", label, "fold-label"),
      iconNode("caret", "fold-caret"),
    );
    return s;
  }
  function row(key, cls, label, glyph, body, open = false) {
    const d = make("details", undefined, cls);
    d.dataset.part = key;
    d.open = open;
    const inner = make("div", undefined, "fold-body");
    inner.append(...body);
    d.append(disclosure(label, glyph), inner);
    return d;
  }
  function describe(s, r) {
    const running = s.status === "running",
      label = s.label;
    let glyph = "terminal",
      action;
    if (label === "查看图片") {
      glyph = "image";
      action =
        (running ? "正在查看 " : "已查看 ") + (r.imageCount || 1) + " 张图像";
    } else if (label === "运行本地模型" || label === "运行本地图像模型") {
      action = running ? "正在运行模型命令" : "运行了模型命令";
    } else if (label === "查询本机收件记录") {
      glyph = "messages";
      action = running ? "正在查询收件记录" : "查询了收件记录";
    } else if (label.includes("文件")) {
      glyph = "file";
      action = running ? "正在" + label : "已" + label;
    } else if (label.includes("定时") || label.includes("跟进")) {
      glyph = "schedules";
      action = running ? "正在" + label : "已" + label;
    } else if (label.includes("联网") || label.includes("网页")) {
      glyph = "desktop";
      action = running ? "正在" + label : "已" + label;
    } else {
      action = (running ? "正在" : "已") + label;
    }
    if (s.status === "failed" || s.status === "cancelled")
      action = label + " · " + flags[s.status];
    return { glyph, action };
  }
  function pieces(parent, r, text, live, kind) {
    const steps = r.steps || [];
    for (const s of steps) {
      if (
        s.label === "规划定时任务" &&
        steps.some((other) => other.label.includes("安排定时任务"))
      )
        continue;
      const { glyph, action } = describe(s, r),
        body = [];
      if (s.label === "查看图片" && r.images?.length) {
        const strip = make("div", undefined, "fold-gallery");
        for (const p of r.images) {
          if (!/^data:image\/jpeg;base64,/.test(p.preview)) continue;
          const img = make("img");
          img.src = p.preview;
          img.alt = p.name || "本轮附图";
          img.title = img.alt;
          strip.append(img);
        }
        body.push(strip);
      } else if (s.label === "查看图片")
        body.push(make("p", "图片预览仅在本次打开期间保留。", "fold-note"));
      const block = make("div", undefined, "run-step");
      if (s.detail) block.append(make("code", s.detail));
      block.append(
        make(
          "small",
          [flags[s.status], s.seconds != null ? clock(s.seconds) : ""]
            .filter(Boolean)
            .join(" · "),
        ),
      );
      if (s.label !== "查看图片" || !r.images?.length || s.status === "failed")
        body.push(block);
      parent.append(row("step-" + s.key, "run-steps", action, glyph, body));
    }
    if (r.thought) {
      const thinking = live && !r.thoughtDone;
      parent.append(
        row(
          "thought",
          "run-thought",
          thinking ? "正在思考" : "已完成思考",
          "thought",
          [make("pre", r.thought)],
          thinking,
        ),
      );
    }
    if (text) {
      const message = make("div", text, "utterance");
      message.dataset.part = "text";
      parent.append(message);
    }
    if (kind === "answer" || r.model || r.tokens != null || r.rate != null) {
      const model = (r.model || "")
        .replace(/\.gguf$/i, "")
        .replace(/-\d{5}-of-\d{5}$/, "");
      const meta = make(
        "div",
        [
          model,
          r.rate != null
            ? r.rate + " tok/s"
            : model
              ? live
                ? (r.decodeStarted ? "统计速度中" : "等待首个 token")
                : "速度未提供"
              : "",
          r.tokens != null ? r.tokens + " tokens" : "",
          (live ? "已用 " : "用时 ") + clock(r.seconds || 0),
        ]
          .filter(Boolean)
          .join(" · "),
        "run-meta",
      );
      meta.title = r.model || "";
      meta.dataset.part = "meta";
      parent.append(meta);
    }
    if (!parent.children.length && live) {
      const pending = make("div", r.label + "…", "fold-note");
      pending.dataset.part = "pending";
      parent.append(pending);
    }
  }
  function legacyTool(parent, text) {
    const [head] = text.split("\n");
    const title =
      (head || "工具执行记录").slice(0, 44) + (head.length > 44 ? "…" : "");
    parent.append(
      row("legacy", "run-steps", title, "terminal", [make("pre", text)]),
    );
  }
  let last = "";
  function liveView(r) {
    const root = timeline(),
      old = document.getElementById("liveTurn");
    if (!r) {
      old?.remove();
      last = "";
      return;
    }
    if (old?.dataset.runId === r.id && Number(old.dataset.version) > r.version)
      return;
    const sig = r.id + ":" + r.version + ":" + Math.floor(r.seconds || 0);
    if (old && sig === last) return;
    last = sig;
    const near = root.scrollHeight - root.scrollTop - root.clientHeight < 100;
    const fresh = make("div", undefined, "turn-content");
    pieces(fresh, r, r.text, true, "answer");
    if (old && old.dataset.runId === r.id) {
      const target = old.firstElementChild;
      const previous = new Map(
        [...target.children].map((c) => [c.dataset.part, c]),
      );
      const desired = new Set([...fresh.children].map((c) => c.dataset.part));
      for (const [key, c] of previous) if (!desired.has(key)) c.remove();
      for (const [i, node] of [...fresh.children].entries()) {
        const prev = previous.get(node.dataset.part);
        if (!prev) {
          target.insertBefore(node, target.children[i] || null);
          continue;
        }
        if (node.tagName !== "DETAILS") {
          if (prev.textContent !== node.textContent)
            prev.textContent = node.textContent;
          continue;
        }
        const label = node.querySelector(".fold-label").textContent,
          prior = prev.querySelector(".fold-label");
        if (prior.textContent !== label) prior.textContent = label;
        const after = node.querySelector(".fold-body"),
          before = prev.querySelector(".fold-body");
        if (!before.isEqualNode(after)) before.replaceWith(after);
        if (
          node.dataset.part === "thought" &&
          r.thoughtDone &&
          old.dataset.thoughtDone !== "true"
        )
          prev.open = false;
      }
      old.dataset.thoughtDone = String(!!r.thoughtDone);
      old.dataset.version = r.version;
    } else {
      const art = make("article", undefined, "turn answer live-turn");
      art.id = "liveTurn";
      art.setAttribute("aria-label", "助手");
      Object.assign(art.dataset, {
        runId: r.id,
        version: r.version,
        thoughtDone: String(!!r.thoughtDone),
      });
      art.append(fresh);
      if (old) old.replaceWith(art);
      else root.append(art);
    }
    if (near) root.scrollTop = root.scrollHeight;
  }
  function decorate(details) {
    for (const d of details) {
      const original = d.querySelector(":scope > summary");
      if (!original || original.classList.contains("fold-toggle")) continue;
      const glyph =
        {
          syncInfo: "schedules",
          mailArchive: "messages",
          archiveDetail: "doc",
        }[d.id] || "thought";
      const heading = disclosure(original.textContent, glyph);
      if (original.id) heading.querySelector(".fold-label").id = original.id;
      original.replaceWith(heading);
      const content = make("div", undefined, "fold-body");
      while (heading.nextSibling) content.append(heading.nextSibling);
      d.append(content);
      d.classList.add("panel-fold");
    }
  }
  return { disclosure, pieces, liveView, legacyTool, decorate };
};
