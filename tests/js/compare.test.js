// Сравнение двух брендов (static/compare.js) на минимальном DOM: оговорки, клавиатура, поздние ответы, смена выбора.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const core = require("../../src/brands/site/static/explore-core.js");
const { browser, deferred, flush, response } = require("./fake-dom.js");

const AG = "org:ag";
const ORGS = [{ id: "org:m", t: "org", n: "Мултон" }, { id: AG, t: "org", n: "Coca-Cola HBC AG" }];
const answer = (o) => Object.assign({ as_of: "01.10.2026", stale: false, by_maker: false, joint: false }, o || {});
const step = (kind, ref, name) => ({ kind, ref, name, label: kind, url: null, share: null, level: "registry",
                                     level_label: "реестр", dashed: false });
const DOBRYY = {
  brand: "dobryy", nodes: [{ id: "brand:dobryy", t: "brand", n: "Добрый" }].concat(ORGS), edges: [],
  chains: [[step("trademark", "tm:1", "№ 1"), step("holder", "org:m", "Мултон"), step("owner", AG, "Coca-Cola HBC AG"),
            step("end", "end:public_company", "Публичная компания")]],
  chain_meta: [{ start: "trademark", open: false }], answer: answer(), category: { name: "Соки", url: "/category/juice/" }
};
const RICH = {
  brand: "rich", nodes: [{ id: "brand:rich", t: "brand", n: "Rich" }].concat(ORGS), edges: [],
  chains: [[step("manufacturer", "org:m", "Мултон"), step("owner", AG, "Coca-Cola HBC AG"),
            step("end", "end:public_company", "Публичная компания")]],
  chain_meta: [{ start: "manufacturer", open: false }],
  answer: answer({ as_of: "01.01.2025", stale: true, by_maker: true }), category: { name: "Соки", url: "/category/juice/" }
};
const plain = (slug, name) => ({ brand: slug, nodes: [{ id: "brand:" + slug, t: "brand", n: name }], edges: [],
                                 chains: [], chain_meta: [], answer: answer({ as_of: "" }), category: null });
const INDEX = [{ t: "b", n: "Добрый", u: "/brand/dobryy/", s: "" }, { t: "b", n: "Rich", u: "/brand/rich/", s: "" }];

/* Страница сравнения: graph.json отвечает тест (deferred на адрес), индекс поиска — по opts.index. */
function page(hash, opts) {
  opts = opts || {};
  const graphs = {};
  const w = browser({ pathname: "/compare/", hash: hash || "",
                      fetch: opts.fetch || (() => response(opts.index || INDEX)) });
  w.ExploreCore = core;
  w.MiniSearch = class {
    addAll(docs) { this.docs = docs; }
    search(q) { return this.docs.filter((d) => d.n.toLowerCase().indexOf(q.toLowerCase()) === 0); }
  };
  w.KvGraph = {
    json: (url) => { (graphs[url] = graphs[url] || []).push(deferred()); return graphs[url][graphs[url].length - 1].promise; },
    load: () => Promise.resolve(),
    mount: () => ({ destroy() {} })
  };
  const doc = w.document;
  const app = doc.createElement("div");
  app.setAttribute("id", "compare-app");
  doc.body.appendChild(app);
  w.run("share.js");  // общее копирование (KvShare.copy) — как на странице, до compare.js
  w.run("compare.js");
  // последний запрос graph.json бренда
  const answerGraph = (slug, g) => { const q = graphs["/brand/" + slug + "/graph.json"]; q[q.length - 1].resolve(g); };
  const failGraph = (slug, err) => { const q = graphs["/brand/" + slug + "/graph.json"]; q[q.length - 1].reject(err); };
  return { w, doc, app, graphs, answerGraph, failGraph };
}
const text = (node) => (node ? node.textContent : "");

