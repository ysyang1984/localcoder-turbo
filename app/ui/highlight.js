/* ============================================================
   경량 구문 강조기 — 외부 의존성 없음
   규칙 기반 스티키(y) 정규식 토크나이저.
   ============================================================ */
const HL = (function () {
  "use strict";

  // 이보다 큰 파일은 강조하지 않는다(입력 지연 방지).
  const MAX_HIGHLIGHT_CHARS = 300000;

  const set = (s) => new Set(s.split(" "));

  const NUM = /0[xXbBoO][\da-fA-F_]+n?|\d[\d_]*(?:\.\d[\d_]*)?(?:[eE][+-]?\d+)?[a-zA-Z%]{0,3}/y;
  const WORD = /[A-Za-z_$][\w$]*/y;
  const WS = /[ \t]+/y;
  // 주석/문자열을 시작할 수 있는 문자는 런에서 제외한다.
  const PUNCT_RUN = /[^\w\s'"`\/#\-<@$]+/y;

  const DQ = /"(?:\\[\s\S]|[^"\\\n])*"?/y;
  const SQ = /'(?:\\[\s\S]|[^'\\\n])*'?/y;
  const BQ = /`(?:\\[\s\S]|[^`\\])*`?/y;

  const C_LINE = /\/\/[^\n]*/y;
  const C_BLOCK = /\/\*[\s\S]*?(?:\*\/|$)/y;
  const HASH = /#[^\n]*/y;

  /* ── 언어 정의 ───────────────────────────────────────────── */
  const JS_CTRL = set("if else for while do switch case default break continue return try catch finally throw await yield");
  const JS_KW = set("const let var function class extends implements new this super import export from as async of in instanceof typeof delete void static get set public private protected readonly abstract interface type enum namespace declare satisfies keyof infer");
  const JS_LIT = set("true false null undefined NaN Infinity");
  const JS_TYPE = set("string number boolean object symbol bigint any unknown never void Array Object String Number Boolean Promise Map Set WeakMap WeakSet Date RegExp Error JSON Math console window document");

  const PY_CTRL = set("if elif else for while try except finally with return yield break continue raise pass match case assert await");
  const PY_KW = set("def class import from as in is not and or lambda global nonlocal del async self cls");
  const PY_LIT = set("None True False Ellipsis NotImplemented");
  const PY_TYPE = set("int str list dict set tuple float bool bytes bytearray complex frozenset object type Exception ValueError TypeError KeyError IndexError RuntimeError OSError IOError StopIteration Any Optional Union Callable Iterable Sequence Mapping List Dict Set Tuple print len range enumerate zip map filter sorted sum min max abs open isinstance hasattr getattr setattr super staticmethod classmethod property");

  const C_CTRL = set("if else for while do switch case default break continue return try catch finally throw goto");
  const C_KW = set("class struct enum interface public private protected static final const void new delete this super extends implements import package namespace using typedef template typename virtual override abstract synchronized volatile transient native inline explicit friend operator func fn let var mut pub impl trait where match move ref dyn crate mod use as unsafe defer go chan select type range");
  const C_LIT = set("true false null nil None NULL nullptr undefined");
  const C_TYPE = set("int long short char float double bool boolean byte string String var auto size_t uint8_t uint16_t uint32_t uint64_t int8_t int16_t int32_t int64_t i8 i16 i32 i64 u8 u16 u32 u64 f32 f64 usize isize str Vec Option Result Box Rc Arc HashMap error interface map");

  const SH_CTRL = set("if then elif else fi for while until do done case esac break continue return exit function switch foreach param begin end process try catch finally throw");
  const SH_KW = set("echo cd set export local readonly source alias unset shift eval exec trap declare typeset let Write-Host Write-Output Get-Item Set-Item New-Item Remove-Item Get-Content Set-Content Join-Path Test-Path Select-Object Where-Object ForEach-Object Get-ChildItem Invoke-RestMethod Invoke-WebRequest Start-Process Stop-Process param");
  const SH_LIT = set("true false null $true $false $null");

  const SQL_CTRL = set("SELECT FROM WHERE JOIN INNER LEFT RIGHT FULL OUTER ON GROUP BY ORDER HAVING LIMIT OFFSET UNION INTERSECT EXCEPT CASE WHEN THEN ELSE END INSERT UPDATE DELETE INTO VALUES SET RETURNING WITH");
  const SQL_KW = set("CREATE ALTER DROP TABLE VIEW INDEX SEQUENCE TRIGGER FUNCTION PROCEDURE DATABASE SCHEMA PRIMARY FOREIGN KEY REFERENCES UNIQUE NOT NULL DEFAULT CHECK CONSTRAINT CASCADE AND OR IN EXISTS BETWEEN LIKE ILIKE IS AS DISTINCT ALL ANY ASC DESC");
  const SQL_TYPE = set("INT INTEGER BIGINT SMALLINT SERIAL VARCHAR CHAR TEXT BOOLEAN DATE TIME TIMESTAMP NUMERIC DECIMAL REAL DOUBLE JSON JSONB UUID BLOB");

  const RUBY_CTRL = set("if elsif else unless while until for do end begin rescue ensure return yield break next case when then retry");
  const RUBY_KW = set("def class module require require_relative include extend attr_accessor attr_reader attr_writer self super new lambda proc puts print raise");
  const RUBY_LIT = set("true false nil");

  const LANGS = {
    javascript: { line: C_LINE, block: C_BLOCK, strings: [DQ, SQ, BQ],
                  ctrl: JS_CTRL, kw: JS_KW, lit: JS_LIT, type: JS_TYPE, dollarWord: true },
    typescript: { line: C_LINE, block: C_BLOCK, strings: [DQ, SQ, BQ],
                  ctrl: JS_CTRL, kw: JS_KW, lit: JS_LIT, type: JS_TYPE, dollarWord: true },
    python:     { line: HASH, strings: [/[rbuf]{0,2}(?:"""[\s\S]*?(?:"""|$)|'''[\s\S]*?(?:'''|$))/iy, DQ, SQ],
                  ctrl: PY_CTRL, kw: PY_KW, lit: PY_LIT, type: PY_TYPE,
                  extra: [{ re: /@[\w.]+/y, cls: "func" }] },
    clike:      { line: C_LINE, block: C_BLOCK, strings: [DQ, SQ],
                  ctrl: C_CTRL, kw: C_KW, lit: C_LIT, type: C_TYPE },
    go:         { line: C_LINE, block: C_BLOCK, strings: [DQ, BQ, SQ],
                  ctrl: C_CTRL, kw: C_KW, lit: C_LIT, type: C_TYPE },
    rust:       { line: C_LINE, block: C_BLOCK, strings: [DQ, SQ],
                  ctrl: C_CTRL, kw: C_KW, lit: C_LIT, type: C_TYPE,
                  extra: [{ re: /#!?\[[^\]]*\]/y, cls: "func" }] },
    ruby:       { line: HASH, strings: [DQ, SQ],
                  ctrl: RUBY_CTRL, kw: RUBY_KW, lit: RUBY_LIT, type: new Set(),
                  extra: [{ re: /[@$][\w]+|:[A-Za-z_]\w*/y, cls: "prop" }] },
    shell:      { line: HASH, strings: [DQ, SQ, BQ],
                  ctrl: SH_CTRL, kw: SH_KW, lit: SH_LIT, type: new Set(),
                  extra: [{ re: /\$\{?[\w:]+\}?|%\w+%/y, cls: "prop" },
                          { re: /^\s*::[^\n]*/y, cls: "comment" },
                          { re: /(?:^|\s)-{1,2}[A-Za-z][\w-]*/y, cls: "attr" }] },
    powershell: { line: HASH, block: /<#[\s\S]*?(?:#>|$)/y, strings: [DQ, SQ],
                  ctrl: SH_CTRL, kw: SH_KW, lit: SH_LIT, type: new Set(),
                  extra: [{ re: /\$[\w:]+/y, cls: "prop" },
                          { re: /(?:^|\s)-[A-Za-z][\w]*/y, cls: "attr" }] },
    sql:        { line: /--[^\n]*/y, block: C_BLOCK, strings: [SQ, DQ],
                  ctrl: SQL_CTRL, kw: SQL_KW, lit: set("TRUE FALSE NULL"),
                  type: SQL_TYPE, caseInsensitiveWords: true },
    json:       { strings: [DQ], lit: set("true false null"),
                  ctrl: new Set(), kw: new Set(), type: new Set(), keyBeforeColon: true },
    yaml:       { line: HASH, strings: [DQ, SQ],
                  lit: set("true false null yes no on off ~"),
                  ctrl: new Set(), kw: new Set(), type: new Set(),
                  keyBeforeColon: true, extra: [{ re: /^\s*-(?=\s)/y, cls: "ctrl" }] },
    toml:       { line: /[#;][^\n]*/y, strings: [DQ, SQ],
                  lit: set("true false"),
                  ctrl: new Set(), kw: new Set(), type: new Set(),
                  keyBeforeColon: true,
                  extra: [{ re: /^\s*\[[^\]\n]*\]/y, cls: "type" }] },
  };

  /* ── HTML / CSS / Markdown 전용 ──────────────────────────── */
  const HTML_RULES = [
    { re: /<!--[\s\S]*?(?:-->|$)/y, cls: "comment" },
    { re: /<!\[CDATA\[[\s\S]*?(?:\]\]>|$)/y, cls: "comment" },
    { re: /<\/?[A-Za-z][\w:-]*/y, cls: "tag" },
    { re: /<!DOCTYPE[^>]*>?/iy, cls: "tag" },
    { re: DQ, cls: "string" }, { re: SQ, cls: "string" },
    { re: /[A-Za-z_:@#][\w:.-]*(?=\s*=)/y, cls: "attr" },
    { re: /[<>\/=]+/y, cls: "punct" },
  ];

  const CSS_RULES = [
    { re: C_BLOCK, cls: "comment" },
    { re: DQ, cls: "string" }, { re: SQ, cls: "string" },
    { re: /@[\w-]+/y, cls: "ctrl" },
    { re: /[.#][A-Za-z_][\w-]*/y, cls: "type" },
    { re: /:{1,2}[A-Za-z-]+(?=[\s{(,:]|$)/y, cls: "func" },
    { re: /[A-Za-z-]+(?=\s*:)/y, cls: "prop" },
    { re: /#[0-9a-fA-F]{3,8}\b/y, cls: "number" },
    { re: NUM, cls: "number" },
    { re: /[{}();:,]+/y, cls: "punct" },
  ];

  function escapeHtml(s) {
    return s.replace(/[&<>]/g, (c) => (c === "&" ? "&amp;" : c === "<" ? "&lt;" : "&gt;"));
  }
  const wrap = (cls, text) =>
    cls ? '<span class="tok-' + cls + '">' + escapeHtml(text) + "</span>" : escapeHtml(text);

  function tryRule(re, code, i) {
    re.lastIndex = i;
    const m = re.exec(code);
    return m && m.index === i && m[0].length ? m[0] : null;
  }

  /* ── 규칙 목록 기반 토크나이저(HTML/CSS 등) ──────────────── */
  function runRules(code, rules) {
    let out = "", i = 0;
    const n = code.length;
    while (i < n) {
      let hit = null;
      for (const r of rules) {
        const t = tryRule(r.re, code, i);
        if (t) { hit = { t, cls: r.cls }; break; }
      }
      if (hit) { out += wrap(hit.cls, hit.t); i += hit.t.length; continue; }
      const ws = tryRule(WS, code, i);
      if (ws) { out += ws; i += ws.length; continue; }
      out += escapeHtml(code[i]); i++;
    }
    return out;
  }

  /* ── Markdown ────────────────────────────────────────────── */
  function markdown(code) {
    let out = "", i = 0;
    const n = code.length;
    let lineStart = true;
    while (i < n) {
      if (lineStart) {
        const fence = tryRule(/```[\s\S]*?(?:\n```|$)/y, code, i);
        if (fence) { out += wrap("string", fence); i += fence.length; lineStart = false; continue; }
        const head = tryRule(/#{1,6}[^\n]*/y, code, i);
        if (head) { out += wrap("key", head); i += head.length; continue; }
        const quote = tryRule(/>[^\n]*/y, code, i);
        if (quote) { out += wrap("comment", quote); i += quote.length; continue; }
        const rule = tryRule(/(?:---+|===+|\*\*\*+)(?=\n|$)/y, code, i);
        if (rule) { out += wrap("ctrl", rule); i += rule.length; continue; }
        const li = tryRule(/[ \t]*(?:[-*+]|\d+\.)(?=\s)/y, code, i);
        if (li) { out += wrap("ctrl", li); i += li.length; lineStart = false; continue; }
      }
      const inline = tryRule(/`[^`\n]*`/y, code, i);
      if (inline) { out += wrap("string", inline); i += inline.length; lineStart = false; continue; }
      const bold = tryRule(/\*\*[^*\n]+\*\*|__[^_\n]+__/y, code, i);
      if (bold) { out += wrap("key", bold); i += bold.length; lineStart = false; continue; }
      const link = tryRule(/!?\[[^\]\n]*\]\([^)\n]*\)/y, code, i);
      if (link) { out += wrap("prop", link); i += link.length; lineStart = false; continue; }
      const ch = code[i];
      lineStart = ch === "\n";
      out += escapeHtml(ch);
      i++;
    }
    return out;
  }

  /* ── 범용 프로그래밍 언어 토크나이저 ─────────────────────── */
  function generic(code, spec) {
    let out = "", i = 0;
    const n = code.length;
    let lineStart = true;

    while (i < n) {
      // 1) 줄 시작 전용 규칙 + 추가 규칙
      let hit = null;
      if (spec.extra) {
        for (const r of spec.extra) {
          const t = tryRule(r.re, code, i);
          if (t) { hit = { t, cls: r.cls }; break; }
        }
      }
      if (hit) {
        out += wrap(hit.cls, hit.t);
        i += hit.t.length;
        lineStart = hit.t.endsWith("\n");
        continue;
      }

      // 2) 주석
      if (spec.block) {
        const t = tryRule(spec.block, code, i);
        if (t) { out += wrap("comment", t); i += t.length; lineStart = false; continue; }
      }
      if (spec.line) {
        const t = tryRule(spec.line, code, i);
        if (t) { out += wrap("comment", t); i += t.length; lineStart = false; continue; }
      }

      // 3) 문자열
      let str = null;
      if (spec.strings) {
        for (const re of spec.strings) {
          const t = tryRule(re, code, i);
          if (t) { str = t; break; }
        }
      }
      if (str) { out += wrap("string", str); i += str.length; lineStart = false; continue; }

      // 4) 숫자
      const num = tryRule(NUM, code, i);
      if (num && /^[\d.]/.test(num)) {
        out += wrap("number", num); i += num.length; lineStart = false; continue;
      }

      // 5) 식별자
      const word = tryRule(WORD, code, i);
      if (word) {
        const probe = spec.caseInsensitiveWords ? word.toUpperCase() : word;
        let cls;
        if (spec.ctrl.has(probe)) cls = "ctrl";
        else if (spec.kw && spec.kw.has(probe)) cls = "key";
        else if (spec.lit && spec.lit.has(probe)) cls = "key";
        else if (spec.type && spec.type.has(probe)) cls = "type";
        else {
          const after = code.slice(i + word.length, i + word.length + 24);
          if (/^\s*\(/.test(after)) cls = "func";
          else if (spec.keyBeforeColon && /^\s*:/.test(after)) cls = "prop";
          else if (/^[A-Z]/.test(word) && word.length > 1) cls = "type";
          else if (code[i - 1] === ".") cls = "prop";
        }
        out += wrap(cls, word);
        i += word.length; lineStart = false;
        continue;
      }

      // 6) 공백 / 구두점
      const ws = tryRule(WS, code, i);
      if (ws) { out += ws; i += ws.length; continue; }
      if (code[i] === "\n") { out += "\n"; i++; lineStart = true; continue; }

      const punct = tryRule(PUNCT_RUN, code, i);
      if (punct) { out += wrap("punct", punct); i += punct.length; lineStart = false; continue; }

      out += wrap("punct", code[i]); i++; lineStart = false;
    }
    return out;
  }

  function highlight(code, lang) {
    if (code.length > MAX_HIGHLIGHT_CHARS) return escapeHtml(code);
    try {
      if (lang === "html") return runRules(code, HTML_RULES);
      if (lang === "css") return runRules(code, CSS_RULES);
      if (lang === "markdown") return markdown(code);
      const spec = LANGS[lang];
      if (!spec) return escapeHtml(code);
      return generic(code, spec);
    } catch (e) {
      // 강조가 실패해도 편집은 계속되어야 한다.
      return escapeHtml(code);
    }
  }

  return { highlight, MAX_HIGHLIGHT_CHARS };
})();
