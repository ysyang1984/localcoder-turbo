/* LocalCoder CodeMirror adapter — replaces textarea/highlight overlay editing core. */
(function (root) {
  "use strict";

  const CM = root.CodeMirror;
  if (!CM) {
    root.LCTCodeMirror = { available: false, create: function () { throw new Error("CodeMirror is not loaded"); } };
    return;
  }

  const IDENT_CHAR = /[\p{L}\p{N}\p{M}_$]/u;
  const IDENT_TEXT = /^[\p{L}\p{N}\p{M}_$]+$/u;

  function isIdent(ch) { return !!ch && IDENT_CHAR.test(ch); }
  function extOf(path) {
    const n = String(path || "").split("/").pop() || "";
    const i = n.lastIndexOf(".");
    return i >= 0 ? n.slice(i).toLowerCase() : "";
  }

  function modeFor(lang, path) {
    const ext = extOf(path);
    switch (lang) {
      case "javascript":
        return ext === ".jsx" ? "text/jsx" : "javascript";
      case "typescript":
        return { name: "javascript", typescript: true, jsx: ext === ".tsx" };
      case "json":
        return { name: "javascript", json: true };
      case "python": return "python";
      case "html":
        if (ext === ".xml") return "application/xml";
        return "htmlmixed";
      case "css": return "css";
      case "markdown": return "markdown";
      case "shell":
        if ((String(path || "").split("/").pop() || "").toLowerCase() === "dockerfile") return "dockerfile";
        return "shell";
      case "powershell": return "powershell";
      case "yaml": return "yaml";
      case "toml":
        if (ext === ".properties") return "properties";
        return "toml";
      case "go": return "text/x-go";
      case "rust": return "text/x-rustsrc";
      case "ruby": return "ruby";
      case "sql": return "text/x-sql";
      case "clike":
        if ([".java", ".gradle"].includes(ext)) return "text/x-java";
        if ([".kt", ".kts"].includes(ext)) return "text/x-kotlin";
        if (ext === ".cs") return "text/x-csharp";
        if ([".cpp", ".hpp", ".cc", ".cxx"].includes(ext)) return "text/x-c++src";
        if ([".c", ".h"].includes(ext)) return "text/x-csrc";
        return "text/x-c++src";
      default: return null;
    }
  }

  function makeEvent(type, original) {
    let ev;
    try { ev = new Event(type, { bubbles: true, cancelable: true }); }
    catch (_) { ev = { type }; }
    if (original) {
      for (const key of ["key", "code", "ctrlKey", "metaKey", "altKey", "shiftKey", "button", "clientX", "clientY", "pageX", "pageY"]) {
        try { Object.defineProperty(ev, key, { configurable: true, value: original[key] }); } catch (_) {}
      }
      const nativePrevent = ev.preventDefault ? ev.preventDefault.bind(ev) : function () {};
      try {
        ev.preventDefault = function () { nativePrevent(); if (original.preventDefault) original.preventDefault(); };
        ev.stopPropagation = function () { if (original.stopPropagation) original.stopPropagation(); };
      } catch (_) {}
    }
    return ev;
  }

  function create(textarea, opts) {
    opts = opts || {};
    let suppressChange = 0;
    let currentLang = opts.language || "plain";
    let currentPath = opts.path || "";
    let occurrenceMarks = [];
    let occurrenceTimer = 0;
    let ghostNode = null;
    let ghostText = "";
    let ghostAt = -1;
    const listeners = new Map();

    const cm = CM.fromTextArea(textarea, {
      lineNumbers: true,
      lineWrapping: false,
      indentUnit: 4,
      tabSize: 4,
      indentWithTabs: false,
      smartIndent: true,
      electricChars: true,
      matchBrackets: true,
      autoCloseBrackets: true,
      styleActiveLine: true,
      viewportMargin: 20,
      mode: modeFor(currentLang, currentPath),
      extraKeys: {
        "Ctrl-/": function (editor) {
          if (editor.execCommand) editor.execCommand("toggleComment");
        },
        "Cmd-/": function (editor) {
          if (editor.execCommand) editor.execCommand("toggleComment");
        }
      }
    });

    const wrapper = cm.getWrapperElement();
    wrapper.classList.add("lct-codemirror");
    const scroller = cm.getScrollerElement();

    function emit(type, original) {
      const rows = listeners.get(type);
      if (!rows || !rows.length) return true;
      const ev = original && original.type === type ? original : makeEvent(type, original);
      for (const row of rows.slice()) {
        try { row.fn.call(adapter, ev); } catch (err) { console.error(err); }
        if (row.once) removeEventListener(type, row.fn);
      }
      return !ev.defaultPrevented;
    }

    function addEventListener(type, fn, options) {
      if (typeof fn !== "function") return;
      if (!listeners.has(type)) listeners.set(type, []);
      const capture = options === true || !!(options && options.capture);
      const once = !!(options && options.once);
      const row = { fn, capture, once };
      listeners.get(type).push(row);

      // DOM events must preserve capture ordering (AI autocomplete uses capture for Tab).
      if (["keydown", "keyup", "click", "contextmenu", "pointerdown", "pointerup", "mousedown", "mouseup", "dblclick"].includes(type)) {
        wrapper.addEventListener(type, fn, options);
        row.dom = true;
      }
    }

    function removeEventListener(type, fn, options) {
      const rows = listeners.get(type) || [];
      for (let i = rows.length - 1; i >= 0; i--) {
        if (rows[i].fn !== fn) continue;
        if (rows[i].dom) wrapper.removeEventListener(type, fn, options);
        rows.splice(i, 1);
      }
    }

    function clearOccurrences() {
      if (occurrenceTimer) { clearTimeout(occurrenceTimer); occurrenceTimer = 0; }
      for (const m of occurrenceMarks) { try { m.clear(); } catch (_) {} }
      occurrenceMarks = [];
    }

    function scheduleOccurrences(delay) {
      if (occurrenceTimer) clearTimeout(occurrenceTimer);
      occurrenceTimer = setTimeout(function () {
        occurrenceTimer = 0;
        paintOccurrences();
      }, delay == null ? 45 : Math.max(0, Number(delay) || 0));
    }

    function paintOccurrences() {
      clearOccurrences();
      if (!cm.hasFocus() || !cm.somethingSelected()) return;
      const from = cm.getCursor("from"), to = cm.getCursor("to");
      if (from.line !== to.line) return;
      const needle = cm.getRange(from, to);
      if (!needle || needle.length < 2 || needle.length > 256 || needle !== needle.trim() || /[\r\n]/.test(needle)) return;
      const text = cm.getValue();
      const selectedStart = cm.indexFromPos(from);
      const selectedEnd = cm.indexFromPos(to);
      const identOnly = IDENT_TEXT.test(needle);
      let at = 0, count = 0;
      while (at <= text.length - needle.length && count < 400) {
        const found = text.indexOf(needle, at);
        if (found < 0) break;
        const end = found + needle.length;
        const boundaryOK = !identOnly || (!isIdent(text[found - 1]) && !isIdent(text[end]));
        if (boundaryOK && !(found === selectedStart && end === selectedEnd)) {
          occurrenceMarks.push(cm.markText(cm.posFromIndex(found), cm.posFromIndex(end), {
            className: "cm-lct-occurrence",
            clearWhenEmpty: true
          }));
          count++;
        }
        at = found + Math.max(1, needle.length);
      }
    }

    function clearGhost() {
      ghostText = ""; ghostAt = -1;
      if (ghostNode && ghostNode.parentNode) ghostNode.parentNode.removeChild(ghostNode);
      ghostNode = null;
    }

    function showGhost(text, caretIndex) {
      clearGhost();
      text = String(text || "");
      if (!text) return;
      ghostText = text;
      ghostAt = Math.max(0, Math.min(cm.getValue().length, Number(caretIndex) || 0));
      const pos = cm.posFromIndex(ghostAt);
      const coords = cm.cursorCoords(pos, "local");
      const node = document.createElement("pre");
      node.className = "cm-lct-ghost";
      node.textContent = text;
      node.style.left = Math.round(coords.left) + "px";
      node.style.top = Math.round(coords.bottom) + "px";
      wrapper.appendChild(node);
      ghostNode = node;
    }

    function refreshGhost() {
      if (ghostText && ghostAt >= 0) showGhost(ghostText, ghostAt);
    }

    cm.on("change", function () {
      clearOccurrences();
      if (!suppressChange) emit("input");
    });
    cm.on("cursorActivity", function () {
      clearGhost();
      scheduleOccurrences(35);
      if (typeof opts.onCaretChange === "function") opts.onCaretChange();
    });
    cm.on("scroll", function () {
      refreshGhost();
      emit("scroll");
    });
    cm.on("focus", function () { scheduleOccurrences(20); });
    cm.on("blur", clearOccurrences);

    function selectionIndexes() {
      return {
        start: cm.indexFromPos(cm.getCursor("from")),
        end: cm.indexFromPos(cm.getCursor("to"))
      };
    }
    function setSelection(start, end, direction) {
      const len = cm.getValue().length;
      start = Math.max(0, Math.min(len, Number(start) || 0));
      end = Math.max(start, Math.min(len, Number(end) || 0));
      const a = cm.posFromIndex(start), b = cm.posFromIndex(end);
      if (direction === "backward") cm.setSelection(b, a, { scroll: false });
      else cm.setSelection(a, b, { scroll: false });
    }

    const adapter = {
      _cm: cm,
      _textarea: textarea,
      get value() { return cm.getValue(); },
      set value(v) {
        v = String(v == null ? "" : v);
        if (v === cm.getValue()) return;
        suppressChange++;
        try { cm.setValue(v); } finally { suppressChange--; }
        clearOccurrences(); clearGhost();
      },
      get selectionStart() { return selectionIndexes().start; },
      set selectionStart(v) { setSelection(v, selectionIndexes().end); },
      get selectionEnd() { return selectionIndexes().end; },
      set selectionEnd(v) { setSelection(selectionIndexes().start, v); },
      get selectionDirection() {
        const a = cm.getCursor("anchor"), h = cm.getCursor("head");
        return cm.indexFromPos(h) < cm.indexFromPos(a) ? "backward" : "forward";
      },
      get scrollTop() { return scroller.scrollTop; },
      set scrollTop(v) { scroller.scrollTop = Number(v) || 0; },
      get scrollLeft() { return scroller.scrollLeft; },
      set scrollLeft(v) { scroller.scrollLeft = Number(v) || 0; },
      get scrollWidth() { return scroller.scrollWidth; },
      get scrollHeight() { return scroller.scrollHeight; },
      get clientWidth() { return scroller.clientWidth; },
      get clientHeight() { return scroller.clientHeight; },
      focus() { cm.focus(); },
      blur() { try { cm.getInputField().blur(); } catch (_) {} },
      setSelectionRange(start, end, direction) { setSelection(start, end, direction); },
      setRangeText(replacement, start, end, selectionMode) {
        const len = cm.getValue().length;
        start = Math.max(0, Math.min(len, Number(start) || 0));
        end = Math.max(start, Math.min(len, Number(end) || 0));
        replacement = String(replacement == null ? "" : replacement);
        suppressChange++;
        try { cm.replaceRange(replacement, cm.posFromIndex(start), cm.posFromIndex(end), "+lct"); }
        finally { suppressChange--; }
        const after = start + replacement.length;
        if (selectionMode === "select") setSelection(start, after);
        else if (selectionMode === "start") setSelection(start, start);
        else if (selectionMode === "preserve") setSelection(start, after);
        else setSelection(after, after);
        clearOccurrences(); clearGhost();
      },
      replaceSelection(text) {
        text = String(text == null ? "" : text);
        cm.replaceSelection(text, "end", "+lct-paste");
        clearOccurrences(); clearGhost();
      },
      revealRange(start, end) {
        const len = cm.getValue().length;
        start = Math.max(0, Math.min(len, Number(start) || 0));
        end = Math.max(start, Math.min(len, Number(end) || 0));
        const a = cm.posFromIndex(start), b = cm.posFromIndex(end);
        cm.setSelection(a, b);
        cm.scrollIntoView({ from: a, to: b }, 60);
      },
      addEventListener,
      removeEventListener,
      dispatchEvent(ev) { return emit(ev && ev.type ? ev.type : "", ev); },
      setLanguage(lang, path) {
        currentLang = lang || "plain";
        currentPath = path || "";
        cm.setOption("mode", modeFor(currentLang, currentPath));
      },
      refresh() { cm.refresh(); },
      syncExtras() { refreshGhost(); },
      showGhost,
      clearGhost,
      scheduleOccurrences,
      clearOccurrences,
      getWrapperElement() { return wrapper; },
      coordsAtIndex(index) { return cm.cursorCoords(cm.posFromIndex(index), "local"); },
      lineAtIndex(index) { return cm.getLine(cm.posFromIndex(index).line); }
    };

    return adapter;
  }

  root.LCTCodeMirror = {
    available: true,
    version: "5.58.3-lct-1.9.0",
    modeFor: modeFor,
    create: create,
  };
})(typeof window !== "undefined" ? window : globalThis);