test("сравнение: совпадение через этикетку — «общая группа по производителю», оговорки карточки у колонок", async () => {
  const p = page("#a=dobryy&b=rich");
  p.answerGraph("dobryy", DOBRYY);
  p.answerGraph("rich", RICH);
  await flush();
  const summary = text(p.app.querySelector("p.answer"));
  assert.match(summary, /^«Добрый» и «Rich»: общая группа по производителю — Coca-Cola HBC AG\./);
  assert.doesNotMatch(summary, /общий верхний владелец/);
  // общего изготовителя у них нет: к группе «Rich» привёл производитель, «Добрый» — правообладатель знака
  assert.match(text(p.app), /производство марки не доказывает, что права на неё принадлежат той же группе/);
  assert.doesNotMatch(text(p.app), /общий изготовитель/);
  assert.match(text(p.app), /Данные о «Rich» устарели/);
  const cols = p.app.querySelectorAll("section.compare-col");
  const tags = (col) => col.querySelectorAll("span.tag").map((t) => t.textContent);
  assert.deepEqual(tags(cols[0]), ["По данным на 01.10.2026"]);
  assert.deepEqual(tags(cols[1]), ["По данным на 01.01.2025", "устарело", "по производителю"]);
});

test("сравнение: обе цепочки от знака — «общий верхний владелец» без оговорки", async () => {
  const fanta = Object.assign({}, DOBRYY, { brand: "fanta", nodes: [{ id: "brand:fanta", t: "brand", n: "Fanta" }].concat(ORGS) });
  const p = page("#a=dobryy&b=fanta");
  p.answerGraph("dobryy", DOBRYY);
  p.answerGraph("fanta", fanta);
  await flush();
  assert.match(text(p.app.querySelector("p.answer")), /общий верхний владелец — Coca-Cola HBC AG\./);
  assert.doesNotMatch(text(p.app), /не доказывает/);
});

const key = (input, k) => input.dispatch("keydown", { key: k });
async function typeIn(input, value) {
  input.focus();
  input.dispatch("focus");
  input.value = value;
  input.dispatch("input");
  await flush();
}

test("сравнение: второй бренд выбирается без мыши — стрелки, Enter, Escape, ARIA-связи", async () => {
  const p = page("#a=dobryy");
  p.answerGraph("dobryy", DOBRYY);
  await flush();
  const input = p.doc.getElementById("pick-b");
  const list = p.doc.getElementById(input.getAttribute("aria-controls"));
  assert.equal(input.getAttribute("role"), "combobox");
  assert.equal(input.getAttribute("aria-expanded"), "false");
  assert.ok(list && list.getAttribute("role") === "listbox");

  await typeIn(input, "Д");  // одной буквы мало
  assert.equal(list.hidden, true);
  await typeIn(input, "Ri");
  assert.equal(input.getAttribute("aria-expanded"), "true");
  assert.equal(list.hidden, false);
  key(input, "Escape");
  assert.equal(list.hidden, true);
  assert.equal(input.getAttribute("aria-expanded"), "false");
  assert.equal(input.getAttribute("aria-activedescendant"), null);

  await typeIn(input, "Ric");
  assert.ok(key(input, "ArrowDown").defaultPrevented);
  const opt = list.children[0];
  assert.equal(input.getAttribute("aria-activedescendant"), opt.id);
  assert.equal(opt.getAttribute("aria-selected"), "true");
  assert.ok(key(input, "Enter").defaultPrevented);
  assert.equal(p.w.location.hash, "#a=dobryy&b=rich");
  assert.equal(list.hidden, true);
  assert.equal(input.getAttribute("aria-expanded"), "false");
  p.answerGraph("rich", RICH);
  await flush();
  assert.match(text(p.app.querySelector("p.answer")), /^«Добрый» и «Rich»/);
});

/* Индекс поиска грузится медленно: тест сам завершает загрузку. */
function slowIndex() {
  const load = deferred();
  return { load, fetch: () => load.promise, done: () => load.resolve({ ok: true, status: 200, json: () => Promise.resolve(INDEX) }) };
}

