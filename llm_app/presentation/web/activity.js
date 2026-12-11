"use strict";
// 展示记录只消费已有事件，任何展开、收起或预览操作都不会重新执行工具。
window.cgentActivity = function ({ make, iconNode, timeline, openSource }) {
  const originals = new Map(), viewer = document.getElementById("imageViewer"),
    large = document.getElementById("largeImage"), scale = document.getElementById("imageScale");
  let objectUrl = "";
  function rememberImage(picture, file) {
    if (picture.key) originals.set(picture.key, file);
    if (originals.size > 400) originals.delete(originals.keys().next().value);
    return picture;
  }
  function imageButton(picture) {
    const button = make("button", undefined, "image-thumb"), img = make("img");
    button.type = "button";
    img.src = picture.preview;
    img.alt = picture.name || "本轮附图";
    button.setAttribute("aria-label", "放大查看 " + img.alt);
    button.title = "放大查看";
    button.append(img);
    button.onclick = () => {
      const file = originals.get(picture.key);
      objectUrl = file instanceof Blob ? URL.createObjectURL(file) : "";
      large.src = objectUrl || file || picture.preview;
      large.alt = img.alt;
      document.getElementById("imageTitle").textContent = img.alt + (file ? "" : " · 缩略图");
      viewer.classList.remove("actual-size");
      scale.textContent = "实际大小";
      viewer.showModal();
    };
    return button;
  }
  scale.onclick = () => {
    scale.textContent = viewer.classList.toggle("actual-size") ? "适应窗口" : "实际大小";
  };
  document.getElementById("imageClose").onclick = () => viewer.close();
  viewer.onclick = event => { if (event.target === viewer) viewer.close(); };
  viewer.addEventListener("close", () => {
    large.removeAttribute("src");
    if (objectUrl) URL.revokeObjectURL(objectUrl);
    objectUrl = "";
  });
  const flags = {
    running: "运行中",
    done: "完成",
    cancelled: "已取消",
    failed: "失败",
    empty: "没有结果",
    partial: "部分结果",
    retry: "已拆分重试",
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
    } else if (label === "整理收件") {
      glyph = "messages";
      const count = (s.records || []).filter(v => v.status === "done").reduce((n,v) => n + v.sources.length, 0);
      action = (running ? "正在整理收件" : "已整理收件") + (count && !s.omitted ? " · " + count + " 条" : "");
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
    if (["failed","cancelled","empty","partial"].includes(s.status))
      action = label + " · " + flags[s.status];
    return { glyph, action };
  }
  function recordView(entry, glyph = "messages") {
    const output = make("div", undefined, "execution-output");
    output.append(make("pre", entry.output));
    if (entry.sources?.length && openSource) {
      const sources = make("div", undefined, "execution-sources");
      for (const id of entry.sources) {
        const jump = make("button", "原文 #" + id, "source-link");
        jump.onclick = () => openSource(id);
        sources.append(jump);
      }
      output.append(sources);
    }
    output.append(make("small", flags[entry.status] || ""));
    return row("record-" + entry.id, "execution-record", entry.title, glyph, [output]);
  }
  function pieces(parent, r, text, live, kind) {
    const steps = r.steps || [];
    for (const s of steps) {
      if (s.key === "action" && steps.length > 1) continue;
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
          strip.append(imageButton(p));
        }
        body.push(strip);
      } else if (s.label === "查看图片")
        body.push(make("p", "图片预览仅在本次打开期间保留。", "fold-note"));
      const block = make("div", undefined, "run-step");
      if (s.detail) block.append(make("code", s.detail));
      if (s.omitted) block.append(make("small", "另有 " + s.omitted + " 项较早记录"));
      for (const entry of s.records || []) block.append(recordView(entry, glyph));
      if (!s.records?.length && !s.detail && s.label !== "查看图片") {
        block.append(make("small", s.status === "running" ? "等待工具返回结果…" : "这条记录仅保存了执行状态和耗时。"));
      }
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
      meta.title = [r.model, r.rate != null ? (r.rateSource === "backend" ? "模型后端报告的解码速度" : "从首个 token 估算的解码速度") : "",
        "用时包含等待、读取资料和生成"].filter(Boolean).join(" · ");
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
        const records = new Map([...before.querySelectorAll(".execution-record")].map(d => [d.dataset.part, d]));
        for (const d of after.querySelectorAll(".execution-record")) {
          const prior = records.get(d.dataset.part);
          if (prior) d.open = prior.open;
        }
        if (!before.isEqualNode(after)) {
          const focusKey = document.activeElement?.closest(".execution-record")?.dataset.part;
          before.replaceWith(after);
          if (focusKey) [...after.querySelectorAll(".execution-record")]
            .find(d => d.dataset.part === focusKey)?.firstElementChild.focus({ preventScroll: true });
        }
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
  return { disclosure, pieces, liveView, legacyTool, decorate, recordView, imageButton, rememberImage,
    forgetImage: key => originals.delete(key) };
};
