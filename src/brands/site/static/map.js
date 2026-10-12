/* Карта владельцев: масштаб и перетаскивание. Без JS карта вписана в панель стилями и остаётся картинкой со
   ссылками. Скрипт меняет только ширину SVG и прокрутку панели. */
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
})();
