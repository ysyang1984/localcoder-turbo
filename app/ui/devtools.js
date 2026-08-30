/* LocalCoder Turbo — terminal / run / Python / Docker module */
(function (global) {
  "use strict";

  function init(ctx) {
    const { $, el, api, jpost, toast, activeTab, saveActive, extOf, showMenu, syncScroll, S } = ctx;
    /* ══════════════════════════════════════════════════════════
       터미널 (Ctrl+`)
       ══════════════════════════════════════════════════════════ */
    const termBody = $("termBody");
    const T = {
      sessions: [],        // {id, title, kind, running, exit_code}
      active: null,
      streams: new Map(),  // id -> EventSource
      buffers: new Map(),  // id -> 화면에 쌓인 텍스트
      seqs: new Map(),     // id -> 마지막으로 받은 seq
      history: [],
      histIdx: -1,
    };

    /* ANSI SGR을 최소한만 해석한다(색·굵기·리셋). 나머지 제어열은 버린다. */
    const ANSI_FG = {
      30: "#5c6370", 31: "#f0645f", 32: "#3fb950", 33: "#d9a13b", 34: "#4c9bff",
      35: "#c586c0", 36: "#4ec9b0", 37: "#c9d1d9",
      90: "#767d8a", 91: "#ff8a85", 92: "#69d67c", 93: "#e8bf6a", 94: "#7db4ff",
      95: "#d7a3d7", 96: "#79ddcd", 97: "#ffffff",
    };

    function ansiToHtml(text) {
      const esc = (s) => s.replace(/[&<>]/g, (c) =>
        c === "&" ? "&amp;" : c === "<" ? "&lt;" : "&gt;");
      let out = "";
      let open = 0;
      // \r 은 그 줄을 처음부터 다시 쓴다는 뜻이라 진행률 표시에 필요하다.
      text = text.replace(/\r(?!\n)/g, CR);
      const re = /\x1b\[([0-9;]*)m|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-9;?]*[A-Za-z]/g;
      let last = 0, m;
      while ((m = re.exec(text)) !== null) {
        out += esc(text.slice(last, m.index));
        last = m.index + m[0].length;
        if (m[1] === undefined) continue;          // 색이 아닌 제어열은 버린다
        for (const codeStr of (m[1] || "0").split(";")) {
          const code = parseInt(codeStr || "0", 10);
          if (code === 0) { out += "</span>".repeat(open); open = 0; }
          else if (code === 1) { out += '<span class="ansi-b">'; open++; }
          else if (code === 2) { out += '<span class="ansi-dim">'; open++; }
          else if (ANSI_FG[code]) { out += `<span style="color:${ANSI_FG[code]}">`; open++; }
        }
      }
      out += esc(text.slice(last));
      out += "</span>".repeat(open);
      return out;
    }

    /** (=\r)로 표시해 둔 지점부터 그 줄을 다시 쓴다. */
    const CR = String.fromCharCode(13);
    const NL = String.fromCharCode(10);

    /** 캐리지 리턴 처리.
     *
     * CRLF의 CR은 단순한 줄바꿈이므로 먼저 없앤다. 그러고도 남은 CR만
     * "그 줄을 처음부터 다시 쓴다"는 뜻이라 마지막 덮어쓰기만 남긴다
     * (pip / docker 진행률 표시).
     */
    function applyCarriageReturns(buffer) {
      if (buffer.indexOf(CR) < 0) return buffer;
      const normalized = buffer.split(CR + NL).join(NL);
      if (normalized.indexOf(CR) < 0) return normalized;
      return normalized.split(NL).map((line) => {
        if (line.indexOf(CR) < 0) return line;
        const parts = line.split(CR);
        return parts[parts.length - 1];
      }).join(NL);
    }

    function paintTerm() {
      const id = T.active;
      if (!id) { termBody.innerHTML = ""; return; }
      const raw = applyCarriageReturns(T.buffers.get(id) || "");
      const stick = termBody.scrollTop + termBody.clientHeight >= termBody.scrollHeight - 30;
      termBody.innerHTML = ansiToHtml(raw);
      const s = T.sessions.find((x) => x.id === id);
      if (s && !s.running && s.exit_code !== null && s.exit_code !== undefined) {
        const tag = el("div", s.exit_code === 0 ? "exit-ok" : "exit-bad");
        tag.textContent = `\n[종료 코드 ${s.exit_code}]`;
        termBody.appendChild(tag);
      }
      if (stick) termBody.scrollTop = termBody.scrollHeight;
    }

    function renderTermTabs() {
      const box = $("termTabs");
      box.innerHTML = "";
      for (const s of T.sessions) {
        const tab = el("div", "tterm"
          + (s.id === T.active ? " on" : "")
          + (s.running ? " running" : (s.exit_code ? " failed" : "")));
        const dot = el("span", "tt-dot");
        const nm = el("span", "tt-name");
        nm.textContent = s.title;
        nm.title = s.title;
        const x = el("span", "tt-x");
        x.textContent = "×";
        x.onclick = (ev) => { ev.stopPropagation(); closeTerm(s.id); };
        tab.append(dot, nm, x);
        tab.onclick = () => selectTerm(s.id);
        box.appendChild(tab);
      }
      const cur = T.sessions.find((x) => x.id === T.active);
      $("termKill").disabled = !cur || !cur.running;
      const canType = !!(cur && (cur.kind === "shell" || cur.running));
      $("termInput").disabled = !canType;
      $("termInput").placeholder = (cur && cur.kind === "task" && cur.running)
        ? "프로그램에 입력하고 Enter"
        : "명령을 입력하고 Enter (↑↓ 기록)";
    }

    function attachStream(id) {
      if (T.streams.has(id)) return;
      const from = T.seqs.get(id) || 0;
      const es = new EventSource(`/api/term/${id}/stream?from=${from}`);
      es.addEventListener("out", (ev) => {
        const d = JSON.parse(ev.data);
        T.buffers.set(id, (T.buffers.get(id) || "") + d.text);
        T.seqs.set(id, d.seq);
        if (id === T.active) paintTerm();
      });
      es.addEventListener("end", (ev) => {
        const info = JSON.parse(ev.data);
        const s = T.sessions.find((x) => x.id === id);
        if (s) { s.running = false; s.exit_code = info.exit_code; }
        es.close(); T.streams.delete(id);
        renderTermTabs();
        if (id === T.active) paintTerm();
        // 명령이 파일을 바꿨을 수 있다.
        scheduleLiveRefresh(null);
        refreshPython();
      });
      es.onerror = () => { if (es.readyState === 2) { es.close(); T.streams.delete(id); } };
      T.streams.set(id, es);
    }

    function selectTerm(id) {
      T.active = id;
      renderTermTabs();
      paintTerm();
      attachStream(id);
      if (!$("termInput").disabled) $("termInput").focus();
    }

    async function newTerm() {
      try {
        const info = await jpost("/api/term", { kind: "shell" });
        T.sessions.push(info);
        T.buffers.set(info.id, "");
        openTerminal(true);
        selectTerm(info.id);
      } catch (e) { toast(e.message, true); }
    }

    /** 작업(task) 세션을 터미널에 붙이고 화면에 띄운다. */
    function adoptTask(info) {
      T.sessions.push(info);
      T.buffers.set(info.id, "");
      openTerminal(true);
      selectTerm(info.id);
    }

    async function closeTerm(id) {
      const es = T.streams.get(id);
      if (es) { es.close(); T.streams.delete(id); }
      try { await jpost(`/api/term/${id}/close`, {}); } catch (e) {}
      T.sessions = T.sessions.filter((s) => s.id !== id);
      T.buffers.delete(id); T.seqs.delete(id);
      if (T.active === id) T.active = T.sessions.length ? T.sessions[T.sessions.length - 1].id : null;
      renderTermTabs();
      if (T.active) selectTerm(T.active); else { paintTerm(); openTerminal(false); }
    }

    function openTerminal(on) {
      $("terminal").hidden = !on;
      $("termResize").hidden = !on;
      try { localStorage.setItem("lct-term", on ? "1" : "0"); } catch (e) {}
      if (on && !T.sessions.length) newTerm();
      else if (on && !$("termInput").disabled) $("termInput").focus();
      syncScroll();
    }
    const toggleTerminal = () => openTerminal($("terminal").hidden);

    $("termNew").onclick = newTerm;
    $("termHide").onclick = () => openTerminal(false);
    $("sbTerm").onclick = toggleTerminal;
    $("termKill").onclick = async () => {
      if (!T.active) return;
      try { await jpost(`/api/term/${T.active}/kill`, {}); } catch (e) { toast(e.message, true); }
    };

    $("termInput").addEventListener("keydown", async (e) => {
      const input = $("termInput");
      if (e.key === "Enter") {
        e.preventDefault();
        const cmd = input.value;
        if (!T.active) return;
        const s = T.sessions.find((x) => x.id === T.active);
        const toProgram = !!(s && s.kind === "task" && s.running);
        if (!toProgram && !cmd.trim()) return;
        if (!toProgram) {
          T.history.push(cmd); T.histIdx = T.history.length;
        }
        input.value = "";
        if (!toProgram && (cmd.trim() === "clear" || cmd.trim() === "cls")) {
          T.buffers.set(T.active, ""); paintTerm(); return;
        }
        try {
          if (toProgram) {
            await jpost(`/api/term/${T.active}/input`, { data: cmd + "\n" });
          } else {
            await jpost(`/api/term/${T.active}/command`, { command: cmd });
            if (s) { s.running = true; renderTermTabs(); }
          }
          attachStream(T.active);
        } catch (err) { toast(err.message, true); }
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        if (!T.history.length) return;
        T.histIdx = Math.max(0, T.histIdx - 1);
        input.value = T.history[T.histIdx] || "";
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        T.histIdx = Math.min(T.history.length, T.histIdx + 1);
        input.value = T.history[T.histIdx] || "";
      }
      e.stopPropagation();
    });

    // 터미널 높이 조절
    $("termResize").addEventListener("mousedown", (e) => {
      e.preventDefault();
      const col = document.querySelector(".editor-col");
      const move = (ev) => {
        const r = col.getBoundingClientRect();
        const h = Math.max(90, Math.min(r.height - 140, r.bottom - ev.clientY - 27));
        document.documentElement.style.setProperty("--h-term", h + "px");
        try { localStorage.setItem("lct-termh", h); } catch (er) {}
      };
      const up = () => {
        document.removeEventListener("mousemove", move);
        document.removeEventListener("mouseup", up);
        document.body.style.cursor = ""; syncScroll();
      };
      document.body.style.cursor = "row-resize";
      document.addEventListener("mousemove", move);
      document.addEventListener("mouseup", up);
    });
    try {
      const h = localStorage.getItem("lct-termh");
      if (h) document.documentElement.style.setProperty("--h-term", h + "px");
    } catch (e) {}

    /* ══════════════════════════════════════════════════════════
       실행 (F5) · 파이썬 환경 · Docker
       ══════════════════════════════════════════════════════════ */
    const RUNNABLE = [".py", ".js", ".mjs", ".ts", ".ps1", ".sh", ".bat", ".cmd"];
    const isRunnable = (p) => RUNNABLE.includes("." + extOf(p));

    async function runActiveFile() {
      const t = activeTab();
      if (!t || t.previewOnly || !isRunnable(t.path)) return;
      if (!t.saved) await saveActive();          // VS Code처럼 저장 후 실행
      try {
        const info = await jpost("/api/run", { path: t.path });
        adoptTask(info);
      } catch (e) { toast(e.message, true); }
    }
    $("runFileBtn").onclick = runActiveFile;

    function syncRunButton() {
      const t = activeTab();
      const ok = !!t && !t.previewOnly && isRunnable(t.path);
      $("runFileBtn").disabled = !ok;
      $("runFileBtn").title = ok ? "실행 (F5)" : "이 형식은 실행할 수 없습니다";
    }

    /* ── 파이썬 인터프리터 ─────────────────────────────────── */
    async function refreshPython() {
      try {
        S.python = await api("/api/python");
        const a = S.python.active;
        $("sbPythonText").textContent = a
          ? (a.kind === "venv" ? `venv: ${a.label}` : a.label) + (a.version ? ` (${a.version})` : "")
          : "Python 없음";
        $("sbPython").classList.toggle("warn", !a);
      } catch (e) { $("sbPythonText").textContent = "Python —"; }
    }

    $("sbPython").onclick = (ev) => {
      const d = S.python || { envs: [] };
      const items = [];
      for (const e of d.envs) {
        items.push({
          label: (e.selected ? "✓ " : "   ") + (e.kind === "venv" ? `venv · ${e.label}` : e.label),
          key: e.version,
          action: async () => {
            try {
              S.python = await jpost("/api/python/select", { path: e.path });
              await refreshPython();
              toast("인터프리터: " + e.label);
            } catch (err) { toast(err.message, true); }
          },
        });
      }
      if (items.length) items.push({ sep: true });
      items.push({
        label: "가상환경 만들기 (.venv)",
        action: async () => {
          const base = (d.envs.find((e) => e.kind === "system") || d.envs[0] || {}).path;
          if (!base) { toast("설치된 파이썬을 찾지 못했습니다.", true); return; }
          try {
            const info = await jpost("/api/python/venv", { base, name: ".venv" });
            adoptTask(info);
            toast("가상환경을 만드는 중입니다…");
          } catch (err) { toast(err.message, true); }
        },
      });
      if (d.has_requirements) {
        items.push({
          label: "requirements.txt 설치",
          action: async () => {
            try { adoptTask(await jpost("/api/python/install", {})); }
            catch (err) { toast(err.message, true); }
          },
        });
      }
      showMenu(ev, items);
    };

    /* ── Docker ────────────────────────────────────────────── */
    async function refreshDocker() {
      try {
        const d = await api("/api/docker");
        S.docker = d;
        const show = d.dockerfile || d.compose_file;
        $("sbDocker").hidden = !show;
        if (show) {
          $("sbDockerText").textContent = d.compose_file
            ? `compose · ${d.services.length}개` : "Dockerfile";
          $("sbDocker").classList.toggle("warn", !d.docker);
        }
      } catch (e) { $("sbDocker").hidden = true; }
    }

    const SECRET_RE = /(secret|token|password|passwd|pwd|key|credential|api[_-]?key)/i;

    function renderDockerSheet() {
      const d = S.docker || {};
      const body = $("dkBody");
      const actions = $("dkActions");
      body.innerHTML = "";
      actions.innerHTML = "";

      const addBtn = (label, action, service, primary) => {
        const b = el("button", primary ? "primary-btn" : "mini-btn");
        b.textContent = label;
        b.onclick = async () => {
          try {
            adoptTask(await jpost("/api/docker/run", { action, service: service || "" }));
            $("dockerOverlay").classList.remove("on");
          } catch (e) { toast(e.message, true); }
        };
        actions.appendChild(b);
      };

      if (!d.docker) {
        body.innerHTML = `<div class="dk-note">${d.message || "Docker를 찾을 수 없습니다."}</div>`;
        return;
      }
      if (d.compose_file) {
        addBtn("up --build", "up", "", true);
        addBtn("up -d", "up-d");
        addBtn("build", "build");
        addBtn("ps", "ps");
        addBtn("logs -f", "logs");
        addBtn("down", "down");
      } else if (d.dockerfile) {
        addBtn("docker build", "image-build", "", true);
        addBtn("docker run", "image-run");
      }

      if (d.message) {
        const n = el("div", "dk-note");
        n.textContent = d.message;
        body.appendChild(n);
      }

      for (const svc of d.services || []) {
        const card = el("div", "dk-svc");
        const head = el("div", "dk-svc-head");
        const nm = el("span"); nm.textContent = svc.name;
        const meta = el("span", "dk-meta");
        meta.textContent = [svc.image || (svc.build ? "build ." : ""),
                            svc.ports.join(", ")].filter(Boolean).join("  ·  ");
        head.append(nm, meta);
        const sp = el("div", "spacer"); head.appendChild(sp);
        const up = el("button", "mini-btn"); up.textContent = "이 서비스만 up";
        up.onclick = async () => {
          try {
            adoptTask(await jpost("/api/docker/run", { action: "up", service: svc.name }));
            $("dockerOverlay").classList.remove("on");
          } catch (e) { toast(e.message, true); }
        };
        head.appendChild(up);
        card.appendChild(head);

        const envBox = el("div", "dk-env");
        const keys = Object.keys(svc.env);
        if (!keys.length) {
          const e0 = el("div", "dk-empty");
          e0.textContent = "환경변수 없음";
          envBox.appendChild(e0);
        }
        for (const k of keys) {
          const row = el("div", "dk-env-row");
          const kk = el("span", "k"); kk.textContent = k;
          const eq = el("span", "eq"); eq.textContent = "=";
          const vv = el("span", "v");
          const raw = svc.env[k];
          if (SECRET_RE.test(k) && raw) {
            // 비밀값은 기본으로 가린다(클릭하면 보인다).
            vv.classList.add("masked");
            vv.textContent = "•".repeat(Math.min(12, raw.length)) + "  (클릭하면 표시)";
            vv.onclick = () => { vv.classList.remove("masked"); vv.textContent = raw; };
          } else {
            vv.textContent = raw;
          }
          vv.title = k;
          row.append(kk, eq, vv);
          envBox.appendChild(row);
        }
        card.appendChild(envBox);
        body.appendChild(card);
      }
    }

    $("sbDocker").onclick = async () => {
      $("dockerOverlay").classList.add("on");
      $("dkBody").innerHTML = '<div class="dk-note">Docker 설정을 읽는 중…</div>';
      await refreshDocker();
      renderDockerSheet();
    };
    $("dockerClose").onclick = () => $("dockerOverlay").classList.remove("on");
    $("dockerOverlay").onclick = (e) => {
      if (e.target === $("dockerOverlay")) $("dockerOverlay").classList.remove("on");
    };


    return {
      toggleTerminal, runActiveFile, syncRunButton, refreshPython, refreshDocker,
      openTerminal, adoptTask,
    };
  }

  global.LocalCoderDevtools = { init };
})(window);
