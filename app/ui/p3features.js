/* LocalCoder P3 — inline completion, Plan/Apply, Git checkpoints, test suggestions */
(function () {
  "use strict";
  const B = window.LCTBridge;
  if (!B) return;
  const $ = (id) => document.getElementById(id);
  const code = B.code;
  const ghost = $("autocompleteGhost"); // legacy fallback; CodeMirror uses its own ghost overlay.

  /* ── Inline AI autocomplete ─────────────────────────────── */
  let enabled = true;
  try { enabled = localStorage.getItem("lct-ai-complete") !== "0"; } catch (e) {}
  let debounceMs = 1200;
  let timer = null, controller = null, suggestion = "", suggestionAt = -1, seq = 0;

  function paintToggle() {
    const btn = $("sbAutocomplete");
    if (!btn) return;
    btn.classList.toggle("active", enabled);
    $("sbAutocompleteText").textContent = enabled ? "AI Complete" : "AI Complete off";
  }
  function clearSuggestion() {
    suggestion = ""; suggestionAt = -1;
    if (code && code.clearGhost) code.clearGhost();
    if (ghost) ghost.textContent = "";
  }
  function renderSuggestion(text, caret) {
    suggestion = text || ""; suggestionAt = caret;
    if (!suggestion) { clearSuggestion(); return; }
    if (code && code.showGhost) {
      code.showGhost(suggestion, caret);
      return;
    }
    if (!ghost) { clearSuggestion(); return; }
    const prefix = code.value.slice(0, caret);
    const mask = prefix.replace(/[^\n\t]/g, " ");
    ghost.textContent = "";
    ghost.appendChild(document.createTextNode(mask));
    const span = document.createElement("span");
    span.className = "ghost-text";
    span.textContent = suggestion;
    ghost.appendChild(span);
    B.syncScroll();
  }
  async function requestCompletion(force) {
    if (!enabled && !force) return;
    const t = B.activeTab();
    if (!t || t.previewOnly || code.selectionStart !== code.selectionEnd) return;
    const caret = code.selectionStart;
    const prefix = code.value.slice(0, caret);
    if (!prefix.trim() || (!force && prefix.length < 12)) return;
    const mySeq = ++seq;
    if (controller) controller.abort();
    controller = new AbortController();
    try {
      const r = await fetch("/api/autocomplete", {
        method: "POST",
        signal: controller.signal,
        headers: {"Content-Type":"application/json", "X-LocalCoder-Workspace": B.workspaceId()},
        body: JSON.stringify({
          path: t.path, language: t.lang, manual: !!force,
          prefix, suffix: code.value.slice(caret),
        }),
      });
      const d = await r.json();
      if (!r.ok) return;
      if (mySeq !== seq || code.selectionStart !== caret) return;
      const text = String(d.text || "");
      if (text) renderSuggestion(text, caret);
    } catch (e) {
      if (e && e.name !== "AbortError" && force) B.toast("자동완성 실패: " + e.message, true);
    }
  }
  function scheduleCompletion() {
    clearTimeout(timer); clearSuggestion();
    if (!enabled) return;
    timer = setTimeout(() => requestCompletion(false), debounceMs);
  }
  code.addEventListener("input", scheduleCompletion);
  code.addEventListener("click", clearSuggestion);
  code.addEventListener("keydown", (e) => {
    if (e.key === "Tab" && suggestion && code.selectionStart === suggestionAt) {
      e.preventDefault();
      const pos = code.selectionStart;
      code.setRangeText(suggestion, pos, pos, "end");
      clearSuggestion();
      code.dispatchEvent(new Event("input", {bubbles:true}));
      return;
    }
    if (e.key === "Escape" && suggestion) { e.preventDefault(); clearSuggestion(); return; }
    if (e.ctrlKey && e.code === "Space") {
      e.preventDefault(); clearSuggestion(); requestCompletion(true); return;
    }
    if (!e.ctrlKey && !e.metaKey && !e.altKey && e.key !== "Shift") clearSuggestion();
  }, true);
  $("sbAutocomplete").onclick = () => {
    enabled = !enabled; clearSuggestion();
    try { localStorage.setItem("lct-ai-complete", enabled ? "1" : "0"); } catch (e) {}
    paintToggle(); B.toast(enabled ? "AI 자동완성 켬 · Tab 적용" : "AI 자동완성 끔");
  };
  paintToggle();
  window.addEventListener("lct:product-settings", (ev) => {
    const detail = ev.detail || {}, cfg = (detail.settings || {}).autocomplete || {};
    const force = !!detail.force;
    let hasLocal = false;
    try { hasLocal = localStorage.getItem("lct-ai-complete") !== null; } catch (e) {}
    if (force || !hasLocal) {
      enabled = cfg.enabled !== false;
      try { localStorage.setItem("lct-ai-complete", enabled ? "1" : "0"); } catch (e) {}
    }
    debounceMs = Math.max(250, Math.min(5000, Number(cfg.debounce_ms || 1200)));
    paintToggle();
  });

  /* ── Plan → Apply ───────────────────────────────────────── */
  let lastPlan = null;
  $("planBtn").onclick = () => B.runAgentMode("plan");
  $("applyPlanBtn").onclick = () => {
    if (!lastPlan) return;
    $("applyPlanBtn").hidden = true;
    if (Array.isArray(lastPlan.refs)) {
      B.state.refs = lastPlan.refs.map((r) => Object.assign({}, r));
      B.renderRefs();
    }
    B.runAgentMode("apply", lastPlan.prompt, lastPlan.answer);
  };
  window.addEventListener("lct:plan-ready", (ev) => {
    lastPlan = ev.detail || null;
    if (lastPlan) {
      $("applyPlanBtn").hidden = false;
      B.toast("계획 완료 · '계획 적용'으로 실제 변경을 시작할 수 있습니다");
    }
  });

  /* ── Test suggestions ───────────────────────────────────── */
  function renderTests(items) {
    const box = $("testSuggestions");
    box.innerHTML = "";
    if (!items || !items.length) { box.hidden = true; return; }
    box.hidden = false;
    const head = document.createElement("div"); head.className = "ts-head"; head.textContent = "추천 검증"; box.appendChild(head);
    for (const item of items) {
      const row = document.createElement("div"); row.className = "ts-row";
      const c = document.createElement("code"); c.textContent = item.command; c.title = item.reason || ""; row.appendChild(c);
      const btn = document.createElement("button"); btn.className = "mini-btn"; btn.textContent = "복사";
      btn.onclick = async () => { try { await navigator.clipboard.writeText(item.command); B.toast("검증 명령 복사됨"); } catch (e) {} };
      row.appendChild(btn); box.appendChild(row);
    }
  }
  window.addEventListener("lct:test-suggestions", (ev) => renderTests((ev.detail || {}).items || []));

  /* ── Git checkpoints ────────────────────────────────────── */
  const overlay = $("checkpointOverlay"), list = $("checkpointList");
  function closeCheckpoint() { overlay.classList.remove("on"); }
  async function refreshCheckpoints() {
    list.innerHTML = '<div class="checkpoint-sub">읽는 중…</div>';
    try {
      const d = await B.api("/api/git/checkpoints");
      list.innerHTML = "";
      if (!d.git) { list.innerHTML = '<div class="checkpoint-sub">Git 저장소 최상위 폴더에서 사용할 수 있습니다.</div>'; return; }
      if (!d.items.length) list.innerHTML = '<div class="checkpoint-sub">저장된 체크포인트가 없습니다.</div>';
      for (const item of d.items) {
        const row = document.createElement("div"); row.className = "checkpoint-row";
        const meta = document.createElement("div"); meta.className = "checkpoint-meta";
        const title = document.createElement("div"); title.className = "checkpoint-title"; title.textContent = item.label || item.id; meta.appendChild(title);
        const sub = document.createElement("div"); sub.className = "checkpoint-sub"; sub.textContent = item.created + " · " + item.commit.slice(0, 9); meta.appendChild(sub); row.appendChild(meta);
        const actions = document.createElement("div"); actions.className = "checkpoint-buttons";
        const rb = document.createElement("button"); rb.className = "mini-btn"; rb.textContent = "롤백";
        rb.onclick = async () => {
          if (!confirm("현재 작업트리를 이 체크포인트로 되돌릴까요? Git index/staging은 변경하지 않습니다.")) return;
          try { await B.jpost("/api/git/checkpoints", {action:"rollback", id:item.id}); B.toast("체크포인트로 복원했습니다"); await B.refreshTree(); await B.reconcileOpenFiles(); closeCheckpoint(); }
          catch (e) { B.toast("롤백 실패: " + e.message, true); }
        };
        const del = document.createElement("button"); del.className = "mini-btn"; del.textContent = "삭제";
        del.onclick = async () => { try { await B.jpost("/api/git/checkpoints", {action:"delete", id:item.id}); refreshCheckpoints(); } catch (e) { B.toast(e.message, true); } };
        actions.append(rb, del); row.appendChild(actions); list.appendChild(row);
      }
    } catch (e) { list.innerHTML = '<div class="checkpoint-sub">' + e.message + '</div>'; }
  }
  $("sbCheckpoint").onclick = () => { overlay.classList.add("on"); refreshCheckpoints(); };
  $("checkpointClose").onclick = closeCheckpoint;
  overlay.addEventListener("click", (e) => { if (e.target === overlay) closeCheckpoint(); });
  $("checkpointCreate").onclick = async () => {
    try { await B.jpost("/api/git/checkpoints", {action:"create", label:"manual"}); B.toast("Git 체크포인트 저장됨"); refreshCheckpoints(); }
    catch (e) { B.toast("체크포인트 실패: " + e.message, true); }
  };
  window.addEventListener("lct:checkpoint-created", () => B.toast("Agent 실행 전 Git 체크포인트 저장됨"));
})();
