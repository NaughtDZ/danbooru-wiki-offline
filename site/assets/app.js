/* Danbooru Wiki · offline viewer
 * Plain ES2018, no build step. Data lives in ./data.
 */
(function () {
  "use strict";

  var SHARD_SIZE = 1000;
  var state = {
    meta: null,
    index: [],
    lowerTitles: [],
    lowerAliases: [],
    posById: new Map(),
    posByTitle: new Map(),
    posByAlias: new Map(),
    shards: new Map(),
    fts: null,
    currentPos: -1,
    query: ""
  };

  var $ = function (sel, root) { return (root || document).querySelector(sel); };
  var app = document.getElementById("app");
  var input = document.getElementById("q");
  var suggest = document.getElementById("suggest");
  var toastEl = document.getElementById("toast");
  var toastTimer = null;
  var searchModes = document.getElementById("searchModes");
  var searchMode = localStorage.getItem("dbw-smode") || "normal";

  /* ---------------------------------------------------------------- utils */

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  }

  function attr(s) {
    return esc(s).replace(/"/g, "&quot;");
  }

  function fetchJSON(url) {
    return fetch(url, { cache: "no-cache" }).then(function (r) {
      if (!r.ok) throw new Error(url + " -> HTTP " + r.status);
      return r.json();
    });
  }

  function debounce(fn, ms) {
    var t = null;
    return function () {
      var args = arguments, self = this;
      clearTimeout(t);
      t = setTimeout(function () { fn.apply(self, args); }, ms);
    };
  }

  function toast(msg) {
    toastEl.textContent = msg;
    toastEl.hidden = false;
    toastEl.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () {
      toastEl.classList.remove("show");
      setTimeout(function () { toastEl.hidden = true; }, 250);
    }, 1600);
  }

  function fmtDate(iso) {
    if (!iso) return "";
    var d = new Date(iso);
    if (isNaN(d)) return iso.slice(0, 10);
    return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
  }

  function num(n) { return Number(n || 0).toLocaleString("en-US"); }

  var CAT_NAMES = { 0: "general", 1: "artist", 3: "copyright", 4: "character", 5: "meta" };
  var QUALITY_TAGS = new Set([
    "highres", "absurdres", "incredibly_absurdres", "very_highres", "lowres", "masterpiece", "best_quality",
    "good_quality", "normal_quality", "low_quality", "worst_quality", "great_quality",
    "amazing_quality", "ultra_quality", "high_quality", "wallpaper", "official_art",
    "game_cg", "promotional_art"
  ]);

  function catBadge(title, categoryId) {
    var isQuality = QUALITY_TAGS.has(String(title || "").toLowerCase());
    var name = categoryId == null ? "unknown" : (CAT_NAMES[categoryId] || "unknown");
    var label = isQuality ? "quality" : name;
    var cls = isQuality ? "quality" : name;
    return '<span class="cat cat-' + cls + '">' + label + "</span>";
  }

  function setHash(hash) {
    if (("#" + hash) === location.hash) route();
    else location.hash = hash;
  }

  /* ---------------------------------------------------------------- boot */

  function setBoot(pct, text) {
    var bar = document.getElementById("bootBar");
    var t = document.getElementById("bootText");
    if (bar) bar.style.width = Math.max(4, Math.min(100, pct)) + "%";
    if (t && text) t.textContent = text;
  }

  function boot() {
    var started = Date.now();
    Promise.all([fetchJSON("data/meta.json"), fetchJSON("data/index.json")])
      .then(function (res) {
        var meta = res[0], index = res[1];
        state.meta = meta;
        state.index = index;
        setBoot(60, "正在建立词条索引…");
        index.forEach(function (row, pos) {
          var id = row[0], title = row[1], aliases = row[2] || "";
          state.posById.set(id, pos);
          var lt = title.toLowerCase();
          state.lowerTitles.push(lt);
          if (!state.posByTitle.has(lt)) state.posByTitle.set(lt, pos);
          var la = aliases ? aliases.toLowerCase() : "";
          state.lowerAliases.push(la);
          if (la) {
            var parts = la.split("\n");
            for (var i = 0; i < parts.length; i++) {
              if (parts[i] && !state.posByAlias.has(parts[i])) state.posByAlias.set(parts[i], pos);
            }
          }
        });
        setBoot(100, "完成");
        document.getElementById("statLine").textContent =
          num(meta.count) + " 词条 · " + num(meta.aliases) + " 别名 · 快照 " + meta.snapshot;
        if (meta.has_fts) {
          fetch("/api/health").then(function (r) { return r.json(); }).then(function (h) {
            state.fts = !!h.ok;
          }).catch(function () { state.fts = false; });
        }
        document.title = "Danbooru Wiki · " + num(meta.count) + " 词条（离线）";
        route();
        console.info("index ready in " + (Date.now() - started) + "ms");
      })
      .catch(function (err) {
        app.innerHTML = '<div class="empty-state"><h2>索引加载失败</h2><p>' + esc(err.message) +
          '</p><p>请通过 <code>启动离线Wiki.bat</code>（或 <code>python serve.py</code>）打开本页面，' +
          '直接双击 index.html 时浏览器会阻止本地数据读取。</p></div>';
      });
  }

  /* ---------------------------------------------------------------- router */

  function route() {
    var hash = location.hash.replace(/^#/, "") || "/";
    var qm = hash.indexOf("?");
    var path = qm >= 0 ? hash.slice(0, qm) : hash;
    var query = qm >= 0 ? new URLSearchParams(hash.slice(qm + 1)) : new URLSearchParams();
    var parts = path.split("/").filter(Boolean);
    state.currentPos = -1;
    document.querySelectorAll(".nav a").forEach(function (a) { a.classList.remove("on"); });
    window.scrollTo(0, 0);

    if (parts.length === 0) {
      renderHome();
    } else if (parts[0] === "p" && parts[1]) {
      renderPageById(parts[1]);
    } else if (parts[0] === "t" && parts[1]) {
      renderPageByTitle(decodeURIComponent(parts.slice(1).join("/")));
    } else if (parts[0] === "search") {
      var q = query.get("q") || "";
      var semantic = query.get("semantic") === "1";
      var page = parseInt(query.get("page") || "1", 10) || 1;
      var size = parseInt(query.get("size") || localStorage.getItem("dbw-page-size") || "50", 10) || 50;
      input.value = q;
      renderSearch(q, semantic, page, size);
    } else if (parts[0] === "attr" && parts[1]) {
      renderAttr(decodeURIComponent(parts.slice(1).join("/")), query);
    } else if (parts[0] === "gacha") {
      renderGacha();
    } else if (parts[0] === "help") {
      renderHelp();
    } else if (parts[0] === "recent") {
      renderRecent();
    } else if (parts[0] === "browse") {
      renderBrowse((parts[1] || "A").toUpperCase());
    } else if (parts[0] === "random") {
      renderRandom();
    } else {
      renderNotFound();
    }
  }

  /* ---------------------------------------------------------------- home */

  var POPULAR = [
    "1girl", "solo", "long_hair", "highres", "blue_eyes", "dress", "original",
    "smile", "looking_at_viewer", "blush", "twintails", "skirt", "short_hair",
    "brown_hair", "blonde_hair", "black_hair", "gloves", "hat", "weapon", "swimsuit"
  ];

  function renderHome() {
    var m = state.meta;
    var tags = POPULAR.map(function (t) {
      return '<a class="tag" href="#/search?q=' + encodeURIComponent(t) + '">' + esc(t) + "</a>";
    }).join("");

    var letters = m.letters.map(function (l) {
      return '<a class="letter' + (l.count ? "" : " empty") + '" href="#/browse/' + encodeURIComponent(l.key) +
        '" title="' + num(l.count) + ' 个词条">' + esc(l.key) + "</a>";
    }).join("");

    app.innerHTML =
      '<section class="hero">' +
        '<h1>Danbooru <span>Wiki</span>，离线可查</h1>' +
        '<p>本地保存的完整 Danbooru 维基：标签定义、角色设定、画师条目、术语与站务帮助。' +
        "无需联网，输入关键词即可检索 " + num(m.count) + " 个词条。</p>" +
        '<div class="hero-stats">' +
          "<span><b>" + num(m.count) + "</b> 词条</span>" +
          "<span><b>" + num(m.aliases) + "</b> 别名</span>" +
          "<span><b>" + num(m.help_count) + "</b> 帮助页</span>" +
          "<span><b>" + m.snapshot + "</b> 快照</span>" +
        "</div>" +
      "</section>" +
      '<div class="home-grid">' +
        '<div class="card span-7">' +
          "<h2>常用标签</h2>" +
          '<div class="tag-cloud">' + tags + "</div>" +
        "</div>" +
        '<div class="card span-5">' +
          "<h2>入口</h2>" +
          '<div class="quick-links">' +
            '<a class="quick-link" href="#/help"><span class="ico">📖</span>帮助文档<small>' + num(m.help_count) + "</small></a>" +
            '<a class="quick-link" href="#/recent"><span class="ico">🕒</span>最近更新<small>500</small></a>' +
            '<a class="quick-link" href="#/random"><span class="ico">🎲</span>随机词条<small>R</small></a>' +
            '<a class="quick-link" href="#/browse/A"><span class="ico">🔤</span>按字母浏览<small>A-Z</small></a>' +
          "</div>" +
        "</div>" +
        '<div class="card span-12">' +
          "<h2>按首字母浏览</h2>" +
          '<div class="letter-grid">' + letters + "</div>" +
        "</div>" +
      "</div>" +
      '<div id="homeRecent"></div>';

    fetchJSON("data/recent.json").then(function (rows) {
      var el = document.getElementById("homeRecent");
      if (!el) return;
      el.innerHTML = '<h2 class="section-title">最近更新 <span class="count-pill">' + rows.length + "</span></h2>" +
        '<div class="result-list">' + rows.slice(0, 12).map(resultRow).join("") + "</div>";
    }).catch(function () {});
  }

  function resultRow(row) {
    var id = row[0], title = row[1], updated = row[2] || "";
    return '<a class="result" href="#/p/' + id + '">' +
      '<span class="r-title">' + esc(title) + "</span>" +
      (updated ? '<span class="r-meta">' + esc(fmtDate(updated)) + "</span>" : "") +
      "</a>";
  }

  /* ---------------------------------------------------------------- search */

  function searchLocal(query, limit) {
    var q = query.trim().toLowerCase();
    if (!q) return [];
    limit = limit || 60;
    var titles = state.lowerTitles, aliases = state.lowerAliases, index = state.index;
    var hits = [];
    for (var i = 0, n = index.length; i < n; i++) {
      var t = titles[i], score = -1;
      if (t === q) score = 1000;
      else if (t.lastIndexOf(q, 0) === 0) score = 900 - Math.min(t.length - q.length, 60);
      else {
        var at = t.indexOf(q);
        if (at >= 0) score = 700 - Math.min(at, 50);
      }
      if (score < 0) {
        var a = aliases[i];
        if (a) {
          if (a === q || a.indexOf("\n" + q + "\n") >= 0 || a.lastIndexOf(q + "\n", 0) === 0) score = 850;
          else if (a.indexOf(q) >= 0) score = 600 - Math.min(a.indexOf(q), 50);
        }
      }
      if (score >= 0) hits.push([score, i]);
    }
    hits.sort(function (x, y) { return y[0] - x[0] || x[1] - y[1]; });
    return hits.slice(0, limit).map(function (h) {
      var row = index[h[1]];
      return {
        id: row[0], title: row[1], aliases: row[2] || "",
        category: row[3] == null ? null : row[3], pos: h[1], score: h[0]
      };
    });
  }

  var searchFts = debounce(function (query, token, localCount) {
    if (state.fts === false) return;
    fetch("/api/search?q=" + encodeURIComponent(query) + "&limit=40")
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (token !== state._searchToken) return;
        state.fts = data.mode !== "unavailable";
        var el = document.getElementById("ftsResults");
        if (!el) return;
        if (data.mode === "unavailable") { el.innerHTML = ""; return; }
        var seen = state._localIds || new Set();
        var results = (data.results || []).filter(function (r) { return !seen.has(r.id); });
        if (!results.length) {
          el.innerHTML = '<h2 class="section-title">全文命中 <span class="count-pill">0</span></h2>' +
            '<div class="empty-state">正文中没有匹配内容。</div>';
          if (!localCount) runSemantic(query, { reason: "fallback" });
          return;
        }
        el.innerHTML = '<h2 class="section-title">全文命中 <span class="count-pill">' + results.length + "</span></h2>" +
          '<div class="result-list">' + results.map(function (r) {
            return '<a class="result" href="#/p/' + r.id + '">' +
              '<span class="r-title">' + esc(r.title) + "</span>" + catBadge(r.title, r.category_id) +
              '<span class="r-meta">' + esc(fmtDate(r.updated_at)) + "</span>" +
              '<div class="r-body">' + (r.snippet || "") + "</div></a>";
          }).join("") + "</div>";
      })
      .catch(function () {
        var el = document.getElementById("ftsResults");
        if (el) el.innerHTML = "";
      });
  }, 220);

  function renderSearch(query, semantic, page, size) {
    var q = (query || "").trim();
    document.title = q ? q + " · 搜索 · Danbooru Wiki" : "搜索 · Danbooru Wiki";
    if (!q) {
      app.innerHTML = '<div class="hero"><h1>搜索</h1><p>输入标签名、角色名、画师名或任何关键词，' +
        "支持残缺词（如 <code>miku</code>、<code>twintail</code>）。支持中文与日文别名。" +
        "开启「语义」后按回车会走向量检索。</p></div>";
      input.focus();
      return;
    }
    if (semantic) {
      app.innerHTML =
        '<div class="crumb"><a href="#/">首页</a><span>/</span><a href="#/search?q=' + encodeURIComponent(q) + '">搜索</a></div>' +
        '<div class="page-head"><h1>' + esc(q) + '</h1><span class="sub">语义搜索</span></div>' +
        '<div id="semanticResults"></div>';
      runSemantic(q, { reason: "explicit" });
      return;
    }
    size = [50, 100, 200].indexOf(size) >= 0 ? size : 50;
    page = Math.max(1, page || 1);
    var offset = (page - 1) * size;
    app.innerHTML =
      '<div class="crumb"><a href="#/">首页</a><span>/</span>搜索</div>' +
      '<div class="page-head"><h1>' + esc(q) + '</h1><span class="sub" id="searchSub">搜索中…</span></div>' +
      '<div id="searchResults"></div><div id="pager"></div><div id="semanticResults"></div>';
    fetch("/api/search?q=" + encodeURIComponent(q) + "&mode=fuzzy&limit=" + size + "&offset=" + offset)
      .then(function (r) { return r.json(); })
      .then(function (data) {
        var sub = document.getElementById("searchSub");
        if (sub) sub.textContent = num(data.total != null ? data.total : data.count) + " 条匹配";
        var el = document.getElementById("searchResults");
        if (!el) return;
        if (!data.results.length) {
          el.innerHTML = '<div class="empty-state">没有匹配「' + esc(q) +
            '」的词条。试试更短的关键词，或检查拼写。</div>';
          if (page === 1) runSemantic(q, { reason: "fallback" });
          return;
        }
        el.innerHTML = '<div class="result-list">' + data.results.map(function (r) {
          var names = (r.aliases || []).slice(0, 6).join(" · ");
          return '<a class="result" href="#/p/' + r.id + '">' +
            '<span class="r-title">' + esc(r.title) + "</span>" + catBadge(r.title, r.category_id) +
            (names ? '<div class="r-body">' + esc(names) + "</div>" : "") +
            "</a>";
        }).join("") + "</div>";
        renderPager(q, data.total || data.count || data.results.length, page, size);
      })
      .catch(function (err) {
        var el = document.getElementById("searchResults");
        if (el) el.innerHTML = '<div class="empty-state">搜索失败：' + esc(err.message) + "</div>";
      });
  }

  function renderPager(q, total, page, size) {
    var el = document.getElementById("pager");
    if (!el) return;
    var pages = Math.max(1, Math.ceil(total / size));
    if (pages <= 1) { el.innerHTML = ""; return; }
    function link(p) { return "#/search?q=" + encodeURIComponent(q) + "&page=" + p + "&size=" + size; }
    el.innerHTML = '<div class="pager">' +
      (page > 1 ? '<a class="btn" href="' + link(page - 1) + '">← 上一页</a>' : '<span class="btn disabled">← 上一页</span>') +
      '<span class="pager-info">第 ' + page + " / " + pages + " 页 · 共 " + num(total) + " 条</span>" +
      (page < pages ? '<a class="btn" href="' + link(page + 1) + '">下一页 →</a>' : '<span class="btn disabled">下一页 →</span>') +
      '<select id="pageSize">' + [50, 100, 200].map(function (n) {
        return '<option value="' + n + '"' + (n === size ? " selected" : "") + ">每页 " + n + "</option>";
      }).join("") + "</select></div>";
    var sel = document.getElementById("pageSize");
    if (sel) sel.addEventListener("change", function () {
      localStorage.setItem("dbw-page-size", this.value);
      setHash("/search?q=" + encodeURIComponent(q) + "&page=1&size=" + this.value);
    });
  }

  function renderAttr(tagIn, query) {
    var tag = String(tagIn || "").trim().toLowerCase();
    if (!tag) { renderNotFound("缺少 tag"); return; }
    var sort = query.get("sort") || "hybrid";
    var minPosts = parseInt(query.get("min") || "0", 10) || 0;
    var page = Math.max(1, parseInt(query.get("page") || "1", 10) || 1);
    var size = parseInt(query.get("size") || localStorage.getItem("dbw-page-size") || "50", 10) || 50;
    var offset = (page - 1) * size;
    document.title = tag + " · 角色反查 · Danbooru Wiki";
    app.innerHTML =
      '<div class="crumb"><a href="#/">首页</a><span>/</span><a href="#/search?q=' +
        encodeURIComponent(tag) + '">' + esc(tag) + '</a><span>/</span>角色</div>' +
      '<div class="page-head"><h1>' + esc(tag) + '</h1><span class="sub" id="attrSub">查询中…</span></div>' +
      '<div class="attr-toolbar"><span>排序：</span>' +
        ["hybrid", "lift", "ratio", "posts"].map(function (s) {
          return '<a class="btn' + (s === sort ? " on" : "") + '" href="#/attr/' +
            encodeURIComponent(tag) + "?sort=" + s + "&size=" + size +
            (minPosts ? "&min=" + minPosts : "") + '">' +
            ({ hybrid: "综合", lift: "典型度 lift", ratio: "浓度 ratio", posts: "热度 posts" })[s] + "</a>";
        }).join("") +
        '<label class="min-posts"><input type="checkbox" id="minPostsChk"' +
        (minPosts ? " checked" : "") + "> 只看 100 帖以上</label>" +
      '</div><div id="attrResults"></div><div id="pager"></div>';
    var minChk = document.getElementById("minPostsChk");
    if (minChk) {
      minChk.addEventListener("change", function () {
        setHash("/attr/" + encodeURIComponent(tag) + "?sort=" + sort + "&size=" + size +
          (this.checked ? "&min=100" : ""));
      });
    }
    var url = "/api/v1/role/by-attr?tag=" + encodeURIComponent(tag) + "&sort=" + encodeURIComponent(sort) +
      "&limit=" + size + "&offset=" + offset;
    if (minPosts) url += "&min_posts=" + minPosts;
    fetch(url)
      .then(function (r) { return r.json(); })
      .then(function (d) {
        var el = document.getElementById("attrResults");
        var sub = document.getElementById("attrSub");
        if (!d.ok) {
          el.innerHTML = '<div class="empty-state">' + esc(d.error || "没有角色数据") +
            '<br><a href="#/search?q=' + encodeURIComponent(tag) + '">去搜索这个词条</a></div>';
          return;
        }
        if (sub) sub.textContent = "共 " + num(d.total) + " 个角色";
        if (!d.roles.length) {
          el.innerHTML = '<div class="empty-state">没有角色带这个 tag。</div>';
          return;
        }
        el.innerHTML = '<div class="result-list">' + d.roles.map(function (r) {
          var href = r.wiki_id ? "#/p/" + r.wiki_id : "#/search?q=" + encodeURIComponent(r.tag);
          return '<a class="result" href="' + href + '">' +
            '<span class="r-title">' + esc(r.tag) + "</span>" +
            '<span class="r-meta">ratio ' + r.ratio + " · lift " + r.lift + " · " + num(r.posts) + " 帖</span></a>";
        }).join("") + "</div>";
        renderAttrPager(tag, sort, minPosts, d.total || d.roles.length, page, size);
      })
      .catch(function (e) {
        var el = document.getElementById("attrResults");
        if (el) el.innerHTML = '<div class="empty-state">反查失败：' + esc(e.message) + "</div>";
      });
  }

  function renderAttrPager(tag, sort, minPosts, total, page, size) {
    var el = document.getElementById("pager");
    if (!el) return;
    var pages = Math.max(1, Math.ceil(total / size));
    if (pages <= 1) { el.innerHTML = ""; return; }
    function link(p) {
      return "#/attr/" + encodeURIComponent(tag) + "?sort=" + sort + "&page=" + p + "&size=" + size +
        (minPosts ? "&min=" + minPosts : "");
    }
    el.innerHTML = '<div class="pager">' +
      (page > 1 ? '<a class="btn" href="' + link(page - 1) + '">← 上一页</a>' : '<span class="btn disabled">← 上一页</span>') +
      '<span class="pager-info">第 ' + page + " / " + pages + " 页 · 共 " + num(total) + " 条</span>" +
      (page < pages ? '<a class="btn" href="' + link(page + 1) + '">下一页 →</a>' : '<span class="btn disabled">下一页 →</span>') +
      "</div>";
  }

  function loadRolePanel(title) {
    var el = document.getElementById("rolePanel");
    if (!el) return;
    fetch("/api/v1/role?tag=" + encodeURIComponent(title.toLowerCase()) + "&limit=80")
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (!d.ok || !d.attrs || !d.attrs.length) { el.innerHTML = ""; return; }
        el.innerHTML = '<h3>角色属性 <span class="hint">ratio 越高越典型，点击反查同 tag 角色</span></h3>' +
          '<div class="attr-chips">' + d.attrs.map(function (a) {
            return '<a class="attr-chip" href="#/attr/' + encodeURIComponent(a.tag) + '">' +
              esc(a.tag) + '<span class="ratio">' + a.ratio.toFixed(2) + "</span></a>";
          }).join("") + "</div>";
      })
      .catch(function () { el.innerHTML = ""; });
  }

  function renderGacha() {
    document.title = "提示词抽卡 · Danbooru Wiki";
    var fields = [
      ["quality", "质量", 2, "masterpiece / best_quality"],
      ["character", "角色", 1, "character tag"],
      ["copyright", "作品", 1, "copyright tag"],
      ["general", "通用", 12, "外观 / 服装 / 动作 / 场景"],
      ["artist", "画师", 0, "artist tag"],
      ["meta", "元数据", 0, "highres 等"],
    ];
    app.innerHTML =
      '<div class="crumb"><a href="#/">首页</a><span>/</span>抽卡</div>' +
      '<div class="page-head"><h1>提示词抽卡</h1><span class="sub">按类别指定数量，随机抽 tag</span></div>' +
      '<div class="gacha-form">' + fields.map(function (f) {
        return '<label class="gacha-row"><span>' + f[1] + "<em>" + f[3] + "</em></span>" +
          '<input type="number" min="0" max="60" value="' + f[2] + '" data-gacha="' + f[0] + '">' +
          "</label>";
      }).join("") + "</div>" +
      '<div class="actions" style="margin:10px 0">' +
        '<button class="btn primary" id="gachaGo">抽卡</button> ' +
        '<button class="btn" id="gachaCopy">复制 tag 串</button> ' +
        '<span id="gachaMsg" class="hint"></span>' +
      "</div>" +
      '<div id="gachaResult"></div>';
    function run() {
      var qs = fields.map(function (f) {
        var el = document.querySelector('[data-gacha="' + f[0] + '"]');
        return f[0] + "=" + encodeURIComponent(el ? el.value : "0");
      }).join("&");
      document.getElementById("gachaMsg").textContent = "抽卡中…";
      fetch("/api/v1/gacha?" + qs)
        .then(function (r) { return r.json(); })
        .then(function (d) {
          var el = document.getElementById("gachaResult");
          if (!d.ok) {
            el.innerHTML = '<div class="empty-state">' + esc(d.error || "抽卡失败") + "</div>";
            return;
          }
          document.getElementById("gachaMsg").textContent = "共 " + d.tags.length + " 个 tag";
          el.innerHTML = '<div class="gacha-out">' + d.tags.map(function (t) {
            return '<a class="tag" href="#/search?q=' + encodeURIComponent(t) + '">' + esc(t) + "</a>";
          }).join("") + "</div>" +
            '<div class="gacha-text" id="gachaText">' + esc(d.tags.join(", ")) + "</div>";
        })
        .catch(function (e) {
          document.getElementById("gachaMsg").textContent = e.message;
        });
    }
    document.getElementById("gachaGo").addEventListener("click", run);
    document.getElementById("gachaCopy").addEventListener("click", function () {
      var el = document.getElementById("gachaText");
      if (el && navigator.clipboard) {
        navigator.clipboard.writeText(el.textContent).then(function () { toast("已复制 tag 串"); });
      }
    });
  }

  function runSemantic(query, opts) {
    opts = opts || {};
    var el = document.getElementById("semanticResults");
    if (!el) return;
    var heading = opts.reason === "fallback" ? "字面没有结果，以下是语义结果" : "语义搜索结果";
    el.innerHTML = '<h2 class="section-title">' + heading + ' <span class="count-pill">…</span></h2>';
    fetch("/api/v1/embed/status")
      .then(function (r) { return r.json(); })
      .then(function (s) {
        if (!s.has_index) {
          if (opts.reason === "fallback") return null;
          throw new Error("还没有构建向量索引");
        }
        return fetch("/api/v1/semantic?q=" + encodeURIComponent(query) + "&limit=30")
          .then(function (r) {
            return r.json().then(function (d) {
              if (!r.ok) throw new Error(d.error || ("HTTP " + r.status));
              return d;
            });
          });
      })
      .then(function (data) {
        if (!data) { el.innerHTML = ""; return; }
        var results = data.results || [];
        if (!results.length) {
          el.innerHTML = '<h2 class="section-title">' + heading +
            ' <span class="count-pill">0</span></h2><div class="empty-state">没有语义匹配。</div>';
          return;
        }
        el.innerHTML = '<h2 class="section-title">' + heading +
          ' <span class="count-pill">' + results.length + "</span></h2>" +
          '<div class="result-list">' + results.map(function (r) {
            return '<a class="result" href="#/p/' + r.id + '">' +
              '<span class="r-title">' + esc(r.title) + "</span>" + catBadge(r.title, r.category) +
              '<span class="r-meta">score ' + r.score + "</span></a>";
          }).join("") + "</div>" +
          '<p style="color:var(--text-faint);font-size:12px;margin-top:8px">模型：' + esc(data.model || "") + "</p>";
      })
      .catch(function (err) {
        el.innerHTML = '<div class="empty-state">语义搜索不可用：' + esc(err.message) +
          '<br><a href="/embed.html">去向量索引页</a></div>';
      });
  }

  /* ---------------------------------------------------------------- wiki page */

  function loadShard(n) {
    if (state.shards.has(n)) return state.shards.get(n);
    var name = String(n).padStart(4, "0");
    var p = fetchJSON("data/pages/" + name + ".json").then(function (rows) {
      state.shards.set(n, rows);
      return rows;
    });
    state.shards.set(n, p);
    return p;
  }

  function renderPageById(id) {
    var pid = Number(id);
    var pos = state.posById.get(pid);
    if (pos == null) { renderNotFound("找不到 id 为 " + id + " 的词条"); return; }
    renderPageAt(pos);
  }

  function renderPageByTitle(title) {
    var key = title.toLowerCase();
    var pos = state.posByTitle.get(key);
    if (pos == null) pos = state.posByAlias.get(key);
    if (pos == null) { renderNotFound("找不到词条「" + title + "」"); return; }
    setHash("/p/" + state.index[pos][0]);
  }

  function renderPageAt(pos) {
    var row = state.index[pos];
    var id = row[0];
    state.currentPos = pos;
    app.innerHTML = '<div class="boot" style="padding:12vh 0"><div class="boot-text">正在读取词条…</div></div>';
    var shard = Math.floor(pos / SHARD_SIZE);
    loadShard(shard).then(function (rows) {
      var page = null;
      for (var i = 0; i < rows.length; i++) if (rows[i][0] === id) { page = rows[i]; break; }
      if (!page) { renderNotFound(); return; }
      drawPage(page, pos);
    }).catch(function (err) {
      app.innerHTML = '<div class="empty-state">词条数据读取失败：' + esc(err.message) + "</div>";
    });
  }

  function drawPage(page, pos) {
    var id = page[0], title = page[1], body = page[2] || "", aliases = page[3] || [], updated = page[4] || "";
    var category = page[5] == null ? null : page[5];
    var postCount = page[6] || 0;
    document.title = title + " · Danbooru Wiki";
    var ctx = { toc: [], links: [] };
    var html = renderDText(body, ctx);
    var aliasHtml = "";
    if (aliases.length) {
      var shownAliases = aliases.slice(0, 14);
      aliasHtml = '<div class="alias-chips" id="aliasChips">' + shownAliases.map(aliasChip).join("") +
        (aliases.length > shownAliases.length
          ? '<span class="alias-chip more" id="moreAlias" title="展开全部别名">+' + (aliases.length - shownAliases.length) + " 个…</span>"
          : "") + "</div>";
    }
    var tocHtml = ctx.toc.length
      ? '<aside class="toc"><h3>目录</h3>' + ctx.toc.map(function (t) {
          return '<a class="lvl-' + t.level + '" href="#' + t.slug + '">' + esc(t.text) + "</a>";
        }).join("") + "</aside>"
      : "";
    var prev = pos > 0 ? state.index[pos - 1] : null;
    var next = pos < state.index.length - 1 ? state.index[pos + 1] : null;
    var online = "https://danbooru.donmai.us/wiki_pages/" + encodeURIComponent(title);
    var related = ctx.links.filter(function (v, i, arr) { return arr.indexOf(v) === i; }).slice(0, 28);

    app.innerHTML =
      '<div class="wiki-layout">' +
        '<article class="wiki-main">' +
          '<div class="wiki-head">' +
            '<div class="crumb"><a href="#/">首页</a><span>/</span><a href="#/search?q=' + encodeURIComponent(title) + '">词条</a></div>' +
            '<h1 class="wiki-title">' + esc(title) + "</h1>" +
            '<div class="wiki-sub">' +
              "<span>" + catBadge(title, category) + "</span><i class=\"dot\"></i>" +
              "<span>" + num(postCount) + " posts</span><i class=\"dot\"></i>" +
              "<span>更新于 " + esc(fmtDate(updated)) + "</span><i class=\"dot\"></i>" +
              "<span>" + num(body.length) + " 字符</span>" +
            "</div>" +
            aliasHtml +
          "</div>" +
          '<div class="role-panel" id="rolePanel"></div>' +
          '<div class="wiki-body" id="wikiBody">' + (html || '<p class="empty-state">这个词条还没有正文。</p>') + "</div>" +
          (related.length ? '<div class="related"><h3>文中提及</h3><div class="tag-cloud">' + related.map(function (t) {
            var p = state.posByTitle.get(t.toLowerCase());
            return p != null
              ? '<a class="tag alt" href="#/attr/' + encodeURIComponent(t) + '" title="查看所有带此 tag 的角色">' + esc(t) + "</a>"
              : '<span class="tag alt" style="opacity:.45">' + esc(t) + "</span>";
          }).join("") + "</div></div>" : "") +
          '<div class="wiki-foot">' +
            '<button class="btn" id="copyTitle">复制标题</button>' +
            '<a class="btn" href="' + attr(online) + '" target="_blank" rel="noreferrer">在 Danbooru 查看 ↗</a>' +
            '<div class="page-nav">' +
              (prev ? '<a class="btn" href="#/p/' + prev[0] + '" title="' + attr(prev[1]) + '">← ' + esc(prev[1]) + "</a>" : "") +
              (next ? '<a class="btn" href="#/p/' + next[0] + '" title="' + attr(next[1]) + '">' + esc(next[1]) + " →</a>" : "") +
            "</div>" +
          "</div>" +
        "</article>" +
        tocHtml +
      "</div>";

    document.querySelectorAll(".alias-chip").forEach(function (chip) {
      chip.addEventListener("click", function () {
        var alias = chip.getAttribute("data-alias");
        if (alias) setHash("/search?q=" + encodeURIComponent(alias));
      });
    });
    var moreAlias = document.getElementById("moreAlias");
    if (moreAlias) {
      moreAlias.addEventListener("click", function () {
        document.getElementById("aliasChips").innerHTML = aliases.map(aliasChip).join("");
        document.querySelectorAll(".alias-chip").forEach(function (chip) {
          chip.addEventListener("click", function () {
            var alias = chip.getAttribute("data-alias");
            if (alias) setHash("/search?q=" + encodeURIComponent(alias));
          });
        });
      });
    }
    if (category === 4) loadRolePanel(title);
    document.getElementById("copyTitle").addEventListener("click", function () {
      var text = title;
      if (navigator.clipboard) navigator.clipboard.writeText(text).then(function () { toast("已复制：" + text); });
      else toast(text);
    });
    document.querySelectorAll("#wikiBody .spoiler").forEach(function (el) {
      el.addEventListener("click", function () { el.classList.toggle("revealed"); });
    });
  }

  function aliasChip(a) {
    return '<span class="alias-chip" data-alias="' + attr(a) + '" title="点击搜索该别名">' + esc(a) + "</span>";
  }

  /* ---------------------------------------------------------------- DText */

  function slugify(text, used) {
    var base = String(text).toLowerCase().replace(/[^\w\u4e00-\u9fff]+/g, "-").replace(/^-+|-+$/g, "") || "section";
    var slug = base, n = 2;
    while (used[slug]) { slug = base + "-" + n; n++; }
    used[slug] = true;
    return slug;
  }

  function wikiHref(target) {
    var key = target.toLowerCase();
    var pos = state.posByTitle.get(key);
    if (pos == null) pos = state.posByAlias.get(key);
    if (pos == null) {
      var norm = key.trim().replace(/\s+/g, "_");
      if (norm !== key) {
        pos = state.posByTitle.get(norm);
        if (pos == null) pos = state.posByAlias.get(norm);
      }
    }
    if (pos == null) return null;
    return { href: "#/p/" + state.index[pos][0], title: state.index[pos][1] };
  }

  function inline(text, ctx) {
    var s = esc(text);
    var stash = [];
    var hold = function (h) { stash.push(h); return "\u0000" + (stash.length - 1) + "\u0000"; };

    // a handful of wiki pages contain literal HTML; allow only harmless tags
    s = s.replace(/&lt;(\/?)(b|i|u|s|br)\s*\/?&gt;/gi, "<$1$2>");

    s = s.replace(/\[\[([^\[\]|]+?)(?:\|([^\[\]]*))?\]\]/g, function (m, target, label) {
      target = target.replace(/&amp;/g, "&").trim();
      var shown = label ? label : target;
      var hit = wikiHref(target);
      if (hit) {
        if (ctx && ctx.links) ctx.links.push(target);
        return hold('<a class="wiki-link" href="' + attr(hit.href) + '">' + shown + "</a>");
      }
      if (/^https?:\/\//i.test(target)) {
        return hold('<a class="ext-link" href="' + attr(target) + '" target="_blank" rel="noreferrer">' + shown + "</a>");
      }
      return hold('<span class="wiki-link missing" title="本地没有这个词条">' + shown + "</span>");
    });

    s = s.replace(/"([^"\n]+?)":\[?(\/[^\s<\]|]*)\]?/g, function (m, label, path) {
      return hold('<a class="ext-link" href="' + attr("https://danbooru.donmai.us" + path.replace(/&amp;/g, "&")) + '" target="_blank" rel="noreferrer">' + label + "</a>");
    });

    s = s.replace(/"([^"\n]+?)":(https?:\/\/[^\s<]+)/g, function (m, label, url) {
      url = url.replace(/&amp;/g, "&");
      return hold('<a class="ext-link" href="' + attr(url) + '" target="_blank" rel="noreferrer">' + label + "</a>");
    });

    s = s.replace(/(https?:\/\/[^\s<>"']+)/g, function (url) {
      var clean = url.replace(/[.,;:!?)]+$/, "");
      var tail = url.slice(clean.length);
      return hold('<a class="ext-link" href="' + attr(clean) + '" target="_blank" rel="noreferrer">' + clean + "</a>") + tail;
    });

    s = s.replace(/\[b\]([\s\S]*?)\[\/b\]/gi, "<strong>$1</strong>");
    s = s.replace(/\[i\]([\s\S]*?)\[\/i\]/gi, "<em>$1</em>");
    s = s.replace(/\[u\]([\s\S]*?)\[\/u\]/gi, "<u>$1</u>");
    s = s.replace(/\[s\]([\s\S]*?)\[\/s\]/gi, "<s>$1</s>");
    s = s.replace(/\[spoiler\]([\s\S]*?)\[\/spoiler\]/gi, '<span class="spoiler" tabindex="0">$1</span>');
    s = s.replace(/\[tn\]([\s\S]*?)\[\/tn\]/gi, '<span title="译注">$1</span>');
    s = s.replace(/\[math\]([\s\S]*?)\[\/math\]/gi, '<code class="math">$1</code>');
    s = s.replace(/\[url=([^\]]+)\]([\s\S]*?)\[\/url\]/gi, function (m, href, label) {
      href = href.replace(/&amp;/g, "&");
      if (href.charAt(0) === "/") href = "https://danbooru.donmai.us" + href;
      return '<a class="ext-link" href="' + attr(href) + '" target="_blank" rel="noreferrer">' + label + "</a>";
    });
    s = s.replace(/\{\{([^{}\n]+)\}\}/g, '<code class="dtext-template" title="Danbooru 模板">{{$1}}</code>');
    s = s.replace(/!post #(\d+)/g, '<a class="ext-link" href="https://danbooru.donmai.us/posts/$1" target="_blank" rel="noreferrer">post #$1</a>');
    s = s.replace(/!asset #(\d+)/g, '<a class="ext-link" href="https://danbooru.donmai.us/assets/$1" target="_blank" rel="noreferrer">asset #$1</a>');

    s = s.replace(/\u0000(\d+)\u0000/g, function (m, n) { return stash[+n]; });
    s = s.replace(/\[\/?(?:b|i|u|s|spoiler|tn|math)\]/gi, "");
    return s;
  }

  function relatedTag(text, ctx) {
    var raw = String(text || "").trim();
    if (!raw || /^\[\[/.test(raw)) return inline(text, ctx);
    var name = raw.toLowerCase().replace(/\s+/g, "_");
    if (!/^[a-z0-9_()\-']+$/.test(name)) return inline(text, ctx);
    var pos = state.posByTitle.get(name);
    if (pos != null) {
      if (ctx && ctx.links) ctx.links.push(name);
      return '<a class="wiki-link" href="#/p/' + state.index[pos][0] + '">' + esc(raw) + "</a>";
    }
    return '<a class="wiki-link missing" href="#/search?q=' + encodeURIComponent(name) +
      '" title="本地没有这个词条，点击搜索">' + esc(raw) + "</a>";
  }

  function renderDText(src, ctx) {
    var lines = String(src || "").replace(/\r\n?/g, "\n").split("\n");
    var out = [];
    var listStack = [];
    var usedSlugs = {};
    var inRelated = false;
    ctx = ctx || {};
    ctx.toc = ctx.toc || [];

    function closeLists(toDepth) {
      while (listStack.length > toDepth) out.push("</" + listStack.pop().type + ">");
    }

    var i = 0;
    while (i < lines.length) {
      var line = lines[i];

      if (/^\s*\[code\]\s*$/i.test(line) || /^\s*\[code\]/i.test(line)) {
        closeLists(0);
        var code = [];
        var rest = line.replace(/^\s*\[code\]\s*/i, "");
        if (!/\[\/code\]/i.test(rest)) {
          if (rest) code.push(rest);
          i++;
          while (i < lines.length && !/\[\/code\]/i.test(lines[i])) { code.push(lines[i]); i++; }
        } else {
          code.push(rest.replace(/\[\/code\][\s\S]*$/i, ""));
        }
        out.push("<pre><code>" + esc(code.join("\n")) + "</code></pre>");
        i++;
        continue;
      }

      if (/^\s*\[quote\]/i.test(line)) {
        closeLists(0);
        var quote = [];
        var first = line.replace(/^\s*\[quote\]\s*/i, "");
        if (!/\[\/quote\]/i.test(first)) {
          if (first) quote.push(first);
          i++;
          while (i < lines.length && !/\[\/quote\]/i.test(lines[i])) { quote.push(lines[i]); i++; }
        } else {
          quote.push(first.replace(/\[\/quote\][\s\S]*$/i, ""));
        }
        out.push("<blockquote>" + renderDText(quote.join("\n"), ctx) + "</blockquote>");
        i++;
        continue;
      }

      var exp = /^\s*\[expand(?:=([^\]]*))?\]/i.exec(line);
      if (exp) {
        closeLists(0);
        var expTitle = exp[1] || "展开";
        var expLines = [];
        var expFirst = line.replace(/^\s*\[expand(?:=[^\]]*)?\]\s*/i, "");
        if (!/\[\/expand\]/i.test(expFirst)) {
          if (expFirst) expLines.push(expFirst);
          i++;
          while (i < lines.length && !/\[\/expand\]/i.test(lines[i])) { expLines.push(lines[i]); i++; }
        } else {
          expLines.push(expFirst.replace(/\[\/expand\][\s\S]*$/i, ""));
        }
        out.push('<details class="dtext-expand"><summary>' + inline(expTitle, ctx) + "</summary>" +
          renderDText(expLines.join("\n"), ctx) + "</details>");
        i++;
        continue;
      }

      var h = /^\s*h([1-6])(?:#([\w:.-]+))?\.\s*(.*)$/i.exec(line);
      if (h) {
        closeLists(0);
        var level = Math.min(6, Math.max(2, parseInt(h[1], 10)));
        var anchor = h[2];
        var heading = h[3];
        var htext = heading
          .replace(/\[\[([^\[\]|]+)\|([^\]]+)\]\]/g, "$2")
          .replace(/\[\[([^\[\]]+)\]\]/g, "$1")
          .replace(/\[[^\]]*\]/g, "")
          .replace(/\{\{([^{}\n]+)\}\}/g, "$1");
        if (/related tags/i.test(htext)) inRelated = true;
        else if (level <= 4) inRelated = false;
        var slug = anchor || slugify(htext || "section", usedSlugs);
        usedSlugs[slug] = true;
        ctx.toc.push({ level: level, text: htext, slug: slug });
        out.push("<h" + level + ' id="' + slug + '">' + inline(heading, ctx) + "</h" + level + ">");
        i++;
        continue;
      }

      var li = /^(\*+|#+)\s+(.*)$/.exec(line);
      if (li) {
        var depth = li[1].length;
        var type = li[1][0] === "*" ? "ul" : "ol";
        while (listStack.length < depth) { out.push("<" + type + ">"); listStack.push({ type: type }); }
        if (listStack.length > depth) closeLists(depth);
        if (listStack.length && listStack[listStack.length - 1].type !== type) {
          out.push("</" + listStack.pop().type + ">");
          out.push("<" + type + ">");
          listStack.push({ type: type });
        }
        out.push("<li>" + (inRelated ? relatedTag(li[2], ctx) : inline(li[2], ctx)) + "</li>");
        i++;
        continue;
      }

      closeLists(0);
      if (/^\s*$/.test(line)) { i++; continue; }
      if (/^\s*-{4,}\s*$/.test(line)) { out.push("<hr>"); i++; continue; }
      out.push("<p>" + inline(line, ctx) + "</p>");
      i++;
    }
    closeLists(0);
    return out.join("\n");
  }

  /* ---------------------------------------------------------------- other views */

  function renderHelp() {
    fetchJSON("data/help.json").then(function (rows) {
      app.innerHTML =
        '<div class="crumb"><a href="#/">首页</a><span>/</span>帮助</div>' +
        '<div class="page-head"><h1>帮助文档</h1><span class="sub">' + rows.length + " 个 help: 词条</span></div>" +
        '<div class="result-list">' + rows.map(function (r) {
          return '<a class="result" href="#/p/' + r[0] + '"><span class="r-title">' + esc(r[1]) + "</span></a>";
        }).join("") + "</div>";
    });
  }

  function renderRecent() {
    fetchJSON("data/recent.json").then(function (rows) {
      app.innerHTML =
        '<div class="crumb"><a href="#/">首页</a><span>/</span>最近更新</div>' +
        '<div class="page-head"><h1>最近更新</h1><span class="sub">按更新时间排序的前 ' + rows.length + " 条</span></div>" +
        '<div class="result-list">' + rows.map(resultRow).join("") + "</div>";
    });
  }

  function renderBrowse(letter) {
    var key = letter || "A";
    var rows = [];
    for (var i = 0; i < state.index.length && rows.length < 800; i++) {
      var title = state.index[i][1];
      var ch = title ? title[0].toUpperCase() : "#";
      if (!(ch >= "A" && ch <= "Z") && !(ch >= "0" && ch <= "9")) ch = "#";
      if (ch === key) rows.push(state.index[i]);
    }
    app.innerHTML =
      '<div class="crumb"><a href="#/">首页</a><span>/</span>浏览</div>' +
      '<div class="page-head"><h1>' + esc(key) + ' 开头</h1><span class="sub">显示前 ' + rows.length + " 条</span></div>" +
      (rows.length
        ? '<div class="result-list">' + rows.map(function (r) {
            return '<a class="result" href="#/p/' + r[0] + '"><span class="r-title">' + esc(r[1]) + "</span></a>";
          }).join("") + "</div>"
        : '<div class="empty-state">这个字母下没有词条。</div>');
  }

  function renderRandom() {
    var i = Math.floor(Math.random() * state.index.length);
    setHash("/p/" + state.index[i][0]);
  }

  function renderNotFound(msg) {
    app.innerHTML = '<div class="empty-state"><h2>404</h2><p>' + esc(msg || "页面不存在") +
      '</p><p><a href="#/">返回首页</a></p></div>';
  }

  /* ---------------------------------------------------------------- topbar */

  function buildSuggest(query) {
    if (!query.trim()) { suggest.hidden = true; return; }
    var hits = searchLocal(query, 8);
    if (!hits.length) {
      suggest.innerHTML = '<div class="suggest-empty">没有匹配的标题或别名，按 Enter 进行全文搜索</div>';
      suggest.hidden = false;
      return;
    }
    suggest.innerHTML = hits.map(function (r, i) {
      return '<div class="suggest-item' + (i === 0 ? " active" : "") + '" data-id="' + r.id + '">' +
        '<span class="t">' + esc(r.title) + "</span>" +
        (r.aliases ? '<span class="n">' + esc(r.aliases.split("\n")[0]) + "</span>" : "") +
        "</div>";
    }).join("");
    suggest.hidden = false;
  }

  var updateSuggest = debounce(function () { buildSuggest(input.value); }, 110);

  input.addEventListener("input", function () {
    updateSuggest();
  });
  input.addEventListener("keydown", function (e) {
    if (e.key === "Enter") {
      e.preventDefault();
      var q = input.value.trim();
      suggest.hidden = true;
      if (!q) return;
      if (state.fts === null) state.fts = true;
      var url;
      if (searchMode === "attr") url = "/attr/" + encodeURIComponent(q);
      else if (searchMode === "semantic") url = "/search?q=" + encodeURIComponent(q) + "&semantic=1";
      else url = "/search?q=" + encodeURIComponent(q);
      setHash(url);
    } else if (e.key === "Escape") {
      suggest.hidden = true;
      input.blur();
    } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      var items = Array.prototype.slice.call(suggest.querySelectorAll(".suggest-item"));
      if (!items.length) return;
      e.preventDefault();
      var active = suggest.querySelector(".suggest-item.active");
      var idx = active ? items.indexOf(active) : -1;
      if (active) active.classList.remove("active");
      idx = e.key === "ArrowDown" ? Math.min(items.length - 1, idx + 1) : Math.max(0, idx - 1);
      items[idx].classList.add("active");
      items[idx].scrollIntoView({ block: "nearest" });
    }
  });
  suggest.addEventListener("mousedown", function (e) {
    var item = e.target.closest(".suggest-item");
    if (!item) return;
    e.preventDefault();
    suggest.hidden = true;
    setHash("/p/" + item.getAttribute("data-id"));
  });
  document.addEventListener("click", function (e) {
    if (!document.getElementById("searchbox").contains(e.target)) suggest.hidden = true;
  });

  document.addEventListener("keydown", function (e) {
    var tag = (document.activeElement && document.activeElement.tagName) || "";
    if (e.key === "/" && tag !== "INPUT" && tag !== "TEXTAREA") {
      e.preventDefault();
      input.focus();
      input.select();
    } else if (e.key === "r" && !e.ctrlKey && !e.metaKey && tag !== "INPUT" && tag !== "TEXTAREA") {
      setHash("/random");
    }
  });

  document.getElementById("randomLink").addEventListener("click", function (e) {
    e.preventDefault();
    renderRandom();
  });

  function applySearchMode(mode) {
    searchMode = mode;
    localStorage.setItem("dbw-smode", mode);
    var radios = document.querySelectorAll('input[name="smode"]');
    Array.prototype.forEach.call(radios, function (r) { r.checked = r.value === mode; });
    if (input) {
      input.placeholder =
        mode === "attr" ? "输入属性 tag，例如 twintails…" :
        mode === "semantic" ? "语义搜索（回车触发）…" : "搜索标签 / 角色 / 画师 / 术语…";
    }
  }
  applySearchMode(searchMode);
  if (searchModes) {
    searchModes.addEventListener("change", function (e) {
      if (e.target && e.target.name === "smode") applySearchMode(e.target.value);
    });
  }

  var themeBtn = document.getElementById("themeBtn");
  var savedTheme = localStorage.getItem("dbw-theme");
  if (savedTheme) document.documentElement.setAttribute("data-theme", savedTheme);
  themeBtn.addEventListener("click", function () {
    var cur = document.documentElement.getAttribute("data-theme") === "light" ? "dark" : "light";
    document.documentElement.setAttribute("data-theme", cur);
    localStorage.setItem("dbw-theme", cur);
  });

  window.addEventListener("hashchange", route);
  boot();
})();
