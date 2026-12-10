/* «Поделиться результатом»: общая функция копирования (KvShare.copy — её же берёт сравнение) и кнопки блока
   .share-actions на карточках бренда, группы и категории. Текст справки собирает сборка (data-share-text), скрипт
   только копирует. Без JS блок скрыт. Системное меню отправки — только по нажатию. Текст — только через textContent. */
(function () {
  "use strict";

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }

  /* Копирование: Clipboard API; без него или при отказе — поле с текстом, выделенное для ручного копирования.
     Итог пишется в out (у него aria-live). o: done — подпись успеха, manual — подсказка к полю, label — имя поля,
     multiline — многострочное поле. */
  function copy(text, out, o) {
    out.textContent = "";
    var done = function () { out.textContent = o.done; };
    var manual = function () {
      var field = el(o.multiline ? "textarea" : "input", "copy-field");
      field.readOnly = true;
      field.value = text;
      field.setAttribute("aria-label", o.label);
      out.append(o.manual, field);
      field.focus();
      field.select();
    };
    var clip = window.navigator && navigator.clipboard;
    if (clip && clip.writeText) clip.writeText(text).then(done, manual);
    else manual();
  }
  window.KvShare = { copy: copy };

  var LINK = { done: "Ссылка скопирована.", manual: "Скопируйте адрес из поля: ", label: "Адрес страницы" };
  var NOTE = { done: "Справка скопирована.", manual: "Скопируйте справку из поля: ", label: "Справка",
               multiline: true };

  function button(label, fn) {
    var b = el("button", "btn", label);
    b.type = "button";
    b.addEventListener("click", fn);
    return b;
  }

  document.querySelectorAll("[data-copy-edge]").forEach(function (anchor) {
    anchor.addEventListener("click", function (event) {
      if (!navigator.clipboard || !navigator.clipboard.writeText) return;
      event.preventDefault();
      var url = new URL(anchor.getAttribute("href"), window.location.href);
      navigator.clipboard.writeText(url.href).then(function () {
        anchor.nextElementSibling.textContent = LINK.done;
      }, function () { window.location.hash = url.hash; });
    });
  });

  Array.prototype.forEach.call(document.querySelectorAll("div.share-actions"), function (box) {
    var url = box.getAttribute("data-share-url"), text = box.getAttribute("data-share-text");
    var title = box.getAttribute("data-share-title") || "";
    var status = el("span", "share-status");
    status.setAttribute("aria-live", "polite");
    var actions = box;
    if (box.getAttribute("data-share-menu") !== null) {
      var menu = el("details", "share-menu"), trigger = el("summary", "btn", "Поделиться");
      actions = el("div", "share-options");
      menu.append(trigger, actions);
      box.appendChild(menu);
      menu.addEventListener("keydown", function (event) {
        if (event.key === "Escape" && menu.open) { menu.open = false; trigger.focus(); }
      });
    }
    var buttons = [button("Скопировать ссылку", function () { copy(url, status, LINK); }),
                   button("Скопировать справку", function () { copy(text, status, NOTE); })];
    var nav = window.navigator;
    if (nav && typeof nav.share === "function") {
      buttons.push(button("Отправить…", function () {
        status.textContent = "";
        nav.share({ title: title, text: text, url: url }).catch(function (err) {
          if (!err || err.name !== "AbortError") copy(text, status, NOTE);  // отмена человеком — не ошибка
        });
      }));
    }
    buttons.forEach(function (b) { actions.appendChild(b); });
    actions.appendChild(status);
    box.hidden = false;
  });
})();
