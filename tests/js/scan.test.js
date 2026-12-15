// scan.js на минимальном DOM (tests/js/fake-dom.js): согласие до первого запроса, ручной ввод и исходы, запрос к
// Open Food Facts без cookie и адреса страницы, камера на подменённых BarcodeDetector и getUserMedia.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { browser, deferred, flush } = require("./fake-dom.js");

const DOBRYY = "4607042438776";
const PRESIDENT = "4601234567893";
const OFF = "https://world.openfoodfacts.org/api/v2/product/";
const HIT = "/scan/hit.txt?";
const INDEX = {
  dobryy: [{ n: "Добрый", u: "/brand/dobryy/", c: ["Соки, нектары, морсы", "Газированные напитки"],
             o: [["Coca-Cola HBC AG", "/group/ch-x/"], ["АО «Мултон»", null]], a: "1 октября 2026", s: false, m: false }],
  pustoy: [{ n: "Пустой", u: "/brand/pustoy/", c: [], o: [], a: "", s: false, m: false }],
  president: [{ n: "President (молочные продукты)", u: "/brand/president/", c: ["Сыры"], o: [["Lactalis", "/group/fr-x/"]],
                a: "2 марта 2025", s: true, m: true, j: true },
              { n: "President (гигиена и уход)", u: "/brand/president-hygiene/", c: ["Личная гигиена"], o: [],
                a: "", s: false, m: false }]
};
const PRODUCTS = {
  "4607042438776": { status: 1, product: { brands: "Добрый", product_name: "Нектар апельсиновый" } },
  "4601234567893": { status: 1, product: { brands: "President", product_name: "Зубная паста" } },
  "86946247": { status: 1, product: { brands: "Pepsi", product_name: "pepsi" } },
  "036000291452": { status: 1, product: { brands: "", product_name: "Салфетки" } },
  "4600494600579": { status: 1, product: { brands: "Пустой" } },
  "042100005264": { status: 1, product: { brands: "Добрый", product_name: "Сок" } },   // UPC-E 04252614
  "065432000073": { status: 1, product: { brands: "Pepsi" } }                         // UPC-E 06543273
};

function add(doc, parent, tag, attrs) {
  const e = doc.createElement(tag);
  Object.keys(attrs || {}).forEach((k) => (k === "class" ? (e.className = attrs[k]) : e.setAttribute(k, attrs[k])));
  return parent.appendChild(e);
}

function answer(status, body) {
  return Promise.resolve({ ok: status === 200, status, json: () => Promise.resolve(body) });
}

function known(code) {
  return code in PRODUCTS ? answer(200, PRODUCTS[code]) : answer(404, { status: 0, status_verbose: "product not found" });
}

/* Страница как в templates/scan.html. opts.storage — localStorage (null — недоступно); opts.off(code, init) — свой
   ответ Open Food Facts; opts.index(init) — свой ответ на /scan/brands.json; opts.timers — сюда складываются
   отложенные вызовы (у каждого — срок ms), тест выполняет их сам; clearTimeout убирает вызов из списка. */
