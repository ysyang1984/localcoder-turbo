(function (root) {
  "use strict";

  function init(ctx) {
    const { $, el, api, jpost, toast, code, S, activeTab, openFile, showMenu, showDiff, baseName, copyText,
      closeTab, renderTabs, markActiveNode, reconcileOpenFiles } = ctx;
    const panel = $("textSearch");
    const input = $("textSearchInput");
    const resultsBox = $("textSearchResults");
    const countEl = $("textSearchCount");
    const hintEl = $("textSearchHint");
    const caseBtn = $("textSearchCase");
    const win = document.querySelector(".window");

    let scope = "current";
    let caseSensitive = false;
    let hits = [];
    let cursor = -1;
    let searchSeq = 0;
    let searchTimer = 0;
    let focusMode = false;
    let auxMinimized = false;
    let replaceOpen = false;

    const tabText = (t) => {
      if (!t) return "";
      if (t.path === S.active && !t.previewOnly) return code.value;
      return t.buffer !== undefined ? t.buffer : (t.content || "");
    };

    function lineCol(text, index) {
      index = Math.max(0, Math.min(text.length, Number(index) || 0));
      const before = text.slice(0, index);
      const last = before.lastIndexOf("\n");
      return {
        line: (before.match(/\n/g) || []).length + 1,
        column: index - last,
      };
    }

    function indexAtLineCol(text, line, column) {
      line = Math.max(1, Number(line) || 1);
      column = Math.max(1, Number(column) || 1);
      let at = 0;
      for (let n = 1; n < line; n++) {
        const next = text.indexOf("\n", at);
        if (next < 0) return text.length;
        at = next + 1;
      }
      return Math.min(text.length, at + column - 1);
    }

    function findAll(text, query, path, max) {
      const out = [];
      if (!query) return out;
      const hay = caseSensitive ? text : text.toLocaleLowerCase();
      const needle = caseSensitive ? query : query.toLocaleLowerCase();
      let at = 0;
      const limit = Math.max(1, max || 500);
      while (at <= hay.length - needle.length && out.length < limit) {
        const found = hay.indexOf(needle, at);
        if (found < 0) break;
        const loc = lineCol(text, found);
        const lineStart = text.lastIndexOf("\n", found - 1) + 1;
        const nl = text.indexOf("\n", found);
        const lineEnd = nl < 0 ? text.length : nl;
        out.push({
          path,
          start: found,
          end: found + query.length,
          line: loc.line,
          column: loc.column,
          preview: text.slice(lineStart, lineEnd).trimEnd(),
        });
        at = found + Math.max(1, needle.length);
      }
      return out;
    }

    function literalEquals(a, b) {
      return caseSensitive ? a === b : String(a).toLocaleLowerCase() === String(b).toLocaleLowerCase();
    }

    function replaceLiteral(text, query, replacement) {
      text = String(text == null ? "" : text);
      query = String(query == null ? "" : query);
      replacement = String(replacement == null ? "" : replacement);
      if (!query) return { text, count: 0 };
      if (caseSensitive) {
        const count = text.split(query).length - 1;
        return { text: text.split(query).join(replacement), count };
      }
      const hay = text.toLocaleLowerCase();
      const needle = query.toLocaleLowerCase();
      let at = 0, count = 0;
      const out = [];
      while (at <= text.length - query.length) {
        const found = hay.indexOf(needle, at);
        if (found < 0) break;
        out.push(text.slice(at, found), replacement);
        at = found + query.length;
        count++;
      }
      out.push(text.slice(at));
      return { text: out.join(""), count };
    }

    function syncTabVisuals() {
      if (typeof renderTabs === "function") renderTabs();
      if (typeof markActiveNode === "function") markActiveNode();
    }

    function setTabBuffer(t, nextText) {
      if (!t || t.previewOnly) return;
      t.buffer = nextText;
      t.saved = nextText === t.content;
      if (t.path === S.active) {
        const pos = Math.min(code.selectionStart, nextText.length);
        const top = code.scrollTop, left = code.scrollLeft;
        code.value = nextText;
        code.setSelectionRange(pos, pos);
        code.scrollTop = top; code.scrollLeft = left;
        code.dispatchEvent(new Event("input"));
      }
    }

    function selectedQuery() {
      if (code.selectionStart === code.selectionEnd) return "";
      const s = code.value.slice(code.selectionStart, code.selectionEnd);
      if (!s || s.length > 128 || /[\r\n]/.test(s)) return "";
      return s;
    }

    function setScope(next) {
      scope = next || "current";
      panel.querySelectorAll("[data-search-scope]").forEach((b) => {
        b.classList.toggle("active", b.dataset.searchScope === scope);
      });
      hintEl.textContent = scope === "current"
        ? "Enter 다음 · Shift+Enter 이전"
        : scope === "open" ? "열린 탭의 저장 전 내용까지 검색" : "현재 프로젝트 정확한 텍스트 검색";
      runSearch();
    }

    function renderHits() {
      const query = input.value;
      countEl.textContent = hits.length ? `${Math.max(1, cursor + 1)}/${hits.length}` : "0/0";
      const showList = scope !== "current" || hits.length > 8;
      resultsBox.hidden = !showList || !query;
      resultsBox.innerHTML = "";
      if (resultsBox.hidden) return;
      if (!hits.length) {
        const n = el("div", "search-empty");
        n.textContent = "일치하는 텍스트가 없습니다.";
        resultsBox.appendChild(n);
        return;
      }
      hits.slice(0, 200).forEach((h, i) => {
        const row = el("div", "search-hit" + (i === cursor ? " active" : ""));
        const p = el("span", "path"); p.textContent = h.path || "(현재 파일)"; p.title = h.path || "";
        const l = el("span", "loc"); l.textContent = `${h.line}:${h.column}`;
        const pv = el("span", "preview"); pv.textContent = h.preview || "";
        row.append(p, l, pv);
        row.onclick = () => { cursor = i; jumpToHit(h); renderHits(); };
        resultsBox.appendChild(row);
      });
    }

    async function jumpToHit(hit) {
      if (!hit) return;
      if (hit.path && hit.path !== S.active) await openFile(hit.path);
      const t = activeTab();
      if (!t || t.previewOnly) return;
      let start = hit.start;
      let end = hit.end;
      if (start == null) {
        start = indexAtLineCol(code.value, hit.line, hit.column);
        end = Math.min(code.value.length, start + input.value.length);
      }
      code.setSelectionRange(start, end);
      if (code.revealRange) code.revealRange(start, end);
      code.focus();
    }

    async function runSearch() {
      const query = input.value;
      const seq = ++searchSeq;
      cursor = -1;
      if (!query) { hits = []; renderHits(); return; }
      if (scope === "current") {
        const t = activeTab();
        hits = t && !t.previewOnly ? findAll(code.value, query, t.path, 500) : [];
      } else if (scope === "open") {
        const out = [];
        for (const t of S.tabs) {
          if (t.previewOnly) continue;
          out.push(...findAll(tabText(t), query, t.path, Math.max(1, 500 - out.length)));
          if (out.length >= 500) break;
        }
        hits = out;
      } else {
        try {
          const q = encodeURIComponent(query);
          const d = await api(`/api/text/search?q=${q}&case=${caseSensitive ? 1 : 0}&limit=300`);
          if (seq !== searchSeq) return;
          hits = (d.hits || []).map((h) => ({ ...h, start: null, end: null }));
          hintEl.textContent = `${d.engine || "search"}${d.truncated ? " · 일부 결과" : ""}`;
        } catch (e) {
          if (seq !== searchSeq) return;
          hits = [];
          hintEl.textContent = e.message || "프로젝트 검색 실패";
        }
      }
      if (seq !== searchSeq) return;
      if (hits.length) cursor = 0;
      renderHits();
      if (scope === "current" && hits.length) jumpToHit(hits[0]);
    }

    function scheduleSearch() {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(runSearch, scope === "project" ? 140 : 35);
    }

    function openSearch(nextScope) {
      panel.hidden = false;
      setScope(nextScope || scope || "current");
      const sel = selectedQuery();
      if (sel) input.value = sel;
      input.focus();
      input.select();
      runSearch();
    }

    function closeSearch() {
      panel.hidden = true;
      searchSeq++;
      clearTimeout(searchTimer);
      code.focus();
    }

    function move(delta) {
      if (!hits.length) return;
      cursor = (cursor + delta + hits.length) % hits.length;
      jumpToHit(hits[cursor]);
      renderHits();
    }

    async function copySelection() {
      const text = code.value.slice(code.selectionStart, code.selectionEnd);
      if (!text) return;
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(text);
          toast("선택 영역을 복사했습니다");
        } else if (copyText) copyText(text, "선택 영역이");
      } catch (_) {
        if (copyText) copyText(text, "선택 영역이");
        else toast("클립보드 복사에 실패했습니다", true);
      }
    }

    async function pasteClipboard() {
      if (!navigator.clipboard || !navigator.clipboard.readText) {
        toast("브라우저의 클립보드 읽기 권한이 필요합니다", true);
        return;
      }
      try {
        const text = await navigator.clipboard.readText();
        if (!text) return;
        if (code.replaceSelection) code.replaceSelection(text);
        else {
          code.setRangeText(text, code.selectionStart, code.selectionEnd, "end");
          code.dispatchEvent(new Event("input"));
        }
        code.focus();
      } catch (e) {
        toast("붙여넣기 실패 · 클립보드 권한을 확인하세요", true);
      }
    }

    async function compareTabs(left, right) {
      if (!left || !right || left.path === right.path || left.previewOnly || right.previewOnly) return;
      setFocusMode(false);
      try {
        const d = await jpost("/api/diff/compare", {
          left_path: left.path,
          right_path: right.path,
          left_text: tabText(left),
          right_text: tabText(right),
        });
        showDiff(`${left.name} ↔ ${right.name}`, d);
      } catch (e) { toast(e.message, true); }
    }

    function compareActiveWith(target) {
      const left = activeTab();
      if (!left || !target || left.path === target.path) return;
      compareTabs(left, target);
    }

    function showCompareMenu(ev) {
      const current = activeTab();
      if (!current) return;
      const others = S.tabs.filter((t) => !t.previewOnly && t.path !== current.path);
      if (!others.length) { toast("비교할 다른 열린 파일이 없습니다"); return; }
      showMenu(ev, others.map((t) => ({
        label: `${t.name} 와 Diff`,
        action: () => compareTabs(current, t),
      })));
    }

    function setReplaceOpen(on) {
      replaceOpen = !!on;
      $("textReplaceRow").hidden = !replaceOpen;
      $("textReplaceToggle").classList.toggle("active", replaceOpen);
      $("textReplaceToggle").setAttribute("aria-expanded", replaceOpen ? "true" : "false");
      $("textReplaceToggle").textContent = replaceOpen ? "⌃" : "⌄";
      if (replaceOpen) $("textReplaceInput").focus();
    }

    async function replaceOne() {
      const query = input.value;
      if (!query) { toast("먼저 검색어를 입력하세요", true); return; }
      if (!hits.length) await runSearch();
      if (!hits.length) { toast("교체할 일치 항목이 없습니다"); return; }
      const hit = hits[Math.max(0, cursor)];
      await jumpToHit(hit);
      const selected = code.value.slice(code.selectionStart, code.selectionEnd);
      if (!literalEquals(selected, query)) {
        toast("현재 일치 항목을 선택하지 못했습니다", true); return;
      }
      code.replaceSelection($("textReplaceInput").value);
      toast("1건 교체 · " + (activeTab() ? activeTab().name : "현재 파일"));
      await runSearch();
    }

    async function replaceCurrentAll() {
      const t = activeTab(), query = input.value;
      if (!t || t.previewOnly) return;
      if (!query) { toast("먼저 검색어를 입력하세요", true); return; }
      const r = replaceLiteral(code.value, query, $("textReplaceInput").value);
      if (!r.count) { toast("현재 파일에 일치 항목이 없습니다"); return; }
      setTabBuffer(t, r.text); syncTabVisuals();
      toast(`현재 파일 ${r.count}건 교체 · ${t.name}`);
      await runSearch();
    }

    async function replaceOpenAll() {
      const query = input.value;
      if (!query) { toast("먼저 검색어를 입력하세요", true); return; }
      let total = 0, files = 0;
      for (const t of S.tabs) {
        if (t.previewOnly) continue;
        const r = replaceLiteral(tabText(t), query, $("textReplaceInput").value);
        if (!r.count) continue;
        setTabBuffer(t, r.text); total += r.count; files++;
      }
      syncTabVisuals();
      if (!total) { toast("열린 파일에 일치 항목이 없습니다"); return; }
      toast(`열린 파일 ${files}개 · ${total}건 교체`);
      await runSearch();
    }

    async function replaceProjectAll() {
      const query = input.value;
      if (!query) { toast("먼저 검색어를 입력하세요", true); return; }
      const dirtyMatches = S.tabs.filter((t) => !t.previewOnly && !t.saved && findAll(tabText(t), query, t.path, 1).length);
      if (dirtyMatches.length) {
        toast(`저장하지 않은 열린 파일 ${dirtyMatches.length}개에 검색어가 있습니다. 먼저 저장해 주세요.`, true);
        return;
      }
      const body = {
        query,
        replacement: $("textReplaceInput").value,
        case_sensitive: caseSensitive,
        apply: false,
      };
      let preview;
      try { preview = await jpost("/api/text/replace", body); }
      catch (e) { toast(e.message, true); return; }
      if (!preview.occurrences) { toast("프로젝트에 일치 항목이 없습니다"); return; }
      if (preview.truncated) { toast("교체 대상이 안전 상한을 넘었습니다. 검색 범위를 줄여 주세요.", true); return; }
      const ok = confirm(
        `프로젝트 전체에서 ${preview.file_count}개 파일, ${preview.occurrences}건을 교체할까요?\n\n` +
        `검색: ${query}\n교체: ${$("textReplaceInput").value}`
      );
      if (!ok) return;
      try {
        const done = await jpost("/api/text/replace", Object.assign({}, body, { apply: true }));
        if (typeof reconcileOpenFiles === "function") await reconcileOpenFiles();
        toast(`프로젝트 전체 ${done.file_count}개 파일 · ${done.occurrences}건 교체 완료`);
        await runSearch();
      } catch (e) { toast("프로젝트 교체 실패: " + e.message, true); }
    }

    function setAuxMinimized(on) {
      on = !!on;
      auxMinimized = on;
      win.classList.toggle("editor-aux-minimized", on);
      $("trafficMinimize").classList.toggle("active", on);
      $("trafficMinimize").title = on ? "보조 패널 복원" : "보조 패널 최소화/복원";
      setTimeout(() => { if (code.refresh) code.refresh(); }, 0);
    }

    function toggleAuxMinimized() { setAuxMinimized(!auxMinimized); }

    function setFocusMode(on) {
      on = !!on;
      if (focusMode === on) return;
      focusMode = on;
      win.classList.toggle("editor-focus", on);
      $("focusExit").hidden = !on;
      $("focusBtn").textContent = on ? "집중 해제" : "집중";
      setTimeout(() => { if (code.refresh) code.refresh(); code.focus(); }, 0);
    }
    const toggleFocusMode = () => setFocusMode(!focusMode);

    input.addEventListener("input", scheduleSearch);
    input.addEventListener("keydown", (e) => {
      if (e.key === "Escape") { e.preventDefault(); closeSearch(); }
      else if (e.key === "Enter") { e.preventDefault(); move(e.shiftKey ? -1 : 1); }
    });
    $("textReplaceInput").addEventListener("keydown", (e) => {
      if (e.key === "Escape") { e.preventDefault(); closeSearch(); }
      else if (e.key === "Enter") { e.preventDefault(); replaceOne(); }
    });
    $("textSearchPrev").onclick = () => move(-1);
    $("textSearchNext").onclick = () => move(1);
    $("textSearchClose").onclick = closeSearch;
    $("textReplaceToggle").onclick = () => setReplaceOpen(!replaceOpen);
    $("replaceOnce").onclick = replaceOne;
    $("replaceCurrentAll").onclick = replaceCurrentAll;
    $("replaceOpenAll").onclick = replaceOpenAll;
    $("replaceProjectAll").onclick = replaceProjectAll;
    caseBtn.onclick = () => { caseSensitive = !caseSensitive; caseBtn.classList.toggle("active", caseSensitive); runSearch(); };
    panel.querySelectorAll("[data-search-scope]").forEach((b) => {
      b.onclick = () => setScope(b.dataset.searchScope);
    });
    $("focusBtn").onclick = toggleFocusMode;
    $("focusExit").onclick = () => setFocusMode(false);
    $("trafficClose").onclick = () => {
      const t = activeTab();
      if (t && typeof closeTab === "function") closeTab(t.path);
      else toast("닫을 파일 탭이 없습니다");
    };
    $("trafficMinimize").onclick = toggleAuxMinimized;
    $("trafficFocus").onclick = toggleFocusMode;

    document.addEventListener("keydown", (e) => {
      const mod = e.ctrlKey || e.metaKey;
      if (mod && !e.shiftKey && e.key.toLowerCase() === "f") {
        e.preventDefault(); e.stopPropagation();
        openSearch("current");
        return;
      }
      if (mod && !e.shiftKey && e.key.toLowerCase() === "h") {
        e.preventDefault(); e.stopPropagation();
        openSearch("current");
        setReplaceOpen(true);
        return;
      }
      if (mod && e.shiftKey && e.key === "Enter") {
        e.preventDefault(); e.stopPropagation(); toggleFocusMode(); return;
      }
      if (e.key === "Escape" && focusMode && panel.hidden) {
        e.preventDefault(); setFocusMode(false);
      }
    }, true);

    return {
      openSearch, closeSearch, copySelection, pasteClipboard,
      compareTabs, compareActiveWith, showCompareMenu,
      setFocusMode, toggleFocusMode, setAuxMinimized, toggleAuxMinimized,
      replaceOne, replaceCurrentAll, replaceOpenAll, replaceProjectAll, setReplaceOpen,
      get focusMode() { return focusMode; },
      get auxMinimized() { return auxMinimized; },
    };
  }

  root.LocalCoderEditorTools = { init };
})(typeof window !== "undefined" ? window : globalThis);