for (const [name, act] of [
  ["очистка поля", (input) => { input.value = ""; input.dispatch("input"); }],
  ["Escape", (input) => key(input, "Escape")],
  ["уход фокуса", (input) => input.dispatch("blur")]
]) {
  test("сравнение: " + name + " до загрузки индекса отменяет показ поздней выдачи", async () => {
    const idx = slowIndex();
    const p = page("", { fetch: idx.fetch });
    const input = p.doc.getElementById("pick-a");
    const list = p.doc.getElementById(input.getAttribute("aria-controls"));
    await typeIn(input, "Доб");
    act(input);
    idx.done();
    await flush();
    assert.equal(list.hidden, true);
    assert.equal(list.children.length, 0);
    assert.equal(input.getAttribute("aria-expanded"), "false");
    key(input, "Enter");
    assert.equal(p.w.location.hash, "", "Enter после отмены ничего не выбирает");
  });
}

test("сравнение: смена бренда сразу убирает прежнюю цепочку, ошибка — явное состояние с повтором", async () => {
  const p = page("#a=x&b=z");
  p.answerGraph("x", plain("x", "Икс"));
  p.answerGraph("z", plain("z", "Зет"));
  await flush();
  assert.match(text(p.app.querySelector("p.answer")), /^«Икс» и «Зет»/);

  const input = p.doc.getElementById("pick-a");
  await typeIn(input, "Ri");
  key(input, "Enter");  // выбран Rich вместо «Икса», ответ ещё не пришёл
  assert.equal(p.w.location.hash, "#a=rich&b=z");
  const cols = () => p.app.querySelector("div.compare-cols");
  assert.doesNotMatch(text(cols()), /Икс/);
  assert.doesNotMatch(text(p.app.querySelector("p.answer")), /Икс/);
  assert.match(text(p.app), /Загружаем/);

  p.failGraph("rich", new Error("/brand/rich/graph.json: HTTP 500"));
  await flush();
  assert.doesNotMatch(text(p.app), /Икс/);
  assert.match(text(p.app.querySelector("p.answer")), /Не удалось загрузить/);
  const retry = p.app.querySelectorAll("button").filter((b) => b.textContent === "Повторить")[0];
  assert.ok(retry, "есть кнопка «Повторить»");
  retry.click();
  assert.equal(p.graphs["/brand/rich/graph.json"].length, 2);
  p.answerGraph("rich", RICH);
  await flush();
  assert.match(text(p.app.querySelector("p.answer")), /^«Rich» и «Зет»/);
  assert.equal(p.app.querySelectorAll("section.compare-col").length, 2);
});

test("сравнение: несуществующий бренд — «не найден» и ссылка на все бренды", async () => {
  const p = page("#a=nope&b=z");
  p.failGraph("nope", new Error("/brand/nope/graph.json: HTTP 404"));
  p.answerGraph("z", plain("z", "Зет"));
  await flush();
  assert.match(text(p.app), /не найден/);
  assert.ok(p.app.querySelectorAll("a[href]").some((a) => a.href === "/explore/"));
});

/* --- экран сравнения: итог трёх видов, путь, очистка, перестановка, ссылка, примеры, состояния выдачи --- */

const makerGraph = (slug, name) => Object.assign({}, RICH, {
  brand: slug, nodes: [{ id: "brand:" + slug, t: "brand", n: name }].concat(ORGS), answer: answer({ by_maker: true })
});

test("сравнение: общий изготовитель с этикетки и путь каждой марки до совпадения", async () => {
  const p = page("#a=rich&b=moya");
  p.answerGraph("rich", makerGraph("rich", "Rich"));
  p.answerGraph("moya", makerGraph("moya", "Моя"));
  await flush();
  assert.equal(text(p.app.querySelector("p.answer")),
               "«Rich» и «Моя»: общий изготовитель — Мултон, его верхний владелец — Coca-Cola HBC AG.");
  assert.deepEqual(p.app.querySelector("ul.compare-why").children.map(text),
                   ["Путь «Rich»: Rich → Мултон → Coca-Cola HBC AG", "Путь «Моя»: Моя → Мултон → Coca-Cola HBC AG"]);
  assert.match(text(p.app), /общий изготовитель не доказывает, что права на обе марки принадлежат одной группе/);
});

