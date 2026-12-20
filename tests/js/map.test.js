// map.js на минимальном DOM (tests/js/fake-dom.js): кнопки масштаба, «Вся карта», перетаскивание, Ctrl+колесо;
// поиск участка (индекс /map/index.json через управляемый fetch), адрес в hash и возврат к обзору.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { browser, deferred, flush, response } = require("./fake-dom.js");

function add(doc, parent, tag, attrs) {
  const e = doc.createElement(tag);
  Object.keys(attrs || {}).forEach((k) => (k === "class" ? (e.className = attrs[k]) : e.setAttribute(k, attrs[k])));
  return parent.appendChild(e);
}

/* Панель 1024×600 (рамка 1 px, поля 12 px) в окне высотой 800, лист 2400×1600: «вся карта» — 945 px по ширине,
   ограничивает высота: (800 × 0,82 − 24 − 2) × 1,5. opts.height — другая высота окна; opts.timers — сюда складываются
   отложенные вызовы setTimeout, тест выполняет их сам. */
function page(opts) {
  opts = opts || {};
  const w = browser(opts);
  const doc = w.document;
  w.innerHeight = opts.height || 800;
  if (opts.timers) w.setTimeout = (fn) => { opts.timers.push(fn); };
  const tools = add(doc, doc.body, "p", { class: "map-tools" });
  tools.hidden = true;
  const buttons = {};
  ["in", "out", "fit"].forEach((kind) => { buttons[kind] = add(doc, tools, "button", { "data-zoom": kind }); });
  const view = add(doc, doc.body, "div", { class: "panel map-view" });
  Object.assign(view, { clientWidth: 1024, clientHeight: 600, scrollLeft: 0, scrollTop: 0 });
  view.getBoundingClientRect = () => ({ left: 10, top: 20 });
  const svg = add(doc, view, "svg", { class: "tree map", viewBox: "0 0 2400 1600" });
  svg.getBoundingClientRect = () => ({ width: svg.style.width ? parseFloat(svg.style.width) : 1000 });
  w.run("map.js");
  return { doc, tools, buttons, view, svg };
}

/* Точка листа (в долях его ширины) под точкой панели (cx, cy). Карта уже панели стоит по центру: вписанная шириной
   945 — слева (1024 − 945) / 2 = 39,5 px; карта шире панели начинается от её поля, 12 px. Сверху всегда 12 px. */
function under(view, width, cx, cy) {
  const left = Math.max(12, (1024 - width) / 2);
  return [(view.scrollLeft + cx - left) / width, (view.scrollTop + cy - 12) / width];
}

function same(a, b) {
  a.forEach((v, i) => assert.ok(Math.abs(v - b[i]) < 1e-9, `точка листа сдвинулась: ${a} вместо ${b}`));
}

test("map: скрипт показывает кнопки масштаба", () => {
  const { tools, view, svg } = page();
  assert.equal(tools.hidden, false);
  assert.equal(view.classList.contains("zoomed"), false);
  assert.equal(svg.style.width, undefined);
});

test("map: «+» приближает от центра панели, «−» возвращает вписанный вид", () => {
  const { buttons, view, svg } = page();
  const fitted = under(view, 945, 512, 300);
  buttons.in.click();
  assert.equal(svg.style.width, "1323px");  // 945 × 1,4
  assert.equal(view.classList.contains("zoomed"), true);
  same(under(view, 1323, 512, 300), fitted);  // точка листа под центром панели (512, 300) осталась на месте
  const zoomed = under(view, 1323, 512, 300);
  buttons.in.click();  // и из приближенного вида тоже
  assert.equal(svg.style.width, "1852px");
  same(under(view, 1852, 512, 300), zoomed);
  buttons.out.click();
  assert.equal(svg.style.width, "1323px");
  buttons.out.click();
  assert.equal(svg.style.width, "");
  assert.equal(view.classList.contains("zoomed"), false);
  assert.equal(view.scrollLeft, 0);
});

