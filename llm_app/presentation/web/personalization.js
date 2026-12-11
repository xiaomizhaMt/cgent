"use strict";
window.cgentPreferences = function ({
  $,
  make,
  run,
  call,
  clicks,
  warn,
  showOriginal,
}) {
  let catalog = {},
    sig = "",
    ns = "",
    refs = "",
    saving = null;
  function setCatalog(c) {
    const next = JSON.stringify(c);
    if (next === sig) return;
    sig = next;
    catalog = c;
    const sel = $("presetList"),
      previous = sel.value;
    sel.replaceChildren(...Object.keys(c).map((k) => new Option(k, k)));
    if (Object.hasOwn(c, previous)) sel.value = previous;
    $("usePreset").disabled = $("removePreset").disabled =
      !Object.keys(c).length;
  }
  clicks("storePreset", async () => {
    const label = $("presetName").value.trim();
    if (!label) throw Error("请先给预设起一个名字。");
    if (Object.hasOwn(catalog, label) && !confirm("用当前文本更新同名预设？"))
      return;
    if (saving) return;
    saving = (async () => {
      const c = await run("prompt_library", {
        op: "save",
        label,
        text: $("systemPrompt").value,
      });
      setCatalog(c);
      $("presetList").value = label;
      $("presetNote").textContent = "已保存预设。";
    })();
    try {
      await saving;
    } finally {
      saving = null;
    }
  });
  clicks("usePreset", async () => {
    if (saving) await saving;
    const label = $("presetList").value,
      text = catalog[label];
    if (!text) throw Error("请先选中一个预设。");
    const result = await run("system_preset", { text });
    $("systemPrompt").value = text;
    $("systemPromptState").textContent = result;
    $("presetNote").textContent = "正在使用「" + label + "」。";
  });
  clicks("removePreset", async () => {
    if (saving) await saving;
    const label = $("presetList").value;
    if (
      label &&
      confirm("删除预设「" + label + "」？当前正在使用的提示词不变。")
    ) {
      await run("prompt_library", { op: "delete", label });
      $("presetNote").textContent = "已删除预设。";
    }
  });
  for (const [id, key] of [
    ["memoryStrategy", "strategy"],
    ["longEnabled", "longEnabled"],
    ["autoNotes", "autoNotes"],
  ]) {
    $(id).onchange = async () => {
      try {
        await run("memory_options", {
          [key]: key === "strategy" ? $(id).value : $(id).checked,
        });
      } catch (e) {
        warn(e.message);
      }
    };
  }
  clicks("openMemory", () => $("memoryDialog").showModal());
  clicks("closeMemory", () => $("memoryDialog").close());
  $("memoryDialog").addEventListener("close", () => $("openMemory").focus());
  clicks("adjustMemory", async () => {
    const text = $("memoryInstruction").value.trim();
    if (!text) return $("memoryInstruction").focus();
    $("memoryEditStatus").textContent = "本地模型正在拟定改动…";
    try {
      const result = await run("memory_adjust", { text });
      $("memoryEditStatus").textContent = result?.plan ? "请核对本次调整。" : result;
    } catch (error) {
      $("memoryEditStatus").textContent = error.message;
    }
  });
  function btn(label, fn) {
    const b = make("button", label);
    b.onclick = async () => {
      try {
        await fn();
      } catch (e) {
        warn(e.message);
      }
    };
    return b;
  }
  async function original(id) {
    const row = await call("archive_entry", { id });
    if ($("memoryDialog").open) $("memoryDialog").close();
    showOriginal(row);
  }
  function update(s) {
    if (!saving) setCatalog(s.promptPresets || {});
    const m = s.memory;
    if (!m) return;
    $("memoryStrategy").value = m.strategy || "adaptive";
    $("longEnabled").checked = !!m.longEnabled;
    $("autoNotes").checked = !!m.autoNotes;
    if (m.usage?.method && m.strategy === "adaptive")
      $("memoryStatus").textContent +=
        " · 历史占用 " +
        m.usage.used +
        " / " +
        m.usage.limit +
        " token（" +
        m.usage.method +
        "）";
    const sign = JSON.stringify(m.notes || []);
    if (ns !== sign) {
      ns = sign;
      const el = $("longNotes");
      el.replaceChildren();
      if (!m.notes?.length) el.append(make("p", "还没有长期记忆。", "note"));
      for (const n of m.notes || []) {
        const r = make("div", undefined, "memory-item");
        r.append(make("span", "#" + n.id + " · " + n.title + "　" + n.body));
        if (n.source_id) r.append(btn("原文", () => original(n.source_id)));
        r.append(
          btn("调整", () => {
            $("memoryInstruction").value = "调整 #" + n.id + "（" + n.title + "）：";
            $("memoryInstruction").focus();
          }),
          btn("忘记", async () => {
            if (confirm("忘记「" + n.title + "」这条长期记忆？"))
              await run("memory_note", { op: "forget", title: "#" + n.id });
          }),
        );
        el.append(r);
      }
    }
    const key = JSON.stringify(m.references || []);
    if (refs !== key) {
      refs = key;
      const el = $("recallLinks");
      el.replaceChildren();
      if (m.references?.length) el.append(make("span", "本轮回查", "note"));
      for (const r of m.references || [])
        el.append(btn("原文 #" + r.id, () => original(r.id)));
    }
  }
  return { update, original };
};