test("сравнение: общей группы нет — так и сказано, неполные цепочки отмечены", async () => {
  const open = Object.assign({}, plain("t", "Тандер-марка"), {
    chains: [[step("manufacturer", "org:t", "Тандер"), step("end", "end:ao_not_disclosed", "Акционеры не раскрыты")]],
    chain_meta: [{ start: "manufacturer", open: true }]
  });
  const p = page("#a=x&b=t");
  p.answerGraph("x", plain("x", "Икс"));
  p.answerGraph("t", open);
  await flush();
  assert.equal(text(p.app.querySelector("p.answer")),
               "«Икс» и «Тандер-марка»: общая группа не найдена в опубликованных цепочках.");
  assert.match(text(p.app), /У «Икс» цепочка владения пока не построена\./);
  assert.match(text(p.app), /Цепочка «Тандер-марка» не доведена до конца — общий владелец может быть выше\./);
  assert.equal(p.app.querySelector("ul.compare-why"), null);
});

test("сравнение: один и тот же бренд с двух сторон — подсказка выбрать марку из той же ниши", async () => {
  const p = page("#a=dobryy&b=dobryy");
  p.graphs["/brand/dobryy/graph.json"].forEach((d) => d.resolve(DOBRYY));
  await flush();
  assert.match(text(p.app.querySelector("p.answer")), /Выбран один и тот же бренд — «Добрый»/);
  const a = p.app.querySelectorAll("a[href]").filter((x) => x.href === "/category/juice/")[0];
  assert.ok(a && a.textContent === "«Соки»");
  assert.equal(p.app.querySelectorAll("section.compare-col").length, 1);
});

async function both(p) {
  p.answerGraph("dobryy", DOBRYY);
  p.answerGraph("rich", RICH);
  await flush();
}
const buttonOf = (root, label) => root.querySelectorAll("button").filter((b) => b.textContent === label && !b.hidden);

test("сравнение: «Очистить» убирает сторону, «Поменять местами» меняет стороны без новых запросов", async () => {
  const p = page("#a=dobryy&b=rich");
  await both(p);
  buttonOf(p.app, "Поменять местами")[0].click();
  assert.equal(p.w.location.hash, "#a=rich&b=dobryy");
  assert.match(text(p.app.querySelector("p.answer")), /^«Rich» и «Добрый»/);
  assert.equal(p.doc.getElementById("pick-a").value, "Rich");
  assert.equal(p.graphs["/brand/rich/graph.json"].length, 1);

  const inputA = p.doc.getElementById("pick-a");
  const clearA = inputA.parentNode.querySelector("button.pick-clear");
  clearA.click();
  assert.equal(p.w.location.hash, "#b=dobryy");
  assert.equal(inputA.value, "");
  assert.equal(p.doc.activeElement, inputA);
  assert.equal(clearA.hidden, true);
  assert.equal(text(p.app.querySelector("p.answer")), "Выберите первый бренд.");
  assert.equal(buttonOf(p.app, "Скопировать ссылку").length, 0);
});

test("сравнение: перестановка, пока сторона грузится, не отдаёт поздний ответ не той стороне", async () => {
  const p = page("#a=dobryy&b=rich");
  p.answerGraph("dobryy", DOBRYY);
  await flush();
  buttonOf(p.app, "Поменять местами")[0].click();  // «Rich» ещё грузится — теперь он первый
  assert.equal(p.w.location.hash, "#a=rich&b=dobryy");
  p.graphs["/brand/rich/graph.json"][0].resolve(RICH);  // ответ на запрос до перестановки
  await flush();
  assert.equal(p.graphs["/brand/rich/graph.json"].length, 2);
  p.answerGraph("rich", RICH);
  await flush();
  assert.match(text(p.app.querySelector("p.answer")), /^«Rich» и «Добрый»/);
});

