// Чистые функции режима изучения (src/brands/site/static/explore-core.js). Запуск: node --test tests/js/
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const core = require("../../src/brands/site/static/explore-core.js");

const DATA = {
  built: "2026-10-08",
  categories: [{ id: "drinks", name: "Напитки", parent: null }, { id: "juice", name: "Соки", parent: "drinks" },
               { id: "water", name: "Вода", parent: "drinks" }],
  retailers: { magnit: "Магнит" },
  ends: { public_company: "Публичная компания" },
  countries: { CH: "Швейцария", RU: "Россия" },
  orgs: {
    "org:ag": { n: "Coca-Cola HBC AG", c: "CH", u: "/company/ag/", s: "ag", g: "org:ag", x: false, i: "" },
    "org:m": { n: "Мултон", c: "RU", u: "/company/m/", s: "m", g: "org:ag", x: false, i: "7701215046" },
    "org:t": { n: "Тандер", c: "RU", u: "/company/t/", s: "t", g: "org:t", x: false, i: "2310031475" },
    "org:x": { n: "Икс", c: "RU", u: "/company/x/", s: "x", g: "org:x", x: true, i: "7800000002" }
  },
  brands: [
    { id: "dobryy", n: "Добрый", u: "/brand/dobryy/", cat: ["juice"], ret: ["magnit"], pl: [], tops: ["org:ag"],
      makers: ["org:m"], lvl: "press", asof: "2026-10-01", stale: false, chg: "2026-09-01" },
    { id: "rich", n: "Rich", u: "/brand/rich/", cat: ["juice"], ret: ["magnit"], pl: [], tops: ["org:ag"],
      makers: ["org:m"], lvl: "company_report", asof: "2026-10-08", stale: false, chg: null },
    { id: "moya", n: "Моя цена", u: "/brand/moya/", cat: ["water"], ret: ["magnit"], pl: ["magnit"], tops: ["org:t"],
      makers: ["org:t"], lvl: "company_report", asof: "2026-10-01", stale: true, chg: "2025-01-01" },
    { id: "pustoy", n: "Пустой", u: "/brand/pustoy/", cat: ["water"], ret: ["magnit"], pl: [], tops: [],
      makers: [], lvl: "none", asof: null, stale: false, chg: null }
  ],
  edges: [
    ["brand:dobryy", "manufacturer", "org:m", null, "company_report"],
    ["brand:rich", "manufacturer", "org:m", null, "company_report"],
    ["brand:moya", "manufacturer", "org:t", null, "company_report"],
    ["org:m", "owner", "org:ag", 100, "registry"],
    ["org:ag", "chain_end", "end:public_company@org:ag", null, "registry"],
    ["org:x", "owner", "org:ag", null, "unconfirmed"]
  ]
};
const ix = core.index(DATA);
const ids = (brands) => brands.map((b) => b.id);
const state = (patch) => Object.assign(core.emptyState(), patch);

test("адрес: разбор и сборка, неизвестные ключи и значения", () => {
  const s = core.parseState("#view=table&cat=juice,water&owner=ag&chg=1&sort=-asof&bogus=1");
  assert.equal(s.view, "table");
  assert.deepEqual([s.cat, s.owner, s.chg, s.sort], [["juice", "water"], ["ag"], ["1"], "-asof"]);
  assert.equal(core.formatState(s), "#view=table&cat=juice,water&owner=ag&chg=1&sort=-asof");
  const bad = core.parseState("#view=nope&type=x&sort=1;drop");
  assert.deepEqual([bad.view, bad.type, bad.sort], ["list", "brands", "name"]);
  assert.equal(core.formatState(core.emptyState()), "");
  // битый %-код (старая или обрезанная ссылка) — пропускается, а не роняет страницу URIError
  assert.deepEqual(core.parseState("#cat=%E0%A4%A&view=table").cat, []);
  assert.equal(core.parseState("#cat=%E0%A4%A&view=table").view, "table");
  assert.deepEqual(core.parseHash("#a=%zz&b=rich&%=1"), { b: "rich" });
  const clean = core.cleanState(ix, state({ owner: ["ag", "gone"], cat: ["juice", "nope"], lvl: ["x", "none"] }));
  assert.deepEqual([clean.owner, clean.cat, clean.lvl], [["ag"], ["juice"], ["none"]]);
});

