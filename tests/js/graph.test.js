// graph.js на минимальном DOM (tests/js/fake-dom.js) с подменённым Cytoscape: смена темы перекрашивает открытые графы.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { browser, flush, response } = require("./fake-dom.js");

const THEMES = {
  light: { "--fg": "#15171b", "--muted": "#5f6570", "--accent": "#1c5cab" },
  dark: { "--fg": "#eceef1", "--muted": "#959ca7", "--accent": "#7fb4fb" }
};
const GRAPH = { nodes: [{ id: "brand:d", t: "brand", n: "Добрый" }, { id: "org:m", t: "org", n: "Мултон", g: "org:m" }],
                edges: [{ s: "brand:d", r: "manufacturer", o: "org:m", l: "registry" }] };

/* Cytoscape без холста: запоминает таблицы стилей, раскладки и удаления элементов. */
function fakeCytoscape(made) {
  return function (opts) {
    const cy = {
      styles: [opts.style], layouts: 0, removed: 0, destroyed: false, handlers: {},
      on(type, a, b) { cy.handlers[type + (b ? ":" + a : "")] = b || a; },
      resize() {}, fit() {}, minZoom() {}, add(els) { cy.els = els; },
      elements() { return { boundingBox() { return { w: 600, h: 400 }; }, remove() { cy.removed++; } }; },
      layout() { return { run() { cy.layouts++; } }; },
      style(sheet) { cy.styles.push(sheet); return cy; },
      destroy() { cy.destroyed = true; }
    };
    made.push(cy);
    return cy;
  };
}

function page() {
  const w = browser({ storage: {} });
  const doc = w.document, root = doc.documentElement;
  w.getComputedStyle = () => ({
    getPropertyValue: (name) => THEMES[root.getAttribute("data-theme") === "dark" ? "dark" : "light"][name] || ""
  });
  const made = [];
  w.cytoscape = fakeCytoscape(made);
  const button = doc.body.appendChild(doc.createElement("button"));
  button.className = "theme";
  w.run("ui.js");
  w.run("graph.js");
  const mount = () => w.KvGraph.mount(doc.body.appendChild(doc.createElement("div")), GRAPH, {});
  return { w, button, made, mount };
}

// цвета последней таблицы стилей: подпись узла, ребро, выделение
function colors(cy) {
  const sheet = cy.styles[cy.styles.length - 1], by = (sel) => sheet.filter((r) => r.selector === sel)[0].style;
  return { fg: by("node").color, line: by("edge")["line-color"], accent: by("node:selected")["border-color"] };
}

test("graph: смена темы перекрашивает каждый открытый граф в обе стороны, раскладка и масштаб не трогаются", () => {
  const { button, made, mount } = page();
  mount();
  mount();
  assert.deepEqual(made.map(colors), [0, 1].map(() => ({ fg: "#15171b", line: "#5f6570", accent: "#1c5cab" })));
  const layouts = made.map((cy) => cy.layouts), removed = made.map((cy) => cy.removed);

  button.click();  // светлая → тёмная
  assert.deepEqual(made.map(colors), [0, 1].map(() => ({ fg: "#eceef1", line: "#959ca7", accent: "#7fb4fb" })));
  button.click();  // тёмная → светлая
  assert.deepEqual(made.map(colors), [0, 1].map(() => ({ fg: "#15171b", line: "#5f6570", accent: "#1c5cab" })));

  assert.deepEqual(made.map((cy) => cy.layouts), layouts, "перекраска не запускает раскладку заново");
  assert.deepEqual(made.map((cy) => cy.removed), removed, "раскрытые и скрытые узлы остаются как были");
});

test("graph: граф, открытый в тёмной теме, после перехода в светлую получает тёмные подписи", () => {
  const { button, made, mount } = page();
  button.click();
  mount();
  assert.equal(colors(made[0]).fg, "#eceef1");
  button.click();
  assert.equal(colors(made[0]).fg, "#15171b");
});

