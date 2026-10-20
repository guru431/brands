/* Сравнение двух брендов: выбор на индексе /search.json (MiniSearch), цепочки из /brand/<slug>/graph.json рядом,
   общий владелец, граф обоих брендов. Адрес — #a=<slug>&b=<slug>. Текст — только через textContent. */
(function () {
  "use strict";
  var app = document.getElementById("compare-app");
  if (!app || !window.ExploreCore || !window.KvGraph) return;
  var Core = window.ExploreCore;
  var SIDES = [["a", "Первый бренд"], ["b", "Второй бренд"]];
  var picks = {}, graphs = {}, engine = null, loading = null, graph = null;
  var ui = { pickers: el("div", "compare-pick"), result: el("div", "compare-result"), summary: el("p", "answer"),
             notes: el("div", "compare-notes"), cols: el("div", "compare-cols"), graph: el("div", "compare-graph") };
  ui.result.setAttribute("aria-live", "polite");
  ui.result.append(ui.summary, ui.notes);

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined && text !== null) e.textContent = text;
    return e;
  }
  function link(text, url) {
    if (!url) return el("span", "", text);
    var a = el("a", "", text);
    a.href = url;
    return a;
  }
  function norm(term) {
    term = term.toLowerCase().replace(/ё/g, "е").replace(/[«»"“”„'`’‘\-]/g, "");
    return term || null;
  }
  function script(src) {
    return new Promise(function (resolve, reject) {
      var s = document.createElement("script");
      s.src = src; s.onload = resolve; s.onerror = function () { reject(new Error(src)); };
      document.head.appendChild(s);
    });
  }
  function searchEngine() {
    if (!loading) {
      loading = Promise.all([window.MiniSearch ? null : script("/static/vendor/minisearch-7.1.2.js"),
                             fetch("/search.json", { credentials: "same-origin" }).then(function (r) {
                               if (!r.ok) throw new Error("search.json: HTTP " + r.status);
                               return r.json();
                             })])
        .then(function (res) {
          engine = new window.MiniSearch({ fields: ["n", "a"], storeFields: ["t", "n", "u", "s"], processTerm: norm,
                                           searchOptions: { processTerm: norm, boost: { n: 2 }, prefix: true, fuzzy: 0.2 } });
          engine.addAll(res[1].filter(function (d) { return d.t === "b"; }));
          return engine;
        });
      // сбой (сеть, 5xx) не запоминается: следующий ввод загрузит индекс заново
      loading.catch(function () { loading = null; });
    }
    return loading;
  }
  function slugOf(url) { return url.split("/")[2]; }

  function save() {
    var parts = SIDES.filter(function (s) { return picks[s[0]]; })
      .map(function (s) { return s[0] + "=" + encodeURIComponent(picks[s[0]]); });
    history.replaceState(null, "", location.pathname + (parts.length ? "#" + parts.join("&") : ""));
  }

  function picker(side, title) {
    var box = el("div", "picker"), label = el("label", "", title), input = el("input"), list = el("ul", "results");
    input.type = "search";
    input.placeholder = "Название бренда";
    input.id = "pick-" + side;
    label.htmlFor = input.id;
    list.setAttribute("role", "listbox");
    list.hidden = true;
    input.addEventListener("focus", function () { searchEngine().catch(function () {}); });
    input.addEventListener("input", function () {
      var q = input.value.trim();
      list.textContent = "";
      if (q.length < 2) { list.hidden = true; return; }
      searchEngine().then(function (e) {
        list.textContent = "";
        e.search(q).slice(0, 8).forEach(function (doc) {
          var li = el("li", "", doc.n);
          li.setAttribute("role", "option");
          li.addEventListener("mousedown", function (ev) {
            ev.preventDefault();
            input.value = doc.n;
            list.hidden = true;
            choose(side, slugOf(doc.u));
          });
          list.appendChild(li);
        });
        list.hidden = !list.childNodes.length;
      }).catch(function () { list.hidden = true; });
    });
    input.addEventListener("blur", function () { setTimeout(function () { list.hidden = true; }, 150); });
    box.append(label, input, list);
    box.input = input;
    return box;
  }

  function choose(side, slug) {
    picks[side] = slug;
    delete graphs[side];  // цепочка прежнего бренда не показывается под новым названием
    save();
    window.KvGraph.json("/brand/" + encodeURIComponent(slug) + "/graph.json").then(function (g) {
      if (picks[side] !== slug) return;  // пока шёл запрос, выбрали другой бренд — поздний ответ не нужен
      graphs[side] = g;
      var brand = g.nodes.filter(function (n) { return n.id === "brand:" + slug; })[0];
      ui.inputs[side].value = brand ? brand.n : slug;
      render();
    }).catch(function () { if (picks[side] === slug) ui.summary.textContent = "Бренд не найден: " + slug; });
  }

  function brandName(side) {
    var g = graphs[side], slug = picks[side];
    var n = g.nodes.filter(function (x) { return x.id === "brand:" + slug; })[0];
    return n ? n.n : slug;
  }
  function nodeName(ref) {
    var all = (graphs.a ? graphs.a.nodes : []).concat(graphs.b ? graphs.b.nodes : []);
    var n = all.filter(function (x) { return x.id === ref; })[0];
    return n ? n.n : ref;
  }
  function orgs(chains) {
    var out = [];
    chains.forEach(function (c) {
      c.forEach(function (s) { if (s.ref && s.ref.indexOf("org:") === 0 && !s.dashed) out.push(s.ref); });
    });
    return out;
  }

  /* Плашки ответа — как на карточке бренда (brand.html): по данным на, устарело, по производителю, совместное владение. */
  function tags(answer) {
    var p = el("p", "tags");
    if (answer.as_of) p.appendChild(el("span", "tag asof", "По данным на " + answer.as_of));
    if (answer.stale) p.appendChild(el("span", "tag stale", "устарело"));
    if (answer.by_maker) p.appendChild(el("span", "tag", "по производителю"));
    if (answer.joint) p.appendChild(el("span", "tag", "совместное владение"));
    return p;
  }

  function column(side, common) {
    var g = graphs[side], col = el("section", "compare-col"), h = el("h2");
    h.appendChild(link(brandName(side), "/brand/" + picks[side] + "/"));
    col.appendChild(h);
    if (g.answer) col.appendChild(tags(g.answer));
    if (!g.chains.length) col.appendChild(el("p", "empty", "Цепочка владения пока не построена."));
    g.chains.forEach(function (chain) {
      var ol = el("ol", "chain");
      chain.forEach(function (s) {
        var li = el("li", "step step-" + s.kind + (s.dashed ? " dashed" : "") +
                          (common.indexOf(s.ref) >= 0 ? " common" : ""));
        var who = el("span", "who");
        who.appendChild(link(s.name, s.kind === "trademark" ? null : s.url));
        if (s.share) who.appendChild(el("span", "share", " " + s.share));
        li.append(el("span", "kind", s.label), who);
        if (s.level) li.appendChild(el("span", "badge lvl-" + s.level, s.level_label));
        if (common.indexOf(s.ref) >= 0) li.appendChild(el("span", "note", " общий владелец"));
        ol.appendChild(li);
      });
      col.appendChild(ol);
    });
    return col;
  }

  function render() {
    ui.cols.textContent = "";
    ui.graph.textContent = "";
    if (graph) { graph.destroy(); graph = null; }
    ui.notes.textContent = "";
    if (!graphs.a || !graphs.b || !picks.a || !picks.b) {
      ui.summary.textContent = "Выберите два бренда.";
      return;
    }
    var a = graphs.a, b = graphs.b, inB = orgs(b.chains);
    var common = orgs(a.chains).filter(function (r) { return inB.indexOf(r) >= 0; });
    var res = Core.compare(a, b);
    var pair = "«" + brandName("a") + "» и «" + brandName("b") + "»: ";
    var what = !res ? "по опубликованным данным общих владельцев нет."
      : (res.byMaker ? (res.kind === "top" ? "общая группа по производителю — " : "общее звено по производителю — ")
                     : (res.kind === "top" ? "общий верхний владелец — " : "общий владелец — ")) + nodeName(res.ref) + ".";
    ui.summary.textContent = pair + what;
    ui.notes.textContent = "";
    if (res && res.byMaker) {
      ui.notes.appendChild(el("p", "note", "Совпадение найдено через производителя с этикетки: общий изготовитель " +
                                          "не доказывает, что права на обе марки принадлежат одной группе."));
    }
    SIDES.forEach(function (s) {
      var ans = graphs[s[0]].answer;
      if (ans && ans.stale) {
        ui.notes.appendChild(el("p", "note", "Данные о «" + brandName(s[0]) + "» устарели (по данным на " + ans.as_of +
                                            "): звенья цепочки давно не перепроверялись."));
      }
    });
    ui.cols.append(column("a", common), column("b", common));
    var show = el("button", "btn", "Показать на графе");
    show.type = "button";
    show.addEventListener("click", function () {
      var box = el("div", "graph-box", "Загрузка…");
      ui.graph.textContent = "";
      ui.graph.appendChild(box);
      window.KvGraph.load().then(function () {
        if (!box.isConnected) return;  // пока грузились библиотеки, выбор сменился и колонки перерисованы
        graph = window.KvGraph.mount(box, Core.merge(a, b), { label: "Граф двух брендов", highlight: common });
      }).catch(function () { box.textContent = "Граф недоступен."; });
    });
    ui.graph.appendChild(show);
  }

  ui.inputs = {};
  SIDES.forEach(function (s) {
    var p = picker(s[0], s[1]);
    ui.inputs[s[0]] = p.input;
    ui.pickers.appendChild(p);
  });
  app.append(ui.pickers, ui.result, ui.cols, ui.graph);
  app.hidden = false;
  var start = Core.parseHash(location.hash);
  SIDES.forEach(function (s) { if (start[s[0]]) choose(s[0], start[s[0]]); });
  render();
})();
