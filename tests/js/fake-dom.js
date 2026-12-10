// Минимальный DOM для поведенческих тестов скриптов сайта (tests/js/site-ui.test.js): ровно то, что вызывают
// explore.js, compare.js, card.js, search.js и ui.js. Без зависимостей; скрипт запускается в vm-контексте как в браузере.
"use strict";
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const STATIC = path.join(__dirname, "..", "..", "src", "brands", "site", "static");

class El {
  constructor(doc, tag) {
    this.ownerDocument = doc;
    this.tagName = tag.toUpperCase();
    this.childNodes = [];
    this.parentNode = null;
    this.attrs = {};
    this.dataset = {};
    this.style = {};
    this.listeners = {};
    this.className = "";
    this.hidden = false;
    this.value = "";
    this._text = "";
    const self = this;
    this.classList = {
      add: (c) => { if (!self.classList.contains(c)) self.className = (self.className + " " + c).trim(); },
      remove: (c) => { self.className = self.className.split(/\s+/).filter((x) => x && x !== c).join(" "); },
      contains: (c) => self.className.split(/\s+/).indexOf(c) >= 0
    };
  }
  get children() { return this.childNodes.filter((n) => n.tagName !== "#TEXT"); }
  get textContent() { return this._text + this.childNodes.map((c) => c.textContent).join(""); }
  set textContent(v) {
    this.childNodes.forEach((c) => { c.parentNode = null; });
    this.childNodes = [];
    this._text = String(v);
  }
  get isConnected() {
    let n = this;
    while (n.parentNode) n = n.parentNode;
    return n === this.ownerDocument;
  }
  appendChild(c) {
    if (c.parentNode) c.remove();
    c.parentNode = this;
    this.childNodes.push(c);
    return c;
  }
  insertBefore(c, ref) {
    if (c.parentNode) c.remove();
    this.childNodes.splice(this.childNodes.indexOf(ref), 0, c);
    c.parentNode = this;
    return c;
  }
  append(...cs) { cs.forEach((c) => this.appendChild(typeof c === "string" ? this.ownerDocument.createTextNode(c) : c)); }
  after(c) {
    if (c.parentNode) c.remove();
    const p = this.parentNode;
    p.childNodes.splice(p.childNodes.indexOf(this) + 1, 0, c);
    c.parentNode = p;
  }
  remove() {
    if (!this.parentNode) return;
    this.parentNode.childNodes.splice(this.parentNode.childNodes.indexOf(this), 1);
    this.parentNode = null;
  }
  contains(n) { for (; n; n = n.parentNode) if (n === this) return true; return false; }
  setAttribute(k, v) {
    this.attrs[k] = String(v);
    if (k === "id") this.id = String(v);
    if (k.indexOf("data-") === 0) this.dataset[k.slice(5).replace(/-(\w)/g, (_, x) => x.toUpperCase())] = String(v);
  }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  removeAttribute(k) { delete this.attrs[k]; }
  addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); }
  removeEventListener(type, fn) { this.listeners[type] = (this.listeners[type] || []).filter((f) => f !== fn); }
  dispatch(type, ev) {
    ev = Object.assign({ target: this, defaultPrevented: false }, ev || {});
    ev.preventDefault = () => { ev.defaultPrevented = true; };
    (this.listeners[type] || []).slice().forEach((fn) => fn(ev));
    return ev;
  }
  dispatchEvent(ev) { this.dispatch(ev.type, ev); return true; }
  click() { return this.dispatch("click"); }
  focus() { this.ownerDocument.activeElement = this; }
  scrollIntoView(options) { this.scrollOptions = options; }
  select() { this.selected = true; }
  setSelectionRange(start, end, direction) {
    this.selectionStart = start;
    this.selectionEnd = end;
    this.selectionDirection = direction;
  }
  descendants() {
    const out = [];
    const walk = (n) => n.children.forEach((c) => { out.push(c); walk(c); });
    walk(this);
    return out;
  }
  // Селекторы вида «tag.class[attr]» через запятую — больше скриптам сайта не нужно.
  matches(sel) {
    return sel.split(",").some((one) => {
      const m = one.trim().match(/^([a-z0-9]*)((?:\.[\w-]+)*)((?:\[[\w-]+\])*)$/i);
      if (!m) throw new Error("fake-dom: селектор не поддержан: " + one);
      if (m[1] && this.tagName !== m[1].toUpperCase()) return false;
      if (m[2] && !m[2].split(".").filter(Boolean).every((c) => this.classList.contains(c))) return false;
      return (m[3].match(/[\w-]+/g) || []).every((a) => a in this.attrs || (this[a] !== undefined && this[a] !== ""));
    });
  }
  querySelectorAll(sel) { return this.descendants().filter((n) => n.matches(sel)); }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
}

