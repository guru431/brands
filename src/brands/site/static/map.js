/* Карта владельцев: масштаб, перетаскивание и поиск участка. Без JS карта вписана в панель стилями и остаётся
   картинкой со ссылками. Скрипт меняет только ширину SVG и прокрутку панели; поиск ещё подсвечивает выбранный участок
   классом и пишет его адрес в hash. Текст — только через textContent. */
(function () {
  "use strict";
  var view = document.querySelector("div.map-view"), tools = document.querySelector("p.map-tools");
  var svg = view && view.querySelector("svg.map");
  if (!svg || !tools) return;
  var size = svg.getAttribute("viewBox").split(" "), W = Number(size[2]), H = Number(size[3]);
  var STEP = 1.4, MARGIN = 24, BORDER = 2;  // поля и рамка панели: .map-view { padding: 12px }, .panel { border: 1px }
  /* Узкий экран: стили показывают карту в натуральном размере с прокруткой панели и прячут кнопки — масштаба нет. */
  var narrow = window.matchMedia("(max-width: 700px)");

  /* «Вся карта»: по ширине панели и по её наибольшей высоте (82% экрана) — как вписывают стили без скрипта. */
  function fitWidth() {
    return Math.min(view.clientWidth - MARGIN, (window.innerHeight * 0.82 - MARGIN - BORDER) * W / H);
  }
  /* Ширина карты сейчас: вписанная карта может быть уже своего SVG (поля по бокам при ограничении по высоте). */
  function width() {
    return view.classList.contains("zoomed") ? svg.getBoundingClientRect().width : fitWidth();
  }
  function fit() {
    view.classList.remove("zoomed");
    svg.style.width = "";
    view.scrollLeft = 0;
    view.scrollTop = 0;
  }
  /* Левый край карты этой ширины в панели: карта уже панели стоит по центру (вписанная — всегда, приближенная —
     стилями), шире — начинается от поля панели. */
  function left(w) {
    return Math.max(MARGIN / 2, (view.clientWidth - w) / 2);
  }
  /* Новая ширина карты; точка листа под точкой панели (cx, cy) остаётся на месте. Пределы — от «вся карта» до двух
     натуральных. */
  function zoom(next, cx, cy) {
    if (narrow.matches) return;
    var old = width(), pad = MARGIN / 2;
    next = Math.round(Math.min(2 * W, next));
    if (next <= fitWidth()) { fit(); return; }
    var dx = view.scrollLeft + cx - left(old), dy = view.scrollTop + cy - pad;  // от угла листа до точки
    view.classList.add("zoomed");
    svg.style.width = next + "px";
    view.scrollLeft = dx * next / old - (cx - left(next));
    view.scrollTop = dy * next / old - (cy - pad);
  }

  var buttons = tools.querySelectorAll("button");
  for (var i = 0; i < buttons.length; i++) {
    (function (button) {
      var kind = button.getAttribute("data-zoom");
      button.addEventListener("click", function () {
        if (kind === "fit") fit();
        else zoom(width() * (kind === "in" ? STEP : 1 / STEP), view.clientWidth / 2, view.clientHeight / 2);
      });
    })(buttons[i]);
  }
  tools.hidden = false;

  view.addEventListener("wheel", function (e) {
    if (!e.ctrlKey || narrow.matches) return;  // обычное колесо прокручивает страницу
    e.preventDefault();
    var box = view.getBoundingClientRect();
    zoom(width() * Math.exp(-e.deltaY / 300), e.clientX - box.left, e.clientY - box.top);
  }, { passive: false });

  var drag = null, moved = false;
  view.addEventListener("pointerdown", function (e) {
    if (e.pointerType !== "mouse" || e.button !== 0) return;  // палец прокручивает панель сам
    drag = { x: e.clientX, y: e.clientY, left: view.scrollLeft, top: view.scrollTop };
    moved = false;
  });
  document.addEventListener("pointermove", function (e) {
    if (!drag) return;
    var dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (Math.abs(dx) + Math.abs(dy) > 4) { moved = true; view.classList.add("dragging"); }
    view.scrollLeft = drag.left - dx;
    view.scrollTop = drag.top - dy;
  });
  document.addEventListener("pointerup", function () {
    drag = null;
    view.classList.remove("dragging");
    /* Кнопку отпустили вне панели — щелчка в ней не будет: признак снимается сам, сразу после возможного щелчка. */
    if (moved) setTimeout(function () { moved = false; }, 0);
  });
  view.addEventListener("dragstart", function (e) { e.preventDefault(); });  // ссылку карты не «вытаскивают»
  /* Щелчок сразу после перетаскивания — не переход по ссылке. */
  view.addEventListener("click", function (e) {
    if (moved) { e.preventDefault(); moved = false; }
  }, true);

  /* Поиск по карте. Индекс (ownermap.index): группа и марка → прямоугольник на листе. Выбор прокручивает панель к
     участку, подсвечивает его и пишет адрес #g=<slug> или #b=<id>; на узком экране — без масштаба. */
  var find = document.querySelector("div.map-find"), data = document.getElementById("map-index");
  if (!find || !data) return;
  var entries;
  try { entries = JSON.parse(data.textContent); } catch (e) { return; }
  var input = document.getElementById("map-q"), list = document.getElementById("map-q-results");
  var status = document.getElementById("map-q-status"), picked = find.querySelector("p.map-picked");
  var pickedName = picked.querySelector("span.map-picked-name"), open = picked.querySelector("a.map-open");
  var TYPES = { g: "Группа", b: "Бренд" }, LIMIT = 10;
  var byKey = {}, found = [], active = -1, lit = [], current = null;

  /* Как norm в search.js: регистр, ё/е, кавычки; дефис — как пробел (там слова по нему делит MiniSearch). */
  function norm(s) {
    return s.toLowerCase().replace(/ё/g, "е").replace(/[«»"“”„'`’‘]/g, "").replace(/[\s\-‐–—]+/g, " ").trim();
  }
  entries.forEach(function (e, i) { e.i = i; e.key = norm(e.n); byKey[e.t + "=" + e.k] = e; });

  /* Совпадение: 0 — полное, 1 — начало названия, 2 — начало слова, 3 — внутри слова; нет — −1. */
  function rank(e, q) {
    var at = e.key.indexOf(q);
    if (at < 0) return -1;
    return e.key === q ? 0 : at === 0 ? 1 : e.key.charAt(at - 1) === " " ? 2 : 3;
  }
  function search(text) {
    var q = norm(text), out = [];
    if (!q) return out;
    entries.forEach(function (e) { var r = rank(e, q); if (r >= 0) out.push({ r: r, e: e }); });
    out.sort(function (a, b) { return a.r - b.r || (a.e.t === b.e.t ? a.e.i - b.e.i : a.e.t === "g" ? -1 : 1); });
    return out.slice(0, LIMIT).map(function (x) { return x.e; });
  }

  function select(i) {
    active = i;
    for (var k = 0; k < list.children.length; k++) {
      list.children[k].setAttribute("aria-selected", k === i ? "true" : "false");
    }
    if (i >= 0) input.setAttribute("aria-activedescendant", "map-opt-" + i);
    else input.removeAttribute("aria-activedescendant");
  }
  function span(cls, text) {
    var s = document.createElement("span");
    s.className = cls; s.textContent = text;
    return s;
  }
  function render(results) {
    found = results;
    list.textContent = "";
    results.forEach(function (e, i) {
      var li = document.createElement("li");
      li.id = "map-opt-" + i;
      li.setAttribute("role", "option");
      li.appendChild(span("type", TYPES[e.t]));
      li.appendChild(span("", e.n));
      li.appendChild(span("sub", e.s));
      li.addEventListener("mousedown", function (ev) { ev.preventDefault(); choose(i); });
      list.appendChild(li);
    });
    list.hidden = results.length === 0;
    input.setAttribute("aria-expanded", results.length ? "true" : "false");
    select(results.length ? 0 : -1);
  }

  /* Начало участка в панели: середина, а если участок больше панели — его левый или верхний край у поля панели. */
  function toward(start, size, room) {
    return Math.max(0, size > room - MARGIN ? start - MARGIN / 2 : start + size / 2 - room / 2);
  }
  /* Вписанную карту приближает до натурального размера (приближенную сильнее — не трогает) и ставит участок в
     середину панели. На узком экране карта и так в натуральном размере: только прокрутка. */
  function reveal(e) {
    if (!narrow.matches && W > fitWidth() && width() < W) {
      view.classList.add("zoomed");
      svg.style.width = W + "px";
    }
    var w = narrow.matches ? W : width(), k = w / W;
    view.scrollLeft = toward(left(w) + e.x * k, e.w * k, view.clientWidth);
    view.scrollTop = toward(MARGIN / 2 + e.y * k, e.h * k, view.clientHeight);
    view.scrollIntoView({ block: "nearest" });
  }
  function light(el) { el.classList.add("on"); lit.push(el); }
  function unlight() {
    lit.forEach(function (el) { el.classList.remove("on"); });
    lit = [];
    current = null;
  }
  function show(e) {
    unlight();
    current = e;
    var box = document.getElementById("g=" + (e.t === "g" ? e.k : e.g));
    if (box) light(box);
    if (e.t === "b") {  // марка в нескольких деревьях подсвечивается в каждом
      var links = svg.querySelectorAll("a"), href = "/brand/" + e.k + "/";
      for (var i = 0; i < links.length; i++) if (links[i].getAttribute("href") === href) light(links[i]);
    }
    pickedName.textContent = TYPES[e.t] + ": " + e.n;
    open.hidden = !e.u;
    if (e.u) open.setAttribute("href", e.u);
    picked.hidden = false;
    reveal(e);
  }
  function choose(i) {
    var e = found[i];
    if (!e) return;
    input.value = e.n;
    render([]);
    show(e);
    history.replaceState(null, "", "#" + e.t + "=" + encodeURIComponent(e.k));
  }
  /* «Вернуться к обзору»: без подсветки и адреса участка, карта снова вписана целиком. */
  function overview() {
    unlight();
    picked.hidden = true;
    input.value = "";
    status.textContent = "";
    render([]);
    history.replaceState(null, "", location.pathname + location.search);
    fit();
  }
  function fromHash() {
    var m = /^#([gb])=(.+)$/.exec(location.hash), e = null;
    try { e = m && byKey[m[1] + "=" + decodeURIComponent(m[2])]; } catch (err) { e = null; }  // испорченный %
    if (e) show(e);
    return e;
  }

  input.addEventListener("input", function () {
    var results = search(input.value);
    render(results);
    status.textContent = norm(input.value) && !results.length ? "Ничего не нашлось" : "";
  });
  input.addEventListener("keydown", function (ev) {
    if (ev.key === "ArrowDown" && found.length) { ev.preventDefault(); select((active + 1) % found.length); }
    else if (ev.key === "ArrowUp" && found.length) { ev.preventDefault(); select((active - 1 + found.length) % found.length); }
    else if (ev.key === "Enter" && found.length) { ev.preventDefault(); choose(active >= 0 ? active : 0); }
    else if (ev.key === "Escape") { render([]); }
  });
  input.addEventListener("blur", function () {
    setTimeout(function () { list.hidden = true; input.setAttribute("aria-expanded", "false"); }, 150);
  });
  picked.querySelector("button.map-overview").addEventListener("click", overview);
  /* Ссылка списка групп (#g=…) меняет адрес; «Назад» к адресу без участка — обзор. */
  window.addEventListener("hashchange", function () {
    if (!fromHash() && !location.hash && current) overview();
  });
  /* Браузер сам прокручивает к дереву с id из адреса — после загрузки участок снова ставится в середину. */
  window.addEventListener("load", function () { if (current) reveal(current); });
  find.hidden = false;
  fromHash();
})();
