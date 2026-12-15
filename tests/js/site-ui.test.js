// Поведение скриптов сайта на минимальном DOM (tests/js/fake-dom.js): гонки запросов, ловушка фокуса, повтор загрузки.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const core = require("../../src/brands/site/static/explore-core.js");
const { browser, deferred, flush, response } = require("./fake-dom.js");

function add(doc, parent, tag, attrs) {
  const e = doc.createElement(tag);
  Object.keys(attrs || {}).forEach((k) => e.setAttribute(k, attrs[k]));
  return parent.appendChild(e);
}
const brandGraph = (slug, name) => ({ brand: slug, nodes: [{ id: "brand:" + slug, t: "brand", n: name }], edges: [],
                                      chains: [] });

/* --- explore.js --- */

const DATA = {
  built: "2026-10-08",
  categories: [{ id: "juice", name: "Соки", parent: null }],
  retailers: { magnit: "Магнит" },
  ends: {},
  countries: { RU: "Россия" },
  orgs: { "org:m": { n: "Мултон", c: "RU", u: "/company/m/", s: "m", g: "org:m", x: false, i: "7701215046" },
          "org:h": { n: "Холдер", c: "RU", u: "/company/h/", s: "h", g: "org:h", x: false, i: "7701215047" } },
  brands: [
    { id: "dobryy", n: "Добрый", u: "/brand/dobryy/", cat: ["juice"], ret: ["magnit"], pl: [], tops: ["org:m"], basis: ["manufacturer"],
      makers: ["org:m"], lvl: "registry", asof: "2026-10-01", stale: false, chg: null },
    { id: "rich", n: "Rich", u: "/brand/rich/", cat: ["juice"], ret: ["magnit"], pl: [], tops: ["org:h"], basis: ["trademark"],
      makers: ["org:m"], lvl: "registry", asof: "2026-10-01", stale: false, chg: null }
  ],
  edges: [["brand:dobryy", "manufacturer", "org:m", null, "registry"],
          ["brand:rich", "manufacturer", "org:m", null, "registry"], ["brand:rich", "uses_trademark", "tm:1", null, "registry"],
          ["tm:1", "holder", "org:h", null, "registry"]]
};

function explorePage(data) {
  const w = browser({ pathname: "/explore/", fetch: () => response(data) });
  w.ExploreCore = core;
  const doc = w.document;
  add(doc, doc.body, "p", { id: "explore-hint" });
  const app = add(doc, doc.body, "div", { id: "explore-app", "data-src": "/explore/data.json" });
  app.hidden = true;
  const table = add(doc, doc.body, "div", { id: "explore-static" });
  w.run("explore.js");
  return { w, doc, app, table };
}

test("explore: поиск владельца сохраняет курсор и выделение при вводе в середине", async () => {
  const data = Object.assign({}, DATA, { orgs: Object.assign({}, DATA.orgs), brands: DATA.brands.slice() });
  for (let i = 0; i < 11; i++) {
    const ref = "org:owner" + i;
    data.orgs[ref] = Object.assign({}, DATA.orgs["org:m"], { s: "owner" + i, g: ref });
    data.brands.push(Object.assign({}, DATA.brands[0], { id: "brand" + i, tops: [ref] }));
  }
  const { doc, app } = explorePage(data);
  await flush();
  app.querySelectorAll("button").find((e) => /^Все \d+$/.test(e.textContent)).click();
  const input = app.querySelector("input.facet-q");
  input.value = "Мултон";
  input.setSelectionRange(1, 4, "backward");
  input.focus();
  input.dispatch("input");
  const current = app.querySelector("input.facet-q");
  assert.equal(doc.activeElement, current);
  assert.equal(current.value, "Мултон");
  assert.deepEqual([current.selectionStart, current.selectionEnd, current.selectionDirection], [1, 4, "backward"]);
});