test("фасеты: родитель включает подкатегории, «ИЛИ» внутри, «И» между", () => {
  assert.deepEqual(ids(core.select(ix, state({ cat: ["drinks"] }))), ["dobryy", "rich", "moya", "pustoy"]);
  assert.deepEqual(ids(core.select(ix, state({ cat: ["juice"] }))), ["dobryy", "rich"]);
  assert.deepEqual(ids(core.select(ix, state({ kind: ["pl"] }))), ["moya"]);
  assert.deepEqual(ids(core.select(ix, state({ lvl: ["none"] }))), ["pustoy"]);
  assert.deepEqual(ids(core.select(ix, state({ country: ["CH"] }))), ["dobryy", "rich"]);
  assert.deepEqual(ids(core.select(ix, state({ chg: ["1"] }))), ["dobryy"]);  // 2025-01-01 — раньше 12 месяцев
  assert.deepEqual(ids(core.select(ix, state({ cat: ["water"], owner: ["ag", "t"] }))), ["moya"]);
});

test("счётчики: при всех остальных фасетах, сам фасет не учитывается", () => {
  const c = core.counts(ix, state({ cat: ["juice"] }));
  assert.deepEqual(c.cat, { drinks: 4, juice: 2, water: 2 });
  assert.deepEqual(c.owner, { ag: 2 });
  assert.deepEqual(c.kind, { maker: 2 });
});

test("строки: бренды, компании цепочек, группы; сортировка с пустыми в конце", () => {
  const rows = core.brandRows(ix, DATA.brands);
  assert.deepEqual(rows[0], { id: "dobryy", name: "Добрый", url: "/brand/dobryy/", cat: "Соки", maker: "Мултон",
                              owner: "Coca-Cola HBC AG", country: "Швейцария", asof: "2026-10-01", lvl: "press",
                              stale: false, pl: false, basis: "Цепочки нет", freshness: "" });
  assert.deepEqual(core.sortRows(rows, "-asof").map((r) => r.id), ["rich", "dobryy", "moya", "pustoy"]);
  const companies = core.companyRows(ix, DATA.brands);
  assert.deepEqual(companies.map((r) => [r.id, r.count, r.group]),
                   [["org:ag", 2, "Coca-Cola HBC AG"], ["org:m", 2, "Coca-Cola HBC AG"], ["org:t", 1, "Тандер"]]);
  assert.deepEqual(core.groupRows(ix, DATA.brands).map((r) => [r.url, r.count, r.country]),
                   [["/group/ag/", 2, "Швейцария"], ["/group/t/", 1, "Россия"]]);
});

test("CSV: BOM, «;» — Excel с русской локалью делит по нему столбцы, кавычки, защита от формул", () => {
  const text = core.csv([{ key: "name", title: "Бренд" }, { key: "note", title: "Примечание" }],
                        [{ name: 'Сок "Ясно"', note: "=SUM(A1)" }, { name: "Вода; газ", note: null }]);
  assert.equal(text, '﻿Бренд;Примечание\r\n"Сок ""Ясно""";\'=SUM(A1)\r\n"Вода; газ";\r\n');
  // OWASP CSV Injection: табуляция и \r в начале, формула после пробелов
  const cell = (v) => core.csv([{ key: "v", title: "v" }], [{ v }]).split("\r\n")[1];
  assert.equal(cell("\t=1+1"), "'\t=1+1");
  assert.equal(cell("\rcmd"), '"\'\rcmd"');
  assert.equal(cell("  @SUM(A1)"), "'  @SUM(A1)");
  assert.equal(cell(" +7 495"), "' +7 495");
  assert.equal(cell("Coca-Cola = вкус"), "Coca-Cola = вкус");
});

