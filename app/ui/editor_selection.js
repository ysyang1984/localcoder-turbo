/* LocalCoder editor selection helpers — native textarea selection + CSS Highlight occurrences. */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === "object" && module.exports) module.exports = api;
  root.LCTEditorSelection = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function (root) {
  "use strict";

  const VERSION = "1.5.4";
  const IDENT_RE = /^[\p{L}\p{N}\p{M}_$]$/u;
  const IDENT_TEXT_RE = /^[\p{L}\p{N}\p{M}_$]+$/u;
  const DEFAULT_HIGHLIGHT_NAME = "lct-occurrence";

  function isIdentifierChar(ch) {
    return !!ch && IDENT_RE.test(ch);
  }

  function clamp(n, lo, hi) {
    return Math.max(lo, Math.min(hi, Number(n) || 0));
  }

  function identifierRange(text, start, end) {
    text = String(text || "");
    start = clamp(start, 0, text.length);
    end = clamp(end, start, text.length);
    if (!text.length) return null;

    // 브라우저가 더블클릭으로 잡아 준 범위 안에서 식별자 문자를 먼저 찾는다.
    let probe = start;
    if (end > start) {
      for (let i = start; i < end; i++) {
        if (isIdentifierChar(text[i])) { probe = i; break; }
      }
    }
    if (probe >= text.length) probe = text.length - 1;
    if (!isIdentifierChar(text[probe])) return null;

    let left = probe, right = probe + 1;
    while (left > 0 && isIdentifierChar(text[left - 1])) left--;
    while (right < text.length && isIdentifierChar(text[right])) right++;
    return { start: left, end: right };
  }

  function occurrenceNeedle(text, start, end, textLimit) {
    text = String(text || "");
    start = clamp(start, 0, text.length);
    end = clamp(end, start, text.length);
    const limit = Math.max(2, Number(textLimit) || 256);
    if (start === end) return null;
    const raw = text.slice(start, end);

    // 여러 줄/공백 포함 끝단/너무 짧거나 긴 선택은 occurrence 표시를 하지 않는다.
    if (!raw || raw.includes("\n") || raw.includes("\r")) return null;
    if (raw.length < 2 || raw.length > limit) return null;
    if (!raw.trim() || raw !== raw.trim()) return null;
    return raw;
  }

  function findMatches(text, needle, maxMatches) {
    text = String(text || "");
    needle = String(needle || "");
    const max = Math.max(1, Number(maxMatches) || 400);
    if (!needle || !needle.trim()) return [];

    const identifierOnly = IDENT_TEXT_RE.test(needle);
    const out = [];
    let pos = 0;
    while (pos <= text.length - needle.length && out.length < max) {
      const at = text.indexOf(needle, pos);
      if (at < 0) break;
      const end = at + needle.length;
      const boundaryOk = !identifierOnly || (
        !isIdentifierChar(text[at - 1]) && !isIdentifierChar(text[end])
      );
      if (boundaryOk) out.push({ start: at, end });
      pos = at + Math.max(1, needle.length);
    }
    return out;
  }

  function textNodesWithOffsets(node) {
    if (!node || typeof document === "undefined" || !document.createTreeWalker) return [];
    const showText = typeof NodeFilter !== "undefined" ? NodeFilter.SHOW_TEXT : 4;
    const walker = document.createTreeWalker(node, showText);
    const out = [];
    let offset = 0, current;
    while ((current = walker.nextNode())) {
      const len = (current.nodeValue || "").length;
      if (len) out.push({ node: current, start: offset, end: offset + len });
      offset += len;
    }
    return out;
  }

  function domPoint(nodes, offset) {
    if (!nodes || !nodes.length) return null;
    offset = Math.max(0, Number(offset) || 0);
    for (const part of nodes) {
      if (offset <= part.end) {
        return { node: part.node, offset: Math.max(0, Math.min((part.node.nodeValue || "").length, offset - part.start)) };
      }
    }
    const last = nodes[nodes.length - 1];
    return { node: last.node, offset: (last.node.nodeValue || "").length };
  }

  function rangesForMatches(highlightRoot, matches) {
    if (!highlightRoot || typeof document === "undefined" || !document.createRange) return [];
    const nodes = textNodesWithOffsets(highlightRoot);
    if (!nodes.length) return [];
    const ranges = [];
    for (const m of matches || []) {
      const a = domPoint(nodes, m.start);
      const b = domPoint(nodes, m.end);
      if (!a || !b) continue;
      try {
        const range = document.createRange();
        range.setStart(a.node, a.offset);
        range.setEnd(b.node, b.offset);
        if (!range.collapsed) ranges.push(range);
      } catch (_) {}
    }
    return ranges;
  }

  function supportsCssHighlights() {
    return !!(
      root && root.CSS && root.CSS.highlights &&
      typeof root.Highlight === "function"
    );
  }

  function install(opts) {
    opts = opts || {};
    const code = opts.code;
    const highlightRoot = opts.highlightRoot;
    if (!code || !highlightRoot || typeof document === "undefined") return null;
    const onCaretChange = typeof opts.onCaretChange === "function" ? opts.onCaretChange : function () {};
    const fileLimit = Number(opts.fileLimit || 750000);
    const textLimit = Number(opts.textLimit || 256);
    const matchLimit = Number(opts.matchLimit || 400);
    const highlightName = String(opts.highlightName || DEFAULT_HIGHLIGHT_NAME);
    let timer = 0;
    let pointerSelecting = false;
    let destroyed = false;

    function selectionActive() {
      return document.activeElement === code && (Number(code.selectionEnd) || 0) > (Number(code.selectionStart) || 0);
    }

    function clear() {
      if (supportsCssHighlights()) root.CSS.highlights.delete(highlightName);
    }

    function paint() {
      if (destroyed) return;
      clear();
      const value = String(code.value || "");
      const start = Number(code.selectionStart) || 0;
      const end = Number(code.selectionEnd) || 0;
      if (pointerSelecting || !selectionActive() || value.length > fileLimit) return;
      if (!supportsCssHighlights()) return; // 안정성을 위해 미지원 브라우저에서는 occurrence만 생략한다.

      const needle = occurrenceNeedle(value, start, end, textLimit);
      if (!needle) return;

      // syntax DOM이 아직 최신 입력을 반영하지 않았다면 잘못된 위치에 칠하지 않는다.
      const rendered = String(highlightRoot.textContent || "");
      if (rendered.slice(0, value.length) !== value) return;

      const matches = findMatches(value, needle, matchLimit)
        .filter((m) => !(m.start === start && m.end === end));
      if (!matches.length) return;

      const ranges = rangesForMatches(highlightRoot, matches);
      if (!ranges.length) return;
      try {
        root.CSS.highlights.set(highlightName, new root.Highlight(...ranges));
      } catch (_) {
        clear();
      }
    }

    function schedule(delay) {
      if (timer) clearTimeout(timer);
      timer = setTimeout(function () {
        timer = 0;
        paint();
      }, Math.max(0, Number(delay) || 0));
    }

    function refresh(delay) {
      onCaretChange();
      schedule(delay == null ? 20 : delay);
    }

    function normalizeDoubleClick() {
      // 네이티브 더블클릭 선택을 먼저 사용한다. 식별자 안에서만 범위를 보정하며
      // focus/scroll/렌더링 레이어는 절대 바꾸지 않는다.
      const value = String(code.value || "");
      const start = Number(code.selectionStart) || 0;
      const end = Number(code.selectionEnd) || 0;
      if (end <= start || value.slice(start, end).includes("\n")) return refresh(0);
      const range = identifierRange(value, start, end);
      if (range && (range.start !== start || range.end !== end)) {
        const top = code.scrollTop, left = code.scrollLeft;
        try { code.setSelectionRange(range.start, range.end, "forward"); } catch (_) {}
        code.scrollTop = top;
        code.scrollLeft = left;
      }
      refresh(0);
    }

    function onPointerDown(e) {
      if (e.button !== 0) return;
      pointerSelecting = true;
      if (timer) { clearTimeout(timer); timer = 0; }
      clear();
    }
    function onPointerUp() {
      pointerSelecting = false;
      refresh(15);
    }
    function onPointerCancel() {
      pointerSelecting = false;
      refresh(15);
    }
    function onSelect() {
      if (pointerSelecting) { clear(); return; }
      schedule(15);
    }
    function onFocus() { refresh(0); }
    function onBlur() { clear(); }
    function onSelectionChange() {
      if (document.activeElement !== code) return;
      if (!pointerSelecting) schedule(15);
    }
    function onInput() { clear(); }
    function onHighlightRepaint() { schedule(0); }

    code.addEventListener("pointerdown", onPointerDown);
    code.addEventListener("pointerup", onPointerUp);
    code.addEventListener("pointercancel", onPointerCancel);
    code.addEventListener("select", onSelect);
    code.addEventListener("keyup", refresh);
    code.addEventListener("click", refresh);
    code.addEventListener("dblclick", normalizeDoubleClick);
    code.addEventListener("focus", onFocus);
    code.addEventListener("blur", onBlur);
    code.addEventListener("input", onInput);
    document.addEventListener("selectionchange", onSelectionChange);

    function destroy() {
      destroyed = true;
      if (timer) clearTimeout(timer);
      clear();
      code.removeEventListener("pointerdown", onPointerDown);
      code.removeEventListener("pointerup", onPointerUp);
      code.removeEventListener("pointercancel", onPointerCancel);
      code.removeEventListener("select", onSelect);
      code.removeEventListener("keyup", refresh);
      code.removeEventListener("click", refresh);
      code.removeEventListener("dblclick", normalizeDoubleClick);
      code.removeEventListener("focus", onFocus);
      code.removeEventListener("blur", onBlur);
      code.removeEventListener("input", onInput);
      document.removeEventListener("selectionchange", onSelectionChange);
    }

    return {
      version: VERSION,
      paint, clear, schedule,
      onHighlightRepaint,
      normalizeDoubleClick,
      // 이전 app.js 호출과의 하위 호환. 더 이상 복제 레이어를 스크롤/폭 동기화하지 않는다.
      syncScroll: function () {},
      syncWidth: function () {},
      destroy,
    };
  }

  return {
    VERSION,
    isIdentifierChar,
    identifierRange,
    occurrenceNeedle,
    findMatches,
    textNodesWithOffsets,
    domPoint,
    rangesForMatches,
    supportsCssHighlights,
    install,
  };
});