function page(opts) {
  opts = opts || {};
  const calls = [];
  const w = browser({
    storage: "storage" in opts ? opts.storage : {},
    fetch: (url, init) => {
      calls.push([url, init]);
      if (url === "/scan/brands.json") return opts.index ? opts.index(init) : answer(200, INDEX);
      if (url.indexOf(HIT) === 0) return answer(200, "");
      const code = url.slice(OFF.length).split(".")[0];
      return opts.off ? opts.off(code, init) : known(code);
    }
  });
  const doc = w.document;
  if (opts.timers) {
    const byId = new Map();
    let next = 0;
    w.setTimeout = (fn, ms) => {
      const id = ++next, call = () => { byId.delete(id); fn(); };
      call.ms = ms;
      byId.set(id, call);
      opts.timers.push(call);
      return id;
    };
    w.clearTimeout = (id) => {
      const call = byId.get(id);
      byId.delete(id);
      if (call && opts.timers.indexOf(call) >= 0) opts.timers.splice(opts.timers.indexOf(call), 1);
    };
  }
  const box = add(doc, doc.body, "div", { "data-scan": "" });
  add(doc, box, "p", { "data-method": "" });
  const consent = add(doc, box, "div", { "data-consent": "" });
  consent.hidden = true;
  const agree = add(doc, consent, "button", { "data-agree": "" });
  const tool = add(doc, box, "div", { "data-tool": "" });
  tool.hidden = true;
  add(doc, tool, "p", { "data-pair": "" });
  const cam = add(doc, tool, "div", { "data-cam": "" });
  cam.hidden = true;
  const video = add(doc, cam, "video");
  video.play = () => Promise.resolve();
  const camStop = add(doc, cam, "button", { "data-camera-stop": "" });
  const camButton = add(doc, tool, "button", { "data-camera": "" });
  camButton.hidden = true;
  const camNote = add(doc, tool, "span", { "data-cam-note": "" });
  const form = add(doc, tool, "form");
  const input = add(doc, form, "input");
  const result = add(doc, tool, "div", { "data-result": "" });
  const revoke = add(doc, tool, "button", { "data-revoke": "" });
  if (opts.before) opts.before(w);
  w.run("scan-core.js");
  w.run("scan.js");
  const submit = async (code) => { input.value = code; form.dispatch("submit"); await flush(); };
  const offCalls = () => calls.filter((c) => c[0].indexOf(OFF) === 0);
  const hits = () => calls.filter((c) => c[0].indexOf(HIT) === 0).map((c) => c[0].slice(HIT.length));
  return { w, doc, calls, offCalls, hits, consent, agree, tool, cam, video, camStop, camButton, camNote, form, input,
           result, revoke, submit };
}

/* Поиск в шапке, как в base.html: поле #q; события input записываются в state.inputs. */
function headerSearch(state) {
  return (w) => {
    const doc = w.document;
    const q = add(doc, add(doc, doc.body, "form", { class: "search" }), "input", { id: "q" });
    q.dispatchEvent = (ev) => q.dispatch(ev.type, ev);
    q.addEventListener("input", () => state.inputs.push(q.value));
    w.Event = Event;
    state.q = q;
  };
}

function links(el) { return el.querySelectorAll("a").map((a) => [a.textContent, a.getAttribute("href")]); }
function tags(el) { return el.querySelectorAll("span.tag").map((s) => [s.className, s.textContent]); }

test("scan: до согласия нет ни одного запроса; согласие открывает сканер и запоминается", () => {
  const storage = {};
  const p = page({ storage });
  assert.equal(p.consent.hidden, false);
  assert.equal(p.tool.hidden, true);
  assert.equal(p.calls.length, 0);
  p.agree.click();
  assert.equal(p.consent.hidden, true);
  assert.equal(p.tool.hidden, false);
  assert.equal(storage["scan-consent"], "1");
  assert.equal(p.offCalls().length, 0);
});

test("scan: согласие из прошлого визита — сканер открыт сразу; без хранилища согласие действует до конца визита", () => {
  const again = page({ storage: { "scan-consent": "1" } });
  assert.equal(again.tool.hidden, false);
  assert.equal(again.consent.hidden, true);
  const priv = page({ storage: null });
  assert.equal(priv.consent.hidden, false);
  priv.agree.click();
  assert.equal(priv.tool.hidden, false);
});

test("scan: ручной ввод — бренд, владельцы со ссылками, страница бренда; запрос без cookie и адреса страницы", async () => {
  const p = page({ storage: { "scan-consent": "1" } });
  const ev = p.form.dispatch("submit", {});
  assert.equal(ev.defaultPrevented, true);
  await p.submit(" 4607042 438776 ");
  // объекты из vm-контекста — другой «мир»: сравниваются по содержимому, а не deepEqual
  assert.equal(JSON.stringify(p.offCalls()), JSON.stringify([[OFF + DOBRYY + ".json?fields=code,brands,product_name",
                                                              { credentials: "omit", referrerPolicy: "no-referrer" }]]));
  const text = p.result.textContent;
  assert.match(text, /«Добрый»/);
  assert.match(text, /Группа правообладателя знака: Coca-Cola HBC AG, АО «Мултон»/);
  assert.match(text, /Open Food Facts: «Нектар апельсиновый», марка «Добрый»/);
  assert.match(text, /соки, нектары, морсы; газированные напитки/);
  assert.match(text, /владелец может быть другим/);
  assert.deepEqual(links(p.result), [["Coca-Cola HBC AG", "/group/ch-x/"], ["Вся цепочка владения", "/brand/dobryy/"],
                                     ["Это другой товар", "/explore/"]]);
  // оговорки ответа — как на карточке бренда: дата есть, свежая цепочка от знака — без «устарело» и «по производителю»
  assert.deepEqual(tags(p.result), [["tag asof", "По данным на 1 октября 2026"]]);
});