test("map: первый «+» на невысоком экране карту не сдвигает — приближенная уже панели стоит по центру", () => {
  const { buttons, view, svg } = page({ height: 400 });  // «вся карта» — 453 px: (400 × 0,82 − 26) × 1,5
  const fitted = under(view, 453, 512, 300);
  buttons.in.click();
  assert.equal(svg.style.width, "634px");  // уже панели: по центру её ставят стили (.map-view.zoomed svg.map)
  assert.equal(view.scrollLeft, 0);  // прокручивать нечего; отрицательную прокрутку браузер обрезал бы до нуля
  same(under(view, 634, 512, 300), fitted);
  buttons.in.click();
  assert.equal(svg.style.width, "888px");
  same(under(view, 888, 512, 300), fitted);
  buttons.in.click();  // карта стала шире панели: начинается от поля, точка под центром панели та же
  assert.equal(svg.style.width, "1243px");
  same(under(view, 1243, 512, 300), fitted);
});

test("map: приближение не больше двух натуральных размеров, «Вся карта» сбрасывает", () => {
  const { buttons, view, svg } = page();
  for (let i = 0; i < 8; i++) buttons.in.click();
  assert.equal(svg.style.width, "4800px");
  buttons.fit.click();
  assert.equal(svg.style.width, "");
  assert.equal(view.classList.contains("zoomed"), false);
  assert.equal(view.scrollTop, 0);
});

test("map: перетаскивание мышью прокручивает панель и гасит щелчок по ссылке, следующий щелчок проходит", () => {
  const { doc, buttons, view } = page();
  buttons.in.click();
  view.scrollLeft = 200;
  view.scrollTop = 100;
  view.dispatch("pointerdown", { pointerType: "mouse", button: 0, clientX: 100, clientY: 100 });
  doc.dispatch("pointermove", { clientX: 60, clientY: 80 });
  assert.equal(view.scrollLeft, 240);
  assert.equal(view.scrollTop, 120);
  assert.equal(view.classList.contains("dragging"), true);
  doc.dispatch("pointerup", {});
  assert.equal(view.classList.contains("dragging"), false);
  assert.equal(view.dispatch("click").defaultPrevented, true);
  assert.equal(view.dispatch("click").defaultPrevented, false);
});

test("map: кнопку отпустили вне панели — следующий переход по ссылке с клавиатуры не гасится", () => {
  const timers = [];
  const { doc, buttons, view } = page({ timers });
  buttons.in.click();
  view.dispatch("pointerdown", { pointerType: "mouse", button: 0, clientX: 100, clientY: 100 });
  doc.dispatch("pointermove", { clientX: 60, clientY: 80 });
  doc.dispatch("pointerup", {});  // щелчка в панели нет: указатель ушёл за её пределы
  timers.forEach((fn) => fn());
  assert.equal(view.dispatch("click").defaultPrevented, false);  // Enter на ссылке карты — тот же click
});

test("map: палец панель не таскает — прокрутка остаётся браузеру; сдвиг до 4 px — обычный щелчок", () => {
  const { doc, view } = page();
  view.dispatch("pointerdown", { pointerType: "touch", button: 0, clientX: 100, clientY: 100 });
  doc.dispatch("pointermove", { clientX: 60, clientY: 80 });
  assert.equal(view.scrollLeft, 0);
  view.dispatch("pointerdown", { pointerType: "mouse", button: 0, clientX: 100, clientY: 100 });
  doc.dispatch("pointermove", { clientX: 102, clientY: 101 });
  doc.dispatch("pointerup", {});
  assert.equal(view.dispatch("click").defaultPrevented, false);
});

test("map: на узком экране масштаба нет — карта в натуральном размере, Ctrl+колесо оставлено браузеру", () => {
  const { buttons, view, svg } = page({ phone: true });  // до 700 px стили показывают карту в натуральном размере
  const wheel = view.dispatch("wheel", { ctrlKey: true, deltaY: -300, clientX: 310, clientY: 220 });
  assert.equal(wheel.defaultPrevented, false);
  buttons.in.click();
  assert.equal(svg.style.width, undefined);
  assert.equal(view.classList.contains("zoomed"), false);
});

/* Поиск по карте. Индекс — как ownermap.index (/map/index.json); участок группы скрипт берёт из SVG: дерево с id
   «g=<slug>», сдвиг transform и подложка rect.hit (поле 8 px вокруг дерева), плашка владельца — ссылка с <title>.
   Лист 2400×1600. */
