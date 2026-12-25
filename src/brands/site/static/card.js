/* Карточка бренда: кнопка «Граф связей». Без JS её нет — цепочка уже в HTML; «Сравнить» — ссылка в разметке.
   Компьютер — панель под цепочкой; телефон (< 720 px) — слой на весь экран, Esc и «Закрыть» его убирают. */
(function () {
  "use strict";
  var card = document.querySelector("article.card[data-graph]");
  var actions = card && card.querySelector(".chain-actions");
  if (!actions) return;
  var picker = card.querySelector("[data-niche-picker]");
  if (picker) {
    var select = picker.querySelector("select"), share = card.querySelector("[data-share-text]");
    var panels = Array.from(card.querySelectorAll("[data-niche]"));
    function switchNiche() {
      var url = new URL(window.location.href);
      url.hash = "";
      url.searchParams.set("cat", select.value);
      panels.forEach(function (panel) {
        panel.hidden = panel.dataset.niche !== select.value;
        if (!panel.hidden && share) {
          share.dataset.shareText = panel.dataset.note;
          share.dataset.shareUrl = url.href;
        }
      });
    }
    function fromAddress() {
      var cat = new URL(window.location.href).searchParams.get("cat");
      select.value = panels.some(function (p) { return p.dataset.niche === cat; }) ? cat : panels[0].dataset.niche;
      switchNiche();
    }
    select.addEventListener("change", function () {
      var url = new URL(window.location.href);
      url.searchParams.set("cat", select.value);
      history.pushState(null, "", url);
      switchNiche();
    });
    picker.hidden = false;
    window.addEventListener("popstate", fromAddress);
    fromAddress();
  }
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
  /* Версия статики из <html data-assets> (ставит сборка): после выкладки скрипт не берётся из суточного кеша. */
  function versioned(src) {
    var v = document.documentElement.getAttribute("data-assets");
    return v ? src + "?v=" + v : src;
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
    if (ev.key === "Escape" && layer && (layer.classList.contains("graph-layer") || layer.contains(document.activeElement))) {
      close(); return;
    }
    if (ev.key !== "Tab" || !layer || !layer.classList.contains("graph-layer")) return;
    var f = Array.from(layer.querySelectorAll("button, a[href], select, input, textarea, [tabindex]"))
      .filter(function (e) { return !e.disabled && e.tabIndex >= 0 && e.getClientRects().length; });
    if (!f.length) return;
    var first = f[0], last = f[f.length - 1];
    if (!layer.contains(document.activeElement)) { ev.preventDefault(); (ev.shiftKey ? last : first).focus(); }
    else if (ev.shiftKey && document.activeElement === first) { ev.preventDefault(); last.focus(); }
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
    var mine = layer;  // «открыть — закрыть — открыть»: ответ для закрытой панели не монтируется в новую
    (window.KvGraph ? Promise.resolve() : script(versioned("/static/graph.js")))
      .then(function () { return window.KvGraph.load(); })
      .then(function () { return window.KvGraph.json(card.dataset.graph); })
      // панель шириной 720 px на ноутбуке (высота 60vh) шире 1,6 × высоты — автовыбор дал бы нечитаемую полосу
      .then(function (g) { if (layer === mine) graph = window.KvGraph.mount(box, g, { label: "Граф связей бренда", rankDir: "BT" }); })
      .catch(function () { if (layer === mine) unavailable(box); });
  }
  /* «Граф недоступен» со ссылкой на текстовую цепочку той же карточки; на телефоне ссылка заодно закрывает слой. */
  function unavailable(box) {
    var chain = card.querySelector("ol.chain, p.empty"), p = el("p", "empty", "Граф недоступен — ");
    var a = el("a", "", "смотрите цепочку владения");
    if (!chain.id) chain.id = "chain";
    a.href = "#" + chain.id;
    a.addEventListener("click", function (ev) {
      ev.preventDefault();
      close();
      chain.setAttribute("tabindex", "-1");
      chain.focus();
    });
    p.append(a, document.createTextNode("."));
    box.textContent = "";
    box.appendChild(p);
  }

  opener = el("button", "btn", "Граф связей");
  opener.type = "button";
  opener.setAttribute("aria-expanded", "false");
  opener.addEventListener("click", open);
  actions.append(opener);
  actions.hidden = false;
})();
