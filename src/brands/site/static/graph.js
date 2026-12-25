/* Граф связей «Кто владеет»: Cytoscape.js + dagre из /static/vendor, загружаются только при открытии графа.
   Граф — {nodes: [{id, t, n, u, c, g, x}], edges: [{s, r, o, p, l}]}; текст на страницу — только через textContent. */
window.KvGraph = (function () {
  "use strict";
  var VENDOR = ["/static/vendor/cytoscape-3.34.3.min.js", "/static/vendor/cytoscape-dagre-4.0.1.min.js"];
  // имена файлов vendor содержат версию; своим скриптам её даёт сборка — <html data-assets>
  var ASSETS = document.documentElement.getAttribute("data-assets");
  var CORE = "/static/explore-core.js" + (ASSETS ? "?v=" + ASSETS : "");
  // Цвет — группа узла; палитра различима в светлой и тёмной теме, группы сверх неё — серые.
  var PALETTE = ["#3b6fb6", "#c4473a", "#2f8a57", "#8a5cc7", "#c2761b", "#13858f", "#b8467f", "#6b7a1f"];
  var OTHER = "#8a8f98";
  var KINDS = { brand: "Бренд", tm: "Товарный знак", org: "Компания", end: "Конец цепочки" };
  var loading = null, indexLoading = null;

  function script(src) {
    return new Promise(function (resolve, reject) {
      var s = document.createElement("script");
      s.src = src; s.onload = resolve; s.onerror = function () { reject(new Error(src)); };
      document.head.appendChild(s);
    });
  }
  function load() {
    if (!loading) {
      // каждый скрипт проверяется отдельно: после сбоя одного dagre догружается и при уже загруженном cytoscape
      // (cytoscape-dagre регистрируется сам, если window.cytoscape уже есть)
      loading = (window.cytoscape ? Promise.resolve() : script(VENDOR[0]))
        .then(function () { return window.cytoscapeDagre ? null : script(VENDOR[1]); })
        .then(function () { return window.ExploreCore ? null : script(CORE); });
      // сбой загрузки скриптов не запоминается: следующее открытие графа попробует снова
      loading.catch(function () { loading = null; });
    }
    return loading;
  }
  function json(url) {
    return fetch(url, { credentials: "same-origin" }).then(function (r) {
      if (!r.ok) throw new Error(url + ": HTTP " + r.status);
      return r.json();
    });
  }
  function exploreIndex() {
    if (!indexLoading) {
      indexLoading = json("/explore/data.json").then(function (d) { return window.ExploreCore.index(d); });
      indexLoading.catch(function () { indexLoading = null; });
    }
    return indexLoading;
  }
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }
  function button(text, onClick) {
    var b = el("button", "btn", text);
    b.type = "button";
    b.addEventListener("click", onClick);
    return b;
  }
  function cssVar(node, name, fallback) {
    return getComputedStyle(node).getPropertyValue(name).trim() || fallback;
  }
  function share(p) { return (Math.round(p * 100) / 100).toString().replace(".", ",") + "%"; }

  function colors(graph) {
    var groups = [];
    graph.nodes.forEach(function (n) { if (n.g && groups.indexOf(n.g) < 0) groups.push(n.g); });
    groups.sort();
    var map = {};
    groups.forEach(function (g, i) { map[g] = i < PALETTE.length ? PALETTE[i] : OTHER; });
    return map;
  }

  function elements(graph, color, highlight) {
    var ids = {}, out = [];
    graph.nodes.forEach(function (n) {
      ids[n.id] = true;
      var len = Math.min((n.n || "").length, 60), lines = Math.max(1, Math.ceil(len / 22));
      out.push({ group: "nodes", classes: highlight.indexOf(n.id) >= 0 ? "common" : "",
                 data: { id: n.id, label: n.n || n.id, t: n.t, color: color[n.g] || OTHER, x: n.x ? 1 : 0,
                         nw: Math.max(56, Math.min(len, 22) * 6.6 + 18), nh: lines * 15 + 16 } });
    });
    graph.edges.forEach(function (e) {
      if (!ids[e.s] || !ids[e.o]) return;
      out.push({ group: "edges", data: { id: e.s + "|" + e.r + "|" + e.o, source: e.s, target: e.o, l: e.l,
                                          w: e.p != null ? 1 + 4 * e.p / 100 : 1.5,
                                          label: e.p != null ? share(e.p) : "" } });
    });
    return out;
  }

  function style(fg, line, accent) {
    return [
      { selector: "node", style: { "label": "data(label)", "color": fg, "font-size": 11, "text-wrap": "wrap",
          "text-max-width": "150px", "text-valign": "center", "text-halign": "center", "shape": "round-rectangle",
          "width": "data(nw)", "height": "data(nh)", "background-color": "data(color)", "background-opacity": 0.16,
          "border-width": 2, "border-color": "data(color)" } },
      { selector: "node[t = 'brand']", style: { "font-weight": "bold", "border-width": 3 } },
      { selector: "node[t = 'tm']", style: { "shape": "tag" } },
      { selector: "node[t = 'end']", style: { "shape": "ellipse", "border-style": "dashed", "background-opacity": 0,
          "font-size": 10 } },
      { selector: "node[x = 1]", style: { "opacity": 0.55 } },
      { selector: "node.common", style: { "border-width": 5, "border-color": accent } },
      { selector: "node:selected", style: { "border-color": accent, "border-width": 4 } },
      // ребро «субъект → объект» (бренд → производитель, юрлицо → владелец); стрелка — от владельца к объекту
      { selector: "edge", style: { "width": "data(w)", "line-color": line, "curve-style": "bezier",
          "source-arrow-shape": "triangle", "source-arrow-color": line, "arrow-scale": 0.8, "label": "data(label)",
          "font-size": 10, "color": fg } },
      { selector: "edge[l = 'unconfirmed']", style: { "line-style": "dashed" } }
    ];
  }

  /* mount(box, graph, {label, highlight, rankDir}) — граф в контейнере; возвращает {destroy}.
     rankDir — раскладка без автовыбора (карточка бренда: всегда «BT»). */
  function mount(box, graph, opts) {
    opts = opts || {};
    box.textContent = "";
    var bar = el("div", "graph-bar"), canvas = el("div", "graph-canvas"), legend = el("div", "graph-legend");
    var panel = el("div", "graph-panel"), destroyed = false, groupNames = Object.create(null);
    panel.hidden = true;
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", opts.label || "Граф связей");
    box.append(bar, canvas, legend, panel);
    var highlight = opts.highlight || [], added = {}, hidden = new Set(), current = graph;
    function themed() {
      return style(cssVar(box, "--fg", "#1b1f24"), cssVar(box, "--muted", "#5b6470"), cssVar(box, "--accent", "#0b5cad"));
    }
    var cy = window.cytoscape({ container: canvas, elements: [], minZoom: 0.00001, maxZoom: 1.8, style: themed() });
    // смена темы (ui.js): только новая таблица стилей — масштаб, раскладка и раскрытые узлы остаются
    function retheme() { cy.style(themed()); }
    document.addEventListener("kv-theme", retheme);
    bar.appendChild(button("Вписать", function () { panel.hidden = true; picker.value = ""; fit(); }));
    var observer = window.ResizeObserver && new window.ResizeObserver(fit);
    if (observer) observer.observe(canvas);
    var picker = el("select"), label = el("label", "", "Узел графа ");
    label.appendChild(picker);
    bar.appendChild(label);
    picker.addEventListener("change", function () {
      if (picker.value) show(picker.value);
      else panel.hidden = true;
    });
    cy.on("tap", "node", function (ev) { show(ev.target.id()); });
    cy.on("tap", function (ev) { if (ev.target === cy) { panel.hidden = true; picker.value = ""; } });
    render();

    function render() {
      var color = colors(current);
      current.nodes.forEach(function (n) {
        if (n.g && n.gn) groupNames[n.g] = n.gn;
        if (n.t === "org") groupNames[n.id] = n.n;
      });
      picker.textContent = "";
      var hint = el("option", "", "Выберите узел");
      hint.value = "";
      picker.appendChild(hint);
      current.nodes.slice().sort(function (a, b) { return a.n.localeCompare(b.n, "ru"); }).forEach(function (n) {
        var option = el("option", "", n.n + " · " + KINDS[n.t]);
        option.value = n.id;
        picker.appendChild(option);
      });
      // легенда — до раскладки: она меняет высоту холста, а «вписать» считается по его размеру
      legend.textContent = "";
      Object.keys(color).forEach(function (g) {
        var item = el("span", "lg"), sw = el("span", "sw");
        sw.style.borderColor = color[g];
        item.append(sw, document.createTextNode(groupNames[g] || "Группа"));
        legend.appendChild(item);
      });
      legend.append(el("span", "lg", "— подтверждено"), el("span", "lg", "- - не подтверждено"),
                    el("span", "lg", "овал — конец цепочки"));
      cy.resize();
      cy.elements().remove();
      cy.add(elements(current, color, highlight));
      // слева направо — только в заметно широком контейнере; в карточке и на телефоне бренд внизу, группа наверху
      var wide = canvas.clientWidth > canvas.clientHeight * 1.6;
      cy.layout({ name: "dagre", rankDir: opts.rankDir || (wide ? "LR" : "BT"), nodeSep: 18, rankSep: 46, padding: 16,
                  fit: false }).run();
      fit();
    }
    function fit() {
      if (destroyed) return;
      cy.resize();
      var bounds = cy.elements().boundingBox();
      cy.minZoom(Math.max(0.00001, Math.min(0.2, (canvas.clientWidth - 32) / bounds.w,
                                           (canvas.clientHeight - 32) / bounds.h)));
      cy.fit(undefined, 16);
    }
    function nodeOf(id) { return current.nodes.filter(function (n) { return n.id === id; })[0]; }
    function show(id) {
      var n = nodeOf(id);
      if (!n) return;
      picker.value = id;
      panel.textContent = "";
      var title = el("p", ""), name = el(n.u ? "a" : "strong", "", n.n), actions = el("p", "");
      if (n.u) name.href = n.u;
      title.appendChild(name);
      actions.appendChild(button("Приблизить", function () {
        panel.hidden = true;
        cy.fit(cy.getElementById(id), 36);
      }));
      if (n.t === "org" || n.t === "brand") {
        var open = button("Раскрыть", function () { expand(id, open); });
        actions.appendChild(open);
      }
      if (added[id]) actions.appendChild(button("Свернуть", function () { collapse(id); }));
      actions.appendChild(button("Скрыть", function () { hide(id); }));
      panel.append(title, el("p", "muted", KINDS[n.t] + (n.c ? ", " + n.c : "")), actions);
      panel.hidden = false;
    }
    function expand(id, trigger) {
      var error = panel.querySelector(".error");
      if (error) error.remove();
      // состояния кнопки — по стандарту элементов управления (site.css): занята, пока грузятся соседи; сбой — ошибка
      trigger.disabled = true;
      trigger.setAttribute("aria-busy", "true");
      trigger.classList.remove("is-error");
      exploreIndex().then(function (ix) {
        if (destroyed || panel.hidden || !panel.contains(trigger) || !nodeOf(id)) return;
        Object.keys(ix.orgs || {}).forEach(function (ref) { groupNames[ref] = ix.orgs[ref].n; });
        var selected = picker.value, focused = document.activeElement === trigger || panel.contains(document.activeElement);
        added[id] = window.ExploreCore.neighbors(ix, id);
        added[id].nodes.forEach(function (n) { hidden.delete(n.id); });
        rebuild();
        render();
        if (selected) show(selected);
        if (focused) picker.focus();
      }).catch(function () {
        if (destroyed || panel.hidden || !panel.contains(trigger)) return;
        trigger.disabled = false;
        trigger.removeAttribute("aria-busy");
        trigger.classList.add("is-error");
        panel.appendChild(el("p", "error", "Не удалось загрузить соседей."));
      });
    }
    function rebuild() {
      var core = window.ExploreCore, visited = new Set(), queue = graph.nodes.slice();
      current = graph;
      while (queue.length) {
        var id = queue.pop().id;
        if (hidden.has(id) || visited.has(id)) continue;
        visited.add(id);
        if (!added[id]) continue;
        current = core.merge(current, added[id]);
        queue.push.apply(queue, added[id].nodes);
      }
      current = { nodes: current.nodes.filter(function (n) { return visited.has(n.id); }),
                  edges: current.edges.filter(function (e) { return visited.has(e.s) && visited.has(e.o); }) };
    }
    function resetPanel() {
      rebuild();
      panel.hidden = true;
      render();
      picker.focus();
    }
    function collapse(id) {
      delete added[id];
      resetPanel();
    }
    function hide(id) { hidden.add(id); delete added[id]; resetPanel(); }
    return { destroy: function () {
      destroyed = true;
      if (observer) observer.disconnect();
      document.removeEventListener("kv-theme", retheme);
      cy.destroy();
    } };
  }

  return { load: load, json: json, mount: mount };
})();
