/* Интерфейс «Кто владеет»: тема (светлая по умолчанию, тёмная — по кнопке), вкладки и меню шапки. Подключается в <head> без defer,
   чтобы тёмная тема применилась до отрисовки. Без JS сайт светлый, а панели вкладок стоят друг под другом. */
(function () {
  "use strict";
  var root = document.documentElement;
  function stored() { try { return window.localStorage.getItem("theme"); } catch (e) { return null; } }
  function store(value) { try { window.localStorage.setItem("theme", value); } catch (e) { /* приватный режим */ } }
  if (stored() === "dark") root.setAttribute("data-theme", "dark");

  function theme(button) {
    function sync() { button.setAttribute("aria-pressed", root.getAttribute("data-theme") === "dark" ? "true" : "false"); }
    button.addEventListener("click", function () {
      var dark = root.getAttribute("data-theme") !== "dark";
      if (dark) root.setAttribute("data-theme", "dark"); else root.removeAttribute("data-theme");
      store(dark ? "dark" : "light");
      sync();
      // то, что красит себя скриптом (граф graph.js), перечитывает цвета темы по этому событию
      document.dispatchEvent(new Event("kv-theme"));
    });
    button.hidden = false;
    sync();
  }

  /* Клавиши вкладок (WAI-ARIA APG, Tabs): стрелки — соседняя по кругу, Home и End — крайние; -1 — клавиша не наша.
     Та же функция — в explore.js (вкладки вида). */
  function tabStep(key, index, count) {
    if (key === "ArrowRight") return (index + 1) % count;
    if (key === "ArrowLeft") return (index + count - 1) % count;
    if (key === "Home") return 0;
    if (key === "End") return count - 1;
    return -1;
  }

  var tabSets = 0;
  function tabs(box) {
    var panes = box.querySelectorAll("[data-pane]");
    if (panes.length < 2) return;
    var set = "tabs" + (++tabSets);
    var bar = document.createElement("div");
    bar.className = "tabs";
    bar.setAttribute("role", "tablist");
    bar.setAttribute("aria-label", box.getAttribute("data-tabs-label") || "Разделы карточки");
    var buttons = [];
    function show(index) {
      for (var i = 0; i < panes.length; i++) {
        panes[i].hidden = i !== index;
        buttons[i].setAttribute("aria-selected", i === index ? "true" : "false");
        buttons[i].setAttribute("tabindex", i === index ? "0" : "-1");  // Tab попадает в ряд один раз
      }
    }
    for (var i = 0; i < panes.length; i++) {
      (function (index) {
        var title = panes[index].querySelector(".pane-title");
        var button = document.createElement("button");
        button.type = "button";
        button.className = "tab";
        button.setAttribute("role", "tab");
        button.id = set + "-tab" + index;
        if (!panes[index].id) panes[index].id = set + "-pane" + index;
        button.setAttribute("aria-controls", panes[index].id);
        panes[index].setAttribute("role", "tabpanel");
        panes[index].setAttribute("aria-labelledby", button.id);
        button.textContent = title ? title.textContent : String(index + 1);
        button.addEventListener("click", function () { show(index); });
        button.addEventListener("keydown", function (ev) {
          var to = tabStep(ev.key, index, panes.length);
          if (to < 0) return;
          ev.preventDefault();
          show(to);
          buttons[to].focus();
        });
        if (title) title.hidden = true;
        buttons.push(button);
        bar.appendChild(button);
      })(i);
    }
    box.insertBefore(bar, panes[0]);
    show(0);
  }

  /* Меню шапки — details («Меню» на телефоне, «О проекте» на широком экране): без скрипта открываются и закрываются
     щелчком по кнопке. Скрипт добавляет закрытие по Escape и щелчку мимо меню; фокус возвращается на кнопку. */
  function menus(list) {
    function close(menu, refocus) {
      menu.open = false;
      var summary = menu.querySelector("summary");
      if (refocus && summary) summary.focus();
    }
    document.addEventListener("keydown", function (ev) {
      if (ev.key !== "Escape") return;
      for (var i = 0; i < list.length; i++) if (list[i].open) close(list[i], true);
    });
    document.addEventListener("click", function (ev) {
      for (var i = 0; i < list.length; i++) {
        if (!list[i].open || list[i].contains(ev.target)) continue;
        var active = document.activeElement;
        // фокус ушёл на то, по чему щёлкнули, — его не отнимаем; остался в меню или потерян — на кнопку
        close(list[i], !active || active === document.body || list[i].contains(active));
      }
    });
  }

  /* Ссылка на поле (data-focus, «Найти по названию» на главной): без скрипта браузер только прокручивает к полю,
     со скриптом — ставит в него курсор. */
  function focusLink(link) {
    link.addEventListener("click", function (ev) {
      var field = document.getElementById(link.getAttribute("href").slice(1));
      if (!field) return;
      ev.preventDefault();
      field.focus();
    });
  }

  function start() {
    var i, buttons = document.querySelectorAll(".theme"), boxes = document.querySelectorAll("[data-tabs]");
    var links = document.querySelectorAll("a[data-focus]");
    for (i = 0; i < buttons.length; i++) theme(buttons[i]);
    for (i = 0; i < boxes.length; i++) tabs(boxes[i]);
    menus(document.querySelectorAll("details.menu, details.nav-more"));
    for (i = 0; i < links.length; i++) focusLink(links[i]);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start); else start();
})();
