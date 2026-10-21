// «Поделиться результатом» (static/share.js): копирование ссылки и справки, запасной путь, системное меню отправки.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { browser, flush } = require("./fake-dom.js");

const URL_ = "https://ktovladeet.ru/brand/dobryy/";
const TEXT = "«Добрый»: верхний владелец — Coca-Cola HBC AG.\nПо данным на 01.10.2026.";

/* Страница с блоком действий, как его собирает шаблон: текст справки — в data-атрибуте, блок скрыт. */
function page(nav) {
  const w = browser({ pathname: "/brand/dobryy/" });
  if (nav) w.navigator = nav;
  const doc = w.document;
  const box = doc.createElement("div");
  box.className = "share-actions";
  box.setAttribute("data-share-url", URL_);
  box.setAttribute("data-share-title", "Кому принадлежит «Добрый»");
  box.setAttribute("data-share-text", TEXT);
  box.hidden = true;
  doc.body.appendChild(box);
  w.run("share.js");
  const button = (label) => box.querySelectorAll("button").filter((b) => b.textContent === label)[0];
  return { w, doc, box, button, status: box.querySelector("span.share-status") };
}

test("share: кнопки появляются со скриптом; итог копирования объявляется через aria-live", async () => {
  const copied = [];
  const p = page({ clipboard: { writeText: (t) => { copied.push(t); return Promise.resolve(); } } });
  assert.equal(p.box.hidden, false);
  assert.equal(p.status.getAttribute("aria-live"), "polite");
  assert.equal(p.button("Отправить…"), undefined, "без navigator.share системного меню нет");
  p.button("Скопировать ссылку").click();
  await flush();
  assert.deepEqual(copied, [URL_]);
  assert.equal(p.status.textContent, "Ссылка скопирована.");
  p.button("Скопировать справку").click();
  await flush();
  assert.deepEqual(copied, [URL_, TEXT]);
  assert.equal(p.status.textContent, "Справка скопирована.");
});

test("share: без Clipboard API или при отказе — поле с текстом, выделенное для ручного копирования", async () => {
  const p = page({ clipboard: { writeText: () => Promise.reject(new Error("запрещено")) } });
  p.button("Скопировать справку").click();
  await flush();
  const field = p.status.querySelector("textarea");
  assert.equal(field.value, TEXT);
  assert.equal(field.selected, true);
  assert.equal(p.doc.activeElement, field);
  assert.match(p.status.textContent, /Скопируйте справку из поля/);
  const bare = page(null);
  bare.button("Скопировать ссылку").click();
  await flush();
  assert.equal(bare.status.querySelector("input").value, URL_);
  assert.match(bare.status.textContent, /Скопируйте адрес из поля/);
});

test("share: системное меню — только по нажатию; отмена молчит, сбой даёт запасное копирование", async () => {
  const calls = [];
  let answer = () => Promise.resolve();
  const p = page({ share: (data) => { calls.push(data); return answer(); } });
  assert.equal(calls.length, 0, "меню не открывается само");
  p.button("Отправить…").click();
  await flush();
  // объект из vm-контекста — сравнение по содержимому
  assert.deepEqual(JSON.parse(JSON.stringify(calls)), [{ title: "Кому принадлежит «Добрый»", text: TEXT, url: URL_ }]);
  answer = () => Promise.reject(Object.assign(new Error("отменено"), { name: "AbortError" }));
  p.button("Отправить…").click();
  await flush();
  assert.equal(p.status.textContent, "");
  answer = () => Promise.reject(new Error("не поддерживается"));
  p.button("Отправить…").click();
  await flush();
  assert.equal(p.status.querySelector("textarea").value, TEXT);  // в справке ссылка уже есть
});