test("graph: «Раскрыть» — занята, пока грузятся соседи; после сбоя снова доступна и помечена ошибкой", async () => {
  const { w, made } = page();
  let fail;
  w.fetch = () => new Promise((_, reject) => { fail = reject; });
  const box = w.document.body.appendChild(w.document.createElement("div"));
  w.KvGraph.mount(box, GRAPH, {});
  made[0].handlers["tap:node"]({ target: { id: () => "brand:d" } });
  const more = box.querySelector("div.graph-panel").querySelectorAll("button.btn")
    .filter((b) => b.textContent === "Раскрыть")[0];
  more.click();
  assert.deepEqual([more.disabled, more.getAttribute("aria-busy")], [true, "true"]);
  fail(new Error("сеть"));
  await flush();
  assert.deepEqual([more.disabled, more.getAttribute("aria-busy"), more.classList.contains("is-error")], [false, null, true]);
  assert.match(box.querySelector("div.graph-panel").textContent, /Не удалось загрузить соседей/);
  for (let attempt = 0; attempt < 2; attempt++) {
    more.click();
    assert.equal(box.querySelectorAll("p.error").length, 0, "новая попытка снимает прежнюю ошибку");
    fail(new Error("сеть"));
    await flush();
    assert.equal(box.querySelectorAll("p.error").length, 1, "повторные сбои не копят сообщения");
  }
  w.ExploreCore = require("../../src/brands/site/static/explore-core.js");
  w.fetch = () => response({ built: "2026-10-01", brands: [], orgs: {}, edges: [], categories: [], ends: {}, retailers: {} });
  more.click();
  await flush();
  assert.equal(box.querySelectorAll("p.error").length, 0);
  assert.equal(box.querySelector("button.is-error"), null);
});

test("graph: повторное «Раскрыть» не забывает добавленных соседей — «Свернуть» их убирает", async () => {
  const { w, made } = page();
  w.ExploreCore = require("../../src/brands/site/static/explore-core.js");
  w.fetch = () => response({
    built: "2026-10-01", categories: [], ends: {}, retailers: {},
    brands: [{ id: "d", n: "Добрый", u: "/brand/d/", tops: ["org:ag"], cat: [], makers: ["org:m"], pl: [], ret: [] }],
    orgs: { "org:m": { n: "Мултон", s: "m", c: "RU", g: "org:ag" }, "org:ag": { n: "Coca-Cola HBC AG", s: "ag", c: "CH" } },
    edges: [["brand:d", "manufacturer", "org:m", null, "registry"], ["org:m", "owner", "org:ag", null, "registry"]]
  });
  const box = w.document.body.appendChild(w.document.createElement("div"));
  w.KvGraph.mount(box, GRAPH, {});
  const cy = made[0], nodes = () => Array.from(cy.els.filter((e) => e.group === "nodes"), (e) => e.data.id).sort();
  const press = (label) => box.querySelector("div.graph-panel").querySelectorAll("button.btn")
    .filter((b) => b.textContent === label)[0].click();
  cy.handlers["tap:node"]({ target: { id: () => "org:m" } });
  press("Раскрыть");
  await flush();
  assert.deepEqual(nodes(), ["brand:d", "org:ag", "org:m"]);
  press("Раскрыть");  // новых соседей нет — прежде список добавленных узла затирался пустым
  await flush();
  press("Свернуть");
  assert.deepEqual(nodes(), ["brand:d", "org:m"]);
});

test("graph: destroy снимает подписку на смену темы", () => {
  const { button, made, mount } = page();
  const first = mount();
  mount();
  first.destroy();
  const before = made[0].styles.length;
  button.click();
  assert.equal(made[0].styles.length, before, "закрытый граф не перекрашивается");
  assert.equal(colors(made[1]).fg, "#eceef1");
});


test("graph: отложенный ответ не меняет чужую или закрытую панель", async () => {
  for (const close of [false, true]) {
    const { w, made } = page();
    let fail;
    w.fetch = () => new Promise((_, reject) => { fail = reject; });
    const box = w.document.body.appendChild(w.document.createElement("div"));
    const graph = w.KvGraph.mount(box, GRAPH, {});
    const tap = (id) => made[0].handlers["tap:node"]({ target: { id: () => id } });
    tap("brand:d");
    const panel = box.querySelector("div.graph-panel");
    panel.querySelectorAll("button.btn").find((b) => b.textContent === "Раскрыть").click();
    if (close) graph.destroy(); else tap("org:m");
    fail(new Error("сеть"));
    await flush();
    assert.equal(panel.querySelectorAll("p.error").length, 0);
    if (!close) {
      box.querySelectorAll("button.btn").find((b) => b.textContent === "Вписать").click();
      assert.equal(box.querySelector("select").value, "");
    }
  }
});