test("scan: оговорки карточки — «по данным на», «устарело», «по производителю» — у каждой марки ответа", async () => {
  const p = page({ storage: { "scan-consent": "1" } });
  await p.submit(PRESIDENT);
  p.result.querySelectorAll("button")[0].click();
  assert.deepEqual(tags(p.result), [["tag asof", "По данным на 2 марта 2025"], ["tag stale", "устарело"],
                                    ["tag", "по производителю"], ["tag", "совместное владение"]]);
  await p.submit("4600494600579");  // ни даты, ни цепочки — оговорок нет
  assert.deepEqual(tags(p.result), []);
});

test("scan: тёзки — под одним названием несколько марок, у каждой своя страница и владелец", async () => {
  const p = page({ storage: { "scan-consent": "1" } });
  await p.submit(PRESIDENT);
  const text = p.result.textContent;
  assert.match(text, /Выберите марку с упаковки/);
  assert.match(text, /President \(гигиена и уход\) — личная гигиена/);
  assert.match(text, /Open Food Facts: «Зубная паста», марка «President»/);
  assert.doesNotMatch(text, /Lactalis/);
  p.result.querySelectorAll("button")[1].click();
  assert.match(p.result.textContent, /Владелец пока не установлен/);
  assert.deepEqual(links(p.result), [["Вся цепочка владения", "/brand/president-hygiene/"], ["Это другой товар", "/explore/"]]);
  assert.deepEqual(p.hits(), ["o=open&cam=no", "o=found&via=manual"]);
});

test("scan: отзыв в другой вкладке отменяет запрос и запрещает следующую отправку", async () => {
  const storage = { "scan-consent": "1" }, late = deferred();
  let signal;
  const first = page({ storage });
  const second = page({ storage, before: (w) => { w.AbortController = AbortController; },
                        off: (_code, init) => { signal = init.signal; return late.promise; } });
  await second.submit(DOBRYY);
  first.revoke.click();
  second.w.dispatch("storage", { key: "scan-consent" });
  assert.equal(signal.aborted, true);
  await second.submit(PRESIDENT);
  assert.equal(second.tool.hidden, true);
  assert.equal(second.offCalls().length, 1);
});

test("scan: позднее разрешение камеры в фоновой вкладке сразу закрывает поток", async () => {
  const permission = deferred();
  let stopped = 0;
  const p = page({ storage: { "scan-consent": "1" }, before: (w) => {
    w.navigator = { mediaDevices: { getUserMedia: () => permission.promise } };
    w.BarcodeDetector = class { static getSupportedFormats() { return Promise.resolve(["ean_13"]); } };
  } });
  await flush();
  p.camButton.click();
  p.doc.hidden = true;
  p.doc.dispatch("visibilitychange");
  permission.resolve({ getTracks: () => [{ stop: () => stopped++ }] });
  await flush();
  assert.equal(stopped, 1);
  assert.equal(p.cam.hidden, true);
  assert.equal(p.video.srcObject, null);
});

test("scan: неверный код к Open Food Facts не уходит", async () => {
  const p = page({ storage: { "scan-consent": "1" } });
  await p.submit("4607042438777");
  await p.submit("12345");
  assert.equal(p.offCalls().length, 0);
  assert.equal(p.hits().join(), "o=open&cam=no");
  assert.match(p.result.textContent, /не похоже на штрихкод/);
});

test("scan: бренда нет на сайте, марка не указана, код неизвестен, владелец не установлен — разные ответы", async () => {
  const p = page({ storage: { "scan-consent": "1" } });
  await p.submit("86946247");
  assert.match(p.result.textContent, /^Марка не определена однозначно\. Проверьте название «Pepsi»/);
  await p.submit("036000291452");
  assert.match(p.result.textContent, /^Марка не указана\. Open Food Facts знает этот товар \(«Салфетки»\), но марка у него не указана/);
  await p.submit("4601512006724");
  assert.match(p.result.textContent, /^Штрихкод не найден\. Open Food Facts не знает штрихкод 4601512006724/);
  await p.submit("4607042438777");
  assert.match(p.result.textContent, /^Код не распознан\. Неверная контрольная сумма/);
  await p.submit("4600494600579");
  assert.match(p.result.textContent, /«Пустой»/);
  assert.match(p.result.textContent, /Владелец пока не установлен/);
  assert.equal(p.offCalls().length, 4);
});