test("«по производителю»: цепочка от производителя, а не от правообладателя знака", () => {
  const mini = core.index({
    built: "2026-10-08", categories: [], retailers: {}, ends: {}, countries: {}, orgs: {},
    brands: [{ id: "a" }, { id: "b" }, { id: "c" }, { id: "d" }, { id: "e" }],
    edges: [["brand:a", "manufacturer", "org:m", null, "registry"],
            ["brand:b", "manufacturer", "org:m", null, "registry"], ["brand:b", "uses_trademark", "tm:1", null, "registry"],
            ["tm:1", "holder", "org:h", null, "registry"],
            ["brand:c", "manufacturer", "org:m", null, "unconfirmed"],
            ["brand:d", "manufacturer", "org:m", null, "registry"], ["brand:d", "uses_trademark", "tm:1", null, "unconfirmed"],
            ["brand:e", "manufacturer", "org:m", null, "registry"], ["brand:e", "uses_trademark", "tm:2", null, "registry"],
            ["tm:2", "holder", "org:h", null, "unconfirmed"]]
  });
  assert.deepEqual(mini.brands.map((b) => core.byMaker(mini, b)), [true, false, false, true, true]);
});

test("граф выборки и соседи узла", () => {
  const g = core.selectionGraph(ix, [DATA.brands[0]]);
  assert.deepEqual(g.nodes.map((n) => n.id), ["brand:dobryy", "end:public_company@org:ag", "org:ag", "org:m"]);
  assert.equal(g.nodes[1].n, "Публичная компания");
  const n = core.neighbors(ix, "org:ag");
  assert.ok(n.nodes.some((x) => x.id === "org:x") && n.edges.some((e) => e.l === "unconfirmed"));
  const both = core.merge(g, n);
  assert.equal(both.nodes.filter((x) => x.id === "org:ag").length, 1);
});

test("общий владелец: верхний, ближайший, нет; неподтверждённое не считается", () => {
  const chain = (...refs) => refs.map((ref) => ({ ref, dashed: false }));
  assert.deepEqual(core.commonOwner([chain("tm:1", "org:m", "org:ag", null)], [chain("org:m", "org:ag")]),
                   { kind: "top", ref: "org:ag" });
  assert.deepEqual(core.commonOwner([chain("org:m", "org:ag")], [chain("org:m", "org:z")]),
                   { kind: "nearest", ref: "org:m" });
  assert.equal(core.commonOwner([chain("org:a")], [chain("org:b")]), null);
  assert.equal(core.commonOwner([[{ ref: "org:a", dashed: true }]], [chain("org:a")]), null);
});

/* graph.json для сравнения: цепочки шагов {ref, kind, name} и их основание в chain_meta. */
function graphOf(...chains) {
  return {
    chains: chains.map((c) => c.steps.map(([kind, ref, name]) => ({ kind, ref, name: name || ref, dashed: false }))),
    chain_meta: chains.map((c) => ({ start: c.start, open: !!c.open }))
  };
}
const viaMark = (...steps) => ({ start: "trademark", steps: [["trademark", "tm:1", "№ 1"]].concat(steps) });
const viaMaker = (...steps) => ({ start: "manufacturer", steps });

test("сравнение: совпадение только через цепочку от этикетки помечено «по производителю»", () => {
  const dobryy = graphOf(viaMark(["holder", "org:m"], ["owner", "org:ag"], ["end", "end:public_company"]));
  const rich = graphOf(viaMaker(["manufacturer", "org:m"], ["owner", "org:ag"], ["end", "end:public_company"]));
  assert.deepEqual(core.compare(dobryy, rich).kind, "top");
  assert.equal(core.compare(dobryy, rich).ref, "org:ag");
  assert.equal(core.compare(dobryy, rich).byMaker, true);
  // обе цепочки от знака — совпадение доказывает общее право на марки
  const fanta = graphOf(viaMark(["holder", "org:ag"], ["end", "end:public_company"]));
  assert.equal(core.compare(dobryy, fanta).byMaker, false);
  assert.equal(core.compare(dobryy, fanta).ref, "org:ag");
  assert.equal(core.compare(dobryy, graphOf(viaMark(["holder", "org:z"]))), null);
});