const INDEX = [
  { t: "g", k: "big", n: "Coca-Cola HBC AG", s: "2 бренда", u: "/group/big/" },
  { t: "g", k: "kola", n: "ООО «Кока-Кола Ёлки»", s: "1 бренд", u: "/group/kola/" },
  { t: "b", k: "dobryy", n: "Добрый", s: "Coca-Cola HBC AG", u: "/group/big/", g: "big", x: 1600, y: 950, w: 120, h: 28 },
  { t: "b", k: "kolos", n: "Колосок", s: "владелец не установлен", u: null, g: null, x: 40, y: 1500, w: 90, h: 28 },
  { t: "b", k: "rich", n: "Rich", s: "Coca-Cola HBC AG", u: "/group/big/", g: "big", x: 700, y: 400, w: 80, h: 28 }
];
const TREES = { big: { x: 308, y: 308, w: 1084, h: 984 }, kola: { x: 1508, y: 908, w: 284, h: 84 } };

/* opts.fetch — ответ на запрос индекса (по умолчанию — INDEX); запросы складываются в p.calls. */
function mapPage(opts) {
  opts = opts || {};
  const calls = [];
  const answer = opts.fetch || (() => response(INDEX));
  const w = browser(Object.assign({}, opts, { fetch: (url) => { calls.push(url); return answer(calls.length); } }));
  const doc = w.document;
  w.innerHeight = 800;
  w.location.search = "";
  w.listeners = {};
  w.addEventListener = (type, fn) => { (w.listeners[type] = w.listeners[type] || []).push(fn); };
  w.fire = (type) => (w.listeners[type] || []).forEach((fn) => fn({}));
  if (opts.timers) w.setTimeout = (fn) => { opts.timers.push(fn); };
  let find = null, input = null, list = null, status = null, picked = null, name = null, open = null, back = null;
  if (opts.find !== false) {
    find = add(doc, doc.body, "div", { class: "map-find" });
    find.hidden = true;
    const box = add(doc, find, "div", { class: "search map-search" });
    input = add(doc, box, "input", { id: "map-q" });
    list = add(doc, box, "ul", { id: "map-q-results" });
    list.hidden = true;
    status = add(doc, box, "p", { id: "map-q-status", class: "sr" });
    picked = add(doc, find, "p", { class: "map-picked" });
    picked.hidden = true;
    name = add(doc, picked, "span", { class: "map-picked-name" });
    open = add(doc, picked, "a", { class: "map-open", href: "" });
    back = add(doc, picked, "button", { class: "map-overview" });
  }
  const tools = add(doc, doc.body, "p", { class: "map-tools" });
  const buttons = {};
  ["in", "out", "fit"].forEach((kind) => { buttons[kind] = add(doc, tools, "button", { "data-zoom": kind }); });
  const view = add(doc, doc.body, "div", { class: "panel map-view" });
  Object.assign(view, { clientWidth: 1024, clientHeight: 600, scrollLeft: 0, scrollTop: 0 });
  view.getBoundingClientRect = () => ({ left: 10, top: 20 });
  view.revealed = 0;
  if (picked) picked.scrollIntoView = () => { view.revealed += 1; };
  const svg = add(doc, view, "svg", { class: "tree map", viewBox: "0 0 2400 1600" });
  svg.getBoundingClientRect = () => ({ width: svg.style.width ? parseFloat(svg.style.width) : 1000 });
  const groups = {};
  Object.keys(TREES).forEach((slug) => {
    const t = TREES[slug];
    const g = groups[slug] = add(doc, svg, "g", { class: "grp", id: "g=" + slug, transform: `translate(${t.x} ${t.y})` });
    add(doc, g, "rect", { class: "hit", x: -8, y: -8, width: t.w + 16, height: t.h + 16 });
    const top = add(doc, add(doc, g, "a", { href: "/group/" + slug + "/" }), "g", { class: "n-top" });
    add(doc, top, "title").textContent = INDEX.filter((e) => e.k === slug)[0].n;
  });
  const links = [add(doc, groups.big, "a", { href: "/brand/dobryy/" }), add(doc, groups.kola, "a", { href: "/brand/dobryy/" }),
    add(doc, groups.big, "a", { href: "/brand/rich/" })];
  w.run("map.js");
  return { w, doc, calls, find, input, list, status, picked, name, open, back, buttons, view, svg, groups, links };
}

async function type(p, text) {
  p.input.value = text;
  p.input.dispatch("input");
  await flush();
  return p.list.children.map((li) => li.children[1].textContent);
}

test("map: поле поиска видно, индекс грузится при первом фокусе и один раз", async () => {
  const p = mapPage();
  assert.equal(p.find.hidden, false);
  assert.deepEqual(p.calls, []);  // без фокуса и адреса #b= индекс не нужен
  p.input.dispatch("focus");
  p.input.dispatch("focus");
  await type(p, "добр");
  assert.deepEqual(p.calls, ["/map/index.json"]);
});

