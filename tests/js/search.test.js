// Общий поиск в шапке (static/search.js) на минимальном DOM: поздняя загрузка индекса, состояния выдачи.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { browser, deferred, flush, response } = require("./fake-dom.js");

const INDEX = [{ id: 1, t: "b", n: "Добрый", u: "/brand/dobryy/" }, { id: 2, t: "b", n: "Rich", u: "/brand/rich/" }];

function page(fetch) {
  const w = browser({ fetch: fetch || (() => response(INDEX)) });
  w.MiniSearch = class {
    addAll(docs) { this.docs = docs; }
    search(q) {
      return this.docs.filter((d) => d.n.toLowerCase().indexOf(q.toLowerCase()) === 0)
        .map((d) => Object.assign({ score: 1 }, d));
    }
  };
  const doc = w.document;
  const form = doc.body.appendChild(doc.createElement("form"));
  const input = form.appendChild(doc.createElement("input"));
  // разметка — как в _macros.html::search_form
  input.setAttribute("id", "q");
  input.setAttribute("aria-expanded", "false");
  input.form = form;
  const list = form.appendChild(doc.createElement("ul"));
  list.setAttribute("id", "q-results");
  list.hidden = true;
  w.run("search.js");
  return { w, doc, form, input, list };
}
async function typeIn(input, value) {
  input.focus();
  input.dispatch("focus");
  input.value = value;
  input.dispatch("input");
  await flush();
}

for (const [name, act] of [
  ["очистка поля", (input) => { input.value = ""; input.dispatch("input"); }],
  ["Escape", (input) => input.dispatch("keydown", { key: "Escape" })],
  ["уход фокуса", (input) => input.dispatch("blur")]
]) {
  test("поиск: " + name + " до загрузки индекса отменяет показ поздней выдачи", async () => {
    const load = deferred();
    const p = page(() => load.promise);
    await typeIn(p.input, "Доб");
    act(p.input);
    load.resolve({ ok: true, status: 200, json: () => Promise.resolve(INDEX) });
    await flush();
    assert.equal(p.list.hidden, true);
    assert.equal(p.list.querySelectorAll("li[role]").length, 0);
    assert.equal(p.input.getAttribute("aria-expanded"), "false");
    p.form.dispatch("submit");
    assert.equal(p.w.location.href, "", "Enter после отмены не уводит со страницы");
  });
}

test("поиск: состояния — загрузка, найдено, ничего, ошибка с повтором; пустое поле — без состояния", async () => {
  let calls = 0;
  const load = deferred();
  const p = page(() => (++calls === 1 ? load.promise : response(INDEX)));
  const status = p.form.querySelector("p[aria-live]");
  await typeIn(p.input, "Ri");
  assert.equal(status.textContent, "Загружаем поиск…");
  load.reject(new Error("сеть"));
  await flush();
  assert.match(status.textContent, /^Не удалось загрузить поиск\./);
  assert.ok(status.querySelectorAll("a[href]").some((a) => a.href === "/explore/"));
  const retry = status.querySelectorAll("button").filter((b) => b.textContent === "Повторить")[0];
  retry.click();
  await flush();
  assert.equal(calls, 2);
  assert.equal(p.doc.activeElement, p.input);
  assert.equal(status.textContent, "Найдено вариантов: 1");
  assert.ok(status.classList.contains("sr"));
  assert.equal(p.list.hidden, false);
  await typeIn(p.input, "Zz");
  assert.match(status.textContent, /^Ничего не найдено\./);
  assert.equal(p.list.hidden, true);
  await typeIn(p.input, "");
  assert.equal(status.textContent, "");
});

test("поиск: поле изменилось, пока грузился индекс, — показывается выдача по новому запросу", async () => {
  const load = deferred();
  const p = page(() => load.promise);
  await typeIn(p.input, "Доб");
  await typeIn(p.input, "Ri");
  load.resolve({ ok: true, status: 200, json: () => Promise.resolve(INDEX) });
  await flush();
  assert.deepEqual(p.list.querySelectorAll("li[role]").map((li) => li.textContent), ["БрендRich"]);
});


test("точная компания опережает группы до ограничения выдачи и после возврата фокуса", async () => {
  const docs = Array.from({length: 12}, (_, id) => ({ id, t: "g", n: "АО Тандер " + id, u: "/group/" + id }));
  docs.push({ id: 12, t: "o", n: "АО Тандер", u: "/company/1/" });
  const p = page(() => response(docs));
  await typeIn(p.input, "АО Тандер");
  p.input.dispatch("keydown", { key: "Escape" });
  p.input.dispatch("focus");
  await flush();
  p.form.dispatch("submit");
  assert.equal(p.w.location.href, "/company/1/");
});
