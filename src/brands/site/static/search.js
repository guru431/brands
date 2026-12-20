/* Поиск «Кто владеет»: индекс /search.json и MiniSearch грузятся при первом фокусе в поле. Без innerHTML. */
(function () {
  "use strict";
  var input = document.getElementById("q");
  var list = document.getElementById("q-results");
  if (!input || !list) return;
  var TYPES = { b: "Бренд", g: "Группа", o: "Компания" };
  var ORDER = { b: 0, g: 1, o: 2 };
  var engine = null, loading = null, items = [], active = -1, seq = 0;
  var status = document.createElement("p");
  status.className = "sr";
  status.setAttribute("aria-live", "polite");
  list.after(status);

  function norm(term) {
    term = term.toLowerCase().replace(/ё/g, "е").replace(/[®™©«»"“”„'`’‘\-]/g, "");
    return term || null;
  }
  function digits(term) { return /^\d+$/.test(term); }

  function loadScript(src) {
    return new Promise(function (resolve, reject) {
      var s = document.createElement("script");
      s.src = src; s.onload = resolve; s.onerror = reject;
      document.head.appendChild(s);
    });
  }
  function load() {
    if (loading) return loading;
    loading = Promise.all([
      window.MiniSearch ? null : loadScript("/static/vendor/minisearch-7.1.2.js"),
      fetch("/search.json", { credentials: "same-origin" }).then(function (r) {
        if (!r.ok) throw new Error("search.json: HTTP " + r.status);
        return r.json();
      })
    ]).then(function (res) {
      engine = new MiniSearch({
        fields: ["n", "a", "i"], storeFields: ["t", "n", "u", "s", "short", "i", "legal"], processTerm: norm,
        searchOptions: {
          processTerm: norm, boost: { n: 2 },
          prefix: function (term) { return !digits(term); },
          fuzzy: function (term) { return digits(term) ? false : 0.2; }
        }
      });
      engine.addAll(res[1]);
      return engine;
    });
    // сбой (сеть, 5xx) не запоминается: следующий фокус или ввод загрузит индекс заново
    loading.catch(function () { loading = null; });
    return loading;
  }
  window.KvBrandSearch = function (q) {
    return load().then(function (index) {
      return index.search(q).filter(function (item) { return item.t === "b"; }).slice(0, 5);
    });
  };

  function preload() { load().catch(function () {}); }

  function select(i, scroll) {
    active = i;
    for (var k = 0; k < list.children.length; k++) {
      list.children[k].setAttribute("aria-selected", k === i ? "true" : "false");
    }
    if (i >= 0) input.setAttribute("aria-activedescendant", "q-opt-" + i);
    else input.removeAttribute("aria-activedescendant");
    if (scroll && i >= 0) list.children[i].scrollIntoView({ block: "nearest" });
  }
  function render(results) {
    items = results;
    list.textContent = "";
    results.forEach(function (r, i) {
      var li = document.createElement("li");
      li.id = "q-opt-" + i;
      li.setAttribute("role", "option");
      var type = document.createElement("span");
      type.className = "type"; type.textContent = TYPES[r.t] || "";
      var name = document.createElement("span");
      name.textContent = r.n;
      li.appendChild(type); li.appendChild(name);
      if (r.s) {
        var sub = document.createElement("span");
        sub.className = "sub"; sub.textContent = r.s;
        li.appendChild(sub);
      }
      li.addEventListener("mousedown", function (ev) {
        if (ev.button !== undefined && ev.button !== 0) return;
        ev.preventDefault(); go(i);
      });
      list.appendChild(li);
    });
    list.hidden = results.length === 0;
    input.setAttribute("aria-expanded", results.length ? "true" : "false");
    select(results.length ? 0 : -1);
  }
  /* Состояние выдачи вне listbox, объявляется диктору: «загружаем», «найдено N» (только для диктора), «ничего не
     найдено», «не удалось загрузить» с повтором и ссылкой на все бренды; при пустом поле состояния нет. */
  function link(text, url) {
    var a = document.createElement("a");
    a.href = url; a.textContent = text;
    return a;
  }
  function say(state, n) {
    status.textContent = "";
    status.className = state && state !== "found" ? "results status" : "sr";
    if (state === "loading") status.textContent = "Загружаем поиск…";
    else if (state === "found") status.textContent = "Найдено вариантов: " + n;
    else if (state === "none") status.append("Ничего не найдено. ", link("Все бренды", "/explore/"));
    else if (state === "error") {
      var retry = document.createElement("button");
      retry.type = "button"; retry.className = "btn"; retry.textContent = "Повторить";
      retry.addEventListener("click", function () { input.focus(); search(); });
      status.append("Не удалось загрузить поиск. ", retry, " ", link("Все бренды", "/explore/"));
    }
  }
  function go(i) { if (items[i]) window.location.href = items[i].u; }
  /* Номер запроса: ответ показывается, только если после него не было ввода, очистки, Escape и ухода фокуса. */
  function cancel() { seq++; render([]); say(""); }
  function search() {
    var q = input.value.trim(), my = ++seq;
    if (!q) { render([]); say(""); return; }
    if (!engine) say("loading");
    load().then(function () {
      if (my !== seq || input.value.trim() !== q) return;
      var found = engine.search(q);
      if (q.length === 1) found = found.filter(function (r) {
        return r.t === "b" && [r.n].concat(r.short || []).some(function (n) { return norm(n) === norm(q); });
      });
      function priority(r) {
        if (r.i === q) return 0;
        var exact = [r.n, r.legal].some(function (n) {
          return n && norm(n.replace(/\s+/g, " ").trim()) === norm(q.replace(/\s+/g, " "));
        });
        if (exact) return r.t === "o" ? 1 : 2;
        return 3;
      }
      found.sort(function (a, b) { return priority(a) - priority(b) || b.score - a.score; });
      found = found.slice(0, 10);
      found.sort(function (a, b) { return priority(a) - priority(b) || ORDER[a.t] - ORDER[b.t] || b.score - a.score; });
      render(found);
      say(found.length ? "found" : "none", found.length);
    }).catch(function () { if (my === seq) { render([]); say("error"); } });
  }

  input.addEventListener("focus", function () { if (input.value.trim()) search(); else preload(); });
  input.addEventListener("input", search);
  input.addEventListener("keydown", function (ev) {
    if (ev.key === "ArrowDown" && items.length) { ev.preventDefault(); select((active + 1) % items.length, true); }
    else if (ev.key === "ArrowUp" && items.length) { ev.preventDefault(); select((active - 1 + items.length) % items.length, true); }
    else if (ev.key === "Escape") { cancel(); }
  });
  input.form.addEventListener("submit", function (ev) { ev.preventDefault(); go(active >= 0 ? active : 0); });
  input.addEventListener("blur", function () {
    seq++;
    // фокус ушёл из формы поиска (кнопка «Повторить» — внутри) — выдача и состояние закрываются
    setTimeout(function () { if (!input.form.contains(document.activeElement)) { render([]); say(""); } }, 150);
  });
  input.form.addEventListener("focusout", function (ev) {
    if (ev.target !== input && !input.form.contains(ev.relatedTarget)) cancel();
  });
})();
