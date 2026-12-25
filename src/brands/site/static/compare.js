/* Сравнение двух брендов: выбор на индексе /search.json (MiniSearch), цепочки из /brand/<slug>/graph.json рядом,
   общий владелец, граф обоих брендов. Адрес — #a=<slug>&b=<slug>. Текст — только через textContent. */
(function () {
  "use strict";
  var app = document.getElementById("compare-app");
  if (!app || !window.ExploreCore || !window.KvGraph) return;
  var Core = window.ExploreCore;
  var SIDES = [["a", "Первый бренд"], ["b", "Второй бренд"]];
  var picks = {}, graphs = {}, failed = {}, req = { a: 0, b: 0 }, engine = null, loading = null, graph = null;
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
    term = term.toLowerCase().replace(/ё/g, "е").replace(/[®™©«»"“”„'`’‘\-]/g, "");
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
          engine = new window.MiniSearch({ fields: ["n", "a"], storeFields: ["t", "n", "u", "s", "short"], processTerm: norm,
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
    history.replaceState(null, "", location.pathname + location.search + (parts.length ? "#" + parts.join("&") : ""));
  }

  /* Поле выбора — combobox, как общий поиск (search.js): стрелки, Enter, Escape, aria-activedescendant. Номер запроса
     отменяет показ выдачи, если поле успели изменить, очистить, закрыть Escape или покинуть, пока грузился индекс. */
  function picker(side, title) {
    var box = el("div", "picker"), label = el("label", "", title), input = el("input"), list = el("ul", "results");
    var items = [], active = -1, seq = 0;
    input.type = "search";
    input.placeholder = "Название бренда";
    input.id = "pick-" + side;
    input.autocomplete = "off";
    label.htmlFor = input.id;
    list.id = input.id + "-list";
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-controls", list.id);
    input.setAttribute("aria-expanded", "false");
    list.setAttribute("role", "listbox");
    list.setAttribute("aria-label", title);
    list.hidden = true;
    var status = el("p", "sr"), clear = el("button", "btn pick-clear", "Очистить");
    status.setAttribute("aria-live", "polite");
    clear.type = "button";
    clear.hidden = true;
    clear.setAttribute("aria-label", "Очистить: " + title.toLowerCase());
    clear.addEventListener("click", function () { cancel(); unpick(side); input.focus(); });

    /* Состояние выдачи вне listbox: «загружаем», «найдено N» (только для экранного диктора), «ничего не найдено»,
       «не удалось загрузить» с повтором; пустое поле — без состояния. */
    function say(state, n) {
      status.textContent = "";
      status.className = state && state !== "found" ? "results status" : "sr";
      if (state === "loading") status.textContent = "Загружаем поиск…";
      else if (state === "found") status.textContent = "Найдено вариантов: " + n;
      else if (state === "duplicate") {
        var g = graphs[side === "a" ? "b" : "a"];
        status.append("Эта марка уже выбрана. ", g && g.category ?
          link("Другие марки в нише", g.category.url) : link("Все бренды", "/explore/"));
      }
      else if (state === "none") status.append("Ничего не найдено. ", link("Все бренды", "/explore/"));
      else if (state === "error") {
        var retry = el("button", "btn", "Повторить");
        retry.type = "button";
        retry.addEventListener("click", function () { input.focus(); search(); });
        status.append("Не удалось загрузить поиск. ", retry, " ", link("Все бренды", "/explore/"));
      }
    }

    function mark(i, scroll) {
      active = i;
      for (var k = 0; k < list.children.length; k++) {
        list.children[k].setAttribute("aria-selected", k === i ? "true" : "false");
      }
      if (i >= 0) input.setAttribute("aria-activedescendant", list.id + "-" + i);
      else input.removeAttribute("aria-activedescendant");
      if (scroll && i >= 0) list.children[i].scrollIntoView({ block: "nearest" });
    }
    function show(results) {
      items = results;
      list.textContent = "";
      results.forEach(function (doc, i) {
        var li = el("li", "", doc.n);
        li.id = list.id + "-" + i;
        li.setAttribute("role", "option");
        li.addEventListener("mousedown", function (ev) {
          if (ev.button !== undefined && ev.button !== 0) return;
          ev.preventDefault(); pick(i);
        });
        list.appendChild(li);
      });
      list.hidden = !results.length;
      input.setAttribute("aria-expanded", results.length ? "true" : "false");
      mark(results.length ? 0 : -1);
    }
    function cancel() { seq++; show([]); say(""); }
    function pick(i) {
      var doc = items[i];
      if (!doc) return;
      input.value = doc.n;
      cancel();
      choose(side, slugOf(doc.u));
    }
    function search() {
      var q = input.value.trim(), my = ++seq;
      if (!q) { show([]); say(""); return; }
      if (!engine) say("loading");
      searchEngine().then(function (e) {
        if (my !== seq || input.value.trim() !== q) return;
        var other = picks[side === "a" ? "b" : "a"];
        var found = e.search(q);
        if (q.length === 1) found = found.filter(function (r) {
          return [r.n].concat(r.short || []).some(function (n) { return norm(n) === norm(q); });
        });
        var duplicate = found.some(function (r) { return slugOf(r.u) === other; });
        found = found.filter(function (r) { return slugOf(r.u) !== other; }).slice(0, 8);
        show(found);
        say(found.length ? "found" : duplicate ? "duplicate" : "none", found.length);
      }).catch(function () { if (my === seq) { show([]); say("error"); } });
    }
    input.addEventListener("focus", function () {
      if (!picks[side] && input.value.trim()) search();
      else searchEngine().catch(function () {});
    });
    input.addEventListener("input", function () {
      if (picks[side]) unpick(side, true);
      search();
    });
    input.addEventListener("keydown", function (ev) {
      var n = items.length;
      if (ev.key === "ArrowDown" && n) { ev.preventDefault(); mark((active + 1) % n, true); }
      else if (ev.key === "ArrowUp" && n) { ev.preventDefault(); mark((active - 1 + n) % n, true); }
      else if (ev.key === "Enter" && n) { ev.preventDefault(); pick(active >= 0 ? active : 0); }
      else if (ev.key === "Escape") { cancel(); }
    });
    input.addEventListener("blur", function () {
      seq++;
      // фокус ушёл из поля и его подсказок (кнопка «Повторить» — внутри) — выдача и состояние закрываются
      setTimeout(function () { if (!box.contains(document.activeElement)) { show([]); say(""); } }, 150);
    });
    box.addEventListener("focusout", function (ev) {
      if (ev.target !== input && !box.contains(ev.relatedTarget)) cancel();
    });
    box.append(label, input, list, status, clear);
    box.input = input;
    box.clear = clear;
    return box;
  }

  function unpick(side, keepText) {
    req[side]++;
    delete picks[side];
    delete graphs[side];
    failed[side] = null;
    if (!keepText) ui.inputs[side].value = "";
    save();
    render();
  }

  function swap() {
    var old = {};
    SIDES.forEach(function (s) {
      old[s[0]] = { pick: picks[s[0]], graph: graphs[s[0]], failed: failed[s[0]], text: ui.inputs[s[0]].value };
    });
    [["a", "b"], ["b", "a"]].forEach(function (p) {
      var to = p[0], from = old[p[1]];
      req[to]++;  // ответы на запросы до перестановки уже не для этой стороны
      if (from.pick) picks[to] = from.pick; else delete picks[to];
      if (from.graph) graphs[to] = from.graph; else delete graphs[to];
      failed[to] = from.failed;
      ui.inputs[to].value = from.text;
    });
    save();
    SIDES.forEach(function (s) { if (picks[s[0]] && !graphs[s[0]] && !failed[s[0]]) choose(s[0], picks[s[0]]); });
    render();
  }

  /* «Скопировать ссылку»: общее копирование share.js — Clipboard API, без него (или при отказе) — поле с адресом,
     выделенное для копирования. share.js подключён на странице до compare.js. */
  function copyLink() {
    window.KvShare.copy(location.href, ui.copied, { done: "Ссылка скопирована.", manual: "Скопируйте адрес из поля: ",
                                                    label: "Адрес сравнения" });
  }

  /* Выбор стороны: прежняя цепочка, итог и граф убираются сразу, сторона показывает загрузку; ответ на прежний
     запрос этой стороны (номер в req) не нужен. */
  function choose(side, slug) {
    var my = ++req[side];
    picks[side] = slug;
    delete graphs[side];
    failed[side] = null;
    save();
    render();
    window.KvGraph.json("/brand/" + encodeURIComponent(slug) + "/graph.json").then(function (g) {
      if (req[side] !== my) return;
      graphs[side] = g;
      ui.inputs[side].value = brandName(side);
      render();
    }).catch(function (err) {
      if (req[side] !== my) return;
      failed[side] = /HTTP 404$/.test(String(err && err.message)) ? "missing" : "error";
      render();
    });
  }

  /* Название стороны: из graph.json, пока его нет — из поля выбора, иначе slug из адреса. */
  function brandName(side) {
    var g = graphs[side], slug = picks[side];
    var n = g ? g.nodes.filter(function (x) { return x.id === "brand:" + slug; })[0] : null;
    return n ? n.n : (g ? slug : ui.inputs[side].value.trim() || slug);
  }
  function nodeName(ref) {
    var all = (graphs.a ? graphs.a.nodes : []).concat(graphs.b ? graphs.b.nodes : []);
    var n = all.filter(function (x) { return x.id === ref; })[0];
    return n ? n.n : ref;
  }
  // юрлица цепочек — по тому же правилу, что и общий владелец в Core.compare
  function orgs(chains) { return [].concat.apply([], chains.map(Core.orgsOf)); }

  /* Плашки ответа — как на карточке бренда (brand.html): по данным на, устарело, по производителю, совместное владение. */
  function tags(answer) {
    var p = el("p", "tags");
    if (answer.as_of) p.appendChild(el("span", "tag asof", "По данным на " + answer.as_of));
    if (answer.stale) p.appendChild(el("span", "tag stale", "устарело"));
    if (answer.by_maker) p.appendChild(el("span", "tag", "по производителю"));
    if (answer.conflict) p.appendChild(el("span", "tag stale", "источники расходятся"));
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
        if (common.indexOf(s.ref) >= 0) li.appendChild(el("span", "note", " общее звено"));
        ol.appendChild(li);
      });
      col.appendChild(ol);
    });
    return col;
  }

  /* Итог одной фразой: три вида совпадения — общий изготовитель, общее звено цепочки, общий верхний владелец; при
     совпадении через этикетку — «по производителю», а не доказанное общее право на марки. */
  function verdict(res) {
    if (!res) return "общая группа не найдена в опубликованных цепочках.";
    var who = nodeName(res.ref);
    if (res.kind === "maker") {
      return "общий изготовитель — " + who + (res.top ? ", его верхний владелец — " + nodeName(res.top) : "") + ".";
    }
    if (res.kind === "top") return (res.byMaker ? "общая группа по производителю — " : "общий верхний владелец — ") + who + ".";
    return (res.byMaker ? "общее звено по производителю — " : "общее звено цепочки владения — ") + who + ".";
  }

  /* Колонка стороны, чья цепочка ещё грузится или не загрузилась: прежняя цепочка в ней не остаётся. */
  function pending(side) {
    var col = el("section", "compare-col compare-wait"), name = brandName(side);
    col.appendChild(el("h2", "", name));
    if (!failed[side]) {
      col.appendChild(el("p", "empty", "Загружаем цепочку владения…"));
    } else if (failed[side] === "missing") {
      var p = el("p", "error", "Бренд «" + name + "» не найден. ");
      p.appendChild(link("Все бренды", "/explore/"));
      col.appendChild(p);
    } else {
      col.appendChild(el("p", "error", "Не удалось загрузить цепочку владения."));
      var retry = el("button", "btn", "Повторить");
      retry.type = "button";
      retry.addEventListener("click", function () { choose(side, picks[side]); });
      col.appendChild(retry);
    }
    return col;
  }

  function shelfComparison(a, b) {
    var left = a.shelf || {}, right = b.shelf || {};
    var common = Object.keys(left).filter(function (id) { return right[id] && left[id].total === right[id].total; });
    if (!common.length || a.shelf_date !== b.shelf_date) return;
    var table = el("table", "compare-shelf"), head = el("tr"), body = el("tbody");
    ["Ниша", brandName("a"), brandName("b")].forEach(function (name) { head.appendChild(el("th", "", name)); });
    var header = el("thead");
    header.appendChild(head);
    table.append(header, body);
    common.forEach(function (id) {
      var row = el("tr"), name = el("th");
      name.setAttribute("scope", "row");
      name.appendChild(link(left[id].name, left[id].url));
      row.appendChild(name);
      [left[id], right[id]].forEach(function (n, i) {
        var cell = el("td", "", "Товары — " + n.items + " из " + n.total + " · " + n.share);
        cell.setAttribute("data-brand", brandName(i ? "b" : "a"));
        row.appendChild(cell);
      });
      body.appendChild(row);
    });
    var date = a.shelf_date ? " на " + a.shelf_date.split("-").reverse().join(".") : "";
    ui.notes.append(el("h2", "", "Товары в общих нишах"), el("p", "muted", "Доля полки в каталоге «Магнита»" + date + " по числу товаров. Продажи не учитываются."), table);
  }

  function render() {
    ui.cols.textContent = "";
    ui.graph.textContent = "";
    if (graph) { graph.destroy(); graph = null; }
    ui.notes.textContent = "";
    ui.copied.textContent = "";
    var picked = SIDES.filter(function (s) { return picks[s[0]]; }).map(function (s) { return s[0]; });
    var waiting = picked.filter(function (s) { return !graphs[s]; });
    SIDES.forEach(function (s) { ui.clears[s[0]].hidden = !picks[s[0]]; });
    ui.swap.hidden = !picked.length;
    ui.copy.hidden = picked.length < 2;
    if (picked.length < 2 || waiting.length) {
      picked.forEach(function (s) { ui.cols.appendChild(graphs[s] ? column(s, []) : pending(s)); });
      var names = function (list) { return list.map(function (s) { return "«" + brandName(s) + "»"; }).join(" и "); };
      var lost = waiting.filter(function (s) { return failed[s] === "error"; });
      var missing = waiting.filter(function (s) { return failed[s] === "missing"; });
      ui.summary.textContent = lost.length ? "Не удалось загрузить " + names(lost) + "." :
        missing.length ? "Бренд не найден: " + names(missing) + "." :
        waiting.length ? "Загружаем " + names(waiting) + "…" :
        picked.length ? (picks.a ? "Выберите второй бренд." : "Выберите первый бренд.") : "Выберите два бренда.";
      return;
    }
    var a = graphs.a, b = graphs.b, inB = orgs(b.chains);
    if (picks.a === picks.b) {
      ui.summary.textContent = "Выбран один и тот же бренд — «" + brandName("a") + "».";
      var hint = el("p", "note", "Выберите во втором поле другую марку");
      if (a.category) hint.append(" — например, из ниши ", link("«" + a.category.name + "»", a.category.url));
      hint.append(".");
      ui.notes.appendChild(hint);
      ui.cols.appendChild(column("a", []));
      return;
    }
    var common = orgs(a.chains).filter(function (r) { return inB.indexOf(r) >= 0; });
    var res = Core.compare(a, b);
    ui.summary.textContent = "«" + brandName("a") + "» и «" + brandName("b") + "»: " + verdict(res);
    if (res) {
      var why = el("ul", "compare-why");
      SIDES.forEach(function (s, i) {
        var names = [brandName(s[0])].concat(res.paths[i].map(function (x) { return x.name; }));
        why.appendChild(el("li", "", "Путь «" + brandName(s[0]) + "»: " + names.join(" → ")));
      });
      ui.notes.appendChild(why);
    }
    if (res && res.byMaker) {
      // общий изготовитель есть только у вида maker; у top и nearest к группе привёл производитель одной из марок
      ui.notes.appendChild(el("p", "note", "Совпадение найдено через производителя с этикетки: " + (res.kind === "maker" ?
        "общий изготовитель не доказывает, что права на обе марки принадлежат одной группе." :
        "производство марки не доказывает, что права на неё принадлежат той же группе.")));
    }
    if (!res) {
      SIDES.forEach(function (s) {
        var g = graphs[s[0]], name = "«" + brandName(s[0]) + "»";
        if (!g.chains.length) ui.notes.appendChild(el("p", "note", "У " + name + " цепочка владения пока не построена."));
        else if ((g.chain_meta || []).some(function (m) { return m.open; })) {
          ui.notes.appendChild(el("p", "note", "Цепочка " + name + " не доведена до конца — общий владелец может быть выше."));
        }
      });
    }
    SIDES.forEach(function (s) {
      var ans = graphs[s[0]].answer;
      if (ans && ans.conflict) {
        ui.notes.appendChild(el("p", "note", "Источники расходятся в том, кто контролирует компанию в цепочке «" +
                                brandName(s[0]) + "». Верхний владелец этой цепочки не установлен."));
      }
      if (ans && ans.stale) {
        ui.notes.appendChild(el("p", "note", "Данные о «" + brandName(s[0]) + "» устарели (по данным на " + ans.as_of +
                                            "): звенья цепочки давно не перепроверялись."));
      }
    });
    ui.cols.append(column("a", common), column("b", common));
    shelfComparison(a, b);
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

  function button(text, onClick) {
    var b = el("button", "btn", text);
    b.type = "button";
    b.addEventListener("click", onClick);
    return b;
  }

  /* Выбор из адреса: при загрузке страницы и по переходу на другую пару (ссылки «Например», «Назад»). */
  function fromHash() {
    var want = Core.parseHash(location.hash);
    SIDES.forEach(function (s) {
      var side = s[0];
      if (want[side] === picks[side] || (!want[side] && !picks[side])) return;
      if (!want[side]) { unpick(side); return; }
      ui.inputs[side].value = "";  // до ответа сторона называется slug из адреса, а не прежним брендом
      choose(side, want[side]);
    });
    render();
  }

  ui.inputs = {};
  ui.clears = {};
  SIDES.forEach(function (s) {
    var p = picker(s[0], s[1]);
    ui.inputs[s[0]] = p.input;
    ui.clears[s[0]] = p.clear;
    ui.pickers.appendChild(p);
  });
  ui.swap = button("Поменять местами", swap);
  ui.copy = button("Скопировать ссылку", copyLink);
  ui.copied = el("span", "copied");
  ui.copied.setAttribute("aria-live", "polite");
  var actions = el("div", "compare-actions");
  actions.append(ui.swap, ui.copy, ui.copied);
  app.append(ui.pickers, actions, ui.result, ui.cols, ui.graph);
  app.hidden = false;
  window.addEventListener("hashchange", fromHash);
  fromHash();
})();
