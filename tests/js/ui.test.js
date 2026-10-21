// ui.js на минимальном DOM (tests/js/fake-dom.js): тема из localStorage, кнопка темы, вкладки из заголовков панелей.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { browser } = require("./fake-dom.js");

function add(doc, parent, tag, attrs, text) {
  const e = doc.createElement(tag);
  Object.keys(attrs || {}).forEach((k) => (k === "class" ? (e.className = attrs[k]) : e.setAttribute(k, attrs[k])));
  if (text !== undefined) e.textContent = text;
  return parent.appendChild(e);
}

function page(storage) {
  const w = browser({ storage });
  const doc = w.document;
  const button = add(doc, doc.body, "button", { class: "theme" });
  button.hidden = true;
  return { w, doc, button, root: doc.documentElement };
}

test("ui: сохранённая тёмная тема применяется при загрузке скрипта, кнопка возвращает светлую", () => {
  const storage = { theme: "dark" };
  const { w, button, root } = page(storage);
  w.run("ui.js");
  assert.equal(root.getAttribute("data-theme"), "dark");
  assert.equal(button.hidden, false);
  assert.equal(button.getAttribute("aria-pressed"), "true");
  button.click();
  assert.equal(root.getAttribute("data-theme"), null);
  assert.equal(storage.theme, "light");
  assert.equal(button.getAttribute("aria-pressed"), "false");
});

test("ui: без сохранённого выбора тема светлая; кнопка включает тёмную и запоминает её", () => {
  const storage = {};
  const { w, button, root } = page(storage);
  w.run("ui.js");
  assert.equal(root.getAttribute("data-theme"), null);
  button.click();
  assert.equal(root.getAttribute("data-theme"), "dark");
  assert.equal(storage.theme, "dark");
});

test("ui: хранилище недоступно (приватный режим) — тема переключается без ошибки", () => {
  const { w, button, root } = page(null);
  w.run("ui.js");
  button.click();
  assert.equal(root.getAttribute("data-theme"), "dark");
});

test("ui: вкладки собираются из заголовков панелей, видна одна панель", () => {
  const { w, doc } = page({});
  const box = add(doc, doc.body, "section", { "data-tabs": "" });
  add(doc, box, "h2", {}, "Крупные владельцы");
  const panes = ["Крупнейшие", "Международные", "Российские"].map((name) => {
    const pane = add(doc, box, "div", { "data-pane": "" });
    add(doc, pane, "h3", { class: "pane-title" }, name);
    return pane;
  });
  w.run("ui.js");
  const bar = box.querySelector(".tabs");
  assert.equal(box.children.indexOf(bar), box.children.indexOf(panes[0]) - 1, "кнопки стоят перед первой панелью");
  const buttons = bar.querySelectorAll("button");
  assert.deepEqual(buttons.map((b) => b.textContent), ["Крупнейшие", "Международные", "Российские"]);
  assert.deepEqual(panes.map((p) => p.hidden), [false, true, true]);
  assert.deepEqual(panes.map((p) => p.querySelector(".pane-title").hidden), [true, true, true]);
  buttons[1].click();
  assert.deepEqual(panes.map((p) => p.hidden), [true, false, true]);
  assert.deepEqual(buttons.map((b) => b.getAttribute("aria-selected")), ["false", "true", "false"]);
});

test("ui: вкладка и её панель связаны для скринридера (tab — tabpanel)", () => {
  const { w, doc } = page({});
  const boxes = [0, 1].map(() => {
    const box = add(doc, doc.body, "section", { "data-tabs": "" });
    ["Первая", "Вторая"].forEach((name) => add(doc, add(doc, box, "div", { "data-pane": "" }), "h3", { class: "pane-title" }, name));
    return box;
  });
  w.run("ui.js");
  const ids = [];
  boxes.forEach((box) => {
    const buttons = box.querySelectorAll("button.tab");
    box.querySelectorAll("div[data-pane]").forEach((pane, i) => {
      assert.equal(pane.getAttribute("role"), "tabpanel");
      assert.equal(buttons[i].getAttribute("aria-controls"), pane.id);
      assert.equal(pane.getAttribute("aria-labelledby"), buttons[i].id);
      ids.push(pane.id, buttons[i].id);
    });
  });
  assert.equal(new Set(ids).size, 8, "id вкладок и панелей не повторяются между блоками страницы");
});