test("сравнение: доказанное совпадение важнее совпадения по производителю", () => {
  // у A две цепочки: от знака к группе G и от этикетки к заводу A; у B — от знака к G и от этикетки к тому же заводу
  // (org:a по алфавиту раньше org:g — без приоритета доказанного выбрался бы завод)
  const a = graphOf(viaMaker(["manufacturer", "org:a"]), viaMark(["holder", "org:g"]));
  const b = graphOf(viaMaker(["manufacturer", "org:a"]), viaMark(["holder", "org:x"], ["owner", "org:g"]));
  const res = core.compare(a, b);
  assert.equal(res.ref, "org:g");
  assert.equal(res.byMaker, false);
  assert.deepEqual(res.paths.map((p) => p.map((s) => s.ref)), [["tm:1", "org:g"], ["tm:1", "org:x", "org:g"]]);
});

test("сравнение: общий производитель с этикетки — вид «maker», с общим верхним владельцем, если он есть", () => {
  const a = graphOf(viaMaker(["manufacturer", "org:m"], ["owner", "org:ag"]));
  const b = graphOf(viaMaker(["manufacturer", "org:m"], ["owner", "org:ag"]));
  const res = core.compare(a, b);
  assert.deepEqual([res.kind, res.ref, res.top, res.byMaker], ["maker", "org:m", "org:ag", true]);
  assert.deepEqual(res.paths.map((p) => p.map((s) => s.ref)), [["org:m", "org:ag"], ["org:m", "org:ag"]]);
  const lone = core.compare(graphOf(viaMaker(["manufacturer", "org:m"])), graphOf(viaMaker(["manufacturer", "org:m"])));
  assert.deepEqual([lone.kind, lone.top, lone.paths[0].length], ["maker", null, 1]);
  // общее звено выше производителей, а производители разные — не «общий изготовитель»
  const up = core.compare(graphOf(viaMaker(["manufacturer", "org:m"], ["owner", "org:ag"])),
                          graphOf(viaMaker(["manufacturer", "org:n"], ["owner", "org:ag"])));
  assert.deepEqual([up.kind, up.ref, up.byMaker], ["top", "org:ag", true]);
});


test("переход из доли ниши ограничивает список, таблицу и CSV свежими товарами", () => {
  const ix = core.index({ ...DATA, brands: DATA.brands.map((b) => ({...b, shelf: b.id === "dobryy" ? ["juice"] : []})) });
  const selected = (hash) => core.select(ix, core.cleanState(ix, core.parseState(hash)));
  assert.equal(selected("#cat=juice&owner=ag").length, 2);
  const recent = selected("#cat=juice&owner=ag&shelf=fresh");
  assert.deepEqual(recent.map((b) => b.id), ["dobryy"]);
  const csv = core.csv([{key:"name", title:"Марка"}], core.brandRows(ix, recent));
  assert.match(csv, /Добрый/);
  assert.doesNotMatch(csv, /Rich/);
});


test("спорная вершина остаётся промежуточным совпадением", () => {
  const a = [{ ref: "org:ag" }], b = [{ ref: "org:ag" }];
  const meta = new Map([[a, { top: "org:ag", conflict: true }], [b, { top: "org:ag" }]]);
  assert.deepEqual(core.commonOwner([a], [b], meta), { kind: "nearest", ref: "org:ag" });
});

test("фильтры качества выбирают соответствующие марки", () => {
  const ix = core.index({ ...DATA, brands: DATA.brands.map((b, i) => ({...b, conflict: i === 0, indirect: i === 1})) });
  for (const [quality, name] of [["conflict", "dobryy"], ["indirect", "rich"], ["stale", "moya"]]) {
    const state = core.cleanState(ix, core.parseState("#quality=" + quality));
    assert.deepEqual(core.select(ix, state).map((b) => b.id), [name]);
  }
});