test("scan: ответ запоминается — тот же код второй раз не спрашивается; сбой не запоминается", async () => {
  let fail = true;
  const p = page({ storage: { "scan-consent": "1" },
                   off: (code) => (fail ? Promise.reject(new Error("сеть")) : answer(200, PRODUCTS[code])) });
  await p.submit(DOBRYY);
  assert.match(p.result.textContent, /Не удалось получить ответ/);
  fail = false;
  await p.submit(DOBRYY);
  assert.match(p.result.textContent, /«Добрый»/);
  await p.submit(DOBRYY);
  assert.equal(p.offCalls().length, 2);
  assert.match(p.result.textContent, /«Добрый»/);
});

test("scan: ответ сервера не 200 и не 404 — сбой, а не «код неизвестен»", async () => {
  const p = page({ storage: { "scan-consent": "1" }, off: () => answer(429, {}) });
  await p.submit(DOBRYY);
  assert.match(p.result.textContent, /Не удалось получить ответ/);
});

test("scan: зависший запрос не держит сканер — новый код ищется сразу, запоздалый ответ прежнего не показывается", async () => {
  const late = deferred(), timers = [];
  const p = page({ storage: { "scan-consent": "1" }, timers,
                   off: (code) => (code === DOBRYY ? late.promise : known(code)) });
  await p.submit(DOBRYY);
  assert.match(p.result.textContent, /Ищем 4607042438776/);
  await p.submit("86946247");
  assert.match(p.result.textContent, /Проверьте название «Pepsi»/);
  late.resolve({ ok: true, status: 200, json: () => Promise.resolve(PRODUCTS[DOBRYY]) });
  await flush();
  assert.match(p.result.textContent, /Pepsi/);
  assert.deepEqual(p.hits(), ["o=open&cam=no", "o=unknown_brand&via=manual"]);  // отменённая попытка не отмечается
  assert.equal(timers.length, 0);  // сроки ожидания сняты
});

test("scan: Open Food Facts не отвечает — по сроку запрос отменяется, сбой и кнопка «Попробовать ещё раз»", async () => {
  const timers = [], signals = [];
  let hang = true;
  const p = page({ storage: { "scan-consent": "1" }, timers,
                   before: (w) => { w.AbortController = AbortController; },
                   off: (code, init) => { signals.push(init.signal); return hang ? new Promise(() => {}) : known(code); } });
  await p.submit(DOBRYY);
  assert.match(p.result.textContent, /Ищем/);
  assert.equal(signals[0].aborted, false);
  assert.ok(timers.length > 0 && timers.every((t) => t.ms >= 5000 && t.ms <= 20000));
  while (timers.length) timers.shift()();
  await flush();
  assert.equal(signals[0].aborted, true);
  assert.match(p.result.textContent, /^Сбой связи\. Не удалось получить ответ/);
  assert.deepEqual(p.hits(), ["o=open&cam=no", "o=error&via=manual"]);
  hang = false;
  p.result.querySelector("button").click();
  await flush();
  assert.match(p.result.textContent, /«Добрый»/);
  assert.deepEqual(p.hits(), ["o=open&cam=no", "o=error&via=manual", "o=found&via=manual"]);
});

test("scan: без AbortController срок ожидания тоже действует; зависший индекс сайта загружается заново", async () => {
  const timers = [];
  let indexCalls = 0;
  const p = page({ storage: { "scan-consent": "1" }, timers,
                   index: () => (++indexCalls === 1 ? new Promise(() => {}) : answer(200, INDEX)) });
  await p.submit(DOBRYY);
  while (timers.length) timers.shift()();
  await flush();
  assert.match(p.result.textContent, /Не удалось получить ответ/);
  await p.submit(DOBRYY);
  assert.match(p.result.textContent, /«Добрый»/);
  assert.equal(indexCalls, 2);
});