test("explore: бейдж «по производителю» в списке; серверная таблица скрыта только после отрисовки", async () => {
  const { app, table } = explorePage(DATA);
  await flush();
  assert.equal(table.hidden, true);
  assert.equal(app.hidden, false);
  const tags = Object.fromEntries(app.querySelectorAll("li").map((li) => [
    li.querySelector("a").textContent, li.querySelectorAll("span.tag").map((t) => t.textContent)]));
  assert.deepEqual(tags, { "Добрый": ["По производителю с этикетки"], "Rich": ["По товарному знаку"] });  // Rich — через знак и правообладателя

  const broken = explorePage(Object.assign({}, DATA, { brands: [Object.assign({}, DATA.brands[0], { cat: null })] }));
  await flush();
  assert.equal(broken.table.hidden, false, "отрисовка упала — серверная таблица должна остаться");
  assert.equal(broken.app.hidden, true);
});

test("explore: верхний владелец, которого нет среди юрлиц, не роняет фасеты", async () => {
  const gone = Object.assign({}, DATA.brands[0], { tops: ["org:gone"] });
  const { app, table } = explorePage(Object.assign({}, DATA, { brands: [gone, DATA.brands[1]] }));
  await flush();
  assert.equal(table.hidden, true, "отрисовка упала — серверная таблица осталась");
  const owners = app.querySelectorAll("fieldset").filter((f) => f.querySelector("legend").textContent === "Верхний владелец")[0];
  assert.deepEqual(owners.querySelectorAll("label").map((l) => l.querySelectorAll("span")[0].textContent).sort(),
                   ["org:gone", "Холдер"]);
});

test("explore и compare: выбор в адресе (#…) не стирает параметры запроса", async () => {
  const { w } = explorePage(DATA), urls = [];
  w.location.search = "?utm=x";
  const replace = w.history.replaceState;
  w.history.replaceState = (s, t, url) => { urls.push(url); replace(s, t, url); };
  await flush();
  w.document.querySelectorAll("button.tab")[1].click();
  assert.deepEqual(urls, ["/explore/?utm=x#view=table"]);

  const page = comparePage("");
  page.w.location.search = "?utm=y";
  const seen = [], orig = page.w.history.replaceState;
  page.w.history.replaceState = (s, t, url) => { seen.push(url); orig(s, t, url); };
  page.w.run("compare.js");
  page.w.location.hash = "#a=x";
  page.w.dispatch("hashchange");
  assert.deepEqual(seen, ["/compare/?utm=y#a=x"]);
});

test("explore: «Список · Таблица · Граф» — вкладки: tablist, панель вида, клик, стрелки и Home с фокусом", async () => {
  const { w, doc, app } = explorePage(DATA);
  await flush();
  const tabs = () => app.querySelectorAll("button.tab");
  const bar = tabs()[0].parentNode, view = doc.getElementById(tabs()[0].getAttribute("aria-controls"));
  assert.equal(bar.getAttribute("role"), "tablist");
  assert.deepEqual(tabs().map((t) => [t.textContent, t.getAttribute("role"), t.getAttribute("aria-selected"),
                                      t.getAttribute("tabindex")]),
                   [["Список", "tab", "true", "0"], ["Таблица", "tab", "false", "-1"], ["Граф", "tab", "false", "-1"]]);
  assert.equal(view.getAttribute("role"), "tabpanel");
  assert.equal(view.getAttribute("aria-labelledby"), tabs()[0].id);
  assert.ok(view.querySelector("ul.explore-list"));

  tabs()[1].click();
  assert.equal(w.location.hash, "#view=table");
  assert.ok(view.querySelector("table.explore-table"));
  assert.equal(view.getAttribute("aria-labelledby"), tabs()[1].id);

  assert.ok(tabs()[1].dispatch("keydown", { key: "Home" }).defaultPrevented);
  assert.equal(w.location.hash, "");
  assert.equal(doc.activeElement, tabs()[0], "фокус — на новой выбранной вкладке после перерисовки");
  tabs()[0].dispatch("keydown", { key: "ArrowRight" });
  assert.equal(w.location.hash, "#view=table");
  assert.equal(doc.activeElement, tabs()[1]);
  assert.equal(tabs()[1].dispatch("keydown", { key: "Enter" }).defaultPrevented, false);
});