test("map: поиск находит группы и марки по подстроке — регистр, ё, кавычки и дефис не мешают", async () => {
  const p = mapPage();
  assert.deepEqual(await type(p, "кока кола елки"), ["ООО «Кока-Кола Ёлки»"]);
  assert.equal(p.list.hidden, false);
  assert.equal(p.input.getAttribute("aria-expanded"), "true");
  assert.equal(p.input.getAttribute("aria-activedescendant"), "map-opt-0");
  assert.equal(p.status.className, "sr");  // «найдено» — только для диктора
  assert.equal(p.status.textContent, "Найдено вариантов: 1");
  const li = p.list.children[0];
  assert.equal(li.getAttribute("role"), "option");
  assert.equal(li.children[0].textContent, "Группа");
  assert.equal(li.children[2].textContent, "1 бренд");
  // сначала полное совпадение, затем начало названия, начало слова, остальное; при равенстве группа раньше марки
  assert.deepEqual(await type(p, "колосок"), ["Колосок"]);
  assert.deepEqual(await type(p, "КОЛ"), ["Колосок", "ООО «Кока-Кола Ёлки»"]);
  assert.deepEqual(await type(p, "о"), ["ООО «Кока-Кола Ёлки»", "Добрый", "Колосок"]);
  assert.deepEqual(await type(p, "xyz"), []);
  assert.equal(p.list.hidden, true);
  assert.equal(p.status.className, "results status");
  assert.equal(p.status.textContent, "На карте ничего не найдено.");
  assert.deepEqual(await type(p, "  "), []);
  assert.equal(p.status.textContent, "");
  assert.equal(p.status.className, "sr");
});

test("map: пока индекс грузится — «загружаем»; ответ на прежний ввод не показывается", async () => {
  const wait = deferred();
  const p = mapPage({ fetch: () => wait.promise });
  p.input.value = "ко";
  p.input.dispatch("input");
  assert.equal(p.status.className, "results status");
  assert.equal(p.status.textContent, "Загружаем поиск по карте…");
  p.input.value = "колосок";
  p.input.dispatch("input");
  wait.resolve({ ok: true, status: 200, json: () => Promise.resolve(INDEX) });
  await flush();
  assert.deepEqual(p.list.children.map((li) => li.children[1].textContent), ["Колосок"]);
  assert.equal(p.calls.length, 1);
});

test("map: сбой загрузки — «не удалось загрузить» и «Повторить», повтор грузит индекс заново", async () => {
  const p = mapPage({ fetch: (n) => response(n === 1 ? null : INDEX, n !== 1) });
  assert.deepEqual(await type(p, "добр"), []);
  assert.equal(p.status.className, "results status");
  assert.equal(p.status.textContent, "Не удалось загрузить поиск по карте. Повторить");
  const retry = p.status.querySelector("button.btn");
  assert.equal(retry.textContent, "Повторить");
  retry.click();
  await flush();
  assert.equal(p.doc.activeElement, p.input);
  assert.deepEqual(p.list.children.map((li) => li.children[1].textContent), ["Добрый"]);
  assert.equal(p.calls.length, 2);
});

test("map: стрелки ходят по списку, Enter выбирает — панель у марки, подсветка, адрес #b=", async () => {
  const p = mapPage();
  assert.deepEqual(await type(p, "о"), ["ООО «Кока-Кола Ёлки»", "Добрый", "Колосок"]);
  p.input.dispatch("keydown", { key: "ArrowUp" });
  assert.equal(p.input.getAttribute("aria-activedescendant"), "map-opt-2");
  assert.equal(p.list.children[2].getAttribute("aria-selected"), "true");
  p.input.dispatch("keydown", { key: "ArrowDown" });
  assert.equal(p.input.getAttribute("aria-activedescendant"), "map-opt-0");
  p.input.dispatch("keydown", { key: "ArrowDown" });
  const enter = p.input.dispatch("keydown", { key: "Enter" });
  assert.equal(enter.defaultPrevented, true);
  assert.equal(p.w.location.hash, "#b=dobryy");
  assert.equal(p.input.value, "Добрый");
  assert.equal(p.list.hidden, true);
  assert.equal(p.status.textContent, "");
  // марка в двух деревьях подсвечена в обоих; дерево — первое из индекса
  assert.deepEqual(p.links.map((a) => a.classList.contains("on")), [true, true, false]);
  assert.equal(p.groups.big.classList.contains("on"), true);
  assert.equal(p.groups.kola.classList.contains("on"), false);
  // вписанная карта (945 px) приближена до натуральной ширины; плашка — по центру панели: 12 + 1600 + 60 − 512
  assert.equal(p.svg.style.width, "2400px");
  assert.equal(p.view.classList.contains("zoomed"), true);
  assert.equal(p.view.scrollLeft, 1160);
  assert.equal(p.view.scrollTop, 676);  // 12 + 950 + 14 − 300
  assert.equal(p.view.revealed, 1);  // панель видна в окне
  assert.equal(p.picked.hidden, false);
  assert.equal(p.name.textContent, "Бренд: Добрый");
  assert.equal(p.open.hidden, false);
  assert.equal(p.open.getAttribute("href"), "/group/big/");
});

