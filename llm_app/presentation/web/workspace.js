"use strict";
// 只为本轮需要的选择或编辑展开工作区。所有标签、路径、网页文字都按文本呈现。
window.cgentWork = function ({
  $,
  make,
  iconNode,
  run,
  call,
  warn,
  panel,
  putPrompt,
  attachShot,
  onFile,
}) {
  const tray = $("workTray"),
    body = $("workBody"),
    heading = $("workTitle"),
    caption = $("workCaption");
  let opened = null,
    browser = null,
    current = null,
    draft = null,
    version = 0,
    savedFocus = null;
  const drafts = new Map();
  let singleResult = null;
  function expireFileActions() {
    singleResult = null;
    document
      .querySelectorAll("#timeline .file-actions")
      .forEach((el) => el.remove());
  }
  const doIt = (fn) => async (e) => {
    try {
      await fn(e);
    } catch (x) {
      warn(x.message || String(x));
    }
  };
  function button(label, fn, primary = false) {
    const b = make("button", label, primary ? "primary" : "");
    b.type = "button";
    b.onclick = doIt(fn);
    return b;
  }
  function line(name, desc, glyph, fn) {
    const b = button("", fn);
    b.className = "work-choice";
    b.append(iconNode(glyph, "work-glyph"));
    const v = make("span", undefined, "work-choice-text");
    v.append(make("strong", name));
    if (desc) v.append(make("small", desc));
    b.append(v, iconNode("caret", "fold-caret"));
    return b;
  }
  function actions(...items) {
    const bar = make("div", undefined, "work-actions");
    bar.append(...items);
    return bar;
  }
  function note(text) {
    return make("p", text, "work-note");
  }
  function show(kind, title, help = "") {
    panel("chat");
    $("toast").hidden = true;
    if (tray.hidden) savedFocus = document.activeElement;
    version++;
    current = kind;
    heading.textContent = title;
    caption.textContent = help;
    caption.hidden = !help;
    body.replaceChildren();
    tray.hidden = false;
    $("workMenu").setAttribute("aria-expanded", "true");
    heading.focus({ preventScroll: true });
    requestAnimationFrame(() => {
      const tl = $("timeline");
      tl.scrollTop = tl.scrollHeight;
    });
    return version;
  }
  function hide(focus = true) {
    version++;
    current = null;
    body.replaceChildren();
    tray.hidden = true;
    $("workMenu").setAttribute("aria-expanded", "false");
    if (focus)
      (savedFocus?.isConnected &&
      !tray.contains(savedFocus) &&
      savedFocus !== document.body
        ? savedFocus
        : $("prompt")
      ).focus();
  }
  function seed(text) {
    hide(false);
    putPrompt(text);
  }
  async function request(action = "choose", instruction = "") {
    const ver = show("pending", "正在查找窗口", "只列出本机可见的应用窗口。");
    try {
      const r = await run("work_targets", { action, instruction });
      if (ver === version) await handle(r);
    } catch (e) {
      if (ver === version) {
        body.append(
          note(e.message),
          button("重新查找", () => request(action, instruction)),
        );
      }
    }
  }
  async function targetAction(action) {
    await handle(await run("work_action", { action }));
  }
  function menu(state = {}) {
    if (current === "menu" && !tray.hidden) {
      hide();
      return;
    }
    show("menu", "在对话中使用工具");
    body.append(
      line("规划并完成任务", "关联聊天和文件，分步核对后起草", "schedules", () => seed("/计划 ")),
      line("让助手连续操作","选择 Windows 窗口或独立 Chrome，逐步执行并核对结果","terminal",()=>multiForm("window")),
      line("查找本机文件", "直接告诉助手文件名或位置", "file", () =>
        seed("帮我找 "),
      ),
      line(
        "读取打开的网页",
        "使用你已打开的 Chrome、Edge 等浏览器",
        "desktop",
        () => request("read"),
      ),
      line("操作应用窗口", "选择窗口后可截图、点击或填写", "rail", () =>
        request("choose"),
      ),
      line("打开网址", "在助手的独立浏览器中访问", "messages", () =>
        seed("打开网页 "),
      ),
    );
    if (opened)
      body.append(line("编辑已打开的文件", opened.name, "doc", () => editor()));
    if (state.workspaceTarget)
      body.append(
        line("继续操作窗口", state.workspaceTarget, "desktop", () =>
          targetAction("choose"),
        ),
      );
    if (browser)
      body.append(
        line("查看助手浏览器", browser.title, "desktop", async () =>
          web(await run("browser_tabs")),
        ),
      );
  }
  function file(v, edit = false) {
    expireFileActions();
    opened = v;
    onFile();
    if (edit) editor();
    else {
      hide(false);
      warn("已带入对话 · " + v.name);
      $("prompt").focus();
    }
  }
  function editor() {
    if (!opened) {
      seed("编辑 ");
      return;
    }
    const v = opened;
    const key = v.path || v.name;
    show("editor", v.name, key === v.name ? "编辑本轮文件" : key);
    draft = drafts.get(key);
    if (!draft || draft.original !== v.text) {
      draft = { original: v.text, text: v.text, paragraph: -1 };
      drafts.set(key, draft);
    }
    const entry = draft,
      area = make("textarea");
    area.rows = 7;
    area.className = "work-editor";
    area.setAttribute("aria-label", "文件正文");
    area.value = entry.text;
    if (v.word) {
      const sel = make("select");
      sel.setAttribute("aria-label", "选择 Word 正文段落");
      sel.add(new Option("选择要修改的正文段落", "-1"));
      v.paragraphs.forEach((t, i) =>
        sel.add(new Option(i + 1 + " · " + t, String(i))),
      );
      sel.value = String(entry.paragraph);
      area.readOnly = entry.paragraph < 0;
      if (entry.paragraph >= 0)
        call("paragraph", { index: entry.paragraph }).catch((e) =>
          warn(e.message),
        );
      sel.onchange = doIt(async () => {
        const selected = Number(sel.value);
        if (selected < 0) {
          entry.paragraph = -1;
          area.value = v.text;
          area.readOnly = true;
          return;
        }
        const text = await run("paragraph", { index: selected });
        entry.paragraph = selected;
        area.readOnly = false;
        entry.text = area.value = text;
      });
      body.append(sel);
    }
    area.oninput = () => {
      entry.text = area.value;
    };
    body.append(area);
    const instruction = make("input");
    instruction.placeholder = "例如：把这段文字改得简洁些";
    instruction.setAttribute("aria-label", "修改要求");
    const sendEdit = button("按要求改写", async () => {
      if (area.readOnly || !instruction.value.trim())
        throw Error("请先选择正文并填写修改要求。");
      entry.text = area.value = await run("edit_draft", {
        text: area.value,
        instruction: instruction.value,
      });
    });
    body.append(
      actions(instruction, sendEdit),
      actions(
        button(
          "预览并保存",
          () => {
            if (area.readOnly) throw Error("请先选择要修改的段落。");
            return run("write", { text: area.value });
          },
          true,
        ),
        button("另存副本", () =>
          run("pick_save", {
            text: area.value,
            edit: true,
            filename: v.name.replace(/(\.[^.]+)$/, "-副本$1"),
          }),
        ),
        button("回到对话", () => {
          hide(false);
          $("prompt").focus();
        }),
      ),
    );
  }
  function mountFile(id, col) {
    if (
      !singleResult ||
      singleResult.id !== id ||
      !col ||
      col.querySelector(".file-actions")
    )
      return;
    const hit = singleResult.item;
    if (!hit.readable) return;
    const bar = make("div", undefined, "toolsline file-actions");
    for (const [label, ed] of [
      ["带入对话", false],
      ["编辑正文", true],
    ])
      bar.append(
        button(label, async () =>
          handle(await run("work_file", { key: hit.key, edit: ed })),
        ),
      );
    col.append(bar);
  }
  function found(r, edit = false, id = 0) {
    expireFileActions();
    if (!r.items.length) {
      hide(false);
      return;
    }
    if (
      id &&
      r.total === 1 &&
      r.items.length === 1 &&
      !r.partial &&
      !r.unreadable
    ) {
      hide(false);
      singleResult = { id, item: r.items[0] };
      mountFile(
        id,
        document.querySelector(
          '#timeline [data-entry="' + id + '"] .turn-content',
        ),
      );
      return;
    }
    show(
      "files",
      r.items.length === 1
        ? "找到一份文件"
        : "选择要" + (edit ? "编辑" : "读取") + "的文件",
      (r.partial || r.unreadable ? "有位置未查完。" : "") +
        r.locations.join("、") +
        " · " +
        r.total +
        " 个匹配",
    );
    for (const [i, item] of r.items.entries()) {
      const b = line(item.name, item.path, "doc", async () =>
        handle(await run("work_file", { key: item.key, edit })),
      );
      b.disabled = !item.readable;
      b.setAttribute("aria-label", i + 1 + " " + item.name + " " + item.path);
      body.append(b);
    }
  }
  function folder(v) {
    show(
      "folder",
      v.folder === "." ? "目录内容" : v.folder,
      v.root + " · " + v.total + " 项",
    );
    const browse = async (rel, offset = 0) =>
      folder(await call("files", { rel, offset }));
    for (const item of v.entries) {
      const b = line(
        item.name,
        item.dir ? "文件夹" : "",
        "" + (item.dir ? "file" : "doc"),
        async () => {
          if (item.dir) await browse(item.path);
          else file(await run("open_file", { rel: item.path }));
        },
      );
      b.disabled = !item.dir && !item.editable;
      body.append(b);
    }
    const bar = actions();
    if (v.folder && v.folder !== ".")
      bar.append(
        button("上一级", () =>
          browse(v.folder.split(/[\\/]/).slice(0, -1).join("/")),
        ),
      );
    if (v.offset > 0)
      bar.append(
        button("上一页", () => browse(v.folder, Math.max(0, v.offset - 150))),
      );
    if (v.offset + 150 < v.total)
      bar.append(button("下一页", () => browse(v.folder, v.offset + 150)));
    if (!v.entries.length) body.append(note("这个目录是空的。"));
    body.append(bar);
  }
  function controls(w) {
    show("controls", "操作窗口中的控件", w.title);
    if (!w.items.length) {
      body.append(
        note("这个窗口没有公开可点击的按钮或可填写的输入框。"),
        button("改用截图", () => targetAction("shot")),
      );
      return;
    }
    for (const item of w.items) {
      const isEdit = item.kind === "edit";
      body.append(
        line(
          item.name,
          isEdit ? "输入框" : "按钮",
          isEdit ? "thought" : "terminal",
          async () => {
            if (!isEdit) {
              await run("act", { index: item.index, value: "" });
              return;
            }
            show("fill", "填写「" + item.name + "」", w.title);
            const input = make("input");
            input.setAttribute("aria-label", "要填写的内容");
            body.append(
              input,
              actions(
                button(
                  "预览填写",
                  () => run("act", { index: item.index, value: input.value }),
                  true,
                ),
                button("返回控件列表", () => targetAction("controls")),
              ),
            );
            input.focus();
          },
        ),
      );
    }
  }
  function multiForm(mode, restore = null) {
    show("multi","让助手完成多步任务","操作范围只包括指定窗口或标签页。发送、提交、覆盖以及无法判断的点击会先停下。");
    const target=make("select");target.setAttribute("aria-label","多步任务目标");
    for(const [v,n] of [["window","已经打开的窗口（包括 Chrome）"],["chrome","独立 Google Chrome"],["msedge","独立 Edge"],...(browser?[["current_browser","当前助手标签页"]]:[])])target.add(new Option(n,v));
    target.value=mode;
    const url=make("input");url.placeholder="https://…";url.setAttribute("aria-label","任务网址");
    const goal=make("textarea");goal.rows=2;goal.maxLength=1800;goal.placeholder="例如：在搜索框填入课程编号，点击查询，告诉我显示的结果";goal.setAttribute("aria-label","多步任务目标描述");
    const lbl=make("label"),check=make("input");check.type="checkbox";lbl.append(check,document.createTextNode(" 每一步都先确认"));
    if (restore) {
      goal.maxLength = 3000;
      goal.value = restore.goal;
      check.checked = true;
      check.disabled = true;
    }
    target.onchange=()=>{url.hidden=!["chrome","msedge"].includes(target.value);};target.onchange();
    const start=button("开始任务",async()=>{
      if(!goal.value.trim())throw Error("请先写明本轮目标。");
      if(!url.hidden&&!url.value.trim())throw Error("请填写要打开的网页地址。");
      const r=await run("computer_start",{mode:target.value,goal:goal.value.trim(),url:url.hidden?"":url.value.trim(),
                                        confirmEach:check.checked,restore:restore?.id});
      await handle(r);
    },true);
    body.append(target,url,goal,actions(lbl,start));goal.focus();
  }
  let lastComputerTask = null;
  let frameTimer = 0, previewId = "", streamVersion = 0;
  function stream(job) {
    const id = job?.status === "running" ? job.id : "";
    if (previewId === id) return;
    previewId = id;
    const version = ++streamVersion;
    clearTimeout(frameTimer);
    $("computerStream").hidden = !id;
    const frame = $("computerFrame");
    frame.hidden = true;
    frame.removeAttribute("src");
    if (!id) return;
    $("frameStatus").textContent = "正在读取目标画面…";
    let previous = "";
    async function refresh() {
      if (!document.hidden && $("chat").classList.contains("selected")) {
        const result = await call("computer_frame", {id, previous}).catch(() => null);
        if (version !== streamVersion) return;
        if (!result || result.version !== previous) {
          previous = result?.version || "";
          const url = typeof result === "string" ? result : result?.image;
          frame.hidden = !url;
          if (url) frame.src = url;
          $("frameStatus").textContent = url ? "实时预览" : "暂时无法预览目标画面";
        }
      }
      if (version === streamVersion) frameTimer = setTimeout(refresh, 1200);
    }
    refresh();
  }
  function computer(job) {
    if (job === lastComputerTask) return;
    lastComputerTask = job;
    stream(job);
    const box=$("computerProgress");box.hidden=!job;if(!job)return;
    $("computerStage").textContent=job.stage||({done:"任务完成",failed:"任务未完成",cancelled:"任务已停止"}[job.status]||job.status);
    $("computerTarget").textContent=job.target;$("computerGoal").textContent=job.goal;
    $("computerResult").textContent=job.result||"";const list=$("computerSteps");list.replaceChildren();
    for(const s of job.steps)list.append(make("li",s.action+" · "+s.result));
    $("computerHistory").hidden=!job.steps.length;
    const extra=$("computerPending"),bar=$("computerActions");extra.replaceChildren();bar.replaceChildren();
    const p=job.pending;
    const control=(label,op,primary=false)=>button(label,()=>run("computer_command",{op,id:job.id,token:p?.token}),primary);
    if(p){extra.append(make("strong",({fill:"填写",select:"选择",click:"点击",visual_click:"按图点击"}[p.action]||p.action)+" · "+p.target),
      note([p.value,p.destination,p.image?"位置 "+Math.round(p.x*100)+"% / "+Math.round(p.y*100)+"%":""].filter(Boolean).join(" · ")));
      if(p.image){const holder=make("div",undefined,"computer-photo"),im=make("img");im.src=p.image;im.alt="本次待确认的目标画面";holder.append(im);
        const marker=document.createElementNS("http://www.w3.org/2000/svg","svg");marker.setAttribute("viewBox","0 0 1000 1000");marker.setAttribute("preserveAspectRatio","none");
        const dot=document.createElementNS(marker.namespaceURI,"circle");dot.setAttribute("cx",p.x*1000);dot.setAttribute("cy",p.y*1000);dot.setAttribute("r","15");marker.append(dot);holder.append(marker);extra.append(holder);}
      bar.append(control("确认这一步","approve",true));}
    if(job.status==="running")bar.append(control("暂停","pause"));
    if (job.status === "interrupted")
      bar.append(button("重新选择目标并继续", () => multiForm(job.mode, job), true));
    if(job.status==="paused"){
      const change=make("input");
      change.placeholder="补充要求（可选）";
      change.setAttribute("aria-label","调整电脑任务");
      change.maxLength=900;
      bar.append(change,button("重新观察并继续",()=>run("computer_command",
        {op:"resume",id:job.id,change:change.value.trim()})));
    }
    if(["running","paused","confirm"].includes(job.status))bar.append(control("停止任务","stop"));
    else bar.append(control("收起结果","dismiss"));
  }
  function windowView(w) {
    show("window", w.title, w.app);
    body.append(line("在此窗口完成多步任务","描述最终目标，助手会逐步核对","terminal",()=>multiForm("window")));
    if (w.web)
      body.append(
        line("读取当前网页", "将当前标签页的正文带入对话", "doc", () =>
          targetAction("read"),
        ),
        line("总结当前网页", "读取后直接生成摘要", "thought", () =>
          targetAction("summarize"),
        ),
      );
    body.append(
      line("查看窗口截图", "向助手提问，或在图上选点操作", "image", () =>
        targetAction("shot"),
      ),
      line("点击或填写控件", "查看此窗口公开的按钮和输入框", "terminal", () =>
        targetAction("controls"),
      ),
      button("更换目标窗口", () => request("choose")),
    );
  }
  function screenshot(w) {
    show("shot", "窗口截图", w.title);
    let point = null;
    const img = make("img");
    img.src = w.preview;
    img.alt = "所选窗口截图";
    img.className = "work-shot";
    const pt = note("可以将截图带入对话。需要操作时，在图上点选位置。");
    const mode = make("select");
    mode.setAttribute("aria-label", "截图操作");
    for (const [n, k] of [
      ["单击", "click"],
      ["向上滚动", "up"],
      ["向下滚动", "down"],
    ])
      mode.add(new Option(n, k));
    const btn = button("预览操作", () =>
      run("pointer", { token: w.token, ...point, action: mode.value }),
    );
    btn.disabled = true;
    const set = (x, y) => {
      point = { x, y };
      pt.textContent =
        "已选位置 " +
        Math.floor(x * w.width) +
        " × " +
        Math.floor(y * w.height);
      btn.disabled = false;
    };
    img.onclick = (e) => {
      const r = img.getBoundingClientRect();
      set(
        Math.min(0.9999, Math.max(0, (e.clientX - r.left) / r.width)),
        Math.min(0.9999, Math.max(0, (e.clientY - r.top) / r.height)),
      );
    };
    const x = make("input"),
      y = make("input");
    for (const [el, label, max] of [
      [x, "横坐标", w.width],
      [y, "纵坐标", w.height],
    ]) {
      el.type = "number";
      el.min = 0;
      el.max = max - 1;
      el.placeholder = label;
      el.setAttribute("aria-label", label);
    }
    x.oninput = y.oninput = () => {
      if (
        x.value !== "" &&
        y.value !== "" &&
        x.validity.valid &&
        y.validity.valid
      )
        set(Number(x.value) / w.width, Number(y.value) / w.height);
      else {
        point = null;
        btn.disabled = true;
      }
    };
    const extra = make("details");
    extra.append(make("summary", "用坐标定位"), actions(x, y));
    body.append(
      img,
      pt,
      actions(
        button(
          "用这张图提问",
          async () => {
            await attachShot(w.preview);
            hide(false);
            $("prompt").focus();
          },
          true,
        ),
        mode,
        btn,
      ),
      extra,
    );
  }
  function web(p) {
    browser = p;
    show("browser", p.title || "助手浏览器", "本次独立浏览器会话");
    body.append(line("让助手操作这个页面","自动完成多个步骤，提交前核对","terminal",()=>multiForm("current_browser")));
    if (!p.tabs.length) {
      body.append(
        note("还没有打开页面。"),
        button("输入网址", () => seed("打开网页 ")),
      );
      return;
    }
    body.append(
      actions(
        button(
          "把正文带入对话",
          async () => {
            await run("page_source");
            hide(false);
            $("prompt").focus();
          },
          true,
        ),
        button("查找页面控件", () => {
          show("webControls", "选择网页控件", p.title);
          if (!p.controls.length) body.append(note("这页没有可用的网页控件。"));
          p.controls.forEach((label, i) => {
            const edit = /^(textbox|searchbox) ·/.test(label);
            body.append(
              line(
                label.replace(/^\w+ · /, ""),
                edit ? "输入框" : "链接或按钮",
                edit ? "thought" : "terminal",
                async () => {
                  if (!edit) {
                    await run("browser_act", { index: i, value: "" });
                    return;
                  }
                  show("webFill", "填写网页输入框", label);
                  const field = make("input");
                  field.setAttribute("aria-label", "网页填写内容");
                  body.append(
                    field,
                    button(
                      "预览填写",
                      () =>
                        run("browser_act", { index: i, value: field.value }),
                      true,
                    ),
                  );
                  field.focus();
                },
              ),
            );
          });
        }),
        button("刷新正文", async () => web(await run("browser_tabs"))),
      ),
    );
    if (p.tabs.length > 1)
      for (const [i, title] of p.tabs.entries())
        if (i !== p.active)
          body.append(
            line(title, "切换到标签页", "desktop", async () =>
              web(await run("browser_switch", { index: i })),
            ),
          );
    if (p.text)
      body.append(
        note(p.text.slice(0, 320) + (p.text.length > 320 ? "…" : "")),
      );
  }
  async function reviewAttachment(request) {
    const { delivery, who, query, channel, instruction } = request;
    const preview = (person, file) => run("delivery_preview", { batch: delivery.batch, person, file });
    if (delivery.people.length === 1 && delivery.files.length === 1 && !delivery.partial) {
      await preview(0, 0);
      hide(false);
      return;
    }
    const ver = show("delivery", "核对附件", instruction);
    const edit = button("修改请求", () => seed(instruction));
    if (!delivery.people.length) {
      body.append(note("未找到收件人，请写明 QQ 号或已绑定的微信会话名。"), actions(edit));
      return;
    }
    const pickFile = button("选择本地文件", async () => {
      const picked = await run("pick_delivery", { who, query, channel });
      if (picked && ver === version) await reviewAttachment({ ...request, delivery: picked });
    });
    if (!delivery.files.length) {
      body.append(note("未找到匹配的附件。"), actions(pickFile, edit));
      return;
    }
    function choice(label, items) {
      const wrap = make("label", label, "delivery-choice");
      const select = make("select");
      items.forEach((text, i) => select.add(new Option(text, String(i))));
      select.selectedIndex = items.length === 1 ? 0 : -1;
      wrap.append(select);
      body.append(wrap);
      return select;
    }
    const people = choice("发件账号与收件人", delivery.people.map(p =>
      p.channel + " " + p.account + " → " + (p.name ? p.name + "（" + p.target + "）" : p.target)
    ));
    const files = choice("附件路径与版本", delivery.files.map(f => f.path + " · " + f.modified + " · " + f.size + " 字节"));
    if (delivery.partial) body.append(note("部分位置尚未搜完，也可以直接选择文件。"));
    const confirm = button("查看发送预览", async () => {
      await preview(people.selectedIndex, files.selectedIndex);
      if (ver === version) hide(false);
    }, true);
    const update = () => { confirm.disabled = people.selectedIndex < 0 || files.selectedIndex < 0; };
    people.onchange = files.onchange = update;
    update();
    body.append(actions(confirm, pickFile, edit));
  }
  async function handle(result) {
    if (!result) return;
    if (result.delivery) return reviewAttachment(result);
    if (result.plan) {
      hide(false);
      return;
    }
    if (result.openedFile) file(result.openedFile, !!result.editFile);
    else if (result.fileLookup)
      found(result.fileLookup, !!result.editFile, result.lookupEntry);
    if (result.webContext) {
      browser = result.webContext;
      hide(false);
    }
    if (result.page) web(result.page);
    const w = result.work;
    if (!w) {
      if (result.message && !result.fileLookup && !result.openedFile)
        hide(false);
      return;
    }
    if (w.kind === "prompt") {
      seed(w.value);
      return;
    }
    if (w.kind === "editCurrent") {
      editor();
      return;
    }
    if (w.kind === "folder") {
      folder(w);
      return;
    }
    if (w.kind === "window") {
      windowView(w);
      return;
    }
    if (w.kind === "controls") {
      controls(w);
      return;
    }
    if (w.kind === "shot") {
      screenshot(w);
      return;
    }
    if (w.kind === "browser") {
      web(w.page);
      return;
    }
    if (w.kind === "targets") {
      show(
        "targets",
        w.title,
        w.items.length
          ? "选中后只对这个窗口执行本次操作。"
          : "当前没有匹配的可见窗口。",
      );
      for (const item of w.items)
        body.append(
          line(item.name, item.app, "desktop", async () =>
            handle(await run("work_choose", { key: item.key })),
          ),
        );
      body.append(button("重新检测", () => request(w.action, w.instruction)));
    }
  }
  $("closeWork").onclick = () => hide();
  tray.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      e.preventDefault();
      hide();
    }
  });
  function original(r) {
    show("original", "对话原文 #" + r.id, r.time);
    body.append(make("pre", r.text, "work-original"));
  }
  return {
    computer,
    handle,
    menu,
    hide,
    file,
    editor,
    found,
    mountFile,
    web,
    request,
    seed,
    original,
    hasFile: () => !!opened,
    reset: () => {
      opened = browser = null;
      drafts.clear();
      singleResult = null;
      hide(false);
    },
  };
};