test("scan: не нашли — форма поиска по названию с маркой из ответа; отправка ведёт в поиск шапки", async () => {
  const state = { inputs: [] };
  const p = page({ storage: { "scan-consent": "1" }, before: headerSearch(state) });
  await p.submit("86946247");
  const byName = p.result.querySelector("form");
  assert.equal(byName.querySelector("input").value, "Pepsi");
  const ev = byName.dispatch("submit");
  assert.equal(ev.defaultPrevented, true);
  assert.equal(state.q.value, "Pepsi");
  assert.equal(p.doc.activeElement, state.q);
  assert.deepEqual(state.inputs, ["Pepsi"]);   // поиск шапки запущен своим событием input
  // марки нет — поле пустое; код неизвестен — форма тоже есть; бренд найден — формы нет
  await p.submit("036000291452");
  assert.equal(p.result.querySelector("form").querySelector("input").value, "");
  await p.submit("4601512006724");
  assert.ok(p.result.querySelector("form"));
  await p.submit(DOBRYY);
  assert.equal(p.result.querySelector("form"), null);
  assert.deepEqual(p.hits(), ["o=open&cam=no", "o=unknown_brand&via=manual", "o=no_brand&via=manual",
                              "o=unknown_code&via=manual", "o=found&via=manual"]);
});

test("scan: поля поиска на странице нет — вместо формы ссылка на каталог брендов", async () => {
  const p = page({ storage: { "scan-consent": "1" } });
  await p.submit("86946247");
  assert.equal(p.result.querySelector("form"), null);
  assert.deepEqual(links(p.result).filter((l) => l[1] === "/explore/").length, 1);
});

test("scan: кнопка «Выключить камеру» останавливает её, кадры больше не проверяются", async () => {
  const state = {}, timers = [];
  const p = page({ storage: { "scan-consent": "1" }, timers, before: camera(["ean_13"], [], state) });
  await flush();
  p.camButton.click();
  await flush();
  assert.equal(p.cam.hidden, false);
  assert.equal(timers.length, 1);
  p.camStop.click();
  assert.equal(state.stopped, true);
  assert.equal(p.cam.hidden, true);
  assert.equal(p.camButton.hidden, false);
  assert.equal(timers.length, 0);
  assert.deepEqual(p.hits(), ["o=open&cam=yes"]);  // остановка не отмечается
});

test("scan: «Отозвать согласие» — запись согласия удалена, камера и поиск остановлены, снова экран согласия", async () => {
  const storage = { "scan-consent": "1" }, state = {}, timers = [], late = deferred();
  const p = page({ storage, timers, off: () => late.promise,
                   before: (w) => { w.localStorage.removeItem = (k) => { delete storage[k]; }; camera(["ean_13"], [], state)(w); } });
  await flush();
  p.camButton.click();
  await flush();
  await p.submit(DOBRYY);
  p.revoke.click();
  assert.equal("scan-consent" in storage, false);
  assert.equal(state.stopped, true);
  assert.equal(p.cam.hidden, true);
  assert.equal(p.consent.hidden, false);
  assert.equal(p.tool.hidden, true);
  assert.equal(p.result.textContent, "");
  late.resolve({ ok: true, status: 200, json: () => Promise.resolve(PRODUCTS[DOBRYY]) });
  await flush();
  assert.equal(p.result.textContent, "");          // ответ отменённого поиска не показан
  assert.equal(timers.length, 0);
  assert.deepEqual(p.hits(), ["o=open&cam=yes"]);
  p.agree.click();
  assert.equal(storage["scan-consent"], "1");
  assert.equal(p.tool.hidden, false);
});

test("scan: согласие отозвано, пока браузер спрашивал разрешение на камеру, — камера не включается", async () => {
  const state = { wait: deferred() }, timers = [];
  const p = page({ storage: { "scan-consent": "1" }, timers, before: camera(["ean_13"], [[{ rawValue: DOBRYY }]], state) });
  await flush();
  p.camButton.click();
  p.revoke.click();
  state.wait.resolve();
  await flush();
  assert.equal(state.stopped, true);
  assert.equal(p.cam.hidden, true);
  assert.equal(timers.length, 0);
  assert.equal(p.offCalls().length, 0);
});

test("scan: отозвать согласие можно и без хранилища — экран согласия возвращается", () => {
  const p = page({ storage: null });
  p.agree.click();
  p.revoke.click();
  assert.equal(p.consent.hidden, false);
  assert.equal(p.tool.hidden, true);
});

