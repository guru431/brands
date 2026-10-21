/* Интерфейс «Кто владеет»: тема (светлая по умолчанию, тёмная — по кнопке) и вкладки. Подключается в <head> без defer,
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

  var tabSets = 0;
  function tabs(box) {
    var panes = box.querySelectorAll("[data-pane]");
    if (panes.length < 2) return;
    var set = "tabs" + (++tabSets);
    var bar = document.createElement("div");
    bar.className = "tabs";
    bar.setAttribute("role", "tablist");
    var buttons = [];
    function show(index) {
      for (var i = 0; i < panes.length; i++) {
        panes[i].hidden = i !== index;
        buttons[i].setAttribute("aria-selected", i === index ? "true" : "false");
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
        if (title) title.hidden = true;
        buttons.push(button);
        bar.appendChild(button);
      })(i);
    }
    box.insertBefore(bar, panes[0]);
    show(0);
  }

  function start() {
    var i, buttons = document.querySelectorAll(".theme"), boxes = document.querySelectorAll("[data-tabs]");
    for (i = 0; i < buttons.length; i++) theme(buttons[i]);
    for (i = 0; i < boxes.length; i++) tabs(boxes[i]);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start); else start();
})();
