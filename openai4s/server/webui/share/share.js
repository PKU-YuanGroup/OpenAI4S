/* OpenAI4S read-only share viewer — self-contained, no external deps.
 * Runs under a strict CSP (script-src 'self'); all untrusted content is placed
 * via textContent, never innerHTML, so shared-session text cannot inject markup.
 */
(function () {
  "use strict";

  var I18N = {
    en: {
      runLocally: "Run locally", runTitle: "Run or continue this session locally",
      runStep1: "Install & start OpenAI4S:", runStep2: "Import this snapshot:",
      runStep3: "The imported session opens view-only. Use “Restart fresh” to establish a trusted runtime, then continue or fork.",
      copy: "Copy", copied: "Copied", downloadBundle: "Download bundle",
      conversation: "Conversation", notebook: "Notebook", artifacts: "Artifacts",
      hidden: "hidden non-scientific cell(s)", download: "Download",
      footer: "A read-only snapshot shared via OpenAI4S. The link is a credential — anyone with it can view this content.",
      langToggle: "中文",
      review: "Automatic review", followupLabel: "Review findings · {0} to check", followupBare: "Review findings",
      firstRows: "Only the first {0} rows are shown.",
      firstChars: "Only the first {0} characters are shown.",
    },
    zh: {
      runLocally: "在本地运行", runTitle: "在本地查看或继续该会话",
      runStep1: "安装并启动 OpenAI4S：", runStep2: "导入本快照：",
      runStep3: "导入的会话为只读隔离态。点击「重新启动全新运行时」建立可信内核后即可继续或分叉。",
      copy: "复制", copied: "已复制", downloadBundle: "下载数据包",
      conversation: "对话", notebook: "Notebook", artifacts: "产物",
      hidden: "个非科学单元已隐藏", download: "下载",
      footer: "经 OpenAI4S 分享的只读快照。链接即凭据——任何持有链接的人都能查看本内容。",
      langToggle: "EN",
      review: "自动审核", followupLabel: "审核发现 · 待核实 {0} 条", followupBare: "审核发现",
      firstRows: "只显示前 {0} 行。",
      firstChars: "只显示前 {0} 个字符。",
    },
  };
  var lang = (navigator.language || "en").toLowerCase().indexOf("zh") === 0 ? "zh" : "en";

  function t(k) { return (I18N[lang] && I18N[lang][k]) || I18N.en[k] || k; }
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function api(path) {
    return fetch(path, { credentials: "omit" }).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    });
  }

  function applyI18n() {
    var nodes = document.querySelectorAll("[data-i18n]");
    for (var i = 0; i < nodes.length; i++) {
      var k = nodes[i].getAttribute("data-i18n");
      if (I18N[lang][k]) nodes[i].textContent = I18N[lang][k];
    }
    document.getElementById("lang-btn").textContent = t("langToggle");
  }

  /* ---- minimal, safe markdown ---- */
  function renderMarkdown(container, text) {
    var lines = String(text || "").split("\n");
    var i = 0;
    while (i < lines.length) {
      if (lines[i].indexOf("```") === 0) {
        var buf = [];
        i++;
        while (i < lines.length && lines[i].indexOf("```") !== 0) { buf.push(lines[i]); i++; }
        i++;
        var pre = el("pre"); pre.appendChild(el("code", null, buf.join("\n")));
        container.appendChild(pre);
        continue;
      }
      var para = [];
      while (i < lines.length && lines[i].trim() !== "" && lines[i].indexOf("```") !== 0) {
        para.push(lines[i]); i++;
      }
      while (i < lines.length && lines[i].trim() === "") i++;
      if (para.length) container.appendChild(inlineParagraph(para.join("\n")));
    }
  }
  function inlineParagraph(text) {
    var p = el("p");
    // Split on `code` and **bold**; everything else is plain text.
    var re = /(`[^`]+`|\*\*[^*]+\*\*)/g;
    var last = 0, m;
    while ((m = re.exec(text)) !== null) {
      if (m.index > last) p.appendChild(document.createTextNode(text.slice(last, m.index)));
      var tok = m[0];
      if (tok.charAt(0) === "`") p.appendChild(el("code", null, tok.slice(1, -1)));
      else p.appendChild(el("strong", null, tok.slice(2, -2)));
      last = m.index + tok.length;
    }
    if (last < text.length) p.appendChild(document.createTextNode(text.slice(last)));
    return p;
  }

  /* H-10: the automatic review handing findings back to the agent. Its label
   * and findings, never the follow-up prompt (which the view no longer
   * carries); the speaker is the review, not the person. */
  function followupBox(label) {
    var items = Array.isArray(label.items) ? label.items : [];
    var count = typeof label.findings === "number" && label.findings > 0 ? label.findings : items.length;
    var box = el("div", "msg review-followup");
    box.appendChild(el("div", "role", t("review")));
    var body = el("div", "msg-body");
    body.appendChild(el("p", "muted", count ? t("followupLabel").split("{0}").join(String(count)) : t("followupBare")));
    var list = el("ul");
    items.forEach(function (item) {
      if (!item || typeof item.id !== "number") return;
      var li = el("li");
      li.appendChild(el("strong", null, String(item.severity || "medium")));
      li.appendChild(document.createTextNode(" " + String(item.title || "")));
      if (item.detail) li.appendChild(el("div", "muted", String(item.detail)));
      list.appendChild(li);
    });
    if (list.childNodes.length) body.appendChild(list);
    box.appendChild(body);
    return box;
  }

  function renderMessages(view) {
    var host = document.getElementById("messages");
    (view.messages || []).forEach(function (m) {
      if (m.role === "user" && m.review_followup && typeof m.review_followup === "object") {
        host.appendChild(followupBox(m.review_followup));
        return;
      }
      var box = el("div", "msg " + (m.role === "user" ? "user" : "assistant"));
      box.appendChild(el("div", "role", m.role));
      var body = el("div", "msg-body");
      if (m.role === "user") body.appendChild(el("div", null, m.content || ""));
      else renderMarkdown(body, m.content || "");
      box.appendChild(body);
      host.appendChild(box);
    });
  }

  function renderCells(view) {
    var host = document.getElementById("cells");
    (view.cells || []).forEach(function (c) {
      var cell = el("div", "cell");
      cell.appendChild(el("div", "cell-head",
        "[" + (c.state_revision || "") + "] " + (c.language || "python") +
        (c.status ? " · " + c.status : "")));
      var pre = el("pre", "cell-src"); pre.appendChild(el("code", null, c.source || ""));
      cell.appendChild(pre);
      var out = el("div", "out");
      if (c.stdout) out.appendChild(streamBlock(c.stdout, c.stdout_truncated));
      if (c.stderr) { var e = el("div", "err"); e.appendChild(streamBlock(c.stderr, c.stderr_truncated)); out.appendChild(e); }
      if (c.error) { var er = el("div", "err"); er.appendChild(el("pre", null, c.error)); out.appendChild(er); }
      cell.appendChild(out);
      (c.figure_refs || []).forEach(function (f) {
        var fig = el("figure");
        var img = el("img"); img.src = "/api/artifacts/" + f.sha256; img.alt = f.filename;
        fig.appendChild(img);
        cell.appendChild(fig);
      });
      host.appendChild(cell);
    });
    if (view.hidden_cell_count) {
      var note = document.getElementById("hidden-note");
      note.textContent = view.hidden_cell_count + " " + t("hidden");
      note.hidden = false;
    }
  }
  function streamBlock(text, truncated) {
    var pre = el("pre", null, truncated ? text + "\n…(truncated)" : text);
    return pre;
  }

  var INLINE_IMG = { "image/png": 1, "image/jpeg": 1, "image/gif": 1, "image/webp": 1 };
  function renderArtifacts(view) {
    var grid = document.getElementById("artifact-grid");
    (view.artifacts || []).forEach(function (a) {
      var card = el("div", "art");
      if (INLINE_IMG[a.content_type]) {
        var img = el("img"); img.src = "/api/artifacts/" + a.sha256; img.alt = a.filename;
        card.appendChild(img);
      }
      card.appendChild(el("div", "art-name", a.filename));
      card.appendChild(el("div", "art-meta", (a.content_type || "") + " · " + bytes(a.size_bytes)));
      card.onclick = function () { openArtifact(a); };
      grid.appendChild(card);
    });
  }
  function bytes(n) {
    n = Number(n || 0);
    if (n < 1024) return n + " B";
    if (n < 1048576) return (n / 1024).toFixed(1) + " KB";
    return (n / 1048576).toFixed(1) + " MB";
  }

  var CSV_ROWS = 200, TEXT_CHARS = 200000;
  function cutNote(key, shown) { return el("p", "muted", t(key).split("{0}").join(String(shown))); }

  var openings = 0;
  function openArtifact(a) {
    var url = "/api/artifacts/" + a.sha256;
    var body = document.getElementById("preview-body");
    var opening = ++openings;
    function read(draw) {
      fetch(url, { credentials: "omit" }).then(function (r) { return r.text(); }).then(function (txt) {
        if (opening === openings) draw(txt); // else another file is open by now
      });
    }
    body.textContent = "";
    if (INLINE_IMG[a.content_type]) {
      var img = el("img"); img.src = url; body.appendChild(img);
    } else if (a.content_type === "text/csv" || /\.csv$/i.test(a.filename || "")) {
      read(function (txt) { csvPreview(body, txt); });
    } else if ((a.content_type || "").indexOf("text/") === 0) {
      read(function (txt) {
        body.appendChild(el("pre", null, txt.slice(0, TEXT_CHARS)));
        if (txt.length > TEXT_CHARS) body.appendChild(cutNote("firstChars", TEXT_CHARS));
      });
    } else {
      var link = el("a", "primary", t("download")); link.href = url; link.download = a.filename;
      body.appendChild(link);
    }
    document.getElementById("preview-overlay").hidden = false;
  }

  /* ---- CSV, read as the workbench reads it (readCell in
   * frontend/src/features/csv/csv.ts; csv.prop.test.ts holds the two together) ---- */
  function cellEnd(txt, from) {
    while (from < txt.length && txt.charAt(from) !== "," && txt.charAt(from) !== "\n") from++;
    return from;
  }
  function withoutCr(s) { return s.replace(/\r/g, ""); }
  /* A quote opens a quoted cell only at its start (`12" pipe` is text), and such
   * a cell may hold commas and line breaks. One that runs over a line break
   * without ending at its closing quote is text, so that it hides no row. */
  function readCell(txt, from) {
    var end = cellEnd(txt, from);
    var plain = { text: withoutCr(txt.slice(from, end)), end: end };
    var lead = /^\s*"/.exec(txt.slice(from, end));
    if (!lead) return plain;
    var open = from + lead[0].length;
    var close = txt.indexOf('"', open);
    while (close >= 0 && txt.charAt(close + 1) === '"') close = txt.indexOf('"', close + 2);
    if (close < 0) return plain;
    var quoted = txt.slice(open, close);
    var last = cellEnd(txt, close + 1);
    var tail = txt.slice(close + 1, last);
    if (tail.trim() && quoted.indexOf("\n") >= 0) return plain;
    return { text: withoutCr(lead[0].slice(0, -1)) + quoted.replace(/""/g, '"') + withoutCr(tail), end: last };
  }
  /* The first `most` rows that hold anything. */
  function csvRows(txt, most) {
    // Lines that end with CR alone, as the first one tells; a cell may hold an LF.
    if (txt.indexOf("\n") < 0 || /^[^\r\n]*\r(?![\r\n])/.test(txt)) txt = txt.replace(/\r\n?/g, "\n");
    var rows = [], row = [];
    for (var at = 0; at <= txt.length && rows.length < most;) {
      var cell = readCell(txt, at);
      row.push(cell.text);
      at = cell.end + 1;
      if (txt.charAt(cell.end) === ",") continue;
      if (row.join("").trim()) rows.push(row);
      row = [];
    }
    return rows;
  }
  function csvPreview(body, txt) {
    var rows = csvRows(txt, CSV_ROWS + 2); // the header, and one row more than is drawn
    var table = el("table", "csv");
    rows.slice(0, CSV_ROWS + 1).forEach(function (row, r) {
      var tr = el("tr");
      row.forEach(function (cell) { tr.appendChild(el(r === 0 ? "th" : "td", null, cell)); });
      table.appendChild(tr);
    });
    body.appendChild(table);
    if (rows.length > CSV_ROWS + 1) body.appendChild(cutNote("firstRows", CSV_ROWS));
  }

  function setup(meta, view) {
    var s = view.session || {};
    document.getElementById("title").textContent = s.name || s.task_summary || "Shared session";
    var sub = [];
    if (s.model) sub.push(s.model);
    if (s.project_name) sub.push(s.project_name);
    document.getElementById("subtitle").textContent = sub.join(" · ");

    var origin = window.location.origin;
    document.getElementById("import-cmd").textContent = "openai4s share import " + origin + "/";
    document.getElementById("bundle-link").href = "/bundle";

    document.getElementById("run-btn").onclick = function () {
      var p = document.getElementById("run-panel");
      p.hidden = !p.hidden;
    };
    document.getElementById("copy-import").onclick = function (ev) {
      var cmd = document.getElementById("import-cmd").textContent;
      if (navigator.clipboard) navigator.clipboard.writeText(cmd);
      ev.target.textContent = t("copied");
    };
    document.getElementById("lang-btn").onclick = function () {
      lang = lang === "zh" ? "en" : "zh"; applyI18n();
    };
    document.getElementById("preview-close").onclick = function () {
      document.getElementById("preview-overlay").hidden = true;
    };
    document.getElementById("preview-overlay").onclick = function (ev) {
      if (ev.target.id === "preview-overlay") ev.currentTarget.hidden = true;
    };
    document.onkeydown = function (ev) {
      if (ev.key === "Escape") document.getElementById("preview-overlay").hidden = true;
    };

    applyI18n();
    renderMessages(view);
    renderCells(view);
    renderArtifacts(view);
  }

  Promise.all([api("/api/meta"), api("/api/view")]).then(function (r) {
    setup(r[0], r[1]);
  }).catch(function (err) {
    document.getElementById("messages").appendChild(
      el("div", "muted", "Unable to load this share (" + err.message + ")."));
  });
})();
