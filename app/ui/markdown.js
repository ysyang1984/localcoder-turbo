/* ============================================================
   경량 Markdown 렌더러 — 외부 의존성 없음
   코드 펜스는 highlight.js(HL)로 강조한다.
   원본의 HTML 태그는 그대로 실행하지 않고 항상 이스케이프한다.
   ============================================================ */
window.MD = window.MD || (function () {
  "use strict";

  const esc = (s) =>
    s.replace(/[&<>"]/g, (c) =>
      c === "&" ? "&amp;" : c === "<" ? "&lt;" : c === ">" ? "&gt;" : "&quot;");

  /** 상대 경로를 /preview/ 아래로 옮겨 프로젝트 파일이 실제로 보이게 한다. */
  function resolveUrl(url, baseDir) {
    const u = (url || "").trim();
    if (!u) return "";
    if (/^(https?:|data:|mailto:|#|\/)/i.test(u)) return u;
    const parts = (baseDir ? baseDir.split("/") : []).filter(Boolean);
    for (const seg of u.split("/")) {
      if (seg === "" || seg === ".") continue;
      if (seg === "..") parts.pop();
      else parts.push(seg);
    }
    return "/preview/" + parts.map(encodeURIComponent).join("/");
  }

  /* ── 인라인 ────────────────────────────────────────────────── */
  function inline(text, baseDir) {
    const codes = [];
    // 인라인 코드는 먼저 빼 두어 다른 규칙이 건드리지 못하게 한다.
    let s = text.replace(/`([^`\n]+)`/g, (_, c) => {
      codes.push("<code>" + esc(c) + "</code>");
      return "\u0000" + (codes.length - 1) + "\u0000";
    });

    s = esc(s);

    // 이미지가 링크보다 먼저다.
    s = s.replace(/!\[([^\]]*)\]\(([^)\s]+)(?:\s+&quot;[^&]*&quot;)?\)/g,
      (_, alt, src) => `<img src="${resolveUrl(src, baseDir)}" alt="${alt}" loading="lazy">`);
    s = s.replace(/\[([^\]]+)\]\(([^)\s]+)(?:\s+&quot;[^&]*&quot;)?\)/g,
      (_, label, href) => {
        const u = resolveUrl(href, baseDir);
        const ext = /^(https?:)/i.test(u) ? ' target="_blank" rel="noreferrer noopener"' : "";
        return `<a href="${u}"${ext}>${label}</a>`;
      });

    s = s.replace(/\*\*\*([^*]+)\*\*\*/g, "<strong><em>$1</em></strong>");
    s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/__([^_]+)__/g, "<strong>$1</strong>");
    s = s.replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>");
    s = s.replace(/(^|[^_])_([^_\n]+)_/g, "$1<em>$2</em>");
    s = s.replace(/~~([^~]+)~~/g, "<del>$1</del>");

    return s.replace(/\u0000(\d+)\u0000/g, (_, i) => codes[+i]);
  }

  /* ── 블록 ──────────────────────────────────────────────────── */
  function render(src, baseDir) {
    const lines = String(src).replace(/\r\n/g, "\n").split("\n");
    const out = [];
    let i = 0;

    const listStack = [];      // {tag, indent}
    const closeLists = (toIndent) => {
      while (listStack.length && listStack[listStack.length - 1].indent >= toIndent) {
        out.push("</li></" + listStack.pop().tag + ">");
      }
    };

    while (i < lines.length) {
      const line = lines[i];

      // 코드 펜스
      const fence = line.match(/^\s*(```+|~~~+)\s*([\w+-]*)\s*$/);
      if (fence) {
        closeLists(0);
        const marker = fence[1][0];
        const lang = (fence[2] || "").toLowerCase();
        const body = [];
        i++;
        while (i < lines.length && !new RegExp("^\\s*" + marker + "{3,}\\s*$").test(lines[i])) {
          body.push(lines[i]); i++;
        }
        i++;   // 닫는 펜스
        const code = body.join("\n");
        const html = (typeof HL !== "undefined" && lang)
          ? HL.highlight(code, MD.langAlias(lang))
          : esc(code);
        out.push('<pre class="md-code"><code>' + html + "</code></pre>");
        continue;
      }

      // 표
      if (/\|/.test(line) && i + 1 < lines.length &&
          /^\s*\|?[\s:|-]+\|[\s:|-]*$/.test(lines[i + 1])) {
        closeLists(0);
        const cells = (row) =>
          row.replace(/^\s*\|/, "").replace(/\|\s*$/, "").split("|").map((c) => c.trim());
        const head = cells(line);
        const align = cells(lines[i + 1]).map((c) =>
          /^:-+:$/.test(c) ? "center" : /-+:$/.test(c) ? "right" : "left");
        i += 2;
        let t = '<table class="md-table"><thead><tr>';
        head.forEach((h, n) =>
          t += `<th style="text-align:${align[n] || "left"}">${inline(h, baseDir)}</th>`);
        t += "</tr></thead><tbody>";
        while (i < lines.length && /\S/.test(lines[i]) && lines[i].includes("|")) {
          const row = cells(lines[i]);
          t += "<tr>" + row.map((c, n) =>
            `<td style="text-align:${align[n] || "left"}">${inline(c, baseDir)}</td>`).join("") + "</tr>";
          i++;
        }
        out.push(t + "</tbody></table>");
        continue;
      }

      // 제목
      const h = line.match(/^(#{1,6})\s+(.*)$/);
      if (h) {
        closeLists(0);
        const n = h[1].length;
        out.push(`<h${n}>${inline(h[2].replace(/\s+#+\s*$/, ""), baseDir)}</h${n}>`);
        i++; continue;
      }

      // 수평선
      if (/^\s*([-*_])\s*(\1\s*){2,}$/.test(line)) {
        closeLists(0); out.push("<hr>"); i++; continue;
      }

      // 인용
      if (/^\s*>/.test(line)) {
        closeLists(0);
        const body = [];
        while (i < lines.length && /^\s*>/.test(lines[i])) {
          body.push(lines[i].replace(/^\s*>\s?/, "")); i++;
        }
        out.push("<blockquote>" + render(body.join("\n"), baseDir) + "</blockquote>");
        continue;
      }

      // 목록
      const li = line.match(/^(\s*)([-*+]|\d+[.)])\s+(.*)$/);
      if (li) {
        const indent = li[1].replace(/\t/g, "    ").length;
        const tag = /\d/.test(li[2]) ? "ol" : "ul";
        const top = listStack[listStack.length - 1];
        if (!top || indent > top.indent) {
          listStack.push({ tag, indent });
          out.push("<" + tag + "><li>");
        } else {
          closeLists(indent + 1);
          if (!listStack.length) { listStack.push({ tag, indent }); out.push("<" + tag + "><li>"); }
          else out.push("</li><li>");
        }
        // 체크박스
        let body = li[3];
        const box = body.match(/^\[([ xX])\]\s+(.*)$/);
        if (box) {
          out.push(`<input type="checkbox" disabled${box[1] === " " ? "" : " checked"}> `);
          body = box[2];
        }
        out.push(inline(body, baseDir));
        i++; continue;
      }

      // 빈 줄
      if (!line.trim()) { closeLists(0); i++; continue; }

      // 문단
      closeLists(0);
      const para = [];
      while (i < lines.length && lines[i].trim() &&
             !/^(\s*(#{1,6}\s|>|```|~~~)|(\s*([-*+]|\d+[.)])\s))/.test(lines[i])) {
        para.push(lines[i]); i++;
      }
      if (para.length) out.push("<p>" + inline(para.join("\n"), baseDir).replace(/\n/g, "<br>") + "</p>");
      else i++;
    }
    closeLists(0);
    return out.join("\n");
  }

  const ALIAS = {
    js: "javascript", jsx: "javascript", ts: "typescript", tsx: "typescript",
    py: "python", sh: "shell", bash: "shell", zsh: "shell", console: "shell",
    ps: "powershell", ps1: "powershell", yml: "yaml", rs: "rust", rb: "ruby",
    golang: "go", c: "clike", cpp: "clike", java: "clike", cs: "clike",
    kotlin: "clike", swift: "clike", ini: "toml", conf: "toml",
  };

  return {
    render,
    resolveUrl,
    langAlias: (l) => ALIAS[l] || l,
  };
})();
