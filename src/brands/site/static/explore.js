/* Режим изучения: фасеты со счётчиками, «Бренды · Компании · Группы», «Список · Таблица · Граф», CSV, состояние в
   адресе (#…). Данные — /explore/data.json; без JS остаётся серверная таблица. Текст — только через textContent. */
(function () {
  "use strict";
  var app = document.getElementById("explore-app");
  if (!app || !window.ExploreCore) return;
  var Core = window.ExploreCore;
  var FACET_LABELS = { cat: "Категория", owner: "Верхний владелец", country: "Страна владельца", ret: "Сеть",
                       kind: "Тип", lvl: "Достоверность цепочки", basis: "Основание ответа", shelf: "Свежая полка",
                       quality: "Качество данных", chg: "Изменения" };
  var VALUE_LABELS = {
    kind: { maker: "Нет отметки СТМ", pl: "Собственная марка сети" },
    lvl: { registry: "реестр", company_report: "отчёт компании", press: "пресса", none: "не установлен" },
    basis: Core.BASIS,
    quality: { conflict: "Спорный контроль", indirect: "Косвенная связь с изготовителем", stale: "Устаревшие проверки" },
    shelf: { fresh: "Все марки на полке", unknown: "Владелец не установлен" },
    chg: { "1": "Владелец менялся за 12 месяцев" }
  };
  var TYPES = [["brands", "Бренды"], ["companies", "Компании"], ["groups", "Группы"]];
  var VIEWS = [["list", "Список"], ["table", "Таблица"], ["graph", "Граф"]];
  var COLUMNS = {
    brands: [["name", "Бренд"], ["cat", "Категория"], ["maker", "Производитель"], ["owner", "Верхний владелец"],
             ["country", "Страна"], ["asof", "По данным на"]],
    companies: [["name", "Компания"], ["country", "Страна"], ["inn", "ИНН"], ["group", "Группа"],
                ["count", "Брендов в выборке"]],
    groups: [["name", "Группа"], ["country", "Страна"], ["count", "Брендов в выборке"]]
  };
  var GRAPH_LIMIT = 300, OWNERS_SHOWN = 10;
  var ix, state, pending = null, graph = null, ownersAll = false, ownersQuery = "";
  var choosingPair = false, compared = new Set(), skipped = [];
  var ui = {};

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined && text !== null) e.textContent = text;
    return e;
  }
  function btn(text, onClick, cls) {
    var b = el("button", cls || "btn", text);
    b.type = "button";
    b.addEventListener("click", onClick);
    return b;
  }
  function plural(n, forms) {
    var a = n % 10, b = n % 100;
    return n + " " + (a === 1 && b !== 11 ? forms[0] : a >= 2 && a <= 4 && (b < 12 || b > 14) ? forms[1] : forms[2]);
  }
  function ruDate(iso) { return iso ? iso.slice(8, 10) + "." + iso.slice(5, 7) + "." + iso.slice(0, 4) : ""; }
  function link(text, url) {
    if (!url) return el("span", "", text);
    var a = el("a", "", text);
    a.href = url;
    return a;
  }
  function copy(s) {
    var out = Object.assign({}, s);
    Core.FACETS.forEach(function (f) { out[f] = s[f].slice(); });
    return out;
  }
  function active(s) { return Core.FACETS.reduce(function (n, f) { return n + s[f].length; }, 0); }

  function setState(next) {
    skipped = [];
    state = next;
    history.replaceState(null, "", location.pathname + location.search + Core.formatState(state));
    render();
  }

  /* --- каркас --- */

  function segmented(name, options, current, onPick) {
    var box = el("fieldset", "seg"), legend = el("legend", "sr", name);
    box.appendChild(legend);
    options.forEach(function (o) {
      var label = el("label"), input = el("input");
      input.type = "radio";
      input.name = "kv-" + name;
      input.value = o[0];
      input.id = "kv-show-" + o[0];
      input.checked = o[0] === current;
      input.addEventListener("change", function () { onPick(o[0]); });
      label.append(input, el("span", "", o[1]));
      box.appendChild(label);
    });
    return box;
  }

  // клавиши вкладок — как в ui.js: стрелки по кругу, Home и End
  function tabStep(key, index, count) {
    if (key === "ArrowRight") return (index + 1) % count;
    if (key === "ArrowLeft") return (index + count - 1) % count;
    if (key === "Home") return 0;
    if (key === "End") return count - 1;
    return -1;
  }

  /* Вид результатов — вкладки (role=tab) над одной панелью ui.view; ряд перерисовывается вместе с шапкой,
     поэтому фокус после стрелки ставится на вкладку из новой разметки (по id). */
  function viewTabs() {
    var bar = el("div", "tabs");
    bar.setAttribute("role", "tablist");
    bar.setAttribute("aria-label", "Вид");
    VIEWS.forEach(function (o, index) {
      var on = o[0] === state.view, tab = btn(o[1], function () { pickView(o[0]); }, "tab");
      tab.id = "kv-tab-" + o[0];
      tab.setAttribute("role", "tab");
      tab.setAttribute("aria-selected", on ? "true" : "false");
      tab.setAttribute("aria-controls", ui.view.id);
      tab.setAttribute("tabindex", on ? "0" : "-1");
      tab.addEventListener("keydown", function (ev) {
        var to = tabStep(ev.key, index, VIEWS.length);
        if (to < 0) return;
        ev.preventDefault();
        pickView(VIEWS[to][0]);
        document.getElementById("kv-tab-" + VIEWS[to][0]).focus();
      });
      bar.appendChild(tab);
    });
    return bar;
  }
  function pickView(v) {
    if (v === state.view) return;
    var s = copy(state);
    s.view = v;
    setState(s);
  }

  function skeleton() {
    app.textContent = "";
    ui.top = el("div", "explore-top");
    ui.open = btn("Фильтры", openDrawer, "btn facets-open");
    ui.body = el("div", "explore-body");
    ui.facets = el("aside", "facets");
    ui.facets.id = "kv-facets";
    ui.open.setAttribute("aria-expanded", "false");
    ui.open.setAttribute("aria-controls", ui.facets.id);
    ui.results = el("section", "explore-results");
    ui.count = el("p", "count");
    ui.count.setAttribute("aria-live", "polite");
    ui.view = el("div", "view");
    ui.view.id = "kv-view";
    ui.view.setAttribute("role", "tabpanel");
    ui.notice = el("div", "selection-note");
    ui.compare = el("div", "compare-selection");
    ui.compare.setAttribute("aria-live", "polite");
    ui.results.append(ui.count, ui.notice, ui.view, ui.compare);
    ui.body.append(ui.facets, ui.results);
    app.append(ui.top, ui.body);
    document.addEventListener("keydown", function (ev) {
      if (!pending) return;
      if (ev.key === "Escape") closeDrawer(false);
      else if (ev.key === "Tab") trapFocus(ev);
    });
    var mobile = window.matchMedia("(max-width: 719px)");
    mobile.addEventListener("change", function (ev) { if (!ev.matches && pending) closeDrawer(false, true); });
  }

  /* Шторка на весь экран — модальная: Tab и Shift+Tab ходят по кругу внутри неё. */
  function trapFocus(ev) {
    var f = ui.facets.querySelectorAll("button, input");
    if (!f.length) return;
    var first = f[0], last = f[f.length - 1], at = document.activeElement;
    if (!ui.facets.contains(at)) { ev.preventDefault(); (ev.shiftKey ? last : first).focus(); }
    else if (ev.shiftKey && at === first) { ev.preventDefault(); last.focus(); }
    else if (!ev.shiftKey && at === last) { ev.preventDefault(); first.focus(); }
  }

  function renderTop() {
    ui.top.textContent = "";
    ui.top.append(
      segmented("Показать", TYPES, state.type, function (v) { var s = copy(state); s.type = v; s.sort = "name"; setState(s); }),
      viewTabs(),
      ui.open);
    ui.view.setAttribute("aria-labelledby", "kv-tab-" + state.view);
    ui.open.textContent = active(state) ? "Фильтры (" + active(state) + ")" : "Фильтры";
  }

  /* --- фасеты; на телефоне — шторка с «Применить» --- */

  // верхний владелец, которого нет среди юрлиц выгрузки, подписан своим ref — как в Core.names
  function ownerLabel(slug) { var o = ix.orgs[ix.bySlug[slug]]; return o ? o.n : slug; }

  function facetValues(f, s, counts) {
    var c = counts[f], out = [];
    if (f === "cat") {
      var walk = function (parent, depth) {
        (ix.children[parent] || []).forEach(function (id) {
          out.push({ v: id, label: ix.catName[id], n: c[id] || 0, depth: depth });
          walk(id, depth + 1);
        });
      };
      walk("", 0);
    } else if (f === "owner") {
      Object.keys(c).forEach(function (slug) { out.push({ v: slug, label: ownerLabel(slug), n: c[slug] }); });
      s.owner.forEach(function (slug) { if (!(slug in c)) out.push({ v: slug, label: ownerLabel(slug), n: 0 }); });
      out.sort(function (a, b) { return b.n - a.n || a.label.localeCompare(b.label, "ru"); });
    } else if (f === "country") {
      Object.keys(c).forEach(function (code) { out.push({ v: code, label: ix.data.countries[code] || code, n: c[code] }); });
      s.country.forEach(function (code) {
        if (!(code in c)) out.push({ v: code, label: ix.data.countries[code], n: 0 });
      });
      out.sort(function (a, b) { return b.n - a.n || a.label.localeCompare(b.label, "ru"); });
    } else if (f === "ret") {
      Object.keys(ix.data.retailers).forEach(function (k) { out.push({ v: k, label: ix.data.retailers[k], n: c[k] || 0 }); });
    } else {
      Object.keys(VALUE_LABELS[f]).forEach(function (k) { out.push({ v: k, label: VALUE_LABELS[f][k], n: c[k] || 0 }); });
    }
    return out.filter(function (x) { return x.n > 0 || s[f].indexOf(x.v) >= 0; });
  }

  function renderFacets() {
    var s = pending || state, counts = Core.counts(ix, s);
    // фасеты перестраиваются целиком: фокус переносится на тот же флажок или кнопку в новой разметке
    var was = document.activeElement, focusKey = was && ui.facets.contains(was) ? was.kvKey : null, keyed = {};
    var selection = focusKey === "q" && was.type === "search" ?
      [was.selectionStart, was.selectionEnd, was.selectionDirection] : null;
    function key(e, k) { e.kvKey = k; keyed[k] = e; return e; }
    function renderOptions(container, f, values) {
      values.forEach(function (x) {
        var label = el("label", x.depth ? "sub" : ""), input = key(el("input"), f + "=" + x.v);
        input.type = "checkbox";
        input.checked = s[f].indexOf(x.v) >= 0;
        input.addEventListener("change", function () { toggle(f, x.v, input.checked); });
        label.append(input, el("span", "", x.label), el("span", "n", String(x.n)));
        container.appendChild(label);
      });
    }
    ui.facets.textContent = "";
    if (pending) {
      var head = el("div", "facets-head");
      head.append(el("strong", "", "Фильтры"), key(btn("Сбросить", function () {
        Core.FACETS.forEach(function (f) { pending[f] = []; });
        renderFacets();
      }), "reset"), key(btn("Применить", function () { closeDrawer(true); }, "btn primary"), "apply"));
      ui.facets.appendChild(head);
    }
    Core.FACETS.forEach(function (f) {
      var values = facetValues(f, s, counts);
      if (!values.length) return;
      var box = el("fieldset"), legend = el("legend", "", FACET_LABELS[f]);
      box.appendChild(legend);
      if (f === "owner" && ownersAll) {
        var q = key(el("input", "facet-q"), "q"), options = el("div");
        q.type = "search";
        q.placeholder = "Найти владельца";
        q.value = ownersQuery;
        q.setAttribute("aria-label", "Найти владельца");
        var renderMatches = function () {
          var query = norm(ownersQuery);
          options.textContent = "";
          renderOptions(options, f, values.filter(function (x) {
            return s.owner.indexOf(x.v) >= 0 || norm(x.label).indexOf(query) >= 0;
          }));
        };
        q.addEventListener("input", function () { ownersQuery = q.value; renderMatches(); });
        box.append(q, options);
        renderMatches();
      } else {
        var shown = f === "owner" ? values.filter(function (x, i) {
          return i < OWNERS_SHOWN || s.owner.indexOf(x.v) >= 0;
        }) : values;
        renderOptions(box, f, shown);
      }
      if (f === "owner" && values.length > OWNERS_SHOWN && !ownersAll) {
        box.appendChild(key(btn("Все " + values.length, function () { ownersAll = true; renderFacets(); }, "link"), "q"));
      }
      ui.facets.appendChild(box);
    });
    if (focusKey && keyed[focusKey]) {
      keyed[focusKey].focus();
      if (selection) keyed[focusKey].setSelectionRange(selection[0], selection[1], selection[2]);
    }
  }

  function toggle(f, v, on) {
    var s = copy(pending || state);
    s[f] = on ? s[f].concat([v]) : s[f].filter(function (x) { return x !== v; });
    if (pending) { pending = s; renderFacets(); } else setState(s);
  }

  function norm(s) {
    return s.toLowerCase().replace(/ё/g, "е").replace(/[«»"“”„'`’‘]/g, "").replace(/[\s\-‐–—]+/g, " ").trim();
  }

  function openDrawer() {
    ui.open.setAttribute("aria-expanded", "true");
    pending = copy(state);
    ui.facets.classList.add("open");
    ui.facets.setAttribute("role", "dialog");
    ui.facets.setAttribute("aria-modal", "true");
    ui.facets.setAttribute("aria-label", "Фильтры");
    document.body.classList.add("graph-open");
    renderFacets();
    var first = ui.facets.querySelector("button, input");
    if (first) first.focus();
  }
  function closeDrawer(apply, desktop) {
    ui.open.setAttribute("aria-expanded", "false");
    var next = pending;
    pending = null;
    ui.facets.classList.remove("open");
    ui.facets.removeAttribute("role");
    ui.facets.removeAttribute("aria-modal");
    ui.facets.removeAttribute("aria-label");
    document.body.classList.remove("graph-open");
    if (apply) setState(next); else renderFacets();
    var focus = desktop ? ui.facets.querySelector("input, button") : ui.open;
    if (focus) focus.focus();
  }

  /* --- результаты --- */

  function rowsFor(brands) {
    var rows = state.type === "companies" ? Core.companyRows(ix, brands)
      : state.type === "groups" ? Core.groupRows(ix, brands) : Core.brandRows(ix, brands);
    if (state.type === "brands" && state.cat.length === 1) rows.forEach(function (row) {
      if ((ix.brandById[row.id].shelf || []).includes(state.cat[0])) row.url += "?cat=" + encodeURIComponent(state.cat[0]);
    });
    return Core.sortRows(rows, state.sort);
  }

  function renderCount(brands, rows) {
    ui.count.textContent = "";
    var text = plural(brands.length, ["бренд", "бренда", "брендов"]);
    if (state.type !== "brands") text += " в выборке";
    if (state.type === "companies") text = plural(rows.length, ["компания", "компании", "компаний"]) + " · " + text;
    if (state.type === "groups") text = plural(rows.length, ["группа", "группы", "групп"]) + " · " + text;
    ui.count.appendChild(document.createTextNode(text));
    if (active(state)) {
      ui.count.appendChild(document.createTextNode(" · "));
      ui.count.appendChild(btn("сбросить", function () {
        var s = copy(state);
        Core.FACETS.forEach(function (f) { s[f] = []; });
        setState(s);
      }, "link"));
    }
    ui.notice.textContent = "";
    if (skipped.length) {
      var warning = el("p", "sample-alert", "Пропущены условия ссылки — " + skipped.join(", ") + ". " + filters());
      warning.setAttribute("role", "alert");
      var status = el("span", "share-status");
      warning.append(" ", btn("Скопировать действующую ссылку", function () {
        copySelection(address(), status);
      }), status);
      ui.notice.appendChild(warning);
    }
    if (state.country.length || state.owner.length) {
      var multi = brands.filter(function (b) { return b.tops.length > 1; });
      if (multi.length) {
        var info = el("details");
        info.appendChild(el("summary", "", "Условия применяются к марке. В выборку входят все её группы, даже из других стран."));
        multi.forEach(function (b) {
          var line = el("p", "small", b.n + " — ");
          b.tops.forEach(function (ref, i) {
            var o = ix.orgs[ref];
            if (!o) return;
            if (i) line.append(" · ");
            line.appendChild(el(state.owner.includes(o.s) ? "strong" : "span", "", o.n));
            line.append(" — ");
            line.appendChild(el(state.country.includes(o.c) ? "strong" : "span", "", ix.data.countries[o.c] || o.c || "страна неизвестна"));
          });
          info.appendChild(line);
        });
        ui.notice.appendChild(info);
      }
    }
    if (choosingPair || (state.type === "brands" && state.view !== "graph" && rows.length >= 2)) {
      ui.count.appendChild(document.createTextNode(" · "));
      ui.count.appendChild(btn(choosingPair ? "Отменить сравнение" : "Выбрать две марки для сравнения", function () {
        choosingPair = !choosingPair;
        compared.clear();
        render();
      }, "link"));
    }
    updatePairLink();
  }

  function updatePairLink(replacement) {
    ui.compare.textContent = "";
    ui.compare.hidden = !choosingPair;
    if (!choosingPair) return;
    if (replacement) ui.compare.append("Какую марку заменить на «" + replacement.name + "»?");
    else if (!compared.size) ui.compare.append("Отметьте две марки");
    compared.forEach(function (id) {
      var name = ix.brandById[id].n;
      ui.compare.appendChild(btn((replacement ? "Заменить " : "Убрать ") + name, function () {
        compared.delete(id);
        if (replacement) compared.add(replacement.id);
        render();
      }, "link"));
    });
    ui.compare.appendChild(btn("Отмена", function () {
      if (replacement) updatePairLink();
      else { choosingPair = false; compared.clear(); render(); }
    }, "link"));
    if (replacement || compared.size !== 2) return;
    var pair = Array.from(compared);
    var open = link("Сравнить выбранные марки", "/compare/#a=" + encodeURIComponent(pair[0]) +
                    "&b=" + encodeURIComponent(pair[1]));
    open.className = "btn";
    open.addEventListener("click", function () {
      try { window.sessionStorage.setItem("explore-return", JSON.stringify([location.hash, window.scrollY])); }
      catch (err) { /* хранилище недоступно */ }
    });
    ui.compare.appendChild(open);
  }

  function compareCheck(row) {
    var input = el("input");
    input.type = "checkbox";
    input.checked = compared.has(row.id);
    input.setAttribute("aria-label", "Выбрать для сравнения " + row.name);
    input.addEventListener("change", function () {
      if (input.checked && !compared.has(row.id) && compared.size === 2) { input.checked = false; updatePairLink(row); return; }
      if (input.checked) compared.add(row.id);
      else compared.delete(row.id);
      updatePairLink();
    });
    return input;
  }

  function renderList(rows) {
    var ul = el("ul", "explore-list");
    rows.forEach(function (r) {
      var li = el("li");
      if (choosingPair && state.type === "brands") li.appendChild(compareCheck(r));
      li.appendChild(link(r.name, r.url));
      if (state.type === "brands") {
        if (r.cat) li.appendChild(el("span", "muted", " · " + r.cat));
        li.appendChild(el("div", "", r.owner ? "→ " + r.owner + (r.country ? " (" + r.country + ")" : "")
                                           : "Владелец не установлен"));
        var tags = el("div", "tags");
        if (r.stale) tags.appendChild(el("span", "tag stale", "устарело"));
        if (r.basis) tags.appendChild(el("span", "tag", r.basis));
        if (r.pl) tags.appendChild(el("span", "tag", "СТМ"));
        if (tags.childNodes.length) li.appendChild(tags);
      } else {
        li.appendChild(el("span", "muted", " · " + plural(r.count, ["бренд", "бренда", "брендов"]) +
                                            (r.country ? " · " + r.country : "")));
      }
      ul.appendChild(li);
    });
    ui.view.appendChild(ul);
  }

  function address() { return location.origin + location.pathname + Core.formatState(state); }
  function filters() {
    var parts = [];
    Core.FACETS.forEach(function (f) {
      var labels = { cat: ix.catName, country: ix.data.countries, ret: ix.data.retailers }[f] || VALUE_LABELS[f];
      if (state[f].length) parts.push(FACET_LABELS[f] + " — " + state[f].map(function (v) {
        return f === "owner" ? ownerLabel(v) : labels[v];
      }).join(", "));
    });
    return parts.join(" · ") || "Все строки без фильтров";
  }
  function copySelection(text, status) {
    window.KvShare.copy(text, status, { done: "Скопировано.", manual: "Скопируйте из поля", label: "Выборка", multiline: true });
  }
  function renderTable(rows) {
    var cols = COLUMNS[state.type], key = state.sort.replace(/^-/, ""), desc = state.sort.charAt(0) === "-";
    var bar = el("p", "table-bar");
    bar.appendChild(btn("Скачать CSV", function () { download(cols, rows); }));
    var status = el("span", "share-status");
    status.setAttribute("aria-live", "polite");
    bar.append(" ", btn("Скопировать описание выборки", function () {
      var sort = cols.find(function (c) { return c[0] === key; });
      copySelection([TYPES.find(function (t) { return t[0] === state.type; })[1] + " · строк " + rows.length,
        filters(), "Сортировка — " + sort[1] + (desc ? " по убыванию" : " по возрастанию"),
        "Полка — " + (ruDate(ix.data.shelf_date) || "нет наблюдений"), "Набор данных — " + ix.data.dataset_id,
        address()].join("\n"), status);
    }), status);
    var wrap = el("div", "table-wrap"), table = el("table", "explore-table"), thead = el("thead"), tr = el("tr");
    cols.forEach(function (c) {
      var th = el("th");
      th.setAttribute("aria-sort", c[0] === key ? (desc ? "descending" : "ascending") : "none");
      var sort = btn(c[1] + (c[0] === key ? (desc ? " ↓" : " ↑") : ""), function () {
        var s = copy(state);
        s.sort = c[0] === key && !desc ? "-" + c[0] : c[0];
        setState(s);
      }, "th-sort");
      sort.id = "kv-sort-" + c[0];
      th.appendChild(sort);
      tr.appendChild(th);
    });
    thead.appendChild(tr);
    var tbody = el("tbody");
    rows.forEach(function (r) {
      var row = el("tr");
      cols.forEach(function (c, i) {
        var td = el("td");
        if (i === 0 && choosingPair && state.type === "brands") td.appendChild(compareCheck(r));
        var value = r[c[0]] === undefined || r[c[0]] === null ? "" : String(r[c[0]]);
        if (!value && ["maker", "owner", "group"].includes(c[0])) value = "не установлен";
        td.appendChild(i === 0 ? link(r.name, r.url) : document.createTextNode(c[0] === "asof" ? ruDate(value) : value));
        if (c[0] === "owner") td.appendChild(el("div", "small muted", r.basis));
        if (c[0] === "asof" && r.stale) td.append(" ", el("span", "tag stale", "устарело"));
        row.appendChild(td);
      });
      tbody.appendChild(row);
    });
    table.append(thead, tbody);
    wrap.appendChild(table);
    ui.view.append(bar, wrap);
  }

  function download(cols, rows) {
    if (state.type === "brands") cols = cols.concat([["basis", "Основание ответа"], ["freshness", "Свежесть данных"]]);
    var text = Core.csv(cols.map(function (c) { return { key: c[0], title: c[1] }; }).concat([{ key: "id", title: "id" }]), rows);
    var url = URL.createObjectURL(new Blob([text], { type: "text/csv;charset=utf-8" }));
    var a = el("a");
    a.href = url;
    a.download = "ktovladeet-" + state.type + ".csv";
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
  }

  function renderGraph(brands) {
    if (brands.length > GRAPH_LIMIT) {
      ui.view.appendChild(el("p", "empty", "Сузьте выборку: граф показывает до " + GRAPH_LIMIT + " брендов."));
      return;
    }
    var box = el("div", "graph-box", "Загрузка…"), holder = el("div", "explore-graph");
    holder.appendChild(box);
    ui.view.appendChild(holder);
    window.KvGraph.load().then(function () {
      if (!box.isConnected) return;
      graph = window.KvGraph.mount(box, Core.selectionGraph(ix, brands), { label: "Граф выбранных брендов" });
    }).catch(function () { box.textContent = "Граф недоступен — переключитесь на список или таблицу."; });
  }

  function render() {
    var focused = document.activeElement;
    var focusId = focused && /^kv-(show|sort)-/.test(focused.id) ? focused.id : "";
    if (graph) { graph.destroy(); graph = null; }
    renderTop();
    renderFacets();
    var brands = Core.select(ix, state), rows = rowsFor(brands);
    var available = new Set(brands.map(function (brand) { return brand.id; }));
    compared.forEach(function (id) { if (!available.has(id)) compared.delete(id); });
    renderCount(brands, rows);
    ui.view.textContent = "";
    if (state.view === "graph") renderGraph(brands);
    else if (state.view === "table") renderTable(rows);
    else renderList(rows);
    var next = focusId && document.getElementById(focusId);
    if (next) next.focus();
  }

  function readAddress() {
    var raw = Core.parseHash(location.hash);
    state = Core.cleanState(ix, Core.parseState(location.hash));
    if (!COLUMNS[state.type].some(function (c) { return c[0] === state.sort.replace(/^-/, ""); })) state.sort = "name";
    skipped = [];
    Object.keys(raw).forEach(function (f) {
      if (Core.FACETS.includes(f)) {
        raw[f].split(",").forEach(function (v) {
          if (!state[f].includes(v)) skipped.push(FACET_LABELS[f] + " (" + v + ")");
        });
      } else if (!["type", "view", "sort"].includes(f) || state[f] !== raw[f]) skipped.push(f + "=" + raw[f]);
    });
  }

  function load() {
    return fetch(app.dataset.src, { credentials: "same-origin" })
    .then(function (r) { if (!r.ok) throw new Error(String(r.status)); return r.json(); })
    .then(function (data) {
      ix = Core.index(data);
      readAddress();
      skeleton();
      render();
      try {
        var saved = JSON.parse(window.sessionStorage.getItem("explore-return"));
        if (saved && saved[0] === location.hash) {
          window.sessionStorage.removeItem("explore-return");
          window.scrollTo(0, saved[1]);
        }
      } catch (err) { /* хранилище недоступно */ }
      window.addEventListener("hashchange", function () {
        if (pending) closeDrawer(false);
        readAddress();
        render();
      });
      // серверная таблица прячется только после удачной отрисовки: упавший render() не оставит пустую страницу
      document.getElementById("explore-static").hidden = true;
      document.getElementById("explore-hint").hidden = true;
      app.hidden = false;
    })
    .catch(function () {
      var hint = document.getElementById("explore-hint");
      hint.textContent = "Не удалось загрузить каталог. Показаны все марки, фильтры из ссылки не применены. ";
      hint.setAttribute("role", "alert");
      hint.appendChild(btn("Повторить загрузку", load));
    });
  }
  load();
})();