function makeDocument() {
  const doc = new El(null, "#document");
  doc.ownerDocument = doc;
  doc.createElement = (tag) => new El(doc, tag);
  doc.createTextNode = (text) => { const t = new El(doc, "#text"); t._text = String(text); return t; };
  doc.documentElement = doc.appendChild(doc.createElement("html"));
  doc.head = doc.documentElement.appendChild(doc.createElement("head"));
  doc.body = doc.documentElement.appendChild(doc.createElement("body"));
  doc.activeElement = doc.body;
  doc.getElementById = (id) => doc.descendants().filter((n) => n.id === id)[0] || null;
  return doc;
}

/* Окружение браузера: document, location, history, fetch (подменяется тестом), setTimeout; window — сам контекст.
   localStorage читает и пишет opts.storage; без него (приватный режим) любое обращение бросает исключение. */
function browser(opts) {
  opts = opts || {};
  const document = makeDocument();
  const location = { pathname: opts.pathname || "/", search: opts.search || "", hash: opts.hash || "", href: "" };
  const ctx = {
    document, location, console, Promise, URL, setTimeout, clearTimeout,
    Event: class { constructor(type) { this.type = type; } },
    history: { replaceState: (_s, _t, url) => { const i = url.indexOf("#"); location.hash = i < 0 ? "" : url.slice(i); } },
    matchMedia: () => ({ matches: !!opts.phone, addEventListener() {} }),
    fetch: opts.fetch || (() => Promise.reject(new Error("fetch не подменён"))),
    localStorage: {
      getItem: (k) => { if (!opts.storage) throw new Error("хранилище недоступно"); return k in opts.storage ? opts.storage[k] : null; },
      setItem: (k, v) => { if (!opts.storage) throw new Error("хранилище недоступно"); opts.storage[k] = String(v); },
      removeItem: (k) => { if (!opts.storage) throw new Error("хранилище недоступно"); delete opts.storage[k]; }
    }
  };
  ctx.window = ctx;
  // события окна (hashchange): ctx.dispatch("hashchange") вызывает подписчиков
  const winListeners = {};
  ctx.addEventListener = (type, fn) => { (winListeners[type] = winListeners[type] || []).push(fn); };
  ctx.dispatch = (type, ev) => (winListeners[type] || []).slice().forEach((fn) => fn(Object.assign({ type }, ev || {})));
  vm.createContext(ctx);
  ctx.run = (name) => vm.runInContext(fs.readFileSync(path.join(STATIC, name), "utf8"), ctx, { filename: name });
  return ctx;
}

/* Обещание, которое тест завершает сам: так проверяется порядок ответов. */
function deferred() {
  let resolve, reject;
  const promise = new Promise((a, b) => { resolve = a; reject = b; });
  return { promise, resolve, reject };
}

async function flush() { for (let i = 0; i < 10; i++) await new Promise((r) => setImmediate(r)); }

function response(body, ok) {
  return Promise.resolve({ ok: ok !== false, status: ok === false ? 500 : 200, json: () => Promise.resolve(body) });
}

module.exports = { browser, deferred, flush, response };
