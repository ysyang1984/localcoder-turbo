/* LocalCoder P3.2 — Repo code search + isolated Git Worktree Agent */
(function () {
  "use strict";
  const B = window.LCTBridge;
  if (!B) return;
  const $ = (id) => document.getElementById(id);

  /* ── RepoIndex code search ─────────────────────────────── */
  const overlay = $("repoSearchOverlay"), input = $("repoSearchInput"), list = $("repoSearchList"), meta = $("repoSearchMeta");
  let searchTimer = null, searchSeq = 0, selected = 0, items = [];

  function closeSearch() { overlay.classList.remove("on"); }
  function openSearch() {
    overlay.classList.add("on");
    setTimeout(() => { input.focus(); input.select(); }, 0);
  }
  function paintSelection() {
    [...list.querySelectorAll(".repo-hit")].forEach((n, i) => n.classList.toggle("sel", i === selected));
    const row = list.querySelectorAll(".repo-hit")[selected];
    if (row) row.scrollIntoView({block:"nearest"});
  }
  async function openHit(hit) {
    if (!hit || !hit.path) return;
    closeSearch();
    await B.openFileAt(hit.path, hit.line || 1);
  }
  function renderSearch(d) {
    items = Array.isArray(d.items) ? d.items : [];
    selected = 0;
    list.innerHTML = "";
    const embedNote = d.embedding_used
      ? ` · embedding (${d.embedding_model || "configured"})`
      : d.embedding_status === "fallback"
        ? " · embedding 오류 → semantic-lite"
        : d.embedding_status === "not-configured" && (d.search_mode || "") !== "lexical"
          ? " · embedding 미설정"
          : "";
    meta.textContent = `${d.search_mode || "lexical"} · ${Number(d.indexed_files || 0).toLocaleString()} files · ${Number(d.symbols || 0).toLocaleString()} symbols · ${Number(d.elapsed_ms || 0).toFixed(1)}ms` + embedNote + (d.truncated ? " · index truncated" : "");
    if (!items.length) {
      const empty = document.createElement("div"); empty.className = "checkpoint-sub"; empty.textContent = "검색 결과가 없습니다."; list.appendChild(empty); return;
    }
    items.forEach((hit, i) => {
      const row = document.createElement("div"); row.className = "repo-hit"; row.dataset.index = String(i);
      const kind = document.createElement("div"); kind.className = "repo-kind"; kind.textContent = hit.kind || "code";
      const main = document.createElement("div"); main.className = "repo-hit-main";
      const name = document.createElement("div"); name.className = "repo-hit-name"; name.textContent = hit.name || hit.path;
      const path = document.createElement("div"); path.className = "repo-hit-path"; path.textContent = hit.path || "";
      main.append(name, path);
      if (hit.excerpt && hit.excerpt !== hit.path) {
        const ex = document.createElement("div"); ex.className = "repo-hit-excerpt"; ex.textContent = hit.excerpt; main.appendChild(ex);
      }
      const line = document.createElement("div"); line.className = "repo-hit-line"; line.textContent = hit.line ? `:${hit.line}` : "";
      row.append(kind, main, line);
      row.onclick = () => openHit(hit);
      row.onmouseenter = () => { selected = i; paintSelection(); };
      list.appendChild(row);
    });
    paintSelection();
  }
  async function doSearch() {
    const q = input.value.trim();
    const my = ++searchSeq;
    if (!q) { list.innerHTML = ""; meta.textContent = "RepoIndex + semantic-lite · 함수/클래스/파일/manifest/본문"; return; }
    meta.textContent = "검색 중…";
    try {
      const mode = $("repoSearchMode") ? $("repoSearchMode").value : "hybrid";
      const d = await B.api("/api/repo/search?q=" + encodeURIComponent(q) + "&limit=70&mode=" + encodeURIComponent(mode));
      if (my === searchSeq) renderSearch(d);
    } catch (e) { if (my === searchSeq) meta.textContent = "검색 실패: " + e.message; }
  }
  input.addEventListener("input", () => { clearTimeout(searchTimer); searchTimer = setTimeout(doSearch, 180); });
  if ($("repoSearchMode")) $("repoSearchMode").addEventListener("change", doSearch);
  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown") { e.preventDefault(); selected = Math.min(items.length - 1, selected + 1); paintSelection(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); selected = Math.max(0, selected - 1); paintSelection(); }
    else if (e.key === "Enter") { e.preventDefault(); openHit(items[selected]); }
    else if (e.key === "Escape") { e.preventDefault(); closeSearch(); }
  });
  $("sbRepoSearch").onclick = openSearch;
  $("repoSearchClose").onclick = closeSearch;
  overlay.addEventListener("click", (e) => { if (e.target === overlay) closeSearch(); });
  document.addEventListener("keydown", (e) => {
    if (e.ctrlKey && e.shiftKey && e.key.toLowerCase() === "f") { e.preventDefault(); openSearch(); }
  }, true);

  /* ── Worktree Agent ────────────────────────────────────── */
  const toggle = $("worktreeToggle"), review = $("worktreeReview");
  let ready = null, readyReview = null;
  try { B.state.worktreeEnabled = localStorage.getItem("lct-worktree-agent") === "1"; } catch (e) {}

  function paintToggle() {
    toggle.classList.toggle("active", !!B.state.worktreeEnabled);
    toggle.textContent = B.state.worktreeEnabled ? "Worktree ON" : "Worktree";
  }
  async function setWorktreeEnabled(next) {
    if (next) {
      try {
        const d = await B.api("/api/worktrees");
        if (!d.git) { B.toast("Worktree Agent는 Git 저장소 최상위 폴더에서 사용할 수 있습니다.", true); return; }
      } catch (e) { B.toast(e.message, true); return; }
    }
    B.state.worktreeEnabled = !!next;
    try { localStorage.setItem("lct-worktree-agent", next ? "1" : "0"); } catch (e) {}
    paintToggle();
    B.toast(next ? "Worktree 격리 실행 켬 · 메인 폴더는 Apply 전까지 유지" : "Worktree 격리 실행 끔");
  }
  toggle.onclick = () => setWorktreeEnabled(!B.state.worktreeEnabled);
  paintToggle();
  window.addEventListener("lct:product-settings", (ev) => {
    const detail = ev.detail || {}, cfg = (detail.settings || {}).agent || {};
    const force = !!detail.force;
    let hasLocal = false;
    try { hasLocal = localStorage.getItem("lct-worktree-agent") !== null; } catch (e) {}
    if (force || !hasLocal) {
      B.state.worktreeEnabled = !!cfg.worktree_default;
      try { localStorage.setItem("lct-worktree-agent", B.state.worktreeEnabled ? "1" : "0"); } catch (e) {}
      paintToggle();
    }
  });

  function hideReview() { review.hidden = true; ready = null; readyReview = null; }
  function showReady(info) {
    ready = info;
    readyReview = null;
    review.hidden = false;
    $("worktreeReviewTitle").textContent = "격리 작업 검토 준비";
    $("worktreeReviewMeta").textContent = `${Number(info.changed_files || 0)}개 파일 · ${info.id || ""}`;
    loadStructuredReview(false);
  }
  window.addEventListener("lct:worktree-started", () => {
    review.hidden = false;
    $("worktreeReviewTitle").textContent = "격리 Worktree 작업 중";
    $("worktreeReviewMeta").textContent = "메인 폴더 변경 없음";
  });
  window.addEventListener("lct:worktree-ready", (ev) => showReady(ev.detail || {}));
  window.addEventListener("lct:worktree-discarded", hideReview);

  function riskLabel(level) { return {critical:"CRITICAL",high:"HIGH",medium:"MEDIUM",low:"LOW"}[level] || String(level || "").toUpperCase(); }
  function renderStructuredReview(d) {
    readyReview = d;
    const counts = d.counts || {};
    $("worktreeRiskSummary").hidden = false;
    $("worktreeReviewFiles").hidden = false;
    $("worktreeReviewTests").hidden = false;
    $("worktreeDiffPre").hidden = true;
    $("worktreeDiffStat").textContent = `+${Number(d.total_additions||0)} −${Number(d.total_deletions||0)} · 위험 ${d.highest_risk || "none"}`;
    $("worktreeRiskSummary").textContent = `critical ${counts.critical||0} · high ${counts.high||0} · medium ${counts.medium||0} · low ${counts.low||0}`;
    const files = $("worktreeReviewFiles"); files.innerHTML = "";
    (d.files || []).forEach((f) => {
      const row = document.createElement("div"); row.className = `worktree-review-file risk-${f.risk || "low"}`;
      const badge = document.createElement("span"); badge.className = "risk-badge"; badge.textContent = riskLabel(f.risk);
      const name = document.createElement("span"); name.className = "review-path"; name.textContent = f.path;
      const stat = document.createElement("span"); stat.className = "review-stat"; stat.textContent = `+${f.additions||0} −${f.deletions||0}`;
      const reason = document.createElement("span"); reason.className = "review-reason"; reason.textContent = (f.reasons || []).join(" · ");
      row.append(badge, name, stat, reason); files.appendChild(row);
    });
    const tests = $("worktreeReviewTests"); tests.innerHTML = "";
    const title = document.createElement("b"); title.textContent = "추천 검증"; tests.appendChild(title);
    if (!(d.tests || []).length) tests.append(" · 자동 추천 없음");
    (d.tests || []).forEach((t) => { const code = document.createElement("code"); code.textContent = t.command; tests.appendChild(code); });
    $("worktreeDiffOverlay").classList.add("on");
  }
  async function loadStructuredReview(openOverlay = true) {
    if (!ready || !ready.id) return null;
    try {
      const d = await B.api(`/api/worktrees/${encodeURIComponent(ready.id)}/review`);
      readyReview = d;
      const counts = d.counts || {};
      $("worktreeReviewMeta").textContent = `${Number(ready.changed_files || 0)}개 · 위험 ${d.highest_risk || "none"}`;
      if (openOverlay) renderStructuredReview(d);
      return d;
    } catch (e) { B.toast("Worktree Review 실패: " + e.message, true); return null; }
  }
  $("worktreeReviewBtn").onclick = () => loadStructuredReview(true);

  async function showDiff() {
    if (!ready || !ready.id) return;
    try {
      const d = await B.api(`/api/worktrees/${encodeURIComponent(ready.id)}/diff`);
      $("worktreeRiskSummary").hidden = true; $("worktreeReviewFiles").hidden = true; $("worktreeReviewTests").hidden = true; $("worktreeDiffPre").hidden = false;
      $("worktreeDiffStat").textContent = d.stat || `${d.changed_files || 0}개 파일 변경`;
      $("worktreeDiffPre").textContent = d.patch || "변경 없음";
      $("worktreeDiffOverlay").classList.add("on");
    } catch (e) { B.toast("Worktree Diff 실패: " + e.message, true); }
  }
  $("worktreeDiffBtn").onclick = showDiff;
  $("worktreeDiffClose").onclick = () => $("worktreeDiffOverlay").classList.remove("on");
  $("worktreeDiffOverlay").addEventListener("click", (e) => { if (e.target === $("worktreeDiffOverlay")) $("worktreeDiffOverlay").classList.remove("on"); });
  $("worktreeApplyBtn").onclick = async () => {
    if (!ready || !ready.id) return;
    if (!confirm("격리 Worktree 변경을 현재 작업 폴더에 적용할까요? Agent 시작 후 메인 폴더가 바뀌었다면 충돌로 중단됩니다.")) return;
    try {
      if (!readyReview) await loadStructuredReview(false);
      const ack = !!(readyReview && readyReview.requires_ack);
      if (ack && !confirm(`고위험 변경(${readyReview.highest_risk})이 포함돼 있습니다. 구조화 리뷰를 확인한 뒤에도 적용할까요?`)) return;
      await B.jpost("/api/worktrees", {action:"apply", id:ready.id, ack_risk:ack});
      B.toast("Worktree 변경을 메인 작업 폴더에 적용했습니다.");
      hideReview();
      await B.refreshTree(); await B.reconcileOpenFiles();
    } catch (e) { B.toast("Worktree Apply 실패: " + e.message, true); }
  };
  $("worktreeDiscardBtn").onclick = async () => {
    if (!ready || !ready.id) return;
    if (!confirm("격리 Worktree 변경을 폐기할까요? 메인 작업 폴더에는 아무 변경도 적용되지 않습니다.")) return;
    try { await B.jpost("/api/worktrees", {action:"discard", id:ready.id}); B.toast("격리 변경을 폐기했습니다."); hideReview(); }
    catch (e) { B.toast("Worktree 폐기 실패: " + e.message, true); }
  };
})();