test("scan: счётчик — отметка своему сайту об открытии сканера и об исходе каждого поиска, без штрихкода", async () => {
  const p = page({ storage: { "scan-consent": "1" } });
  await flush();
  await p.submit(DOBRYY);
  await p.submit(DOBRYY);            // ответ из памяти страницы — не новое сканирование
  await p.submit("86946247");
  await p.submit("4601512006724");
  assert.deepEqual(p.hits(), ["o=open&cam=no", "o=found&via=manual", "o=unknown_brand&via=manual",
                              "o=unknown_code&via=manual"]);
  const sent = p.calls.filter((c) => c[0].indexOf(HIT) === 0);
  assert.equal(JSON.stringify(sent[0][1]), JSON.stringify({ credentials: "same-origin", cache: "no-store" }));
  assert.equal(sent.some((c) => /\d{8}/.test(c[0])), false);
  const down = page({ storage: { "scan-consent": "1" }, off: () => Promise.reject(new Error("сеть")) });
  await down.submit(DOBRYY);
  assert.deepEqual(down.hits(), ["o=open&cam=no", "o=error&via=manual"]);
});

test("scan: сбой самого счётчика сканеру не мешает", async () => {
  const p = page({ storage: { "scan-consent": "1" } });
  const real = p.w.fetch;
  p.w.fetch = (url, init) => (url.indexOf(HIT) === 0 ? Promise.reject(new Error("нет связи")) : real(url, init));
  await p.submit(DOBRYY);
  assert.match(p.result.textContent, /«Добрый»/);
});

/* Камера: BarcodeDetector с форматами formats; detect отдаёт по одному ответу из frames. */
function camera(formats, frames, state) {
  return (w) => {
    w.BarcodeDetector = class {
      constructor(init) { state.formats = init.formats; }
      static getSupportedFormats() { return Promise.resolve(formats); }
      detect() { return Promise.resolve(frames.shift() || []); }
    };
    w.navigator = { mediaDevices: { getUserMedia: (constraints) => {
      state.constraints = constraints;
      if (state.denied) return Promise.reject(new Error("NotAllowedError"));
      const s = { getTracks: () => [{ stop: () => { state.stopped = true; } }] };
      return state.wait ? state.wait.promise.then(() => s) : Promise.resolve(s);
    } } };
  };
}

test("scan: камера — первый верный код выключает её и уходит на поиск; мусор с кадра пропускается", async () => {
  const state = {}, timers = [];
  const frames = [[], [{ rawValue: "12345" }], [{ rawValue: DOBRYY }]];
  const p = page({ storage: { "scan-consent": "1" }, timers, before: camera(["qr_code", "ean_13", "ean_8"], frames, state) });
  await flush();
  assert.equal(p.camButton.hidden, false);
  assert.equal(state.formats.join(), "ean_13,ean_8");
  p.camButton.click();
  await flush();
  assert.equal(JSON.stringify(state.constraints), JSON.stringify({ video: { facingMode: "environment" }, audio: false }));
  assert.equal(p.cam.hidden, false);
  assert.equal(p.camButton.hidden, true);
  for (let i = 0; i < 3; i++) { timers.shift()(); await flush(); }
  assert.equal(state.stopped, true);
  assert.equal(p.cam.hidden, true);
  assert.equal(p.camButton.hidden, false);
  assert.equal(p.input.value, DOBRYY);
  assert.match(p.result.textContent, /«Добрый»/);
  assert.equal(timers.length, 0);
  assert.deepEqual(p.hits(), ["o=open&cam=yes", "o=found&via=camera"]);
});

test("scan: камера — UPC-E разворачивается в UPC-A и спрашивается им; EAN-8 с той же длиной — по своей сумме", async () => {
  const state = {}, timers = [];
  const frames = [[{ rawValue: "04252614", format: "ean_8" }], [{ rawValue: "04252614", format: "upc_e" }]];
  const p = page({ storage: { "scan-consent": "1" }, timers, before: camera(["ean_13", "ean_8", "upc_a", "upc_e"], frames, state) });
  await flush();
  p.camButton.click();
  await flush();
  timers.shift()();   // как EAN-8 код неверен — камера ищет дальше
  await flush();
  assert.equal(p.offCalls().length, 0);
  timers.shift()();
  await flush();
  assert.equal(p.offCalls().map((c) => c[0].slice(OFF.length).split(".")[0]).join(), "042100005264");
  assert.equal(p.input.value, "042100005264");
  assert.match(p.result.textContent, /«Добрый»/);
});

