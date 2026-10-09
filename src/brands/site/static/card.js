/* Карточка бренда: кнопка «Граф связей» и ссылка «Сравнить с…». Без JS их нет — цепочка уже в HTML.
   Компьютер — панель под цепочкой; телефон (< 720 px) — слой на весь экран, Esc и «Закрыть» его убирают. */
(function () {
  "use strict";
  var card = document.querySelector("article.card[data-graph]");
  var actions = card && card.querySelector(".chain-actions");
  if (!actions) return;
  var layer = null, graph = null, opener = null;

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }
  function script(src) {
    return new Promise(function (resolve, reject) {
      var s = document.createElement("script");
      s.src = src; s.onload = resolve; s.onerror = function () { reject(new Error(src)); };
      document.head.appendChild(s);
    });
  }
  function phone() { return window.matchMedia("(max-width: 719px)").matches; }

  function close() {
    if (graph) graph.destroy();
    if (layer) layer.remove();
    layer = graph = null;
    document.body.classList.remove("graph-open");
    document.removeEventListener("keydown", keys);
    opener.setAttribute("aria-expanded", "false");
    opener.focus();
  }
  function keys(ev) {
    if (ev.key === "Escape") { close(); return; }
    if (ev.key !== "Tab" || !layer || !layer.classList.contains("graph-layer")) return;
    var f = layer.querySelectorAll("button, a[href]");
    if (!f.length) return;
    var first = f[0], last = f[f.length - 1];
    if (ev.shiftKey && document.activeElement === first) { ev.preventDefault(); last.focus(); }
    else if (!ev.shiftKey && document.activeElement === last) { ev.preventDefault(); first.focus(); }
  }
  function open() {
    if (layer) { close(); return; }
    var full = phone();
    layer = el("div", full ? "graph-layer" : "graph-inline");
    if (full) {
      layer.setAttribute("role", "dialog");
      layer.setAttribute("aria-modal", "true");
      layer.setAttribute("aria-label", "Граф связей");
    }
    var head = el("div", "graph-head"), shut = el("button", "btn", "Закрыть"), box = el("div", "graph-box", "Загрузка…");
    shut.type = "button";
    shut.addEventListener("click", close);
    head.append(el("strong", "", "Граф связей"), shut);
    layer.append(head, box);
    if (full) {
      document.body.appendChild(layer);
      document.body.classList.add("graph-open");
    } else {
      actions.after(layer);
    }
    document.addEventListener("keydown", keys);
    opener.setAttribute("aria-expanded", "true");
    shut.focus();
    (window.KvGraph ? Promise.resolve() : script("/static/graph.js"))
      .then(function () { return window.KvGraph.load(); })
      .then(function () { return window.KvGraph.json(card.dataset.graph); })
      // панель шириной 720 px на ноутбуке (высота 60vh) шире 1,6 × высоты — автовыбор дал бы нечитаемую полосу
      .then(function (g) { if (layer) graph = window.KvGraph.mount(box, g, { label: "Граф связей бренда", rankDir: "BT" }); })
      .catch(function () { box.textContent = "Граф недоступен — цепочка владения показана выше."; });
  }

  opener = el("button", "btn", "Граф связей");
  opener.type = "button";
  opener.setAttribute("aria-expanded", "false");
  opener.addEventListener("click", open);
  var compare = el("a", "", "Сравнить с…");
  compare.href = "/compare/#a=" + encodeURIComponent(card.dataset.slug);
  actions.append(opener, compare);
  actions.hidden = false;
})();
