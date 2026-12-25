/* Сканер штрихкода «Кто владеет» (/scan/): согласие → камера или ручной ввод → запрос к Open Food Facts из браузера
   посетителя → сверка марки с /scan/brands.json (чистые функции — scan-core.js). До согласия страница к чужим
   серверам не обращается. Счётчик — отметка своему сайту (/scan/hit.txt) без штрихкода. Без innerHTML. */
(function () {
  "use strict";
  var box = document.querySelector("[data-scan]");
  var core = window.ScanCore;
  if (!box || !core) return;
  var consent = box.querySelector("[data-consent]"), tool = box.querySelector("[data-tool]");
  var form = box.querySelector("form"), input = form.querySelector("input");
  var result = box.querySelector("[data-result]");
  var camBox = box.querySelector("[data-cam]"), video = camBox.querySelector("video");
  var camButton = box.querySelector("[data-camera]"), camNote = box.querySelector("[data-cam-note]");
  var camStop = camBox.querySelector("[data-camera-stop]"), revokeButton = box.querySelector("[data-revoke]");
  var pair = box.querySelector("[data-pair]"), first = null, lastInput = "";
  var method = box.querySelector("[data-method]");
  var FORMATS = ["ean_13", "ean_8", "upc_a", "upc_e"];
  var NO_CAMERA = "Камера в этом браузере штрихкоды не распознаёт — введите цифры под штрихкодом.";
  var WAIT = 10000;  // мс: дольше ответа не ждём — запрос отменяется, поиск можно повторить
  var index = null, seen = {}, detector = null, stream = null, timer = null;
  var attempt = 0, asking = null;  // номер поиска и его запрос к Open Food Facts: новый поиск отменяет прежний
  var cameraAttempt = 0, localConsent = false;

  function agreed() {
    if (localConsent) return true;
    try { return window.localStorage.getItem("scan-consent") === "1"; } catch (e) { return false; }
  }
  function remember() {
    try {
      window.localStorage.setItem("scan-consent", "1");
      localConsent = window.localStorage.getItem("scan-consent") !== "1";
    } catch (e) { localConsent = true; }
  }
  function revoke() {
    localConsent = false;
    try { window.localStorage.removeItem("scan-consent"); } catch (e) { /* приватный режим */ }
    close();
  }
  function permitted() {
    if (!tool.hidden && agreed()) return true;
    close();
    return false;
  }

  function el(tag, text, cls) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text) e.appendChild(document.createTextNode(text));
    return e;
  }
  function link(text, href, cls) {
    var a = el("a", text, cls);
    a.setAttribute("href", href);
    return a;
  }
  function say() {
    result.textContent = "";
    for (var i = 0; i < arguments.length; i++) if (arguments[i]) result.appendChild(arguments[i]);
  }

  /* Счётчик без слежки: строка в журнале своего веб-сервера — открыт ли сканер и чем кончился поиск. Штрихкода
     в отметке нет, cookie у сайта нет; сбой отметки сканеру не мешает. */
  function hit(query) {
    try {
      fetch("/scan/hit.txt?" + query, { credentials: "same-origin", cache: "no-store" }).catch(function () {});
    } catch (e) { /* нет fetch — нет отметки */ }
  }

  /* --- ответ --- */

  function ownersOf(entry) {
    var heading = entry.m ? "Группа производителя по этикетке" : "Группа правообладателя знака";
    var p = el("p", entry.o.length ? heading + ": " : "Владелец пока не установлен.");
    entry.o.forEach(function (o, i) {
      if (i) p.appendChild(document.createTextNode(", "));
      p.appendChild(o[1] ? link(o[0], o[1]) : document.createTextNode(o[0]));
    });
    return p;
  }

  /* Оговорки ответа — те же, что на карточке бренда (pages.answer_basis): дата, «устарело», «по производителю». */
  function basisOf(entry) {
    var p = el("p", "", "tags");
    if (entry.a) p.appendChild(el("span", "По данным на " + entry.a, "tag asof"));
    if (entry.s) p.appendChild(el("span", "устарело", "tag stale"));
    if (entry.m) p.appendChild(el("span", "по производителю", "tag"));
    if (entry.cf) p.appendChild(el("span", "Источники расходятся в том, кто контролирует компанию", "tag stale"));
    if (entry.j) p.appendChild(el("span", "совместное владение", "tag"));
    return p.childNodes.length ? p : null;
  }

  function nichesOf(entry) { return entry.c.length ? " — " + entry.c.join("; ").toLowerCase() : ""; }

  function cancelPair() {
    first = null;
    if (pair) { pair.textContent = ""; pair.hidden = true; }
  }
  function comparison(entry, more) {
    var slug = entry.u.split("/")[2];
    if (first === slug) {
      more.appendChild(el("span", " Уже выбрана эта марка. Найдите другую упаковку."));
    } else if (first) {
      more.appendChild(link("Сравнить две марки", "/compare/#a=" + encodeURIComponent(first) +
                            "&b=" + encodeURIComponent(slug), "btn"));
    } else {
      var start = el("button", "Сравнить со следующим товаром", "btn");
      start.type = "button";
      start.addEventListener("click", function () {
        first = slug;
        var cancel = el("button", "Отменить сравнение", "link");
        cancel.type = "button";
        cancel.addEventListener("click", function () { cancelPair(); say(); });
        pair.textContent = "Выбрано — " + entry.n + ". Найдите вторую марку. ";
        pair.appendChild(cancel);
        pair.hidden = false;
        input.value = lastInput = "";
        say();
        input.focus();
      });
      more.appendChild(start);
    }
  }

  function show(code, r) {
    if (r.state === "found") {
      var off = "Open Food Facts: " + (r.product ? "«" + r.product + "», " : "") +
        "марка «" + (r.sourceBrands || r.brand) + "». ";
      if (r.sourceBrands) off += "Сопоставлено по названию «" + r.brand + "». ";
      var same = "Марки с одинаковым названием бывают у разных компаний: если товар другого рода, владелец может быть другим.";
      if (r.entries.length === 1) {
        var e = r.entries[0], more = el("p");
        more.appendChild(link("Вся цепочка владения", e.u, "btn"));
        comparison(e, more);
        var other = el("p");
        other.appendChild(link("Это другой товар", "/explore/"));
        say(el("h2", "«" + e.n + "»"), ownersOf(e), basisOf(e), more,
            el("p", off + "На нашем сайте «" + e.n + "»" + nichesOf(e) + ". " + same, "muted small"), other);
      } else {
        var parts = [el("p", off + "Выберите марку с упаковки.")];
        r.entries.forEach(function (entry) {
          var choice = el("button", entry.n + nichesOf(entry), "btn");
          choice.type = "button";
          choice.addEventListener("click", function () {
            show(code, Object.assign({}, r, { entries: [entry] }));
          });
          parts.push(choice);
        });
        var search = el("p");
        search.appendChild(link("Это другой товар", "/explore/"));
        parts.push(search);
        say.apply(null, parts);
      }
    } else if (r.state === "unknown_brand") {
      say(stopped("Марка не определена однозначно.", "Проверьте название «" + r.brand + "»."),
          el("p", "Open Food Facts: " + (r.product ? "«" + r.product + "», " : "") + "марка «" + r.brand + "».",
             "muted small"),
          byName(r.brand));
      if (window.KvBrandSearch) {
        var current = attempt;
        window.KvBrandSearch(r.brand).then(function (matches) {
          if (current !== attempt || !matches.length) return;
          var list = el("ul");
          matches.forEach(function (item) {
            var row = el("li");
            row.appendChild(link(item.n + (item.s ? " — " + item.s : ""), item.u));
            list.appendChild(row);
          });
          result.appendChild(el("p", "Похожие названия. Выберите марку вручную."));
          result.appendChild(list);
        }).catch(function () { /* остаётся поиск по названию */ });
      }
    } else if (r.state === "no_brand") {
      say(stopped("Марка не указана.", "Open Food Facts знает этот товар" + (r.product ? " («" + r.product + "»)" : "") +
                  ", но марка у него не указана."), byName(""));
    } else {
      say(stopped("Штрихкод не найден.", "Open Food Facts не знает штрихкод " + code + ": в открытой базе есть не все товары."),
          byName(""));
    }
  }

  /* Где остановился поиск: этап — жирным, затем пояснение. */
  function stopped(stage, text) {
    var p = el("p");
    p.appendChild(el("b", stage));
    p.appendChild(document.createTextNode(" " + text));
    return p;
  }

  /* Не нашли по штрихкоду — поиск по названию: поле с маркой из ответа передаёт её поиску в шапке (search.js: поле #q
     и его событие input). Поля на странице нет — ссылка на каталог брендов. */
  function byName(name) {
    var q = document.getElementById("q");
    if (!q) {
      var p = el("p", "Бренд можно найти и по названию — в ");
      p.appendChild(link("каталоге брендов", "/explore/"));
      p.appendChild(document.createTextNode("."));
      return p;
    }
    var f = el("form", "", "scan-form scan-name"), label = el("label", "Найти бренд по названию");
    var field = el("input"), go = el("button", "Искать", "btn");
    field.setAttribute("autocomplete", "off");
    field.setAttribute("required", "");
    field.value = name;
    go.setAttribute("type", "submit");
    label.appendChild(field);
    f.appendChild(label);
    f.appendChild(go);
    f.addEventListener("submit", function (ev) {
      ev.preventDefault();
      q.value = field.value.trim();
      q.focus();
      q.dispatchEvent(new window.Event("input", { bubbles: true }));
    });
    return f;
  }

  /* --- запросы: индекс сайта — один раз, Open Food Facts — по коду, без cookie и без адреса страницы --- */

  /* Запрос не дольше WAIT: по сроку — отказ и отмена (AbortController; без него ответа просто перестают ждать).
     start(signal) запускает запрос; signal — только там, где есть AbortController. cancel() — отменить раньше срока. */
  function timed(start) {
    var ctrl = window.AbortController ? new window.AbortController() : null, stop;
    var p = new Promise(function (resolve, reject) {
      var t = window.setTimeout(function () { stop(new Error("timeout")); }, WAIT);
      stop = function (err) {
        window.clearTimeout(t);
        if (err) { if (ctrl) ctrl.abort(); reject(err); }
      };
      start(ctrl ? ctrl.signal : null).then(function (v) { stop(); resolve(v); }, function (e) { stop(); reject(e); });
    });
    p.cancel = function () { stop(new Error("cancelled")); };
    return p;
  }
  function withSignal(init, signal) {
    if (signal) init.signal = signal;
    return init;
  }

  function loadIndex() {
    if (!index) {
      var p = index = timed(function (signal) {
        return fetch("/scan/brands.json", withSignal({ credentials: "same-origin" }, signal)).then(function (r) {
          if (!r.ok) throw new Error("brands.json: HTTP " + r.status);
          return r.json();
        });
      });
      // сбой и срок не запоминаются: следующий код загрузит индекс заново
      p.catch(function () { if (index === p) index = null; });
    }
    return index;
  }
  function ask(code) {
    asking = timed(function (signal) {
      return fetch(core.productUrl(code), withSignal({ credentials: "omit", referrerPolicy: "no-referrer" }, signal))
        .then(function (r) {
          if (r.status !== 200 && r.status !== 404) throw new Error("Open Food Facts: HTTP " + r.status);
          return r.json().then(function (data) {
            if (data && ((data.code != null && !core.sameCode(code, data.code)) ||
                (data.product && data.product.code != null && !core.sameCode(code, data.product.code)))) {
              throw new Error("Open Food Facts: different code");
            }
            if (data && data.status === 0) return data;
            if (r.status === 200 && data && data.status === 1 && data.product &&
                typeof data.product === "object" && !Array.isArray(data.product) &&
                (data.product.brands == null || typeof data.product.brands === "string") &&
                (data.product.product_name == null || typeof data.product.product_name === "string") &&
                (typeof data.product.code === "string" || typeof data.product.product_name === "string" ||
                 typeof data.product.brands === "string")) return data;
            throw new Error("Open Food Facts: incomplete response");
          });
        });
    });
    return asking;
  }

  /* codes — что спросить по порядку (ScanCore.readings): следующий код — только если Open Food Facts не знает
     предыдущий. Ответ запоминается по всему набору: он один и тот же, пока страница открыта. Каждый новый поиск
     отменяет незавершённый прежний (номер попытки), так что зависший запрос ничего не держит. */
  function lookup(codes, via) {
    if (!permitted()) return;
    lastInput = core.cleanCode(input.value);
    var id = ++attempt;
    if (asking) { asking.cancel(); asking = null; }
    if (!codes.length) {
      var reason = /\D/.test(lastInput) ? "В коде есть посторонние символы. Введите только цифры." :
        [8, 12, 13].includes(lastInput.length) ? "Неверная контрольная сумма. Сверьте цифры с упаковкой." :
        "Это не похоже на штрихкод товара. Введите 8, 12 или 13 цифр.";
      say(stopped("Код не распознан.", reason));
      return;
    }
    var key = codes.join(" ");
    if (seen[key]) { show(seen[key].code, seen[key].r); return; }
    say(el("p", "Ищем " + codes[0] + " в Open Food Facts…", "muted"));
    Promise.all([loadIndex(), ask(codes[0])]).then(function (res) {
      var r = core.match(res[0], res[1]);
      if (id !== attempt || r.state !== "unknown_code" || codes.length < 2) return { code: codes[0], r: r };
      if (!permitted()) return;
      return ask(codes[1]).then(function (data) {
        var again = core.match(res[0], data);
        return { code: again.state === "unknown_code" ? codes[0] : codes[1], r: again };
      });
    }).then(function (got) {
      if (id !== attempt || !permitted()) return;
      seen[key] = got;
      show(got.code, got.r);
      hit("o=" + got.r.state + "&via=" + via);
    }, function () {
      if (id !== attempt) return;
      if (asking) { asking.cancel(); asking = null; }
      var again = el("button", "Попробовать ещё раз", "btn"), row = el("p");
      again.setAttribute("type", "button");
      again.addEventListener("click", function () { if (id === attempt) lookup(codes, via); });
      row.appendChild(again);
      say(stopped("Сбой связи.", "Не удалось получить ответ. Проверьте связь и попробуйте ещё раз."), row);
      hit("o=error&via=" + via);
    }).then(function () { if (id === attempt) asking = null; });
  }

  /* --- камера: только там, где браузер сам распознаёт штрихкоды (BarcodeDetector) --- */

  function stopCamera() {
    cameraAttempt++;
    if (timer) { window.clearTimeout(timer); timer = null; }
    if (stream) { stream.getTracks().forEach(function (t) { t.stop(); }); stream = null; }
    video.srcObject = null;
    camBox.hidden = true;
    camButton.hidden = !detector;
    camButton.disabled = false;
  }
  function watch() { timer = window.setTimeout(frame, 250); }
  function frame() {
    timer = null;
    if (!stream || !permitted()) return;
    var id = cameraAttempt;
    detector.detect(video).then(function (codes) {
      if (id !== cameraAttempt || !stream) return;
      for (var i = 0; i < codes.length; i++) {
        // формат детектора решает, как проверять: восемь цифр UPC-E — не EAN-8
        var found = core.readings(String(codes[i].rawValue || ""), codes[i].format);
        if (found.length) {
          stopCamera();
          input.value = found[0];
          lookup(found, "camera");
          return;
        }
      }
      watch();
    }).catch(function () { if (id === cameraAttempt && stream) watch(); });
  }
  function startCamera() {
    if (document.hidden || !permitted()) return;
    var id = ++cameraAttempt;
    camButton.disabled = true;
    camNote.textContent = "";
    window.navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" }, audio: false }).then(function (s) {
      if (id !== cameraAttempt || document.hidden || !permitted()) {
        s.getTracks().forEach(function (t) { t.stop(); });
        return;
      }
      stream = s;
      video.srcObject = s;
      camBox.hidden = false;
      camButton.hidden = true;
      return video.play();
    }).then(function () { if (id === cameraAttempt && stream) watch(); }).catch(function () {
      if (id !== cameraAttempt) return;
      stopCamera();
      camNote.textContent = "Камера недоступна: разрешите доступ к ней в браузере или введите цифры под штрихкодом.";
    });
  }
  function noCamera(preview) {
    if (method) method.textContent = "Доступен ручной ввод цифр под штрихкодом.";
    if (preview || tool.hidden) return;
    camNote.textContent = NO_CAMERA;
    hit("o=open&cam=no");
  }
  function findCamera(preview) {
    var media = window.navigator && window.navigator.mediaDevices;
    if (!window.BarcodeDetector || !window.BarcodeDetector.getSupportedFormats || !media || !media.getUserMedia) { noCamera(preview); return; }
    window.BarcodeDetector.getSupportedFormats().then(function (supported) {
      var formats = FORMATS.filter(function (f) { return supported.indexOf(f) >= 0; });
      if (!formats.length) { noCamera(preview); return; }
      if (method) method.textContent = "Наведите камеру на штрихкод товара или введите цифры под ним.";
      if (tool.hidden || preview) return;
      detector = new window.BarcodeDetector({ formats: formats });
      camButton.hidden = tool.hidden;
      hit("o=open&cam=yes");
    }).catch(function () { noCamera(preview); });
  }

  function open() {
    consent.hidden = true;
    tool.hidden = false;
    camButton.hidden = true;  // покажет findCamera, если браузер распознаёт штрихкоды
    findCamera();
  }

  function close() {
    stopCamera();
    attempt++;
    if (asking) { asking.cancel(); asking = null; }
    cancelPair();
    seen = {};
    result.textContent = "";
    input.value = "";
    camNote.textContent = "";
    tool.hidden = true;
    consent.hidden = false;
  }

  box.querySelector("[data-agree]").addEventListener("click", function () { remember(); open(); });
  camButton.addEventListener("click", startCamera);
  camStop.addEventListener("click", stopCamera);
  revokeButton.addEventListener("click", revoke);
  input.addEventListener("input", function () {
    var code = core.cleanCode(input.value);
    if (code === lastInput) return;
    lastInput = code;
    attempt++;
    if (asking) { asking.cancel(); asking = null; }
    say();
  });
  form.addEventListener("submit", function (ev) {
    ev.preventDefault();
    stopCamera();
    lookup(core.readings(core.cleanCode(input.value)), "manual");
  });
  document.addEventListener("visibilitychange", function () { if (document.hidden) stopCamera(); });
  window.addEventListener("storage", function (ev) {
    if ((ev.key === "scan-consent" || ev.key === null) && (ev.newValue === null || !agreed())) {
      localConsent = false;
      close();
    }
  });
  if (method) method.hidden = false;
  var byNameLink = box.querySelector("[data-by-name]");
  if (byNameLink) byNameLink.hidden = false;
  if (agreed()) open();
  else { consent.hidden = false; findCamera(true); }
})();
