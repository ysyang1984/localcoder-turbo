/* ============================================================
   LocalCoder Turbo — IDE 셸
   ============================================================ */
(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const el = (tag, cls) => { const n = document.createElement(tag); if (cls) n.className = cls; return n; };

  /* ── 상태 ─────────────────────────────────────────────────── */
  const WORKSPACE_KEY = "lct-workspace-id";
  let workspaceId = "";
  try { workspaceId = sessionStorage.getItem(WORKSPACE_KEY) || ""; } catch (e) {}
  if (!workspaceId) {
    workspaceId = (window.crypto && crypto.randomUUID)
      ? crypto.randomUUID().replace(/-/g, "")
      : (Date.now().toString(36) + Math.random().toString(36).slice(2));
    try { sessionStorage.setItem(WORKSPACE_KEY, workspaceId); } catch (e) {}
  }

  const S = {
    root: "",
    rootName: "",
    tabs: [],          // {path, name, lang, content, saved, mtime, newline, scroll, sel}
    active: null,      // path
    treeOpen: new Set(),
    nodeEls: new Map(),   // rel path -> {row, kids, depth, entry, expand}
    selected: "",         // 탐색기에서 마지막으로 고른 항목(F2/Delete 대상)
    fileIndex: [],
    indexLoaded: false,
    job: null,
    es: null,
    wallTimer: null,
    t0: 0,
    streamBubble: null,
    llmStatusStep: null,
    llmUiTimer: null,
    llmUiStartedAt: 0,
    llmUiBackendElapsed: 0,
    llmUiLastStatusAt: 0,
    llmUiPhase: "waiting",
    llmUiIdleSec: 0,
    llmUiStep: 0,
    llmUiModel: "",
    toolSteps: new Map(),
    recoveryCount: 0,
    activeModelId: "",
    lastRecoveryMessage: "",
    browsing: "",
    previewOn: false,
    sessionTimer: null,
    rightMode: "preview",   // 오른쪽 패널: 미리보기 | diff
    refs: [],               // 에이전트에 붙일 참조
    lastJob: null,
    agentChanged: new Map(),// 이번 작업에서 에이전트가 바꾼 파일 -> kind
    python: null,
    docker: null,
    modelMode: "auto",
    worktreeEnabled: false,
    autoVerify: true,
    jobIsolated: false,
    previewOrigin: location.protocol + "//127.0.0.1:" + ((Number(location.port) || 8765) + 1),
  };

  /* ── 공통 유틸 ────────────────────────────────────────────── */
  async function api(path, opts) {
    const o = Object.assign({}, opts || {});
    o.headers = Object.assign({}, (opts && opts.headers) || {}, {
      "X-LocalCoder-Workspace": workspaceId,
    });
    const r = await fetch(path, o);
    const ct = r.headers.get("Content-Type") || "";
    const d = ct.includes("json") ? await r.json() : await r.text();
    if (!r.ok) {
      const err = new Error((d && d.error) || r.statusText);
      err.status = r.status; err.data = d;
      throw err;
    }
    return d;
  }
  const jpost = (path, body) =>
    api(path, { method: "POST", headers: { "Content-Type": "application/json" },
                body: JSON.stringify(body) });

  const toastHost = el("div", "toast-host");
  document.body.appendChild(toastHost);
  function toast(msg, bad) {
    const t = el("div", "toast" + (bad ? " bad" : ""));
    t.textContent = msg;
    toastHost.appendChild(t);
    setTimeout(() => t.remove(), 2400);
  }

  const baseName = (p) => p.split("/").pop();
  const dirName = (p) => { const i = p.lastIndexOf("/"); return i < 0 ? "" : p.slice(0, i); };

  /* ── 테마 ─────────────────────────────────────────────────── */
  function applyTheme(mode) {
    document.documentElement.setAttribute("data-theme", mode);
    try { localStorage.setItem("lct-theme", mode); } catch (e) {}
    $("rays").style.display = mode === "light" ? "" : "none";
    $("themeIcon").innerHTML = mode === "light"
      ? '<circle cx="8" cy="8" r="3.2"/><g id="rays"><line x1="8" y1="1" x2="8" y2="2.6"/><line x1="8" y1="13.4" x2="8" y2="15"/><line x1="1" y1="8" x2="2.6" y2="8"/><line x1="13.4" y1="8" x2="15" y2="8"/><line x1="3.1" y1="3.1" x2="4.2" y2="4.2"/><line x1="11.8" y1="11.8" x2="12.9" y2="12.9"/><line x1="12.9" y1="3.1" x2="11.8" y2="4.2"/><line x1="4.2" y1="11.8" x2="3.1" y2="12.9"/></g>'
      : '<path d="M13.5 9.5A5.8 5.8 0 0 1 6.5 2.6a5.8 5.8 0 1 0 7 6.9z"/>';
  }
  (function initTheme() {
    let saved = null;
    try { saved = localStorage.getItem("lct-theme"); } catch (e) {}
    const sys = window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches;
    applyTheme(saved || (sys ? "light" : "dark"));
  })();
  $("themeBtn").onclick = () =>
    applyTheme(document.documentElement.getAttribute("data-theme") === "light" ? "dark" : "light");

  /* ══════════════════════════════════════════════════════════
     탐색기 (파일 트리)
     ══════════════════════════════════════════════════════════ */
  function nodeRow(entry, depth) {
    const row = el("div", "node" + (entry.dir ? " dir" : " file"));
    row.dataset.path = entry.path;
    row.style.paddingLeft = 8 + depth * 12 + "px";

    const tw = el("div", "twist" + (entry.dir ? "" : " leaf"));
    tw.innerHTML = '<svg viewBox="0 0 12 12"><path d="M4.5 2.5l3.5 3.5-3.5 3.5"/></svg>';
    row.appendChild(tw);

    const badge = el("span", "badge");
    badge.textContent = entry.dir ? "▸" : (entry.icon || "·");
    if (entry.dir) badge.innerHTML =
      '<svg viewBox="0 0 16 16" style="width:13px;height:13px"><path d="M1.5 4a1.5 1.5 0 0 1 1.5-1.5h3l1.5 1.5h4A1.5 1.5 0 0 1 13 5.5v6A1.5 1.5 0 0 1 11.5 13h-9A1.5 1.5 0 0 1 1 11.5V4z"/></svg>';
    row.appendChild(badge);

    const label = el("span", "label");
    label.textContent = entry.name;
    row.appendChild(label);
    row.title = entry.path;
    return row;
  }

  async function expandDir(relPath, container, depth) {
    let data;
    try {
      data = await api("/api/files/tree?path=" + encodeURIComponent(relPath));
    } catch (e) { toast(e.message, true); return; }

    container.innerHTML = "";
    if (data.truncated) {
      const note = el("div", "node");
      note.style.paddingLeft = 8 + depth * 12 + "px";
      note.innerHTML = '<span class="twist leaf"></span><span class="badge">…</span><span class="label">항목이 많아 일부만 표시</span>';
      container.appendChild(note);
    }
    for (const entry of data.entries) {
      const row = nodeRow(entry, depth);
      container.appendChild(row);
      row.draggable = true;
      row.oncontextmenu = (ev) => {
        ev.preventDefault(); ev.stopPropagation();
        S.selected = entry.path;
        markSelection();
        nodeMenu(ev, entry);
      };
      row.addEventListener("mousedown", () => { S.selected = entry.path; markSelection(); });

      let kids = null;
      let expand = null;
      if (entry.dir) {
        kids = el("div", "children");
        container.appendChild(kids);
        expand = async () => {
          row.classList.add("open");
          kids.classList.add("open");
          S.treeOpen.add(entry.path);
          if (!kids.dataset.loaded) {
            kids.dataset.loaded = "1";
            await expandDir(entry.path, kids, depth + 1);
          }
        };
        row.onclick = async () => {
          if (row.classList.contains("open")) {
            row.classList.remove("open");
            kids.classList.remove("open");
            S.treeOpen.delete(entry.path);
          } else await expand();
        };
      } else {
        row.onclick = () => openFile(entry.path);
      }

      S.nodeEls.set(entry.path, { row, kids, depth, entry, expand });

      if (entry.dir && S.treeOpen.has(entry.path)) {
        row.classList.add("open");
        kids.classList.add("open");
        kids.dataset.loaded = "1";
        await expandDir(entry.path, kids, depth + 1);
      }
    }
  }

  async function refreshTree() {
    const tree = $("tree");
    S.nodeEls.clear();
    tree.innerHTML = '<div class="node"><span class="twist leaf"></span><span class="label">읽는 중…</span></div>';
    await expandDir("", tree, 0);
    markActiveNode();
    markSelection();
    markAgentChanges();
  }

  /** 지정 폴더가 펼쳐진 상태가 되도록 보장하고, 자식 컨테이너/깊이를 돌려준다. */
  async function containerFor(dirRel) {
    if (!dirRel) return { box: $("tree"), depth: 0 };
    const info = S.nodeEls.get(dirRel);
    if (!info || !info.kids) return { box: $("tree"), depth: 0 };
    if (!info.row.classList.contains("open")) await info.expand();
    return { box: info.kids, depth: info.depth + 1 };
  }

  function markSelection() {
    document.querySelectorAll(".node.selected").forEach((n) => n.classList.remove("selected"));
    const info = S.selected && S.nodeEls.get(S.selected);
    if (info) info.row.classList.add("selected");
  }

  /** 에이전트가 이번 작업에서 건드린 파일을 트리에 계속 표시한다. */
  function markAgentChanges() {
    document.querySelectorAll(".node.agent-chg").forEach((n) => {
      n.classList.remove("agent-chg");
      delete n.dataset.chgKind;
    });
    for (const [path, kind] of S.agentChanged) {
      const info = S.nodeEls.get(path);
      if (!info) continue;
      info.row.classList.add("agent-chg");
      info.row.dataset.chgKind = kind || "modified";
    }
  }

  function markActiveNode() {
    document.querySelectorAll(".node.active").forEach((n) => n.classList.remove("active"));
    document.querySelectorAll(".node.dirty").forEach((n) => n.classList.remove("dirty"));
    for (const t of S.tabs) {
      const n = document.querySelector('.node[data-path="' + CSS.escape(t.path) + '"]');
      if (!n) continue;
      if (!t.saved) n.classList.add("dirty");
      if (t.path === S.active) n.classList.add("active");
    }
  }

  /* ══════════════════════════════════════════════════════════
     컨텍스트 메뉴
     ══════════════════════════════════════════════════════════ */
  const menu = el("div", "ctxmenu");
  menu.hidden = true;
  document.body.appendChild(menu);

  const hideMenu = () => { menu.hidden = true; };

  function showMenu(ev, items) {
    menu.innerHTML = "";
    for (const it of items) {
      if (it.sep) { menu.appendChild(el("div", "ctxsep")); continue; }
      const b = el("button", "ctxitem" + (it.danger ? " danger" : ""));
      const label = el("span"); label.textContent = it.label;
      b.appendChild(label);
      if (it.key) { const k = el("span", "k"); k.textContent = it.key; b.appendChild(k); }
      b.disabled = !!it.disabled;
      b.onclick = () => { hideMenu(); it.action && it.action(); };
      menu.appendChild(b);
    }
    // 먼저 보여 준 뒤 실제 크기로 화면 안에 들어오게 보정한다.
    menu.hidden = false;
    menu.style.left = "0px";
    menu.style.top = "0px";
    const r = menu.getBoundingClientRect();
    const x = Math.min(ev.clientX, window.innerWidth - r.width - 8);
    const y = Math.min(ev.clientY, window.innerHeight - r.height - 8);
    menu.style.left = Math.max(6, x) + "px";
    menu.style.top = Math.max(6, y) + "px";
  }

  document.addEventListener("mousedown", (e) => { if (!menu.contains(e.target)) hideMenu(); });
  document.addEventListener("scroll", hideMenu, true);
  window.addEventListener("blur", hideMenu);
  window.addEventListener("resize", hideMenu);

  /* ══════════════════════════════════════════════════════════
     탐색기 파일 관리
     ══════════════════════════════════════════════════════════ */

  /** 트리 안에 임시 입력 행을 띄워 이름을 받는다. */
  function askName(box, depth, initial, onCommit) {
    const row = el("div", "node editing");
    row.style.paddingLeft = 8 + depth * 12 + "px";
    const input = el("input", "rename-input");
    input.value = initial || "";
    input.spellcheck = false;
    row.appendChild(input);
    box.prepend(row);
    row.scrollIntoView({ block: "nearest" });
    input.focus();
    const dot = (initial || "").lastIndexOf(".");
    if (dot > 0) input.setSelectionRange(0, dot); else input.select();

    let settled = false;
    const finish = (ok) => {
      if (settled) return;
      settled = true;
      const value = input.value.trim();
      row.remove();
      if (ok && value && value !== initial) onCommit(value);
    };
    input.onkeydown = (e) => {
      e.stopPropagation();                       // 전역 단축키와 충돌 방지
      if (e.key === "Enter") { e.preventDefault(); finish(true); }
      else if (e.key === "Escape") { e.preventDefault(); finish(false); }
    };
    input.onblur = () => finish(true);
  }

  async function createEntry(parentRel, isDir) {
    const { box, depth } = await containerFor(parentRel);
    askName(box, depth, "", async (name) => {
      try {
        const r = await jpost("/api/files/create", { parent: parentRel, name, dir: isDir });
        S.indexLoaded = false;
        await refreshTree();
        if (!isDir) await openFile(r.path);
        toast((isDir ? "폴더" : "파일") + " 생성 · " + r.name);
      } catch (e) { toast(e.message, true); }
    });
  }

  /** 경로가 바뀐 열린 탭들을 따라 옮긴다. */
  function retargetTabs(oldPath, newPath) {
    const wasActive = S.active === oldPath ||
                      (S.active || "").startsWith(oldPath + "/");
    for (const t of S.tabs) {
      const isSelf = t.path === oldPath;
      const isChild = t.path.startsWith(oldPath + "/");
      if (!isSelf && !isChild) continue;
      const before = t.path;
      t.path = isSelf ? newPath : newPath + t.path.slice(oldPath.length);
      t.name = baseName(t.path);
      if (wasActive && S.active === before) S.active = t.path;
    }
    renderTabs();
  }

  function closeTabsUnder(path) {
    for (const t of [...S.tabs]) {
      if (t.path === path || t.path.startsWith(path + "/")) {
        t.saved = true;              // 파일이 사라졌으므로 저장 확인은 무의미하다
        closeTab(t.path);
      }
    }
  }

  function renameEntry(entry) {
    const info = S.nodeEls.get(entry.path);
    if (!info) return;
    const parent = dirName(entry.path);
    const box = info.row.parentElement;
    askName(box, info.depth, entry.name, async (name) => {
      try {
        const to = parent ? parent + "/" + name : name;
        const r = await jpost("/api/files/rename", { path: entry.path, to });
        retargetTabs(entry.path, r.path);
        S.indexLoaded = false;
        await refreshTree();
        toast("이름 변경 · " + r.name);
      } catch (e) { toast(e.message, true); }
    });
  }

  async function moveEntry(fromPath, toDir) {
    const name = baseName(fromPath);
    const to = toDir ? toDir + "/" + name : name;
    if (to === fromPath) return;
    try {
      const r = await jpost("/api/files/rename", { path: fromPath, to });
      retargetTabs(fromPath, r.path);
      S.indexLoaded = false;
      await refreshTree();
      toast("이동 · " + r.path);
    } catch (e) { toast(e.message, true); }
  }

  async function deleteEntry(entry) {
    const msg = entry.dir
      ? `폴더 "${entry.name}" 와(과) 그 안의 모든 파일을 삭제합니다.\n되돌릴 수 없습니다. 계속할까요?`
      : `"${entry.name}" 을(를) 삭제합니다.\n되돌릴 수 없습니다. 계속할까요?`;
    if (!confirm(msg)) return;
    try {
      await jpost("/api/files/delete", { path: entry.path });
      closeTabsUnder(entry.path);
      S.indexLoaded = false;
      await refreshTree();
      toast("삭제됨 · " + entry.name);
    } catch (e) { toast(e.message, true); }
  }

  async function duplicateEntry(entry) {
    try {
      const r = await jpost("/api/files/duplicate", { path: entry.path });
      S.indexLoaded = false;
      await refreshTree();
      toast("복제됨 · " + r.name);
    } catch (e) { toast(e.message, true); }
  }

  function copyText(text, what) {
    const done = () => toast(what + " 복사됨");
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(done, () => toast("복사 실패", true));
      return;
    }
    // http://127.0.0.1 은 보통 secure context이지만, 아닐 때를 위한 폴백.
    const ta = el("textarea");
    ta.value = text;
    ta.style.cssText = "position:fixed;opacity:0";
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand("copy"); done(); } catch (e) { toast("복사 실패", true); }
    ta.remove();
  }

  function nodeMenu(ev, entry) {
    const parentRel = entry.dir ? entry.path : dirName(entry.path);
    showMenu(ev, [
      { label: "새 파일", action: () => createEntry(parentRel, false) },
      { label: "새 폴더", action: () => createEntry(parentRel, true) },
      { sep: true },
      ...(entry.dir ? [] : [{ label: "편집기에서 열기", action: () => openFile(entry.path) }]),
      // HTML은 /preview/ 로 띄워야 페이지 안의 ./style.css 같은 상대 경로가
      // 프로젝트 안에서 그대로 풀린다.
      ...(!entry.dir && previewKind(entry.path) === "html"
        ? [{ label: "새 창 브라우저로 열기", action: () => openInBrowser(entry.path) }]
        : []),
      { label: "에이전트에 참조 추가", action: () => {
          addRef({ path: entry.path, kind: entry.dir ? "dir" : "file" });
          toast("참조 추가 · " + entry.name);
        } },
      { label: "이름 변경", key: "F2", action: () => renameEntry(entry) },
      { label: "복제", action: () => duplicateEntry(entry) },
      { sep: true },
      { label: "상대 경로 복사", action: () => copyText(entry.path, "경로가") },
      { label: "전체 경로 복사", action: () => copyText(S.root + "\\" + entry.path.replace(/\//g, "\\"), "전체 경로가") },
      { sep: true },
      { label: "삭제", key: "Del", danger: true, action: () => deleteEntry(entry) },
    ]);
  }

  $("tree").addEventListener("contextmenu", (ev) => {
    if (ev.target.closest(".node")) return;   // 행에서는 nodeMenu가 처리
    ev.preventDefault();
    showMenu(ev, [
      { label: "새 파일", action: () => createEntry("", false) },
      { label: "새 폴더", action: () => createEntry("", true) },
      { sep: true },
      { label: "새로고침", action: () => { S.indexLoaded = false; refreshTree(); } },
    ]);
  });

  /* ══════════════════════════════════════════════════════════
     드래그 & 드랍
     ══════════════════════════════════════════════════════════ */
  const DRAG_TYPE = "application/x-lct-path";
  const MAX_UPLOAD = 16 * 1024 * 1024;

  const hasExternalFiles = (dt) =>
    !!dt && [...(dt.types || [])].includes("Files");

  /** OS에서 끌어온 항목을 {relPath, file} 목록으로 편다(폴더는 재귀). */
  function walkEntry(entry, prefix) {
    return new Promise((resolve) => {
      if (entry.isFile) {
        entry.file(
          (f) => resolve([{ relPath: prefix + entry.name, file: f }]),
          () => resolve([]));
      } else if (entry.isDirectory) {
        const reader = entry.createReader();
        const all = [];
        const readBatch = () => reader.readEntries(async (batch) => {
          if (!batch.length) {
            const nested = [];
            for (const c of all) nested.push(...await walkEntry(c, prefix + entry.name + "/"));
            resolve(nested);
            return;
          }
          all.push(...batch);
          readBatch();
        }, () => resolve([]));
        readBatch();
      } else resolve([]);
    });
  }

  /** drop 이벤트에서 즉시(동기) 항목을 확보한 뒤 비동기로 펼친다. */
  function snapshotDrop(dt) {
    const entries = [...(dt.items || [])]
      .map((i) => (i.webkitGetAsEntry ? i.webkitGetAsEntry() : null))
      .filter(Boolean);
    const plain = [...(dt.files || [])];
    return async () => {
      if (entries.length) {
        const out = [];
        for (const en of entries) out.push(...await walkEntry(en, ""));
        return out;
      }
      return plain.map((f) => ({ relPath: f.name, file: f }));
    };
  }

  function toBase64(buf) {
    const bytes = new Uint8Array(buf);
    const CHUNK = 0x8000;
    let bin = "";
    for (let i = 0; i < bytes.length; i += CHUNK) {
      bin += String.fromCharCode.apply(null, bytes.subarray(i, i + CHUNK));
    }
    return btoa(bin);
  }

  async function uploadInto(parentRel, resolveItems, openFirst) {
    let items;
    try { items = await resolveItems(); } catch (e) { toast("읽기 실패: " + e.message, true); return; }
    if (!items.length) return;

    const uploaded = [];
    let ok = 0, skipped = 0, firstText = null;
    for (const it of items) {
      if (it.file.size > MAX_UPLOAD) { skipped++; continue; }
      try {
        const b64 = toBase64(await it.file.arrayBuffer());
        const r = await jpost("/api/files/upload",
          { parent: parentRel, name: it.relPath, data_b64: b64 });
        ok++;
        uploaded.push(r.path);
        if (!firstText && r.text) firstText = r.path;
      } catch (e) {
        skipped++;
        toast(it.relPath + ": " + e.message, true);
      }
    }

    S.indexLoaded = false;
    await refreshTree();
    toast(`${ok}개 추가됨` + (skipped ? ` · ${skipped}개 건너뜀` : ""));
    if (openFirst && firstText) await openFile(firstText);
    return uploaded;
  }

  // ── 탐색기 드랍 ──────────────────────────────────────────
  const tree = $("tree");
  let dropRow = null;
  const clearDropMark = () => {
    if (dropRow) dropRow.classList.remove("drop-into");
    dropRow = null;
    tree.classList.remove("drop-root");
  };

  /** 커서 아래의 드랍 대상 폴더(rel)를 찾는다. 파일 위면 그 부모. */
  function dropDirAt(target) {
    const row = target && target.closest ? target.closest(".node") : null;
    if (!row || !row.dataset.path) return { dir: "", row: null };
    const info = S.nodeEls.get(row.dataset.path);
    if (!info) return { dir: "", row: null };
    return info.entry.dir
      ? { dir: info.entry.path, row }
      : { dir: dirName(info.entry.path), row: S.nodeEls.get(dirName(info.entry.path))?.row || null };
  }

  tree.addEventListener("dragstart", (e) => {
    const row = e.target.closest(".node");
    if (!row || !row.dataset.path) return;
    e.dataTransfer.setData(DRAG_TYPE, row.dataset.path);
    // 트리 안에서는 move, 편집기/에이전트로는 copy·link를 쓴다.
    // effectAllowed 가 좁으면 브라우저가 금지 커서를 띄우고 드롭 자체를 막는다.
    e.dataTransfer.effectAllowed = "all";
    row.classList.add("dragging");
  });
  tree.addEventListener("dragend", (e) => {
    const row = e.target.closest(".node");
    if (row) row.classList.remove("dragging");
    clearDropMark();
    // 에이전트 패널 위에서 취소했을 때도 안내가 남지 않게 정리한다.
    hideRefVeil();
  });

  tree.addEventListener("dragover", (e) => {
    const internal = [...(e.dataTransfer.types || [])].includes(DRAG_TYPE);
    if (!hasExternalFiles(e.dataTransfer) && !internal) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = internal ? "move" : "copy";
    const { row } = dropDirAt(e.target);
    if (row !== dropRow) {
      if (dropRow) dropRow.classList.remove("drop-into");
      dropRow = row;
      if (dropRow) dropRow.classList.add("drop-into");
    }
    tree.classList.toggle("drop-root", !row);
  });
  tree.addEventListener("dragleave", (e) => {
    if (!tree.contains(e.relatedTarget)) clearDropMark();
  });
  tree.addEventListener("drop", async (e) => {
    const internal = e.dataTransfer.getData(DRAG_TYPE);
    if (!hasExternalFiles(e.dataTransfer) && !internal) return;
    e.preventDefault();
    const { dir } = dropDirAt(e.target);
    clearDropMark();
    if (internal) await moveEntry(internal, dir);
    else await uploadInto(dir, snapshotDrop(e.dataTransfer), false);
  });

  // ── 편집기 드랍 ──────────────────────────────────────────
  const editorWrap = $("editorWrap");
  const veil = $("editorVeil");
  let veilDepth = 0;

  editorWrap.addEventListener("dragenter", (e) => {
    const internal = [...(e.dataTransfer.types || [])].includes(DRAG_TYPE);
    if (!hasExternalFiles(e.dataTransfer) && !internal) return;
    veilDepth++;
    veil.classList.add("on");
    veil.querySelector("span").textContent = internal
      ? "놓으면 편집기에서 엽니다"
      : "놓으면 프로젝트에 추가하고 편집기에서 엽니다";
  });
  editorWrap.addEventListener("dragover", (e) => {
    const internal = [...(e.dataTransfer.types || [])].includes(DRAG_TYPE);
    if (!hasExternalFiles(e.dataTransfer) && !internal) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = internal ? "link" : "copy";
  });
  editorWrap.addEventListener("dragleave", () => {
    if (--veilDepth <= 0) { veilDepth = 0; veil.classList.remove("on"); }
  });
  editorWrap.addEventListener("drop", async (e) => {
    const internal = e.dataTransfer.getData(DRAG_TYPE);
    if (!hasExternalFiles(e.dataTransfer) && !internal) return;
    e.preventDefault();
    veilDepth = 0;
    veil.classList.remove("on");
    if (internal) {
      const info = S.nodeEls.get(internal);
      if (info && !info.entry.dir) await openFile(internal);
      return;
    }
    // 현재 열린 파일이 있으면 그 폴더에, 없으면 프로젝트 루트에 넣는다.
    const t = activeTab();
    await uploadInto(t ? dirName(t.path) : "", snapshotDrop(e.dataTransfer), true);
  });

  // ── 에이전트 패널 드랍: 탐색기 항목을 참조로 추가 ─────────
  const agentPanel = $("agent");
  const refVeil = $("refVeil");
  let refVeilDepth = 0;

  const hasTreePath = (dt) => [...((dt && dt.types) || [])].includes(DRAG_TYPE);

  const hideRefVeil = () => {
    refVeilDepth = 0;
    refVeil.classList.remove("on");
  };

  // 트리 항목이든 OS에서 끌어온 파일이든 모두 받는다.
  const droppableOnAgent = (dt) => hasTreePath(dt) || hasExternalFiles(dt);

  agentPanel.addEventListener("dragenter", (e) => {
    if (!droppableOnAgent(e.dataTransfer)) return;
    refVeilDepth++;
    refVeil.querySelector("span").textContent = hasTreePath(e.dataTransfer)
      ? "놓으면 에이전트 참조로 추가합니다"
      : "놓으면 프로젝트에 추가하고 참조로 붙입니다";
    refVeil.classList.add("on");
  });
  agentPanel.addEventListener("dragover", (e) => {
    if (!droppableOnAgent(e.dataTransfer)) return;
    // preventDefault 를 해야 드롭이 허용되고 금지 커서가 사라진다.
    e.preventDefault();
    e.dataTransfer.dropEffect = "copy";
  });
  agentPanel.addEventListener("dragleave", (e) => {
    if (!droppableOnAgent(e.dataTransfer)) return;
    if (--refVeilDepth <= 0) hideRefVeil();
  });
  agentPanel.addEventListener("drop", async (e) => {
    if (!droppableOnAgent(e.dataTransfer)) return;
    e.preventDefault();
    hideRefVeil();

    const path = e.dataTransfer.getData(DRAG_TYPE);
    if (path) {
      // 트리에서 온 항목이므로 폴더/파일 종류를 알고 있다.
      const info = S.nodeEls.get(path);
      const isDir = !!(info && info.entry && info.entry.dir);
      const before = S.refs.length;
      addRef({ path, kind: isDir ? "dir" : "file" });
      toast(
        S.refs.length > before
          ? `참조 추가 · ${baseName(path)}`
          : `이미 참조 중 · ${baseName(path)}`
      );
      $("prompt").focus();
      return;
    }

    // OS에서 끌어온 파일: 프로젝트에 넣은 뒤 그 경로를 참조로 붙인다.
    const snapshot = snapshotDrop(e.dataTransfer);
    const uploaded = (await uploadInto("", snapshot, false)) || [];
    for (const rel of uploaded) addRef({ path: rel, kind: "file" });
    if (uploaded.length) {
      toast(`참조 추가 · ${uploaded.length}개`);
      $("prompt").focus();
    }
  });

  // 창 밖으로 벗어난 드랍이 브라우저 기본 동작(파일 열기)으로 가지 않게 막는다.
  window.addEventListener("dragover", (e) => {
    if (hasExternalFiles(e.dataTransfer)) e.preventDefault();
  });
  window.addEventListener("drop", (e) => {
    if (hasExternalFiles(e.dataTransfer)) e.preventDefault();
  });

  /* ══════════════════════════════════════════════════════════
     편집기
     ══════════════════════════════════════════════════════════ */
  const rawCode = $("code");
  if (!window.LCTCodeMirror || !window.LCTCodeMirror.available) {
    throw new Error("CodeMirror editor core failed to load");
  }

  function updateCaret() {
    const upto = code.value.slice(0, code.selectionStart);
    const line = upto.split("\n").length;
    const col = upto.length - upto.lastIndexOf("\n");
    $("posInfo").textContent = "Ln " + line + ", Col " + col;
  }

  const code = window.LCTCodeMirror.create(rawCode, {
    onCaretChange: updateCaret,
  });
  let editorTools = null;

  const tabOf = (p) => S.tabs.find((t) => t.path === p);
  const activeTab = () => (S.active ? tabOf(S.active) : null);

  // CodeMirror가 syntax highlighting, line number, scrolling을 모두 직접 관리한다.
  // 기존 textarea/pre overlay와 호환을 위해 함수 이름만 유지한다.
  function scheduleHighlight() { /* CodeMirror does incremental highlighting itself. */ }
  function paintHighlight() { if (code && code.refresh) code.refresh(); }
  function paintGutter() { /* CodeMirror lineNumbers */ }
  function syncScroll() { if (code && code.syncExtras) code.syncExtras(); }

  function markDirty() {
    const t = activeTab();
    if (!t) return;
    const dirty = code.value !== t.content;
    if (t.saved === !dirty) return;
    t.saved = !dirty;
    renderTabs();
    markActiveNode();
    $("saveBtn").disabled = t.saved;
  }

  code.addEventListener("input", () => {
    const t = activeTab();
    if (t) t.buffer = code.value;
    scheduleHighlight(); updateCaret(); markDirty();
    schedulePreview();
  });
  code.addEventListener("scroll", syncScroll, { passive: true });
  code.addEventListener("keyup", updateCaret);
  code.addEventListener("click", updateCaret);

  // Tab/Shift+Tab은 CodeMirror 기본 keymap이 처리한다.

  function renderTabs() {
    const bar = $("tabs");
    bar.innerHTML = "";
    for (const t of S.tabs) {
      const tab = el("div", "tab" + (t.path === S.active ? " active" : "") + (t.saved ? "" : " dirty"));
      tab.title = t.path;
      const nm = el("span", "tname"); nm.textContent = t.name; tab.appendChild(nm);
      const cl = el("button", "tclose");
      cl.innerHTML = '<svg viewBox="0 0 16 16"><line x1="4.5" y1="4.5" x2="11.5" y2="11.5"/><line x1="11.5" y1="4.5" x2="4.5" y2="11.5"/></svg>';
      cl.onclick = (ev) => { ev.stopPropagation(); closeTab(t.path); };
      tab.appendChild(cl);
      tab.onclick = () => activateTab(t.path);
      tab.onauxclick = (ev) => {
        if (ev.button === 1) { ev.preventDefault(); closeTab(t.path); }
      };
      tab.oncontextmenu = (ev) => { ev.preventDefault(); ev.stopPropagation(); tabMenu(ev, t); };
      bar.appendChild(tab);
    }
    const activeEl = bar.querySelector(".tab.active");
    if (activeEl) activeEl.scrollIntoView({ inline: "nearest", block: "nearest" });
  }

  function confirmDiscard(list) {
    const dirty = list.filter((t) => !t.saved);
    if (!dirty.length) return true;
    if (dirty.length === 1) {
      return confirm(dirty[0].name + " 의 변경사항이 저장되지 않았습니다. 닫을까요?");
    }
    return confirm("저장하지 않은 파일 " + dirty.length + "개가 있습니다. 닫을까요?");
  }

  function closeOtherTabs(keepPath) {
    const victims = S.tabs.filter((t) => t.path !== keepPath);
    if (!victims.length) return;
    if (!confirmDiscard(victims)) return;
    for (const t of [...victims]) closeTab(t.path, { force: true });
  }

  function closeTabsToTheRight(path) {
    const i = S.tabs.findIndex((t) => t.path === path);
    if (i < 0) return;
    const victims = S.tabs.slice(i + 1);
    if (!victims.length) return;
    if (!confirmDiscard(victims)) return;
    for (const t of [...victims]) closeTab(t.path, { force: true });
  }

  function closeSavedTabs() {
    const victims = S.tabs.filter((t) => t.saved);
    if (!victims.length) { toast("저장되지 않은 탭만 남아 있습니다"); return; }
    for (const t of [...victims]) closeTab(t.path, { force: true });
  }

  function closeAllTabs() {
    if (!S.tabs.length) return;
    if (!confirmDiscard(S.tabs)) return;
    for (const t of [...S.tabs]) closeTab(t.path, { force: true });
  }

  function tabMenu(ev, t) {
    const i = S.tabs.findIndex((x) => x.path === t.path);
    showMenu(ev, [
      { label: "현재 파일과 Diff", disabled: !S.active || S.active === t.path || !!t.previewOnly,
        action: () => editorTools && editorTools.compareActiveWith(t) },
      { sep: true },
      { label: "닫기", key: "Ctrl+W", action: () => closeTab(t.path) },
      { label: "다른 탭 닫기", disabled: S.tabs.length < 2, action: () => closeOtherTabs(t.path) },
      { label: "오른쪽 탭 닫기", disabled: i < 0 || i === S.tabs.length - 1, action: () => closeTabsToTheRight(t.path) },
      { sep: true },
      { label: "저장된 탭 모두 닫기", disabled: !S.tabs.some((x) => x.saved), action: closeSavedTabs },
      { label: "모두 닫기", danger: true, disabled: !S.tabs.length, action: closeAllTabs },
    ]);
  }

  (function enableTabSwipe() {
    const bar = $("tabs");
    bar.addEventListener("wheel", (e) => {
      if (!bar.scrollWidth || bar.scrollWidth <= bar.clientWidth) return;
      if (Math.abs(e.deltaY) < Math.abs(e.deltaX)) return;
      e.preventDefault();
      bar.scrollLeft += e.deltaY;
    }, { passive: false });

    let pid = null, x0 = 0, sl0 = 0, dragged = false;
    bar.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      if (e.target.closest(".tclose")) return;
      pid = e.pointerId;
      x0 = e.clientX;
      sl0 = bar.scrollLeft;
      dragged = false;
    });
    bar.addEventListener("pointermove", (e) => {
      if (pid == null || e.pointerId !== pid) return;
      const dx = e.clientX - x0;
      if (!dragged && Math.abs(dx) < 8) return;
      if (!dragged) {
        dragged = true;
        try { bar.setPointerCapture(pid); } catch (err) {}
        bar.classList.add("dragging");
      }
      bar.scrollLeft = sl0 - dx;
    });
    const endDrag = (e) => {
      if (pid == null || (e && e.pointerId !== pid)) return;
      pid = null;
      bar.classList.remove("dragging");
      if (dragged) bar.dataset.skipClick = "1";
    };
    bar.addEventListener("pointerup", endDrag);
    bar.addEventListener("pointercancel", endDrag);
    bar.addEventListener("click", (e) => {
      if (!bar.dataset.skipClick) return;
      e.stopPropagation();
      e.preventDefault();
      delete bar.dataset.skipClick;
    }, true);
    bar.addEventListener("contextmenu", (ev) => {
      if (ev.target.closest(".tab")) return;
      ev.preventDefault();
      showMenu(ev, [
        { label: "모두 닫기", danger: true, disabled: !S.tabs.length, action: closeAllTabs },
      ]);
    });
  })();

  function stashActive() {
    const t = activeTab();
    if (!t) return;
    t.buffer = code.value;
    t.scroll = code.scrollTop;
    t.selStart = code.selectionStart;
    t.selEnd = code.selectionEnd;
  }

  function activateTab(path) {
    if (S.active === path) return;
    stashActive();
    S.active = path;
    const t = tabOf(path);
    if (!t) return;

    $("emptyState").hidden = true;
    $("editorStatus").hidden = false;
    $("editor").hidden = !!t.previewOnly;   // 이미지/PDF는 편집기 없이 미리보기만

    $("langInfo").textContent = t.previewOnly ? extOf(t.path) || "binary" : t.lang;
    $("saveBtn").disabled = t.saved || !!t.previewOnly;
    const d = dirName(t.path);
    $("crumbs").innerHTML = (d ? d.split("/").map((x) => "<span>" + x + "</span>").join(" › ") + " › " : "")
                          + "<b>" + t.name + "</b>";

    if (!t.previewOnly) {
      if (code.setLanguage) code.setLanguage(t.lang, t.path);
      code.value = t.buffer !== undefined ? t.buffer : t.content;
      paintGutter(); paintHighlight();
      code.scrollTop = t.scroll || 0;
      if (t.selStart !== undefined) { code.selectionStart = t.selStart; code.selectionEnd = t.selEnd; }
      updateCaret();
      if (code.scheduleOccurrences) code.scheduleOccurrences(20);
    } else {
      $("posInfo").textContent = "—";
    }
    renderTabs(); markActiveNode();
    syncPreviewUi();
    saveSession();
    if (!t.previewOnly) code.focus();
  }

  function closeTab(path, opts) {
    const t = tabOf(path);
    const force = !!(opts && opts.force);
    if (!force && t && !t.saved && !confirm(t.name + " 의 변경사항이 저장되지 않았습니다. 닫을까요?")) return;
    const i = S.tabs.findIndex((x) => x.path === path);
    if (i < 0) return;
    S.tabs.splice(i, 1);
    if (S.active === path) {
      S.active = null;
      const next = S.tabs[Math.min(i, S.tabs.length - 1)];
      if (next) activateTab(next.path);
      else {
        $("editor").hidden = true;
        $("editorStatus").hidden = true;
        $("emptyState").hidden = false;
      }
    }
    renderTabs(); markActiveNode();
    saveSession();
  }

  async function openFile(relPath) {
    const existing = tabOf(relPath);
    if (existing) { activateTab(relPath); return; }

    // 이미지/PDF는 편집기로 열 수 없으니 미리보기 탭으로 연다.
    if (PREVIEW_ONLY_EXT.includes(extOf(relPath))) {
      S.tabs.push({
        path: relPath, name: baseName(relPath), lang: "plain",
        content: "", buffer: "", saved: true, previewOnly: true,
        newline: "\n", scroll: 0,
      });
      S.active = null;
      activateTab(relPath);
      return;
    }

    let d;
    try { d = await api("/api/files/read?path=" + encodeURIComponent(relPath)); }
    catch (e) { toast(e.message, true); return; }

    S.tabs.push({
      path: d.path, name: d.name, lang: d.lang, content: d.content,
      buffer: d.content, saved: true, mtime: d.mtime, revision: d.revision, newline: d.newline,
      bom: !!d.bom, scroll: 0,
    });
    if (S.tabs.length > 32) {
      const victim = S.tabs.find((t) => t.saved && t.path !== d.path);
      if (victim) S.tabs.splice(S.tabs.indexOf(victim), 1);
    }
    S.active = null;
    activateTab(d.path);
  }

  async function saveActive() {
    const t = activeTab();
    if (!t || t.saved) return;
    const body = {
      path: t.path, content: code.value, newline: t.newline, bom: t.bom,
      expected_revision: t.revision || "",
    };
    try {
      let r;
      try {
        r = await jpost("/api/files/write", body);
      } catch (e) {
        if (e.status !== 409 || !e.data || e.data.code !== "file_conflict") throw e;
        const overwrite = confirm(
          t.name + " 파일이 Agent/외부 프로그램에서 변경되었습니다.\n" +
          "현재 편집기 내용을 강제로 덮어쓸까요? 취소하면 디스크 변경을 유지합니다."
        );
        if (!overwrite) {
          toast("저장 취소 · 외부 변경을 유지합니다", true);
          return;
        }
        r = await jpost("/api/files/write", Object.assign({}, body, { force: true }));
      }
      t.content = code.value;
      t.buffer = code.value;
      t.mtime = r.mtime;
      t.revision = r.revision;
      t.saved = true;
      renderTabs(); markActiveNode();
      $("saveBtn").disabled = true;
      if (S.previewOn && $("pvAuto").checked) renderPreview();
      toast("저장됨 · " + t.name);
    } catch (e) { toast("저장 실패: " + e.message, true); }
  }
  $("saveBtn").onclick = saveActive;

  /** 에이전트가 파일을 바꿨을 수 있으므로 열려 있는 파일을 다시 확인한다. */
  async function reconcileOpenFiles() {
    for (const t of S.tabs) {
      let st;
      try { st = await api("/api/files/stat?path=" + encodeURIComponent(t.path)); }
      catch (e) { continue; }
      if (!st.exists || (st.revision && st.revision === t.revision) || (!st.revision && st.mtime === t.mtime)) continue;

      if (!t.saved) { toast(t.name + ": 디스크가 변경됨(편집 중이라 유지)", true); continue; }
      try {
        const d = await api("/api/files/read?path=" + encodeURIComponent(t.path));
        t.content = d.content; t.buffer = d.content; t.mtime = d.mtime; t.revision = d.revision; t.revision = d.revision; t.lang = d.lang;
        t.newline = d.newline; t.bom = !!d.bom;
        if (t.path === S.active) {
          const pos = code.selectionStart, top = code.scrollTop;
          if (code.setLanguage) code.setLanguage(d.lang, t.path);
          code.value = d.content;
          paintGutter(); paintHighlight();
          code.selectionStart = code.selectionEnd = Math.min(pos, d.content.length);
          code.scrollTop = top;
        }
        toast(t.name + " 갱신됨");
      } catch (e) { /* 파일이 사라졌을 수 있다 */ }
    }
  }

  /* ══════════════════════════════════════════════════════════
     세션(열어 둔 탭) 저장 / 복원
     ══════════════════════════════════════════════════════════ */
  function saveSession() {
    clearTimeout(S.sessionTimer);
    S.sessionTimer = setTimeout(() => {
      jpost("/api/session", {
        tabs: S.tabs.map((t) => t.path),
        active: S.active || "",
      }).catch(() => {});
    }, 400);
  }

  /** 서버에 기록된 이 작업 폴더의 탭들을 다시 연다. */
  async function restoreSession() {
    let d;
    try { d = await api("/api/session"); } catch (e) { return; }
    if (!d.tabs || !d.tabs.length) return;
    for (const p of d.tabs) {
      try { await openFile(p); } catch (e) { /* 사라진 파일은 건너뛴다 */ }
    }
    if (d.active && tabOf(d.active)) activateTab(d.active);
  }

  /* ══════════════════════════════════════════════════════════
     미리보기
     ══════════════════════════════════════════════════════════ */
  const IMAGE_EXT = ["png", "jpg", "jpeg", "gif", "webp", "bmp", "ico", "avif"];
  const PREVIEW_ONLY_EXT = [...IMAGE_EXT, "pdf"];   // 편집기로는 열 수 없는 것들

  const extOf = (p) => {
    const i = p.lastIndexOf(".");
    return i < 0 ? "" : p.slice(i + 1).toLowerCase();
  };

  /** 이 파일에 어떤 미리보기를 줄 수 있는가. */
  function previewKind(path) {
    const e = extOf(path);
    if (e === "html" || e === "htm") return "html";
    if (e === "md" || e === "markdown" || e === "mdx") return "markdown";
    if (e === "svg") return "svg";
    if (IMAGE_EXT.includes(e)) return "image";
    if (e === "pdf") return "pdf";
    return "";
  }

  const previewUrl = (path) =>
    S.previewOrigin + "/w/" + encodeURIComponent(workspaceId) + "/preview/" +
    path.split("/").map(encodeURIComponent).join("/");

  /** HTML 파일을 별도 브라우저 창/탭으로 연다. */
  function openInBrowser(path) {
    // noopener 없이 열면 새 창이 window.opener 로 이 페이지를 건드릴 수 있다.
    const w = window.open(previewUrl(path), "_blank", "noopener,noreferrer");
    if (w) {
      toast("새 창에서 열기 · " + baseName(path));
    } else {
      toast("팝업이 차단되어 새 창을 열지 못했습니다.", true);
    }
  }

  function setPreviewOpen(on) {
    leaveDiffMode();
    S.previewOn = on;
    $("preview").hidden = !on;
    $("pvResize").hidden = !on;
    $("pvToggle").textContent = on ? "미리보기 끄기" : "미리보기";
    try { localStorage.setItem("lct-preview", on ? "1" : "0"); } catch (e) {}
    if (on) renderPreview(); else $("pvBody").innerHTML = "";
    syncScroll();
  }

  function renderPreview() {
    const t = activeTab();
    const body = $("pvBody");
    if (!S.previewOn || !t) { body.innerHTML = ""; return; }

    const kind = previewKind(t.path);
    $("pvTitle").textContent = t.name;
    $("preview").classList.toggle("solo", !!t.previewOnly);
    body.innerHTML = "";

    if (!kind) {
      const n = el("div", "pv-note");
      n.textContent = "이 형식은 미리보기를 지원하지 않습니다.\nHTML · Markdown · 이미지 · SVG · PDF 를 지원합니다.";
      n.style.whiteSpace = "pre-line";
      body.appendChild(n);
      return;
    }

    if (kind === "markdown") {
      const div = el("div", "md");
      // 저장 전 내용도 그대로 보이도록 버퍼를 렌더한다.
      const src = t.previewOnly ? "" : (code.value !== undefined && t.path === S.active
        ? code.value : (t.buffer !== undefined ? t.buffer : t.content));
      try {
        div.innerHTML = MD.render(src || "", dirName(t.path));
      } catch (e) {
        div.textContent = "렌더 실패: " + e.message;
      }
      // 링크는 새 탭으로 (미리보기 안에서 이탈 방지)
      div.querySelectorAll("a[href]").forEach((a) => {
        if (!/^https?:/i.test(a.getAttribute("href") || "")) a.setAttribute("target", "_blank");
      });
      body.appendChild(div);
      return;
    }

    if (kind === "image" || kind === "svg") {
      const box = el("div", "pv-img");
      const img = el("img");
      img.src = previewUrl(t.path) + "?t=" + Date.now();
      img.alt = t.name;
      img.onerror = () => { box.innerHTML = ""; const n = el("div", "pv-note");
                            n.textContent = "이미지를 불러오지 못했습니다."; box.appendChild(n); };
      box.appendChild(img);
      body.appendChild(box);
      return;
    }

    // html / pdf 는 iframe. 상대 경로가 프로젝트 안에서 풀리도록 /preview/ 로 띄운다.
    const frame = el("iframe");
    frame.src = previewUrl(t.path) + "?t=" + Date.now();
    if (kind === "html") {
      // 로컬 프로젝트지만 상위 페이지는 건드리지 못하게 격리한다.
      frame.setAttribute("sandbox", "allow-scripts allow-forms allow-popups allow-modals");
    }
    body.appendChild(frame);
  }

  /** 탭이 바뀌거나 저장됐을 때 미리보기 버튼/내용을 갱신한다. */
  function syncPreviewUi() {
    const t = activeTab();
    const kind = t ? previewKind(t.path) : "";
    $("pvToggle").disabled = !kind;
    $("diffBtn").disabled = !t || !!t.previewOnly;
    syncRunButton();
    $("pvToggle").title = kind ? "" : "이 형식은 미리보기를 지원하지 않습니다";
    if (t && t.previewOnly && !S.previewOn) { setPreviewOpen(true); return; }
    if (S.previewOn) renderPreview();
  }

  let pvTimer = null;
  /** 마크다운은 저장 전에도 타이핑을 따라 다시 그린다(HTML/이미지는 저장 시에만). */
  function schedulePreview() {
    if (!S.previewOn || !$("pvAuto").checked) return;
    const t = activeTab();
    if (!t || previewKind(t.path) !== "markdown") return;
    clearTimeout(pvTimer);
    pvTimer = setTimeout(renderPreview, 220);
  }

  $("pvToggle").onclick = () => setPreviewOpen(!S.previewOn);
  $("pvClose").onclick = () => setPreviewOpen(false);
  $("pvReload").onclick = () => renderPreview();
  $("pvPop").onclick = () => {
    const t = activeTab();
    if (t) window.open(previewUrl(t.path), "_blank", "noopener");
  };

  // 미리보기 폭 조절
  $("pvResize").addEventListener("mousedown", (e) => {
    e.preventDefault();
    const wrap = $("editorWrap");
    const move = (ev) => {
      const r = wrap.getBoundingClientRect();
      const w = Math.max(200, Math.min(r.width - 220, r.right - ev.clientX));
      $("preview").style.flexBasis = w + "px";
      try { localStorage.setItem("lct-pvw", w); } catch (er) {}
    };
    const up = () => {
      document.removeEventListener("mousemove", move);
      document.removeEventListener("mouseup", up);
      document.body.style.cursor = "";
      syncScroll();
    };
    document.body.style.cursor = "col-resize";
    document.addEventListener("mousemove", move);
    document.addEventListener("mouseup", up);
  });
  try {
    const w = localStorage.getItem("lct-pvw");
    if (w) $("preview").style.flexBasis = w + "px";
  } catch (e) {}

  /* ══════════════════════════════════════════════════════════
     Diff 보기 (오른쪽 패널을 미리보기와 공유한다)
     ══════════════════════════════════════════════════════════ */
  function renderDiffInto(box, data) {
    box.innerHTML = "";
    if (data.identical || !data.lines.length) {
      const n = el("div", "diff-empty");
      n.textContent = "변경 내용이 없습니다.";
      box.appendChild(n);
      return;
    }
    const wrap = el("div", "diff");
    for (const l of data.lines) {
      const row = el("div", "diff-row " + (l.t === "ctx" ? "ctx" : l.t));
      if (l.t === "gap") {
        row.textContent = l.s;
        wrap.appendChild(row);
        continue;
      }
      const ln = el("span", "ln");
      ln.textContent = l.t === "add" ? l.b : l.t === "del" ? l.a : l.b;
      const sign = el("span", "sign");
      sign.textContent = l.t === "add" ? "+" : l.t === "del" ? "−" : " ";
      const txt = el("span", "txt");
      txt.textContent = l.s;
      row.append(ln, sign, txt);
      wrap.appendChild(row);
    }
    box.appendChild(wrap);
    if (data.truncated) {
      const n = el("div", "diff-empty");
      n.textContent = "diff가 너무 길어 일부만 표시했습니다.";
      box.appendChild(n);
    }
  }

  function showDiff(title, data) {
    S.rightMode = "diff";
    $("preview").hidden = false;
    $("pvResize").hidden = false;
    $("preview").classList.remove("solo");
    $("pvHead").classList.add("diff-mode");
    $("pvReload").hidden = true;
    $("pvPop").hidden = true;
    const stat = data.added || data.removed
      ? `  <span class="diff-stat"><span class="plus">+${data.added}</span> `
        + `<span class="minus">−${data.removed}</span></span>`
      : "";
    $("pvTitle").innerHTML = "";
    $("pvTitle").textContent = title;
    if (stat) $("pvTitle").insertAdjacentHTML("beforeend", stat);
    renderDiffInto($("pvBody"), data);
    syncScroll();
  }

  function leaveDiffMode() {
    S.rightMode = "preview";
    $("pvHead").classList.remove("diff-mode");
    $("pvReload").hidden = false;
    $("pvPop").hidden = false;
  }

  /** 저장 전 편집 내용과 디스크를 비교한다. */
  async function showBufferDiff() {
    const t = activeTab();
    if (!t || t.previewOnly) return;
    try {
      const d = await jpost("/api/diff", { path: t.path, text: code.value });
      showDiff(t.name + " (저장 전 변경)", d);
    } catch (e) { toast(e.message, true); }
  }

  /** 에이전트가 이번 작업에서 바꾼 파일의 diff. */
  async function showJobDiff(jobId, relPath) {
    try {
      const d = await api("/api/jobs/" + jobId + "/diff?path=" + encodeURIComponent(relPath));
      showDiff(baseName(relPath) + " (에이전트 변경)", d);
    } catch (e) { toast(e.message, true); }
  }

  $("diffBtn").onclick = showBufferDiff;

  if (!window.LocalCoderEditorTools) {
    throw new Error("Editor productivity tools failed to load");
  }
  editorTools = window.LocalCoderEditorTools.init({
    $, el, api, jpost, toast, code, S, activeTab, openFile, showMenu, showDiff, baseName, copyText,
    closeTab, renderTabs, markActiveNode, reconcileOpenFiles,
  });

  // 편집기 우클릭: 클립보드 / 참조 / diff
  code.addEventListener("contextmenu", (ev) => {
    const t = activeTab();
    if (!t) return;
    ev.preventDefault();
    const hasSel = code.selectionStart !== code.selectionEnd;
    const menuPoint = { clientX: ev.clientX, clientY: ev.clientY };
    showMenu(ev, [
      { label: "복사", key: "Ctrl+C", disabled: !hasSel, action: () => editorTools.copySelection() },
      { label: "붙여넣기", key: "Ctrl+V", action: () => editorTools.pasteClipboard() },
      { sep: true },
      { label: "선택 영역을 에이전트에 참조", disabled: !hasSel, action: attachSelection },
      { label: "이 파일을 에이전트에 참조",
        action: () => { addRef({ path: t.path, kind: "file" }); toast("참조 추가 · " + t.name); } },
      { sep: true },
      { label: "열린 파일과 Diff…", disabled: S.tabs.filter((x) => !x.previewOnly && x.path !== t.path).length === 0,
        action: () => editorTools.showCompareMenu(menuPoint) },
      { label: "저장 전 변경 보기", action: showBufferDiff },
      { sep: true },
      { label: "상대 경로 복사", action: () => copyText(t.path, "경로가") },
    ]);
  });

  /* ── 에이전트가 바꾼 파일 목록 ─────────────────────────── */
  async function loadJobChanges(jobId) {
    let d;
    try { d = await api("/api/jobs/" + jobId + "/changes"); } catch (e) { return; }
    const box = $("changesList");
    box.innerHTML = "";
    if (!d.files.length) { $("changes").hidden = true; return; }

    $("changes").hidden = false;
    $("changesTitle").textContent = `변경된 파일 ${d.files.length}개`;
    for (const f of d.files) {
      const row = el("div", "chg " + (f.kind || "modified"));
      const k = el("span", "kind");
      k.textContent = f.kind === "created" ? "A" : f.kind === "deleted" ? "D" : "M";
      const nm = el("span", "nm");
      nm.textContent = f.path;
      nm.title = f.path;
      const st = el("span", "diff-stat");
      st.innerHTML = `<span class="plus">+${f.added}</span> <span class="minus">−${f.removed}</span>`;
      row.append(k, nm, st);
      row.onclick = () => {
        box.querySelectorAll(".chg.on").forEach((n) => n.classList.remove("on"));
        row.classList.add("on");
        showJobDiff(jobId, f.path);
      };
      box.appendChild(row);
    }
  }
  $("changesClose").onclick = () => { $("changes").hidden = true; };

  /* ══════════════════════════════════════════════════════════
     에이전트 참조(@파일 · @폴더 · 선택 영역)
     ══════════════════════════════════════════════════════════ */
  function refKey(r) {
    return r.kind === "selection" ? `${r.path}:${r.start}-${r.end}` : r.path;
  }

  function addRef(ref) {
    if (S.refs.some((r) => refKey(r) === refKey(ref))) return;
    S.refs.push(ref);
    renderRefs();
  }
  function removeRef(key) {
    S.refs = S.refs.filter((r) => refKey(r) !== key);
    renderRefs();
  }

  // 파일 여러 개를 연달아 참조로 붙이면 renderRefs 가 겹쳐 돈다.
  // 각각 비우고 → await → 각각 전체 목록을 다시 그리면 칩이 배로 늘어난다.
  // 세대 번호를 붙여 마지막 호출만 실제로 그리게 한다.
  let refRenderSeq = 0;

  async function renderRefs() {
    const seq = ++refRenderSeq;
    const box = $("refChips");
    box.hidden = !S.refs.length;
    if (!S.refs.length) { box.innerHTML = ""; return; }

    let info = {};
    try {
      const d = await jpost("/api/context/describe",
        { refs: S.refs.map((r) => r.path) });
      for (const it of d.refs) info[it.path] = it;
    } catch (e) { /* 서버가 없어도 칩은 보여 준다 */ }

    if (seq !== refRenderSeq) return;   // 더 최신 렌더가 이미 시작됐다
    box.innerHTML = "";

    for (const r of S.refs) {
      const meta = info[r.path] || {};
      const missing = meta.exists === false;
      const chip = el("div", "refchip" + (missing ? " missing" : ""));
      const kind = el("span", "rk");
      kind.textContent = r.kind === "dir" ? "DIR" : r.kind === "selection" ? "SEL" : "FILE";
      const nm = el("span", "rn");
      nm.textContent = r.kind === "selection" ? `${r.path}:${r.start}-${r.end}` : r.path;
      chip.title = missing ? nm.textContent + " (없음)" : nm.textContent;
      const x = el("span", "rx");
      x.textContent = "×";
      x.onclick = () => removeRef(refKey(r));
      chip.append(kind, nm, x);
      box.appendChild(chip);
    }
  }

  /** 편집기에서 드래그한 영역을 참조로 붙인다. */
  function attachSelection() {
    const t = activeTab();
    if (!t || t.previewOnly) return;
    const s = code.selectionStart, e = code.selectionEnd;
    if (s === e) { toast("먼저 코드를 선택하세요.", true); return; }
    const start = code.value.slice(0, s).split("\n").length;
    const end = code.value.slice(0, e).split("\n").length;
    addRef({ path: t.path, kind: "selection", start, end });
    toast(`선택 영역 첨부 · ${t.name}:${start}-${end}`);
  }

  /* ── @ 자동완성 ────────────────────────────────────────── */
  let mnItems = [], mnSel = 0, mnAt = -1;
  const mention = $("mention");

  const hideMention = () => { mention.hidden = true; mnAt = -1; };

  async function ensureIndex() {
    if (S.indexLoaded) return;
    try {
      const d = await api("/api/files/index");
      S.fileIndex = d.files;
      S.indexLoaded = true;
    } catch (e) { /* 무시 */ }
  }

  function renderMention(query) {
    const scored = [];
    for (const p of S.fileIndex) {
      const s = Math.max(fuzzy(query, baseName(p)) * 1.6, fuzzy(query, p));
      if (s > 0) scored.push({ p, s });
    }
    // 폴더도 후보에 넣는다(경로 앞부분에서 뽑아낸다).
    const dirs = new Set();
    for (const p of S.fileIndex) {
      const parts = p.split("/");
      for (let i = 1; i < parts.length; i++) dirs.add(parts.slice(0, i).join("/"));
    }
    for (const d of dirs) {
      const s = Math.max(fuzzy(query, baseName(d)) * 1.4, fuzzy(query, d));
      if (s > 0) scored.push({ p: d, s: s * 0.9, dir: true });
    }
    scored.sort((a, b) => b.s - a.s);
    mnItems = scored.slice(0, 40);
    mnSel = 0;

    mention.innerHTML = "";
    if (!mnItems.length) { hideMention(); return; }
    mnItems.forEach((it, i) => {
      const row = el("div", "mn" + (i === 0 ? " sel" : ""));
      const k = el("span", "mk"); k.textContent = it.dir ? "DIR" : "·";
      const nm = el("span", "mn-name"); nm.textContent = baseName(it.p);
      const dp = el("span", "mp"); dp.textContent = dirName(it.p);
      row.append(k, nm, dp);
      row.onclick = () => acceptMention(i);
      mention.appendChild(row);
    });
    mention.hidden = false;
  }

  function moveMention(delta) {
    const rows = mention.children;
    if (!mnItems.length) return;
    rows[mnSel] && rows[mnSel].classList.remove("sel");
    mnSel = (mnSel + delta + mnItems.length) % mnItems.length;
    rows[mnSel].classList.add("sel");
    rows[mnSel].scrollIntoView({ block: "nearest" });
  }

  function acceptMention(i) {
    const it = mnItems[i];
    if (!it || mnAt < 0) { hideMention(); return; }
    addRef({ path: it.p, kind: it.dir ? "dir" : "file" });
    // 프롬프트에서 @조각을 지운다(참조는 칩으로 남는다).
    const ta = $("prompt");
    const before = ta.value.slice(0, mnAt);
    const after = ta.value.slice(ta.selectionStart);
    ta.value = before + after;
    ta.selectionStart = ta.selectionEnd = before.length;
    hideMention();
    ta.focus();
  }

  $("prompt").addEventListener("keydown", (e) => {
    if (mention.hidden) return;
    if (e.key === "ArrowDown") { e.preventDefault(); e.stopImmediatePropagation(); moveMention(1); }
    else if (e.key === "ArrowUp") { e.preventDefault(); e.stopImmediatePropagation(); moveMention(-1); }
    else if (e.key === "Enter" || e.key === "Tab") {
      e.preventDefault(); e.stopImmediatePropagation(); acceptMention(mnSel);
    } else if (e.key === "Escape") {
      e.preventDefault(); e.stopImmediatePropagation(); hideMention();
    }
  });

  $("prompt").addEventListener("input", async () => {
    const ta = $("prompt");
    const upto = ta.value.slice(0, ta.selectionStart);
    const m = upto.match(/(^|\s)@([^\s@]*)$/);
    if (!m) { hideMention(); return; }
    mnAt = upto.length - m[2].length - 1;
    await ensureIndex();
    renderMention(m[2]);
  });

  /* ── 개발 도구 모듈: 터미널 / F5 / Python / Docker ───────────── */
  const {
    toggleTerminal, runActiveFile, syncRunButton, refreshPython, refreshDocker,
    openTerminal, adoptTask,
  } = window.LocalCoderDevtools.init({
    $, el, api, jpost, toast, activeTab, saveActive, extOf, showMenu, syncScroll, S,
  });

  /* ══════════════════════════════════════════════════════════
     빠른 열기 (Ctrl+P)
     ══════════════════════════════════════════════════════════ */
  let palSel = 0, palItems = [];

  function fuzzy(query, target) {
    if (!query) return 1;
    const q = query.toLowerCase(), t = target.toLowerCase();
    let qi = 0, score = 0, run = 0, lastHit = -1;
    for (let i = 0; i < t.length && qi < q.length; i++) {
      if (t[i] === q[qi]) {
        run = lastHit === i - 1 ? run + 1 : 0;
        score += 1 + run * 2 + (i === 0 || "/._-".includes(t[i - 1]) ? 3 : 0);
        lastHit = i; qi++;
      }
    }
    if (qi < q.length) return 0;
    return score + 40 / (1 + t.length);
  }

  function renderPalette(query) {
    const list = $("paletteList");
    const scored = [];
    for (const p of S.fileIndex) {
      const base = baseName(p);
      const s = Math.max(fuzzy(query, base) * 1.6, fuzzy(query, p));
      if (s > 0) scored.push({ p, s });
    }
    scored.sort((a, b) => b.s - a.s);
    palItems = scored.slice(0, 60).map((x) => x.p);
    palSel = 0;

    list.innerHTML = "";
    if (!palItems.length) {
      const e = el("div", "p-empty");
      e.textContent = S.fileIndex.length ? "일치하는 파일이 없습니다" : "파일 목록을 불러오는 중…";
      list.appendChild(e);
      return;
    }
    palItems.forEach((p, i) => {
      const row = el("div", "p-item" + (i === 0 ? " sel" : ""));
      const b = el("span", "pbadge"); b.textContent = "·";
      const nm = el("span", "pname"); nm.textContent = baseName(p);
      const dr = el("span", "pdir"); dr.textContent = dirName(p);
      row.append(b, nm, dr);
      row.onclick = () => { closePalette(); openFile(p); };
      list.appendChild(row);
    });
  }

  function movePalette(delta) {
    const rows = $("paletteList").children;
    if (!palItems.length) return;
    rows[palSel] && rows[palSel].classList.remove("sel");
    palSel = (palSel + delta + palItems.length) % palItems.length;
    const cur = rows[palSel];
    if (cur) { cur.classList.add("sel"); cur.scrollIntoView({ block: "nearest" }); }
  }

  async function openPalette() {
    $("paletteOverlay").classList.add("on");
    $("paletteInput").value = "";
    $("paletteInput").focus();
    renderPalette("");
    if (!S.indexLoaded) {
      try {
        const d = await api("/api/files/index");
        S.fileIndex = d.files; S.indexLoaded = true;
        if ($("paletteOverlay").classList.contains("on")) renderPalette($("paletteInput").value);
      } catch (e) { toast(e.message, true); }
    }
  }
  const closePalette = () => $("paletteOverlay").classList.remove("on");

  $("paletteInput").addEventListener("input", (e) => renderPalette(e.target.value.trim()));
  $("paletteInput").addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown") { e.preventDefault(); movePalette(1); }
    else if (e.key === "ArrowUp") { e.preventDefault(); movePalette(-1); }
    else if (e.key === "Enter") { e.preventDefault(); if (palItems[palSel]) { closePalette(); openFile(palItems[palSel]); } }
    else if (e.key === "Escape") closePalette();
  });
  $("paletteOverlay").onclick = (e) => { if (e.target === $("paletteOverlay")) closePalette(); };
  $("quickOpen").onclick = openPalette;
  $("refreshTree").onclick = () => { S.indexLoaded = false; refreshTree(); };

  /* ══════════════════════════════════════════════════════════
     작업 폴더 시트
     ══════════════════════════════════════════════════════════ */
  async function loadDir(path) {
    let d;
    try {
      d = await api("/api/fs/list?path=" + encodeURIComponent(path || "") +
                    "&hidden=" + ($("showHidden").checked ? "1" : "0"));
    } catch (e) { $("sheetErr").textContent = e.message; return; }

    $("sheetErr").textContent = "";
    S.browsing = d.path;
    $("pathInput").value = d.path;

    const dr = $("drives"); dr.innerHTML = "";
    (d.drives || []).forEach((x) => {
      const b = el("button", "drive"); b.textContent = x;
      b.onclick = () => loadDir(x); dr.appendChild(b);
    });

    const list = $("dirList"); list.innerHTML = "";
    if (!d.entries.length) {
      const e = el("div", "dempty"); e.textContent = "하위 폴더 없음"; list.appendChild(e);
    }
    for (const en of d.entries) {
      const row = el("div", "drow" + (en.is_project ? " proj" : ""));
      const ic = el("span", "dic");
      ic.innerHTML = '<svg viewBox="0 0 16 16"><path d="M1.5 4a1.5 1.5 0 0 1 1.5-1.5h3l1.5 1.5h4A1.5 1.5 0 0 1 13 5.5v6A1.5 1.5 0 0 1 11.5 13h-9A1.5 1.5 0 0 1 1 11.5V4z"/></svg>';
      const nm = el("span", "dname"); nm.textContent = en.name;
      row.append(ic, nm);
      if (en.marker) { const m = el("span", "dmark"); m.textContent = en.marker; row.appendChild(m); }
      row.onclick = () => loadDir(en.path);
      row.ondblclick = () => useFolder(en.path);
      list.appendChild(row);
    }
  }

  function renderRecent(list) {
    const box = $("recent"); box.innerHTML = "";
    (list || []).forEach((it) => {
      const chip = el("button", "rchip" + (it.exists ? "" : " gone"));
      const nm = el("span", "rname"); nm.textContent = it.name || it.path;
      chip.appendChild(nm); chip.title = it.path;
      const x = el("span", "rx"); x.textContent = "×";
      x.onclick = async (ev) => {
        ev.stopPropagation();
        try { renderRecent((await jpost("/api/root/forget", { path: it.path })).recent); }
        catch (e) { toast(e.message, true); }
      };
      chip.appendChild(x);
      chip.onclick = () => useFolder(it.path);
      box.appendChild(chip);
    });
  }

  async function useFolder(path) {
    const dirty = S.tabs.filter((t) => !t.saved);
    if (dirty.length && !confirm("저장하지 않은 파일 " + dirty.length + "개가 있습니다. 폴더를 바꿀까요?")) return;
    try {
      const d = await jpost("/api/root", { path, profile: $("profile").value });
      applyRoot(d.root);
      renderRecent(d.recent);
      $("folderOverlay").classList.remove("on");

      S.tabs = []; S.active = null; S.treeOpen.clear();
      S.fileIndex = []; S.indexLoaded = false;
      renderTabs();
      $("editor").hidden = true; $("editorStatus").hidden = true; $("emptyState").hidden = false;
      $("pvToggle").disabled = true;
      await refreshTree();
      await restoreSession();          // 그 폴더에서 마지막에 열어 두었던 탭
      await restoreChat();
      refreshPython(); refreshDocker();
      toast("작업 폴더: " + d.root.name);
    } catch (e) { $("sheetErr").textContent = e.message; }
  }

  function applyRoot(info) {
    S.root = info.path;
    S.rootName = info.name;
    $("folderName").textContent = info.name;
    $("folderChip").title = info.path;
    $("sbRoot").textContent = info.path;
    $("rootPathFoot").textContent = info.path;
    $("rootPathFoot").title = info.path;
  }

  $("folderChip").onclick = async () => {
    $("folderOverlay").classList.add("on");
    $("sheetErr").textContent = "";
    loadDir(S.root);
    try { renderRecent((await api("/api/root")).recent); } catch (e) {}
  };
  $("folderClose").onclick = () => $("folderOverlay").classList.remove("on");
  $("folderOverlay").onclick = (e) => { if (e.target === $("folderOverlay")) $("folderOverlay").classList.remove("on"); };
  $("goBtn").onclick = () => loadDir($("pathInput").value.trim());
  $("pathInput").onkeydown = (e) => { if (e.key === "Enter") loadDir($("pathInput").value.trim()); };
  $("useBtn").onclick = () => useFolder($("pathInput").value.trim() || S.browsing);
  $("showHidden").onchange = () => loadDir(S.browsing);
  $("upBtn").onclick = async () => {
    try {
      const d = await api("/api/fs/list?path=" + encodeURIComponent(S.browsing || ""));
      loadDir(d.parent == null ? "" : d.parent);
    } catch (e) { $("sheetErr").textContent = e.message; }
  };

  /* ══════════════════════════════════════════════════════════
     에이전트
     ══════════════════════════════════════════════════════════ */
  function restoreChatItems(items) {
    $("chat").innerHTML = "";
    stepBox = null;
    S.streamBubble = null;
    for (const it of items || []) {
      if (it.type === "user") addMsg("user", "나", it.text || "");
      else if (it.type === "ai") addMsg("ai", it.who || "모델", it.text || "");
      else if (it.type === "steps") {
        const box = addSteps();
        for (const s of it.steps || []) {
          addStep(box, s.cls || "ok", s.icon || "✓", s.name || "", s.detail || "");
        }
      }
    }
  }

  async function restoreChat() {
    try {
      const d = await api("/api/chat");
      restoreChatItems(d.items || []);
      $("agentHint").textContent = (d.items && d.items.length)
        ? "이전 대화를 이어서 합니다"
        : "준비됨";
    } catch (e) {
      $("chat").innerHTML = "";
    }
  }

  function addMsg(kind, who, text) {
    const m = el("div", "msg " + kind);
    const w = el("div", "who"); w.textContent = who;
    const b = el("div", "bubble"); b.textContent = text || "";
    m.append(w, b);
    $("chat").appendChild(m);
    $("chat").scrollTop = $("chat").scrollHeight;
    return b;
  }
  function addSteps() {
    const box = el("div", "steps");
    $("chat").appendChild(box);
    return box;
  }
  function addStep(box, cls, icon, name, detail) {
    const s = el("div", "step " + cls);
    const i = el("span", "st-ic"); i.textContent = icon;
    const n = el("span", "st-name"); n.textContent = name;
    const d = el("span", "st-detail"); d.textContent = detail || "";
    s.append(i, n, d);
    box.appendChild(s);
    $("chat").scrollTop = $("chat").scrollHeight;
    return s;
  }

  function stopLlmUiClock() {
    if (S.llmUiTimer) { clearInterval(S.llmUiTimer); S.llmUiTimer = null; }
  }

  function llmWaitingText(sec) {
    const followup = S.llmUiStep > 1;
    if (sec >= 70) return "응답 지연 확인 중";
    if (sec >= 35) return "고난도 분석 중";
    if (sec >= 15) return followup ? "도구 결과 분석 중" : "컨텍스트 분석 중";
    if (sec >= 5) return followup ? "다음 단계 판단 중" : "첫 토큰 준비 중";
    return "응답 대기";
  }

  function paintLlmStatus() {
    const row = S.llmStatusStep;
    if (!row || !S.llmUiStartedAt) return;
    const localElapsed = Math.max(0, (Date.now() - S.llmUiStartedAt) / 1000);
    const sec = Math.max(localElapsed, Number(S.llmUiBackendElapsed || 0));
    const idle = Math.max(0, Number(S.llmUiIdleSec || 0));
    const phaseMap = {
      connected: "연결됨", stream: "생성 중", reasoning: "추론 중",
      // 서버가 도구 호출 인자를 끝까지 버퍼링하므로 이 구간은
      // 몇 분씩 아무 데이터도 오지 않는 게 정상이다.
      content: "답변 생성", tool: "파일 작성 중", done: "완료"
    };
    const phase = S.llmUiPhase === "waiting"
      ? llmWaitingText(sec)
      : (phaseMap[S.llmUiPhase] || "처리 중");

    let detail = Math.floor(sec) + "초 · " + phase;
    // 도구 구간의 침묵은 정상이므로 "마지막 데이터 N초 전"을 띄우지 않는다.
    if (idle >= 30 && S.llmUiPhase !== "tool") {
      detail += " · 마지막 데이터 " + Math.floor(idle) + "초 전";
    }
    row.querySelector(".st-detail").textContent = detail;
    row.dataset.phase = S.llmUiPhase || "waiting";

    row.classList.remove("slow");
    const trulySlow = idle >= 60 || (S.llmUiPhase === "waiting" && sec >= 80);
    if (trulySlow) {
      row.classList.remove("run");
      row.classList.add("warn");
      row.querySelector(".st-ic").textContent = "△";
    } else {
      row.classList.remove("warn");
      row.classList.add("run");
      row.querySelector(".st-ic").textContent = "◌";
      if (S.llmUiPhase === "waiting" && sec >= 25) row.classList.add("slow");
    }
  }

  function startLlmUiClock(step, model) {
    stopLlmUiClock();
    S.llmUiStartedAt = Date.now();
    S.llmUiBackendElapsed = 0;
    S.llmUiLastStatusAt = 0;
    S.llmUiPhase = "waiting";
    S.llmUiIdleSec = 0;
    S.llmUiStep = Number(step || 0);
    S.llmUiModel = model || "";
    paintLlmStatus();
    // SSE heartbeat가 잠시 늦어져도 0초에 멈춰 보이지 않도록 브라우저 자체 시계를 쓴다.
    S.llmUiTimer = setInterval(paintLlmStatus, 500);
  }

  let stepBox = null;
  const fmt = (n, d) => (n == null ? "—" : Number(n).toFixed(d == null ? 2 : d));

  function renderModelMetrics(m) {
    if (!m) return;
    S.activeModelId = m.model_id || S.activeModelId;
    const label = m.model_id === "qwen38" ? "Qwen3.8" : m.model_id === "coder" ? "Coder" : (m.model_id || "모델");
    const ttft = m.avg_ttft_sec == null ? "—" : fmt(m.avg_ttft_sec) + "s";
    const tps = m.avg_tok_per_sec == null ? "—" : fmt(m.avg_tok_per_sec, 1) + " tok/s";
    $("mPerfModel").textContent = `${label} 평균 · TTFT ${ttft} · ${tps} · ${m.llm_calls || 0}회`;
    $("mPerfModel").title = `완료 작업 ${m.job_ok || 0}/${m.jobs || 0} · 평균 작업 ${m.avg_job_elapsed_sec == null ? "—" : fmt(m.avg_job_elapsed_sec, 1) + "s"}`;
  }

  async function loadModelMetrics() {
    try {
      const d = await api("/api/metrics/models");
      const all = (d && d.models) || {};
      let m = null;
      if (S.modelMode && S.modelMode !== "auto") m = all[S.modelMode];
      if (!m) {
        const vals = Object.values(all);
        vals.sort((a, b) => Number((b.last || {}).at || 0) - Number((a.last || {}).at || 0));
        m = vals[0];
      }
      if (m) renderModelMetrics(m);
    } catch (e) {}
  }

  /* ── 에이전트 작업 중 탐색기/편집기 실시간 반영 ─────────── */
  let liveTimer = null;
  const livePaths = new Set();

  function scheduleLiveRefresh(path) {
    if (path) livePaths.add(path);
    clearTimeout(liveTimer);
    // 연속 변경을 모아 한 번에 갱신한다(트리를 매번 다시 그리지 않기 위해).
    liveTimer = setTimeout(async () => {
      const touched = [...livePaths];
      livePaths.clear();
      await refreshTree();
      for (const p of touched) await reloadTabIfOpen(p);
      if (!touched.length) reconcileOpenFiles();
    }, 350);
  }

  /** 에이전트가 바꾼 파일이 열려 있으면 편집기 내용도 즉시 따라간다. */
  async function reloadTabIfOpen(relPath) {
    const t = tabOf(relPath);
    if (!t) return;
    if (!t.saved) { toast(t.name + ": 에이전트가 수정함(편집 중이라 유지)", true); return; }
    try {
      const d = await api("/api/files/read?path=" + encodeURIComponent(relPath));
      t.content = d.content; t.buffer = d.content; t.mtime = d.mtime; t.revision = d.revision;
      t.lang = d.lang; t.newline = d.newline; t.bom = !!d.bom;
      if (t.path === S.active) {
        const pos = code.selectionStart, top = code.scrollTop;
        if (code.setLanguage) code.setLanguage(d.lang, t.path);
        code.value = d.content;
        paintGutter(); paintHighlight();
        code.selectionStart = code.selectionEnd = Math.min(pos, d.content.length);
        code.scrollTop = top;
        if (S.previewOn && S.rightMode === "preview") renderPreview();
      }
    } catch (e) { /* 삭제됐을 수 있다 */ }
  }

  /** 방금 바뀐 파일을 트리에서 잠깐 강조한다. */
  function markLiveChange(path, kind) {
    const info = S.nodeEls.get(path);
    if (!info) return;
    info.row.classList.remove("chg-flash");
    void info.row.offsetWidth;          // 애니메이션 재시작
    info.row.classList.add("chg-flash");
    info.row.dataset.chgKind = kind || "modified";
  }

  function onEvent(e) {
    if (e.type === "agent_start") {
      stepBox = addSteps();
    } else if (e.type === "model_switch") {
      if (e.model_id) S.activeModelId = e.model_id;
      if (!stepBox) stepBox = addSteps();
      const ms = addStep(stepBox, "warn", "◐", "모델", e.message || e.model_id || "");
      ms.classList.add("model-step");
    } else if (e.type === "agent_state") {
      const st = e.state || {};
      if (S.job) {
        const sec = Number(st.elapsed_sec || 0);
        const current = st.current_step || "작업 중";
        $("agentHint").textContent = current + (sec > 0 ? ` · ${sec.toFixed(1)}초` : "");
      }
      S.recoveryCount = Number(st.recovery_count || S.recoveryCount || 0);
      $("mRecovery").textContent = `복구 ${S.recoveryCount}`;
      if (st.last_recovery) $("mRecovery").title = st.last_recovery;
    } else if (e.type === "llm_start") {
      $("mStep").textContent = e.step;
      S.streamBubble = null;
      if (!stepBox) stepBox = addSteps();
      const is38 = (e.model || "").includes("3.8");
      const label = is38 ? `Qwen3.8 분석 · ${e.step}단계` : `모델 분석 · ${e.step}단계`;
      S.llmStatusStep = addStep(stepBox, "run", "◌", label, "0초 · 응답 대기");
      S.llmStatusStep.classList.add("llm-step");
      startLlmUiClock(e.step, e.model || "");
    } else if (e.type === "llm_status") {
      if (!S.llmStatusStep) {
        if (!stepBox) stepBox = addSteps();
        S.llmStatusStep = addStep(stepBox, "run", "◌", "모델 분석", "");
        S.llmStatusStep.classList.add("llm-step");
        startLlmUiClock(e.step, e.model || "");
      }
      S.llmUiBackendElapsed = Math.max(S.llmUiBackendElapsed, Number(e.elapsed_sec || 0));
      S.llmUiIdleSec = Math.max(0, Number(e.idle_sec || 0));
      S.llmUiPhase = e.phase || "waiting";
      S.llmUiLastStatusAt = Date.now();
      paintLlmStatus();
    } else if (e.type === "llm_delta") {
      if (!S.streamBubble) {
        S.streamBubble = addMsg("ai", "모델", "");
        S.streamBubble.classList.add("streaming");
        stepBox = null;
      }
      S.streamBubble.textContent += e.text;
      $("chat").scrollTop = $("chat").scrollHeight;
    } else if (e.type === "llm_abort") {
      stopLlmUiClock();
      if (S.llmStatusStep) {
        S.llmStatusStep.classList.remove("run");
        S.llmStatusStep.classList.add("warn");
        S.llmStatusStep.querySelector(".st-ic").textContent = "△";
        S.llmStatusStep.querySelector(".st-detail").textContent = e.message || "응답 중단";
        S.llmStatusStep = null;
      }
    } else if (e.type === "llm_end") {
      stopLlmUiClock();
      if (S.streamBubble) S.streamBubble.classList.remove("streaming");
      if (S.llmStatusStep) {
        S.llmStatusStep.classList.remove("run", "warn");
        S.llmStatusStep.classList.add("ok");
        S.llmStatusStep.querySelector(".st-ic").textContent = "✓";
        const elapsed = e.elapsed_sec == null ? "" : fmt(e.elapsed_sec) + "s";
        S.llmStatusStep.querySelector(".st-detail").textContent = elapsed || "완료";
        S.llmStatusStep = null;
      }
      if (e.ttft_sec != null) $("mTtft").textContent = fmt(e.ttft_sec) + "s";
      if (e.tok_per_sec) $("mTps").textContent = fmt(e.tok_per_sec, 1);
    } else if (e.type === "model_metrics") {
      renderModelMetrics(e.metrics || {});
      if (e.job_elapsed_sec != null) $("mWall").textContent = fmt(e.job_elapsed_sec, 1) + "s";
    } else if (e.type === "recovery") {
      S.recoveryCount = Math.max(S.recoveryCount, Number(e.attempt || 0));
      $("mRecovery").textContent = `복구 ${S.recoveryCount}`;
      $("mRecovery").title = e.message || "";
      S.lastRecoveryMessage = e.message || "";
      if (!stepBox) stepBox = addSteps();
      const kind = e.kind === "truncation" ? "출력 잘림 복구" : e.kind === "stall" ? "응답 지연 복구" : "반복 루프 복구";
      addStep(stepBox, "warn", "↻", kind, e.message || "재시도");
    } else if (e.type === "file_generation_start") {
      if (!stepBox) stepBox = addSteps();
      const s = addStep(stepBox, "run", "◌", "파일 생성", `${e.path || ""} · 스트리밍 시작`);
      s.classList.add("file-generation-step");
    } else if (e.type === "file_generation_chunk_start") {
      const rows = stepBox ? stepBox.querySelectorAll('.file-generation-step') : [];
      const s = rows.length ? rows[rows.length - 1] : null;
      if (s) {
        const kb = (Number(e.chars || 0) / 1024).toFixed(1);
        const chunk = Number(e.chunk || 1);
        const maxChunks = Number(e.max_chunks || 1);
        s.querySelector(".st-detail").textContent = `${e.path || ""} · ${chunk}/${maxChunks} 청크 · ${kb} KB 누적`;
      }
    } else if (e.type === "file_generation_continue") {
      const rows = stepBox ? stepBox.querySelectorAll('.file-generation-step') : [];
      const s = rows.length ? rows[rows.length - 1] : null;
      if (s) {
        const kb = (Number(e.chars || 0) / 1024).toFixed(1);
        const nextChunk = Number(e.continuation || 0) + 1;
        s.querySelector(".st-detail").textContent = `${e.path || ""} · ${kb} KB 보존 · ${nextChunk}번째 청크 준비`;
      }
    } else if (e.type === "file_generation_progress") {
      const rows = stepBox ? stepBox.querySelectorAll('.file-generation-step') : [];
      const s = rows.length ? rows[rows.length - 1] : null;
      if (s) s.querySelector(".st-detail").textContent = `${e.path || ""} · ${(Number(e.chars || 0) / 1024).toFixed(1)} KB 생성`;
    } else if (e.type === "file_generation_end") {
      const rows = stepBox ? stepBox.querySelectorAll('.file-generation-step') : [];
      const s = rows.length ? rows[rows.length - 1] : null;
      if (s) {
        s.classList.remove("run"); s.classList.add("ok");
        s.querySelector(".st-ic").textContent = "✓";
        s.querySelector(".st-detail").textContent = `${e.path || ""} · ${(Number(e.chars || 0) / 1024).toFixed(1)} KB`;
      }
    } else if (e.type === "tool_start") {
      if (!stepBox) stepBox = addSteps();
      const args = e.args || {};
      const detail = args.path || args.query || args.command || JSON.stringify(args).slice(0, 60);
      const s = addStep(stepBox, "run", "◌", e.tool, detail);
      s.classList.add("tool-step");
      s.dataset.pending = "1";
      if (e.tool_event_id) {
        s.dataset.toolEventId = e.tool_event_id;
        S.toolSteps.set(e.tool_event_id, s);
      }
    } else if (e.type === "tool_end") {
      let pend = e.tool_event_id ? S.toolSteps.get(e.tool_event_id) : null;
      if (!pend) pend = stepBox && stepBox.querySelector('.step[data-pending="1"]');
      if (pend) {
        delete pend.dataset.pending;
        if (e.tool_event_id) S.toolSteps.delete(e.tool_event_id);
        pend.classList.remove("run");
        pend.classList.add(e.ok ? "ok" : "fail");
        pend.querySelector(".st-ic").textContent = e.ok ? "✓" : "✕";
        const d = pend.querySelector(".st-detail");
        const elapsed = e.elapsed_sec == null ? "" : fmt(e.elapsed_sec, e.elapsed_sec < 1 ? 2 : 1) + "s";
        if (elapsed) d.textContent = (d.textContent ? d.textContent + " · " : "") + elapsed;
      }
    } else if (e.type === "plan_ready") {
      window.dispatchEvent(new CustomEvent("lct:plan-ready", { detail: e }));
    } else if (e.type === "test_suggestions") {
      window.dispatchEvent(new CustomEvent("lct:test-suggestions", { detail: e }));
    } else if (e.type === "checkpoint_created") {
      window.dispatchEvent(new CustomEvent("lct:checkpoint-created", { detail: e }));
    } else if (e.type === "worktree_started") {
      S.jobIsolated = true;
      window.dispatchEvent(new CustomEvent("lct:worktree-started", { detail: e }));
      if (!stepBox) stepBox = addSteps();
      addStep(stepBox, "warn", "⑂", "Worktree 격리", e.message || e.path || "격리 작업 시작");
    } else if (e.type === "worktree_ready") {
      window.dispatchEvent(new CustomEvent("lct:worktree-ready", { detail: e }));
      if (!stepBox) stepBox = addSteps();
      addStep(stepBox, "ok", "✓", "Worktree 검토 준비", `${Number(e.changed_files || 0)}개 파일 · Apply 전 메인 폴더 미변경`);
    } else if (e.type === "worktree_discarded") {
      window.dispatchEvent(new CustomEvent("lct:worktree-discarded", { detail: e }));
    } else if (e.type === "verification_start" || e.type === "verification_end" || e.type === "verification_repair" || e.type === "verification_complete" || e.type === "verification_summary" || e.type === "verification_skipped") {
      window.dispatchEvent(new CustomEvent("lct:verification", { detail: e }));
      if (!stepBox) stepBox = addSteps();
      if (e.type === "verification_start") addStep(stepBox, "run", "◌", "자동 검증", e.command || "검증 실행");
      else if (e.type === "verification_end") addStep(stepBox, e.ok ? "ok" : "fail", e.ok ? "✓" : "✕", "검증 결과", `${e.command || ""} · ${e.ok ? "PASS" : "FAIL"}`);
      else if (e.type === "verification_repair") addStep(stepBox, "warn", "↻", "자동 수정", e.message || "검증 실패 수정");
      else if (e.type === "verification_complete") addStep(stepBox, e.status === "passed" ? "ok" : e.status === "skipped" ? "warn" : "fail", e.status === "passed" ? "✓" : e.status === "skipped" ? "△" : "✕", "자동 검증 완료", `${e.status || ""} · 수정 ${Number(e.repair_rounds || 0)}회`);
    } else if (e.type === "agent_end") {
      stopLlmUiClock();
      if (S.streamBubble) S.streamBubble.classList.remove("streaming");
      else if (e.answer) addMsg("ai", "모델", e.answer);
      S.llmStatusStep = null;
    } else if (e.type === "file_changed") {
      S.agentChanged.set(e.path, e.kind);
      if (!S.jobIsolated) {
        markLiveChange(e.path, e.kind);
        scheduleLiveRefresh(e.path);
      }
    } else if (e.type === "tree_dirty") {
      if (!S.jobIsolated) scheduleLiveRefresh(null);
    } else if (e.type === "tool_denied") {
      if (!stepBox) stepBox = addSteps();
      addStep(stepBox, "warn", "⊘", "권한 차단", e.message || `${e.tool || "도구"} 사용이 차단되었습니다.`);
    } else if (e.type === "cancel_requested") {
      if (!stepBox) stepBox = addSteps();
      addStep(
        stepBox, "warn", "■", "취소 요청",
        e.message || (e.buffered_tool ? "버퍼링된 도구 응답 종료 대기 중" : "현재 응답 중단 중")
      );
      $("agentHint").textContent = e.buffered_tool
        ? "취소 요청됨 · 도구 응답 종료 대기(파일은 아직 반영되지 않음)"
        : "취소 요청됨 · 응답 중단 중";
    } else if (e.type === "warning") {
      if (e.message && e.message === S.lastRecoveryMessage) { S.lastRecoveryMessage = ""; return; }
      if (!stepBox) stepBox = addSteps();
      addStep(stepBox, "warn", "△", "주의", e.message);
    } else if (e.type === "error") {
      stopLlmUiClock();
      S.llmStatusStep = null;
      if (!stepBox) stepBox = addSteps();
      addStep(stepBox, "err", "!", "오류", e.message);
    }
  }

  function finishJob(msg) {
    stopLlmUiClock();
    if (S.es) { S.es.close(); S.es = null; }
    if (S.wallTimer) { clearInterval(S.wallTimer); S.wallTimer = null; }
    if (S.streamBubble) S.streamBubble.classList.remove("streaming");
    $("runBtn").disabled = false;
    $("stopBtn").disabled = true;
    $("modelMode").disabled = false;
    $("agentHint").textContent = msg;
    const finished = S.job;
    S.job = null;
    S.jobIsolated = false;
    refreshTree();
    reconcileOpenFiles();
    if (finished) loadJobChanges(finished);
  }

  async function runAgent(runMode, overridePrompt, approvedPlan) {
    const mode = runMode === "plan" ? "plan" : "apply";
    const prompt = String(overridePrompt || $("prompt").value || "").trim();
    if (!prompt) { $("prompt").focus(); return; }
    const requestPrompt = approvedPlan
      ? prompt + "\n\n[승인된 계획]\n" + approvedPlan + "\n\n위 계획을 현재 코드 상태를 다시 확인하며 적용해."
      : prompt;

    const refNote = S.refs.length
      ? "\n\n참조: " + S.refs.map((r) =>
          r.kind === "selection" ? `${r.path}:${r.start}-${r.end}` : r.path).join(", ")
      : "";
    addMsg("user", mode === "plan" ? "계획 요청" : "나", prompt + refNote);
    if (!overridePrompt) $("prompt").value = "";
    $("prompt").style.height = "";
    $("runBtn").disabled = true;
    $("stopBtn").disabled = false;
    $("modelMode").disabled = true;
    $("mTtft").textContent = "—"; $("mTps").textContent = "—"; $("mStep").textContent = "0";
    S.recoveryCount = 0; S.lastRecoveryMessage = ""; $("mRecovery").textContent = "복구 0"; $("mRecovery").title = "";
    S.toolSteps.clear();
    stopLlmUiClock();
    S.streamBubble = null; S.llmStatusStep = null; stepBox = null;
    S.agentChanged.clear();
    $("changes").hidden = true;
    S.t0 = Date.now();
    S.wallTimer = setInterval(
      () => { $("mWall").textContent = ((Date.now() - S.t0) / 1000).toFixed(1) + "s"; }, 100);

    let d;
    S.jobIsolated = mode === "apply" && !!S.worktreeEnabled;
    try {
      d = await jpost("/api/jobs", {
        prompt: requestPrompt, root: S.root, profile: $("profile").value,
        model: $("modelMode").value, run_mode: mode,
        worktree: S.jobIsolated,
        auto_verify: !!S.autoVerify,
        refs: S.refs.map((r) => ({ path: r.path, kind: r.kind, start: r.start, end: r.end })),
      });
    } catch (e) { finishJob("실패: " + e.message); return; }

    S.job = d.id;
    S.lastJob = d.id;
    S.refs = [];
    renderRefs();
    $("agentHint").textContent = "작업 중…";
    S.es = new EventSource("/api/jobs/" + d.id + "/stream");
    S.es.addEventListener("evt", (ev) => onEvent(JSON.parse(ev.data)));
    S.es.addEventListener("tick", (ev) => {
      const tick = JSON.parse(ev.data);
      if (tick.job_elapsed_sec != null) $("mWall").textContent = fmt(tick.job_elapsed_sec, 1) + "s";
      if (tick.llm_elapsed_sec != null && S.llmStatusStep) {
        S.llmUiBackendElapsed = Math.max(S.llmUiBackendElapsed, Number(tick.llm_elapsed_sec));
        if (tick.phase) S.llmUiPhase = tick.phase;
        paintLlmStatus();
      }
    });
    S.es.addEventListener("end", (ev) => {
      const r = JSON.parse(ev.data);
      finishJob(r.status === "error" ? "오류: " + (r.error || "") : "완료");
    });
    S.es.onerror = () => { if (S.es && S.es.readyState === 2) finishJob("연결 종료"); };
  }

  $("runBtn").onclick = () => runAgent("apply");
  $("stopBtn").onclick = async () => {
    if (!S.job) return;
    $("stopBtn").disabled = true;
    $("agentHint").textContent = "취소 요청 전송 중…";
    try {
      const r = await jpost("/api/jobs/" + S.job + "/cancel", {});
      $("agentHint").textContent = r.buffered_tool
        ? "취소 요청됨 · 모델의 버퍼링된 도구 응답 종료 대기(파일은 아직 반영되지 않음)"
        : "취소 요청됨 · 현재 응답 중단 중";
    } catch (e) {
      $("agentHint").textContent = "취소 요청 실패: " + (e.message || e);
    }
  };
  $("clearChat").onclick = async () => {
    if (S.job) { toast("작업 중에는 대화를 지울 수 없습니다", true); return; }
    $("chat").innerHTML = "";
    stepBox = null;
    S.streamBubble = null;
    try { await jpost("/api/chat/clear", {}); } catch (e) {}
    $("agentHint").textContent = "새 대화";
  };
  $("modelMode").onchange = async () => {
    const mode = $("modelMode").value;
    S.modelMode = mode;
    try {
      await jpost("/api/models/select", { mode });
      await jpost("/api/root", { path: S.root, profile: $("profile").value, model: mode });
    } catch (e) {}
    if (mode === "coder" || mode === "qwen38") {
      $("agentHint").textContent = mode === "qwen38"
        ? "Qwen3.8로 전환합니다. 32GB에서는 Coder가 내려갑니다."
        : "Coder로 전환합니다.";
      try { await jpost("/api/models/ensure", { id: mode }); }
      catch (e) { toast(e.message || "모델 전환 실패", true); }
    } else {
      $("agentHint").textContent = "Auto: 지금 올라간 모델을 유지합니다. 전환은 Coder/Qwen3.8을 고르세요.";
    }
    pollStatus();
    loadModelMetrics();
  };
  $("prompt").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); runAgent(); }
  });
  $("prompt").addEventListener("input", (e) => {
    e.target.style.height = "auto";
    e.target.style.height = Math.min(e.target.scrollHeight, 220) + "px";
  });
  $("profile").onchange = () => {
    jpost("/api/root", { path: S.root, profile: $("profile").value }).catch(() => {});
  };

  /* ══════════════════════════════════════════════════════════
     패널 토글 · 스플리터 · 단축키
     ══════════════════════════════════════════════════════════ */
  const body = $("body");
  const narrow = () => window.matchMedia("(max-width: 860px)").matches;

  $("toggleSidebar").onclick = () => {
    if (narrow()) { body.classList.toggle("show-side"); body.classList.remove("show-agent"); return; }
    body.classList.toggle("no-side");
    $("toggleSidebar").classList.toggle("off", body.classList.contains("no-side"));
  };
  $("toggleAgent").onclick = () => {
    if (narrow()) { body.classList.toggle("show-agent"); body.classList.remove("show-side"); return; }
    body.classList.toggle("no-agent");
    $("toggleAgent").classList.toggle("off", body.classList.contains("no-agent"));
  };

  function makeSplitter(node, varName, min, max, fromRight) {
    node.addEventListener("mousedown", (e) => {
      e.preventDefault();
      const move = (ev) => {
        const rect = body.getBoundingClientRect();
        let w = fromRight ? rect.right - ev.clientX : ev.clientX - rect.left;
        w = Math.max(min, Math.min(max, w));
        body.style.setProperty(varName, w + "px");
        try { localStorage.setItem("lct" + varName, w); } catch (er) {}
      };
      const up = () => {
        document.removeEventListener("mousemove", move);
        document.removeEventListener("mouseup", up);
        document.body.style.cursor = "";
        syncScroll();
      };
      document.body.style.cursor = "col-resize";
      document.addEventListener("mousemove", move);
      document.addEventListener("mouseup", up);
    });
  }
  makeSplitter($("splitL"), "--w-side", 170, 460, false);
  makeSplitter($("splitR"), "--w-agent", 280, 640, true);
  try {
    const a = localStorage.getItem("lct--w-side"), b = localStorage.getItem("lct--w-agent");
    if (a) body.style.setProperty("--w-side", a + "px");
    if (b) body.style.setProperty("--w-agent", b + "px");
  } catch (e) {}

  const typingInField = () => {
    const a = document.activeElement;
    return a && (a.tagName === "INPUT" || a.tagName === "TEXTAREA");
  };

  document.addEventListener("keydown", (e) => {
    const mod = e.ctrlKey || e.metaKey;
    // Ctrl+` 는 어디서든 터미널을 토글한다.
    if (mod && (e.key === "`" || e.code === "Backquote")) {
      e.preventDefault(); toggleTerminal(); return;
    }
    // F5는 편집기에 포커스가 있을 때가 정상 상황이므로 입력칸이라고 막지 않는다.
    if (e.key === "F5") { e.preventDefault(); runActiveFile(); return; }
    if (!mod) {
      if (e.key === "Escape") {
        hideMenu();
        closePalette();
        $("folderOverlay").classList.remove("on");
        return;
      }
      // 탐색기 항목 단축키는 입력 중이 아닐 때만 동작한다.
      if (typingInField()) return;
      const info = S.selected && S.nodeEls.get(S.selected);
      if (!info) return;
      if (e.key === "F2") { e.preventDefault(); renameEntry(info.entry); }
      else if (e.key === "Delete") { e.preventDefault(); deleteEntry(info.entry); }
      return;
    }
    const k = e.key.toLowerCase();
    if (k === "p") { e.preventDefault(); openPalette(); }
    else if (k === "s") { e.preventDefault(); saveActive(); }
    else if (k === "b") { e.preventDefault(); $("toggleSidebar").click(); }
    else if (k === "w" && S.active) { e.preventDefault(); closeTab(S.active); }
  });

  window.addEventListener("beforeunload", (e) => {
    if (S.tabs.some((t) => !t.saved)) { e.preventDefault(); e.returnValue = ""; }
  });

  /* ══════════════════════════════════════════════════════════
     서버 상태 폴링 · 부팅
     ══════════════════════════════════════════════════════════ */
  function modelBar(d) {
    const names = { coder: "Coder 30B", qwen38: "Qwen3.8 27B", auto: "Auto" };
    const mode = d.model_mode || S.modelMode || "auto";
    const loaded = d.loaded_id || "";
    const loadedText = names[loaded] || d.loaded_label || d.model || "—";
    if (d.switching) {
      const target = names[d.target_id] || d.target_id || "모델";
      return { text: loadedText + " → " + target + "…", tip: "32GB라 한 모델만 올립니다. 전환 중입니다." };
    }
    if (mode === "auto") {
      return {
        text: "Auto · " + loadedText,
        tip: "Auto는 요청마다 고릅니다. 지금 GPU에 올라간 것은 " + loadedText + " 하나입니다. 병행하지 않습니다.",
      };
    }
    if (mode && loaded && mode !== loaded) {
      return {
        text: (names[mode] || mode) + " 예약 · " + loadedText,
        tip: "드롭다운은 다음 모델이고, 지금은 " + loadedText + "가 올라가 있습니다. 동시에 두 모델을 올리지 않습니다.",
      };
    }
    return { text: loadedText, tip: "지금 GPU에 올라간 모델입니다. 32GB에서는 한 개만 상주합니다." };
  }

  async function pollStatus() {
    try {
      const d = await api("/api/status");
      $("srvDot").className = "dot " + (d.state === "ready" ? "ok" : d.state === "loading" ? "warn" : "bad");
      $("srvText").textContent = d.message;
      $("srvPill").title = d.message;
      $("ovmsPort").value = d.ovms_port || 8000;
      $("uiPort").value = d.ui_port || location.port || 8765;
      if (d.preview_port) S.previewOrigin = `http://127.0.0.1:${d.preview_port}`;
      $("serverPid").textContent = `Web UI PID ${d.ui_pid || "—"}`;
      const bar = modelBar(d);
      $("sbModel").textContent = bar.text;
      $("sbModel").title = bar.tip;
      $("sbStream").textContent = d.stream ? "stream on" : "stream off";
      if (d.switching && d.message) $("srvText").textContent = d.message;
    } catch (e) {
      $("srvDot").className = "dot bad";
      $("srvText").textContent = "UI 서버 응답 없음";
    }
  }

  function setServerPanel(open) {
    $("serverPanel").hidden = !open;
    $("srvPill").setAttribute("aria-expanded", open ? "true" : "false");
  }

  $("srvPill").onclick = (e) => {
    e.stopPropagation();
    setServerPanel($("serverPanel").hidden);
  };
  $("serverPanelClose").onclick = () => setServerPanel(false);
  $("serverPanel").onclick = (e) => e.stopPropagation();
  document.addEventListener("click", () => setServerPanel(false));

  async function ovmsAction(action) {
    const buttons = [$("ovmsStart"), $("ovmsRestart"), $("ovmsStop")];
    buttons.forEach((b) => { b.disabled = true; });
    try {
      const model = $("modelMode").value;
      await jpost("/api/server/ovms", {
        action,
        port: Number($("ovmsPort").value),
        model: model === "auto" ? "" : model,
      });
      toast(action === "stop" ? "추론 서버를 중지했습니다" : `추론 서버 ${action === "start" ? "시작" : "재시작"} 중`);
      setTimeout(pollStatus, 350);
    } catch (e) {
      toast(e.message || "서버 제어 실패", true);
    } finally {
      buttons.forEach((b) => { b.disabled = false; });
    }
  }
  $("ovmsStart").onclick = () => ovmsAction("start");
  $("ovmsRestart").onclick = () => ovmsAction("restart");
  $("ovmsStop").onclick = () => ovmsAction("stop");
  $("openBrowser").onclick = async () => {
    try { await jpost("/api/server/browser", {}); toast("브라우저를 열었습니다"); }
    catch (e) { toast(e.message || "브라우저 실행 실패", true); }
  };
  $("codeReload").onclick = async () => {
    if (S.job) { toast("작업이 끝난 뒤 코드를 재로딩하세요", true); return; }
    const port = Number($("uiPort").value);
    $("codeReload").disabled = true;
    try {
      const d = await jpost("/api/server/reload", { port, open_browser: false });
      const target = d.url || `http://127.0.0.1:${port}`;
      $("srvText").textContent = "코드 서버 재시작 중…";
      const deadline = Date.now() + 30000;
      const reconnect = async () => {
        if (Date.now() >= deadline) { location.href = target; return; }
        try {
          await fetch(target + "/api/status", { mode: "no-cors", cache: "no-store" });
          location.replace(target);
        } catch (e) { setTimeout(reconnect, 350); }
      };
      setTimeout(reconnect, 450);
    } catch (e) {
      $("codeReload").disabled = false;
      toast(e.message || "코드 재로딩 실패", true);
    }
  };

  async function openFileAt(path, line) {
    await openFile(path);
    const t = activeTab();
    if (!t || t.previewOnly || t.path !== path) return;
    const wanted = Math.max(1, Number(line || 1));
    const parts = code.value.split("\n");
    let pos = 0;
    for (let i = 1; i < wanted && i <= parts.length; i++) pos += parts[i - 1].length + 1;
    code.setSelectionRange(pos, pos);
    code.focus();
    updateCaret();
  }

  window.LCTBridge = {
    api, jpost, toast, state: S, code, activeTab, refreshTree, reconcileOpenFiles, renderRefs,
    openFileAt,
    runAgentMode: (mode, prompt, plan) => runAgent(mode, prompt, plan),
    workspaceId: () => workspaceId, syncScroll, scheduleHighlight, paintGutter, updateCaret,
  };

  (async function boot() {
    try {
      const d = await api("/api/root");
      applyRoot(d.root);
      if (d.profile) $("profile").value = d.profile;
      if (d.model && $("modelMode").querySelector('option[value="' + d.model + '"]')) {
        $("modelMode").value = d.model;
        S.modelMode = d.model;
      }
    } catch (e) { toast("초기화 실패: " + e.message, true); }
    await restoreChat();
    await refreshTree();
    try { S.previewOn = localStorage.getItem("lct-preview") === "1"; } catch (e) {}
    await restoreSession();
    if (S.previewOn && activeTab()) setPreviewOpen(true);
    refreshPython();
    refreshDocker();
    try {
      if (localStorage.getItem('lct-term') === '1') openTerminal(true);
    } catch (e) {}
    pollStatus();
    loadModelMetrics();
    setInterval(pollStatus, 4000);
    if (!S.tabs.length) $("prompt").focus();
  })();
})();
