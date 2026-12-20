// Фильтры режима изучения при переходе по адресному фрагменту без перезагрузки страницы.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const core = require("../../src/brands/site/static/explore-core.js");
const { browser, flush, response } = require("./fake-dom.js");

const DATA = {
  built: "2026-10-15",
  categories: [{ id: "dairy", name: "Молочные продукты", parent: null }, { id: "sweets", name: "Сладости", parent: null }],
  brands: [
    { id: "milk", n: "Молоко", u: "/brand/milk/", cat: ["dairy"], tops: [], makers: [], ret: [], pl: [], lvl: "none" },
    { id: "candy", n: "Конфеты", u: "/brand/candy/", cat: ["sweets"], tops: [], makers: [], ret: [], pl: [], lvl: "none" }
  ],
  orgs: {}, groups: [], retailers: {}, countries: {}, edges: []
};

async function page(phone, data = DATA, exploreCore = core) {
  const w = browser({ pathname: "/explore/", hash: "#cat=dairy", phone, fetch: () => response(data) });
  w.ExploreCore = exploreCore;
  for (const id of ["explore-app", "explore-static", "explore-hint"]) {
    const node = w.document.createElement("div");
    node.id = id;
    w.document.body.appendChild(node);
  }
  w.run("explore.js");
  await flush();
  return w;
}

test("поиск владельца обновляет только список владельцев и сохраняет фокус", async () => {
  const orgs = Object.fromEntries(Array.from({ length: 11 }, (_, i) =>
    ["org:owner-" + i, { s: "owner-" + i, n: "Владелец №" + i }]));
  const data = { ...DATA, orgs, brands: [{ ...DATA.brands[0], tops: Object.keys(orgs) }, DATA.brands[1]] };
  let countCalls = 0;
  const w = await page(false, data, { ...core, counts(ix, state) {
    countCalls++;
    return core.counts(ix, state);
  } });
  const doc = w.document;
  const facets = doc.getElementById("kv-facets");
  facets.querySelectorAll("button").find((b) => b.textContent === "Все 11").click();
  const q = facets.querySelector("input.facet-q");
  q.focus();
  const before = countCalls;
  q.value = "№10";
  q.dispatch("input");

  assert.equal(countCalls, before);
  assert.equal(facets.querySelector("input.facet-q"), q);
  assert.equal(doc.activeElement, q);
  assert.deepEqual(facets.querySelectorAll("input").map((e) => e.kvKey).filter((k) => k.startsWith("owner=")),
                   ["owner=owner-10"]);
});

test("смена раздела и возврат по hashchange обновляют фильтры и список", async () => {
  const w = await page();
  const view = () => w.document.getElementById("kv-view").textContent;
  assert.match(view(), /Молоко/);
  assert.doesNotMatch(view(), /Конфеты/);
  w.location.hash = "#cat=sweets";
  w.dispatch("hashchange");
  assert.match(view(), /Конфеты/);
  assert.doesNotMatch(view(), /Молоко/);
  w.location.hash = "#cat=dairy";
  w.dispatch("hashchange");
  assert.match(view(), /Молоко/);
});

test("переход по адресу отменяет черновик мобильных фильтров", async () => {
  const w = await page(true), doc = w.document;
  doc.querySelector("button.facets-open").click();
  const facets = doc.getElementById("kv-facets");
  assert(facets.classList.contains("open"));
  const sweet = facets.querySelectorAll("input").find((e) => e.kvKey === "cat=sweets");
  sweet.checked = true;
  sweet.dispatch("change");
  w.location.hash = "#cat=sweets";
  w.dispatch("hashchange");
  assert(!facets.classList.contains("open"));
  assert(!doc.body.classList.contains("graph-open"));
  assert.match(doc.getElementById("kv-view").textContent, /Конфеты/);
  assert.doesNotMatch(doc.getElementById("kv-view").textContent, /Молоко/);
});


test("старая ссылка пропускает неизвестный код страны и сохраняет действующие фильтры", async () => {
  const w = await page(false, { ...DATA, countries: { RU: "Россия" } });
  w.location.hash = "#cat=dairy&country=ZZ";
  w.dispatch("hashchange");
  assert.match(w.document.getElementById("explore-app").textContent, /Пропущены.*ZZ/);
  assert.match(w.document.getElementById("kv-view").textContent, /Молоко/);
});

test("предупреждение о пропущенном владельце, отмена сравнения при одном результате", async () => {
  const w = await page(true);
  const app = w.document.getElementById("explore-app");
  w.location.hash = "";
  w.dispatch("hashchange");
  app.querySelectorAll("button").find((b) => b.textContent.startsWith("Выбрать две")).click();
  w.location.hash = "#cat=dairy&owner=old-slug";
  w.dispatch("hashchange");
  assert.match(app.textContent, /Пропущены.*old-slug.*Молочные продукты/);
  app.querySelectorAll("button").find((b) => b.textContent === "Отменить сравнение").click();
  assert.equal(w.document.getElementById("kv-view").querySelectorAll("input").length, 0);
  assert.match(w.document.getElementById("kv-view").textContent, /Молоко/);
  assert.doesNotMatch(w.document.getElementById("kv-view").textContent, /Конфеты/);
});