test("explore: шторка фильтров держит фокус (Tab, Shift+Tab), фокус переживает перерисовку, Esc возвращает", async () => {
  const { doc, app } = explorePage(DATA);
  await flush();
  const opener = app.querySelector("button.facets-open");
  opener.click();
  const facets = doc.getElementById("kv-facets");
  assert.ok(facets.classList.contains("open"));
  let f = facets.querySelectorAll("button, input");
  assert.equal(doc.activeElement, f[0]);

  f[f.length - 1].focus();
  assert.ok(doc.dispatch("keydown", { key: "Tab" }).defaultPrevented);
  assert.equal(doc.activeElement, f[0]);
  assert.ok(doc.dispatch("keydown", { key: "Tab", shiftKey: true }).defaultPrevented);
  assert.equal(doc.activeElement, f[f.length - 1]);
  doc.body.focus();  // фокус ушёл под шторку — Tab возвращает его внутрь
  doc.dispatch("keydown", { key: "Tab" });
  assert.ok(facets.contains(doc.activeElement));

  const box = facets.querySelectorAll("input")[0];
  box.focus();
  box.checked = true;
  box.dispatch("change");  // шторка перерисовывается целиком
  assert.ok(doc.activeElement !== box && doc.activeElement.isConnected && facets.contains(doc.activeElement));
  assert.equal(doc.activeElement.checked, true);

  doc.dispatch("keydown", { key: "Escape" });
  assert.equal(facets.classList.contains("open"), false);
  assert.equal(doc.activeElement, opener);
});

/* --- compare.js --- */

function comparePage(hash) {
  const graphs = {};
  const w = browser({ pathname: "/compare/", hash: hash,
                      fetch: () => response([{ t: "b", n: "Игрек", u: "/brand/y/", s: "" }]) });
  w.ExploreCore = core;
  w.MiniSearch = class { addAll(docs) { this.docs = docs; } search() { return this.docs; } };
  w.KvGraph = {
    json: (url) => { graphs[url] = graphs[url] || deferred(); return graphs[url].promise; },
    load: () => Promise.resolve(),
    mount: () => ({ destroy() {} })
  };
  const app = add(w.document, w.document.body, "div", { id: "compare-app" });
  return { w, app, graphs };
}

test("compare: битый %-код в адресе не роняет страницу", () => {
  const { w, graphs } = comparePage("#a=%E0%A4%A&b=z");
  assert.doesNotThrow(() => w.run("compare.js"));
  assert.deepEqual(Object.keys(graphs), ["/brand/z/graph.json"]);
});

test("compare: поздний ответ graph.json не перезаписывает более новый выбор", async () => {
  const { w, app, graphs } = comparePage("#a=x&b=z");
  w.run("compare.js");
  const input = w.document.getElementById("pick-a");
  input.value = "Иг";
  input.dispatch("input");
  await flush();
  input.parentNode.querySelector("ul").children[0].dispatch("mousedown");  // выбран «Игрек» вместо «Икса»
  graphs["/brand/z/graph.json"].resolve(brandGraph("z", "Зет"));
  graphs["/brand/y/graph.json"].resolve(brandGraph("y", "Игрек"));
  await flush();
  graphs["/brand/x/graph.json"].resolve(brandGraph("x", "Икс"));  // ответ на старый выбор пришёл последним
  await flush();
  assert.equal(input.value, "Игрек");
  assert.match(app.querySelector("p.answer").textContent, /^«Игрек» и «Зет»/);
  assert.equal(w.location.hash, "#a=y&b=z");
});

test("compare: после сбоя загрузки индекса следующий ввод грузит его снова", async () => {
  let calls = 0;
  const w = browser({ pathname: "/compare/", hash: "",
                      fetch: () => (++calls === 1 ? response({}, false) :
                                    response([{ t: "b", n: "Игрек", u: "/brand/y/", s: "" }])) });
  w.ExploreCore = core;
  w.MiniSearch = class { addAll(docs) { this.docs = docs; } search() { return this.docs; } };
  w.KvGraph = { json: () => deferred().promise, load: () => Promise.resolve(), mount: () => ({ destroy() {} }) };
  add(w.document, w.document.body, "div", { id: "compare-app" });
  w.run("compare.js");
  const input = w.document.getElementById("pick-a");
  input.value = "Иг";
  input.dispatch("input");
  await flush();
  assert.equal(calls, 1);
  input.dispatch("input");
  await flush();
  assert.equal(calls, 2);
  assert.equal(input.parentNode.querySelector("ul").children.length, 1);
});