test("сравнение: «Скопировать ссылку» — Clipboard API, без него — выделенное поле с адресом", async () => {
  const p = page("#a=dobryy&b=rich");
  await both(p);
  const copied = [];
  p.w.location.href = "https://ktovladeet.ru/compare/#a=dobryy&b=rich";
  p.w.navigator = { clipboard: { writeText: (t) => { copied.push(t); return Promise.resolve(); } } };
  buttonOf(p.app, "Скопировать ссылку")[0].click();
  await flush();
  assert.deepEqual(copied, ["https://ktovladeet.ru/compare/#a=dobryy&b=rich"]);
  const live = p.app.querySelector("span.copied");
  assert.equal(live.getAttribute("aria-live"), "polite");
  assert.equal(text(live), "Ссылка скопирована.");

  p.w.navigator = { clipboard: { writeText: () => Promise.reject(new Error("запрещено")) } };
  buttonOf(p.app, "Скопировать ссылку")[0].click();
  await flush();
  const field = live.querySelector("input");
  assert.equal(field.value, "https://ktovladeet.ru/compare/#a=dobryy&b=rich");
  assert.equal(field.selected, true);
  assert.match(text(live), /Скопируйте адрес из поля/);
});

test("сравнение: переход по ссылке-примеру (hashchange) загружает новую пару, прежняя не остаётся", async () => {
  const p = page("#a=dobryy&b=rich");
  await both(p);
  p.w.location.hash = "#a=x&b=z";
  p.w.dispatch("hashchange");
  assert.doesNotMatch(text(p.app.querySelector("div.compare-cols")), /Добрый|Rich/);
  assert.match(text(p.app.querySelector("p.answer")), /^Загружаем «x» и «z»…/);
  p.answerGraph("x", plain("x", "Икс"));
  p.answerGraph("z", plain("z", "Зет"));
  await flush();
  assert.match(text(p.app.querySelector("p.answer")), /^«Икс» и «Зет»/);
  assert.equal(p.doc.getElementById("pick-a").value, "Икс");
});

test("сравнение: состояния выдачи — загрузка, найдено, ничего, ошибка с повтором; пустое поле — без состояния", async () => {
  let calls = 0;
  const load = deferred();
  const p = page("", { fetch: () => (++calls === 1 ? load.promise : response(INDEX)) });
  const input = p.doc.getElementById("pick-a");
  const status = input.parentNode.querySelector("p[aria-live]");
  await typeIn(input, "Ri");
  assert.equal(text(status), "Загружаем поиск…");
  load.resolve({ ok: false, status: 500, json: () => Promise.resolve({}) });
  await flush();
  assert.match(text(status), /^Не удалось загрузить поиск\./);
  assert.ok(status.querySelectorAll("a[href]").some((a) => a.href === "/explore/"));
  assert.equal(input.getAttribute("aria-expanded"), "false");
  buttonOf(status, "Повторить")[0].click();
  await flush();
  assert.equal(calls, 2);
  assert.equal(text(status), "Найдено вариантов: 1");
  assert.ok(status.classList.contains("sr"), "число вариантов — только для экранного диктора");
  await typeIn(input, "Zz");
  assert.match(text(status), /^Ничего не найдено\./);
  assert.equal(input.getAttribute("aria-expanded"), "false");
  await typeIn(input, "");
  assert.equal(text(status), "");
});


test("вторая марка: уже выбранное название и возврат к заполненному поиску", async () => {
  const p = page("#a=dobryy");
  p.answerGraph("dobryy", DOBRYY);
  await flush();
  const field = p.doc.getElementById("pick-b");
  await typeIn(field, "Добрый");
  assert.match(text(field.parentNode), /уже выбрана/);
  assert.ok(field.parentNode.querySelectorAll("a[href]").some((a) => a.href === "/category/juice/"));
  await typeIn(field, "Ri");
  key(field, "Escape");
  field.dispatch("focus");
  await flush();
  key(field, "Enter");
  assert.match(p.w.location.hash, /b=rich/);
});