test("map: щелчок по строке выбирает группу — участок из SVG; большая — от угла, у марки без владельца нет ссылки", async () => {
  const p = mapPage();
  await type(p, "hbc");
  const down = p.list.children[0].dispatch("mousedown");
  assert.equal(down.defaultPrevented, true);  // фокус остаётся в поле
  assert.equal(p.w.location.hash, "#g=big");
  assert.equal(p.groups.big.classList.contains("on"), true);
  assert.equal(p.links.some((a) => a.classList.contains("on")), false);
  assert.equal(p.view.scrollLeft, 300);  // подложка 1100 px шире панели: 12 + (308 − 8) − 12
  assert.equal(p.view.scrollTop, 300);
  await type(p, "колосок");
  p.input.dispatch("keydown", { key: "Enter" });
  assert.equal(p.groups.big.classList.contains("on"), false);  // прежняя подсветка снята
  assert.equal(p.open.hidden, true);  // у марки без владельца группы нет
  assert.equal(p.view.scrollLeft, 0);  // у левого края: прокрутка не уходит в минус
});

test("map: выбор в приближенной карте масштаб не уменьшает", async () => {
  const p = mapPage();
  for (let i = 0; i < 8; i++) p.buttons.in.click();
  assert.equal(p.svg.style.width, "4800px");
  await type(p, "елки");
  p.input.dispatch("keydown", { key: "Enter" });
  assert.equal(p.svg.style.width, "4800px");
  assert.equal(p.view.scrollLeft, 2800);  // 12 + 1500 × 2 + 300 − 512
  assert.equal(p.view.scrollTop, 1612);  // 12 + 900 × 2 + 100 − 300
});

test("map: Escape закрывает список, уход из поля — тоже; фокус на «Повторить» состояние не прячет", async () => {
  const timers = [];
  const p = mapPage({ timers });
  await type(p, "ко");
  p.input.dispatch("keydown", { key: "Escape" });
  assert.equal(p.list.hidden, true);
  assert.equal(p.input.getAttribute("aria-expanded"), "false");
  await type(p, "ко");
  p.input.dispatch("blur");
  timers.splice(0).forEach((fn) => fn());
  assert.equal(p.list.hidden, true);
  assert.equal(p.w.location.hash, "");  // ничего не выбрано
  await type(p, "xyz");
  p.input.dispatch("blur");
  p.doc.activeElement = p.status;  // фокус внутри блока поиска
  timers.splice(0).forEach((fn) => fn());
  assert.equal(p.status.textContent, "На карте ничего не найдено.");
});

test("map: адрес #g= при открытии сразу показывает участок без индекса; «Вернуться к обзору» снимает всё", () => {
  const p = mapPage({ hash: "#g=kola" });
  assert.deepEqual(p.calls, []);  // группе индекс не нужен: участок — в SVG
  assert.equal(p.groups.kola.classList.contains("on"), true);
  assert.equal(p.view.scrollLeft, 1150);  // 12 + 1500 + 150 − 512
  assert.equal(p.view.scrollTop, 662);
  assert.equal(p.name.textContent, "Группа: ООО «Кока-Кола Ёлки»");
  assert.equal(p.open.getAttribute("href"), "/group/kola/");
  p.view.scrollLeft = 5;  // браузер сам прокрутил панель к элементу с id из адреса — после загрузки участок снова по центру
  p.w.fire("load");
  assert.equal(p.view.scrollLeft, 1150);
  p.back.click();
  assert.equal(p.groups.kola.classList.contains("on"), false);
  assert.equal(p.w.location.hash, "");
  assert.equal(p.picked.hidden, true);
  assert.equal(p.input.value, "");
  assert.equal(p.svg.style.width, "");
  assert.equal(p.view.classList.contains("zoomed"), false);
  assert.equal(p.view.scrollLeft, 0);
  assert.equal(p.view.scrollTop, 0);
});