test("ui: вкладки — roving tabindex, стрелки по кругу, Home и End; чужие клавиши не перехватываются", () => {
  const { w, doc } = page({});
  const box = add(doc, doc.body, "section", { "data-tabs": "" });
  const panes = ["Первая", "Вторая", "Третья"].map((name) => {
    const pane = add(doc, box, "div", { "data-pane": "" });
    add(doc, pane, "h3", { class: "pane-title" }, name);
    return pane;
  });
  w.run("ui.js");
  const buttons = box.querySelectorAll("button.tab");
  const state = () => ({ tabindex: buttons.map((b) => b.getAttribute("tabindex")), hidden: panes.map((p) => p.hidden),
                         focus: buttons.indexOf(doc.activeElement) });
  const press = (i, key) => buttons[i].dispatch("keydown", { key });
  assert.deepEqual(state().tabindex, ["0", "-1", "-1"], "в ряд вкладок Tab попадает один раз — на выбранную");

  assert.ok(press(0, "ArrowRight").defaultPrevented);
  assert.deepEqual(state(), { tabindex: ["-1", "0", "-1"], hidden: [true, false, true], focus: 1 });
  press(1, "ArrowRight");
  press(2, "ArrowRight");  // с последней — на первую
  assert.equal(state().focus, 0);
  press(0, "ArrowLeft");  // с первой — на последнюю
  assert.deepEqual(state(), { tabindex: ["-1", "-1", "0"], hidden: [true, true, false], focus: 2 });
  press(2, "Home");
  assert.equal(state().focus, 0);
  press(0, "End");
  assert.deepEqual(state(), { tabindex: ["-1", "-1", "0"], hidden: [true, true, false], focus: 2 });
  assert.equal(press(2, "Tab").defaultPrevented, false);
  assert.equal(press(2, "a").defaultPrevented, false);
  buttons[0].click();
  assert.deepEqual(state().tabindex, ["0", "-1", "-1"]);
});

test("ui: одна панель остаётся без вкладок", () => {
  const { w, doc } = page({});
  const box = add(doc, doc.body, "section", { "data-tabs": "" });
  const pane = add(doc, box, "div", { "data-pane": "" });
  add(doc, pane, "h3", { class: "pane-title" }, "Напитки");
  w.run("ui.js");
  assert.equal(box.querySelector(".tabs"), null);
  assert.equal(pane.hidden, false);
  assert.equal(pane.querySelector(".pane-title").hidden, false);
});

function menuPage() {
  const { w, doc } = page({});
  const menu = add(doc, doc.body, "details", { class: "menu" });
  const summary = add(doc, menu, "summary", { class: "btn" }, "Меню");
  const link = add(doc, add(doc, menu, "nav", { class: "menu-list" }), "a", { href: "/shelf/" }, "Полка");
  const more = add(doc, doc.body, "details", { class: "nav-more" });
  add(doc, more, "summary", {}, "О проекте");
  const outside = add(doc, doc.body, "p", {}, "Текст страницы");
  const field = add(doc, doc.body, "input", { id: "q" });
  w.run("ui.js");
  return { doc, menu, summary, link, more, outside, field };
}

test("ui: меню закрывается по Escape, фокус возвращается на кнопку; закрытое меню Escape не трогает", () => {
  const { doc, menu, summary, link, more } = menuPage();
  menu.open = true;
  link.focus();
  doc.dispatch("keydown", { key: "Escape" });
  assert.equal(menu.open, false);
  assert.equal(doc.activeElement, summary);
  assert.equal(more.open, undefined, "закрытый список «О проекте» не открывается и не трогается");
  doc.activeElement = doc.body;
  doc.dispatch("keydown", { key: "Escape" });
  assert.equal(doc.activeElement, doc.body, "без открытого меню фокус не переносится");
  menu.open = true;
  doc.dispatch("keydown", { key: "Enter" });
  assert.equal(menu.open, true);
});

test("ui: щелчок мимо меню закрывает его, щелчок внутри — нет", () => {
  const { doc, menu, summary, link, outside, field } = menuPage();
  menu.open = true;
  doc.dispatch("click", { target: link });
  assert.equal(menu.open, true, "переход по пункту меню не закрывает его раньше времени");
  doc.activeElement = doc.body;  // щелчок по тексту: фокус потерян — возвращается на кнопку меню
  doc.dispatch("click", { target: outside });
  assert.equal(menu.open, false);
  assert.equal(doc.activeElement, summary);
  menu.open = true;
  field.focus();  // щелчок по полю: фокус остаётся там, куда щёлкнули
  doc.dispatch("click", { target: field });
  assert.equal(menu.open, false);
  assert.equal(doc.activeElement, field);
});

test("ui: ссылка data-focus ставит курсор в поле; без поля — обычный переход", () => {
  const { w, doc } = page({});
  const field = add(doc, doc.body, "input", { id: "q" });
  const link = add(doc, doc.body, "a", { href: "#q", "data-focus": "" }, "Найти по названию");
  const lost = add(doc, doc.body, "a", { href: "#nope", "data-focus": "" }, "Нет поля");
  w.run("ui.js");
  assert.ok(link.click().defaultPrevented);
  assert.equal(doc.activeElement, field);
  assert.equal(lost.click().defaultPrevented, false);
});
