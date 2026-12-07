// The OpenAI4S standard library book: search, theme, language, navigation.
// No dependencies. `window.STD_INDEX` comes from search-index.<lang>.js.
(function () {
  "use strict";

  var doc = document.documentElement;
  var body = document.body;
  var root = body.getAttribute("data-root") || "";

  function store(key, value) {
    try {
      localStorage.setItem(key, value);
    } catch (error) {
      /* private mode: the choice lasts for this page only */
    }
  }

  // ---- theme ----------------------------------------------------------
  var themeButton = document.querySelector(".theme");
  if (themeButton) {
    themeButton.addEventListener("click", function () {
      var next = doc.dataset.theme === "light" ? "dark" : "light";
      doc.dataset.theme = next;
      store("theme", next);
    });
  }

  // ---- language -------------------------------------------------------
  // The switch keeps the reader on the same item, and remembers the choice
  // under the key the project site uses.
  var languageLink = document.querySelector(".lang");
  if (languageLink) {
    languageLink.addEventListener("click", function () {
      store("o4s-lang", languageLink.getAttribute("data-set-lang") || "en");
      if (location.hash) {
        languageLink.href = languageLink.href.split("#")[0] + location.hash;
      }
    });
  }

  // ---- sidebar on narrow screens --------------------------------------
  var menuButton = document.querySelector(".menu");
  var sidebar = document.getElementById("sidebar");
  function setNav(open) {
    body.classList.toggle("nav-open", open);
    if (menuButton) menuButton.setAttribute("aria-expanded", String(open));
  }
  if (menuButton) {
    menuButton.addEventListener("click", function () {
      setNav(!body.classList.contains("nav-open"));
    });
  }
  document.addEventListener("click", function (event) {
    if (!body.classList.contains("nav-open")) return;
    if (sidebar && sidebar.contains(event.target)) return;
    if (menuButton && menuButton.contains(event.target)) return;
    setNav(false);
  });
  if (sidebar) {
    var current = sidebar.querySelector('[aria-current="page"]');
    if (current && current.offsetTop > sidebar.clientHeight - 80) {
      sidebar.scrollTop = current.offsetTop - sidebar.clientHeight / 2;
    }
  }

  // ---- search ---------------------------------------------------------
  var input = document.getElementById("search");
  var panel = document.getElementById("results");
  var selected = -1;

  function escapeHtml(text) {
    return text.replace(/[&<>"]/g, function (char) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[char];
    });
  }

  function score(entry, terms) {
    var name = entry.n.toLowerCase();
    var last = name.split(/[. ]/).pop();
    var summary = entry.s.toLowerCase();
    var total = 0;
    for (var i = 0; i < terms.length; i++) {
      var term = terms[i];
      var points = 0;
      if (name === term) points = 100;
      else if (last === term) points = 80;
      else if (last.indexOf(term) === 0) points = 60;
      else if (name.indexOf(term) === 0) points = 55;
      else if (name.indexOf("." + term) >= 0 || name.indexOf("_" + term) >= 0) points = 45;
      else if (name.indexOf(term) >= 0) points = 35;
      else if (summary.indexOf(term) >= 0) points = 10;
      else return 0;
      total += points;
    }
    return total - name.length / 100;
  }

  function highlight(name, terms) {
    var lower = name.toLowerCase();
    var marks = [];
    terms.forEach(function (term) {
      var at = lower.indexOf(term);
      if (at >= 0) marks.push([at, at + term.length]);
    });
    marks.sort(function (a, b) {
      return a[0] - b[0];
    });
    var out = "";
    var position = 0;
    marks.forEach(function (mark) {
      if (mark[0] < position) return;
      out += escapeHtml(name.slice(position, mark[0]));
      out += "<mark>" + escapeHtml(name.slice(mark[0], mark[1])) + "</mark>";
      position = mark[1];
    });
    return out + escapeHtml(name.slice(position));
  }

  function close() {
    if (!panel) return;
    panel.hidden = true;
    panel.innerHTML = "";
    selected = -1;
    if (input) input.setAttribute("aria-expanded", "false");
  }

  function select(index) {
    var links = panel.querySelectorAll("a");
    if (!links.length) return;
    selected = (index + links.length) % links.length;
    links.forEach(function (link, at) {
      link.setAttribute("aria-selected", String(at === selected));
    });
    links[selected].scrollIntoView({ block: "nearest" });
  }

  function search() {
    var query = input.value.trim().toLowerCase();
    if (!query) {
      close();
      return;
    }
    var terms = query.split(/\s+/);
    var matches = [];
    var index = window.STD_INDEX || [];
    for (var i = 0; i < index.length; i++) {
      var points = score(index[i], terms);
      if (points > 0) matches.push([points, index[i]]);
    }
    matches.sort(function (a, b) {
      return b[0] - a[0];
    });
    var html = matches
      .slice(0, 14)
      .map(function (match) {
        var entry = match[1];
        return (
          '<a role="option" href="' +
          escapeHtml(root + entry.u) +
          '"><span class="r-name">' +
          highlight(entry.n, terms) +
          '</span><span class="r-kind">' +
          escapeHtml(entry.k) +
          '</span><span class="r-sum">' +
          escapeHtml(entry.s) +
          "</span></a>"
        );
      })
      .join("");
    panel.innerHTML =
      html || '<div class="empty">' + escapeHtml(input.getAttribute("data-empty") || "") + "</div>";
    panel.hidden = false;
    input.setAttribute("aria-expanded", "true");
    selected = -1;
    if (matches.length) select(0);
  }

  if (input && panel) {
    input.addEventListener("input", search);
    input.addEventListener("focus", function () {
      if (input.value.trim()) search();
    });
    input.addEventListener("keydown", function (event) {
      if (event.isComposing) return;
      if (event.key === "ArrowDown") {
        event.preventDefault();
        select(selected + 1);
      } else if (event.key === "ArrowUp") {
        event.preventDefault();
        select(selected - 1);
      } else if (event.key === "Enter") {
        var links = panel.querySelectorAll("a");
        if (links[selected]) {
          event.preventDefault();
          location.href = links[selected].href;
        }
      } else if (event.key === "Escape") {
        close();
        input.blur();
      }
    });
    document.addEventListener("click", function (event) {
      if (!panel.contains(event.target) && event.target !== input) close();
    });
    document.addEventListener("keydown", function (event) {
      if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey) return;
      var target = event.target;
      var typing =
        target instanceof HTMLElement &&
        (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName));
      if (typing) return;
      if (event.key === "/" || event.key === "s" || event.key === "S") {
        event.preventDefault();
        input.focus();
        input.select();
      }
    });
  }

  // ---- copy buttons on code blocks ------------------------------------
  if (navigator.clipboard) {
    var label = doc.getAttribute("data-lang") === "zh" ? ["复制", "已复制"] : ["Copy", "Copied"];
    document.querySelectorAll(".code").forEach(function (block) {
      var button = document.createElement("button");
      button.type = "button";
      button.className = "copy";
      button.textContent = label[0];
      button.addEventListener("click", function () {
        var code = block.querySelector("code");
        navigator.clipboard.writeText(code ? code.textContent : "").then(function () {
          button.textContent = label[1];
          setTimeout(function () {
            button.textContent = label[0];
          }, 1200);
        });
      });
      block.appendChild(button);
    });
  }

  // ---- "on this page" follows the scroll ------------------------------
  var tocLinks = Array.prototype.slice.call(document.querySelectorAll(".toc a"));
  if (tocLinks.length && "IntersectionObserver" in window) {
    var byId = {};
    tocLinks.forEach(function (link) {
      byId[decodeURIComponent(link.hash.slice(1))] = link;
    });
    var visible = {};
    var observer = new IntersectionObserver(
      function (entries) {
        entries.forEach(function (entry) {
          visible[entry.target.id] = entry.isIntersecting;
        });
        var active = null;
        for (var i = 0; i < tocLinks.length; i++) {
          var id = decodeURIComponent(tocLinks[i].hash.slice(1));
          if (visible[id]) {
            active = tocLinks[i];
            break;
          }
        }
        if (!active) return;
        tocLinks.forEach(function (link) {
          link.classList.toggle("active", link === active);
        });
      },
      { rootMargin: "-60px 0px -65% 0px" }
    );
    Object.keys(byId).forEach(function (id) {
      var target = document.getElementById(id);
      if (target) observer.observe(target);
    });
  }
})();