test("map: адрес #b= при открытии грузит индекс и показывает марку; сбой — с повтором", async () => {
  const p = mapPage({ hash: "#b=rich", fetch: (n) => response(n === 1 ? null : INDEX, n !== 1) });
  assert.equal(p.status.textContent, "Загружаем поиск по карте…");
  await flush();
  assert.equal(p.status.textContent, "Не удалось загрузить поиск по карте. Повторить");
  p.status.querySelector("button.btn").click();
  await flush();
  assert.equal(p.status.textContent, "");
  assert.deepEqual(p.links.map((a) => a.classList.contains("on")), [false, false, true]);
  assert.equal(p.name.textContent, "Бренд: Rich");
  assert.deepEqual(p.calls, ["/map/index.json", "/map/index.json"]);
});

test("map: ссылка списка групп меняет адрес — участок показывается; неизвестный адрес не трогает карту", async () => {
  const p = mapPage({ hash: "#g=gone" });
  assert.equal(p.picked.hidden, true);
  assert.equal(p.svg.style.width, undefined);
  p.w.location.hash = "#g=big";
  p.w.fire("hashchange");
  assert.equal(p.name.textContent, "Группа: Coca-Cola HBC AG");
  p.w.location.hash = "#b=rich";
  p.w.fire("hashchange");
  await flush();
  assert.deepEqual(p.links.map((a) => a.classList.contains("on")), [false, false, true]);
  assert.equal(p.name.textContent, "Бренд: Rich");
  p.w.location.hash = "#g=%E0";  // испорченный адрес — не ошибка
  p.w.fire("hashchange");
  p.w.location.hash = "#b=gone";
  p.w.fire("hashchange");
  await flush();
  assert.equal(p.name.textContent, "Бренд: Rich");
  p.w.location.hash = "";  // «Назад» к адресу без участка — обзор
  p.w.fire("hashchange");
  assert.equal(p.picked.hidden, true);
  assert.equal(p.links.some((a) => a.classList.contains("on")), false);
});

test("map: на узком экране выбор только прокручивает и подсвечивает — масштаба нет", async () => {
  const p = mapPage({ phone: true, hash: "#b=dobryy" });
  await flush();
  assert.equal(p.svg.style.width, undefined);
  assert.equal(p.view.classList.contains("zoomed"), false);
  assert.equal(p.view.scrollLeft, 1160);  // натуральный размер: тот же расчёт, что у приближенной до 2400 px карты
  assert.equal(p.view.scrollTop, 676);
  assert.equal(p.links[0].classList.contains("on"), true);
});

test("map: без блока поиска масштаб работает", () => {
  const p = mapPage({ find: false });
  p.buttons.in.click();
  assert.equal(p.svg.style.width, "1323px");
  assert.deepEqual(p.calls, []);
});

test("map: Ctrl+колесо масштабирует к курсору, обычное колесо оставлено странице", () => {
  const { view, svg } = page();
  const plain = view.dispatch("wheel", { ctrlKey: false, deltaY: -300, clientX: 310, clientY: 220 });
  assert.equal(plain.defaultPrevented, false);
  assert.equal(svg.style.width, undefined);
  const fitted = under(view, 945, 300, 200);
  const zoom = view.dispatch("wheel", { ctrlKey: true, deltaY: -300, clientX: 310, clientY: 220 });
  assert.equal(zoom.defaultPrevented, true);
  assert.equal(svg.style.width, "2569px");  // 945 × e
  same(under(view, 2569, 300, 200), fitted);  // точка листа под курсором — (300, 200) панели — осталась под ним
});


test("точный псевдоним на карте опережает частичное совпадение и сохраняет тёзок", async () => {
  const p = mapPage({ fetch: () => response([
    { ...INDEX[2], n: "Ричард" }, { ...INDEX[4], aliases: ["рич"] },
    { ...INDEX[4], n: "Rich (другая ниша)", k: "rich-2", aliases: ["рич"] }
  ]) });
  assert.deepEqual(await type(p, "рич"), ["Rich", "Rich (другая ниша)", "Ричард"]);
});