test("scan: ручной ввод восьми цифр — UPC-E с неверной суммой EAN-8 сразу как UPC-A; верный в обеих — EAN-8, затем UPC-A",
     async () => {
  const p = page({ storage: { "scan-consent": "1" } });
  await p.submit("04252614");
  assert.match(p.result.textContent, /«Добрый»/);
  await p.submit("06543273");   // EAN-8 06543273 Open Food Facts не знает — вторая попытка UPC-A
  assert.match(p.result.textContent, /Проверьте название «Pepsi»/);
  await p.submit("86946247");   // EAN-8, который знают, — второй попытки нет
  assert.deepEqual(p.offCalls().map((c) => c[0].slice(OFF.length).split(".")[0]),
                   ["042100005264", "06543273", "065432000073", "86946247"]);
  assert.deepEqual(p.hits(), ["o=open&cam=no", "o=found&via=manual", "o=unknown_brand&via=manual",
                              "o=unknown_brand&via=manual"]);
});

test("scan: браузер не распознаёт штрихкоды или доступ к камере запрещён — подсказка про ручной ввод", async () => {
  const none = page({ storage: { "scan-consent": "1" } });
  await flush();
  assert.equal(none.camButton.hidden, true);
  assert.match(none.camNote.textContent, /введите цифры под штрихкодом/);
  const qrOnly = page({ storage: { "scan-consent": "1" }, before: camera(["qr_code"], [], {}) });
  await flush();
  assert.equal(qrOnly.camButton.hidden, true);
  assert.match(qrOnly.camNote.textContent, /введите цифры под штрихкодом/);
  const state = { denied: true };
  const denied = page({ storage: { "scan-consent": "1" }, timers: [], before: camera(["ean_13"], [], state) });
  await flush();
  denied.camButton.click();
  await flush();
  assert.equal(denied.cam.hidden, true);
  assert.equal(denied.camButton.hidden, false);
  assert.match(denied.camNote.textContent, /Камера недоступна/);
});


test("чужой код не запоминается, а исправление номера отменяет запрос и повтор", async () => {
  const wait = deferred();
  let calls = 0;
  const p = page({ storage: { "scan-consent": "1" }, off: () => ++calls === 1 ?
    answer(200, { status: 1, product: { code: DOBRYY, brands: "Добрый" } }) : wait.promise });
  await p.submit(PRESIDENT);
  assert.match(p.result.textContent, /Попробовать/);
  const retry = p.result.querySelector("button");
  p.input.value = DOBRYY;
  p.input.dispatch("input");
  retry.click();
  assert.equal(calls, 1);
  await p.submit(PRESIDENT);
  assert.equal(calls, 2);
  p.input.value = DOBRYY;
  p.input.dispatch("input");
  wait.resolve(await known(PRESIDENT));
  await flush();
  assert.equal(p.result.textContent, "");
  assert.equal(p.hits().some((h) => h.includes("o=found")), false);
});

test("сравнение запоминает только марку до отзыва и принимает эквивалентный UPC", async () => {
  const p = page({ storage: { "scan-consent": "1" }, off: (code) => code === DOBRYY ? known(code) :
    answer(200, { status: 1, product: { code: "0036000291452", brands: "Пустой" } }) });
  await p.submit(DOBRYY);
  p.result.querySelector("button").click();
  await p.submit("036000291452");
  assert.ok(links(p.result).some(([, u]) => u === "/compare/#a=dobryy&b=pustoy"));
  p.revoke.click();
  p.agree.click();
  await p.submit("036000291452");
  assert.equal(links(p.result).some(([, u]) => u.includes("compare")), false);
  p.input.value = "ABC";
  p.input.dispatch("input");
  assert.equal(p.result.textContent, "");
  await p.submit("ABC");
  assert.match(p.result.textContent, /посторонние символы/);
});


test("возможности камеры видны до согласия без запроса доступа и счётчика", async () => {
  const state = {};
  const p = page({before: camera(["qr_code"], [], state)});
  await flush();
  assert.match(p.doc.querySelector("[data-method]").textContent, /ручной ввод/);
  assert.deepEqual(p.calls, []);
  assert.equal(state.constraints, undefined);
});