/* --- card.js --- */

function cardPage(json) {
  const mounted = [];
  const w = browser({ pathname: "/brand/d/" });
  w.KvGraph = { load: () => Promise.resolve(), json: json, mount: (box) => { mounted.push(box); return { destroy() {} }; } };
  const doc = w.document;
  const card = add(doc, doc.body, "article", { "data-graph": "/brand/d/graph.json", "data-slug": "d" });
  card.className = "card";
  const chain = add(doc, card, "ol");
  chain.className = "chain";
  const actions = add(doc, card, "p");
  actions.className = "chain-actions";
  actions.hidden = true;
  w.run("card.js");
  return { w, doc, card, chain, opener: actions.querySelector("button"), mounted };
}

test("card: «открыть — закрыть — открыть» монтирует граф один раз и в открытую панель", async () => {
  const answers = [deferred(), deferred()];
  let n = 0;
  const { opener, mounted } = cardPage(() => answers[n++].promise);
  opener.click();
  opener.click();
  opener.click();
  answers[0].resolve(brandGraph("d", "Д"));
  await flush();
  assert.equal(mounted.length, 0, "ответ для закрытой панели не монтируется");
  answers[1].resolve(brandGraph("d", "Д"));
  await flush();
  assert.equal(mounted.length, 1);
  assert.ok(mounted[0].isConnected);
});

test("card: «Граф недоступен» ведёт к цепочке владения и закрывает панель", async () => {
  const { doc, card, chain, opener } = cardPage(() => Promise.reject(new Error("HTTP 404")));
  opener.click();
  await flush();
  const panel = card.querySelector("div.graph-inline");
  assert.match(panel.textContent, /Граф недоступен/);
  const a = panel.querySelector("a[href]");
  assert.equal(a.href, "#" + chain.id);
  a.click();
  assert.equal(card.querySelector("div.graph-inline"), null);
  assert.equal(doc.activeElement, chain);
});

test("card и graph: догружаемые скрипты берутся с версией статики из <html data-assets>", async () => {
  const w = browser({ pathname: "/brand/d/" });
  const doc = w.document;
  doc.documentElement.setAttribute("data-assets", "abc123");
  const card = add(doc, doc.body, "article", { "data-graph": "/brand/d/graph.json", "data-slug": "d" });
  card.className = "card";
  add(doc, card, "ol").className = "chain";
  const actions = add(doc, card, "p");
  actions.className = "chain-actions";
  w.run("card.js");
  actions.querySelector("button").click();
  assert.deepEqual(doc.head.querySelectorAll("script").map((s) => s.src), ["/static/graph.js?v=abc123"]);
  w.run("graph.js");
  w.cytoscape = function () {};
  w.cytoscapeDagre = {};
  w.KvGraph.load().catch(() => {});
  await flush();
  assert.equal(doc.head.querySelectorAll("script")[1].src, "/static/explore-core.js?v=abc123");
});

/* --- search.js --- */

test("search: после сбоя загрузки индекса следующий ввод грузит его снова", async () => {
  let calls = 0;
  const w = browser({ fetch: () => (++calls === 1 ? Promise.reject(new Error("сеть")) :
                                    response([{ id: 1, t: "b", n: "Добрый", u: "/brand/dobryy/" }])) });
  w.MiniSearch = class {
    addAll(docs) { this.docs = docs; }
    search() { return this.docs.map((d) => Object.assign({ score: 1 }, d)); }
  };
  const doc = w.document;
  const form = add(doc, doc.body, "form");
  const input = add(doc, form, "input", { id: "q" });
  input.form = form;
  const list = add(doc, form, "ul", { id: "q-results" });
  w.run("search.js");
  input.value = "до";
  input.dispatch("focus");
  input.dispatch("input");
  await flush();
  assert.equal(calls, 1);
  assert.equal(list.children.length, 0);
  input.dispatch("input");
  await flush();
  assert.equal(calls, 2);
  assert.equal(list.children.length, 1);
});
