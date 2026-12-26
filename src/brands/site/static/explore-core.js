/* «Кто владеет»: чистые функции режима изучения, графа и сравнения — без DOM.
   В браузере — window.ExploreCore, в Node — require(): так их проверяют тесты (tests/js). */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.ExploreCore = factory();
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  var FACETS = ["cat", "owner", "country", "ret", "kind", "lvl", "basis", "quality", "shelf", "chg"];
  var TYPES = ["brands", "companies", "groups"];
  var VIEWS = ["list", "table", "graph"];
  var LEVELS = ["registry", "company_report", "press", "none"];
  var UP = { holder: true, owner: true, chain_end: true };
  var DAY = 86400000;
  var BASIS = { trademark: "По товарному знаку", manufacturer: "По производителю с этикетки",
                incomplete: "Цепочка не завершена", none: "Цепочки нет" };

  function uniq(list) {
    var seen = {}, out = [];
    list.forEach(function (v) { if (!seen[v]) { seen[v] = true; out.push(v); } });
    return out;
  }
  function push(map, key, value) { (map[key] = map[key] || []).push(value); }

  function index(data) {
    var ix = { data: data, brands: data.brands, orgs: data.orgs, brandById: {}, bySlug: {}, parent: {},
               children: {}, catName: {}, bySubject: {}, byObject: {} };
    data.brands.forEach(function (b) { ix.brandById[b.id] = b; });
    Object.keys(data.orgs).forEach(function (ref) { ix.bySlug[data.orgs[ref].s] = ref; });
    data.categories.forEach(function (c) {
      ix.parent[c.id] = c.parent || null;
      ix.catName[c.id] = c.name;
      push(ix.children, c.parent || "", c.id);
    });
    data.edges.forEach(function (e) { push(ix.bySubject, e[0], e); push(ix.byObject, e[2], e); });
    ix.cutoff = new Date(Date.parse(data.built + "T00:00:00Z") - 365 * DAY).toISOString().slice(0, 10);
    return ix;
  }

  /* --- состояние в адресе: #type=…&view=…&cat=a,b&owner=<slug>&…&sort=-asof --- */

  function emptyState() {
    var s = { type: "brands", view: "list", sort: "name" };
    FACETS.forEach(function (f) { s[f] = []; });
    return s;
  }

  /* «#a=1&b=2» → {a: "1", b: "2"}; часть с битым %-кодом (decodeURIComponent бросает URIError) пропускается. */
  function parseHash(hash) {
    var out = {};
    String(hash || "").replace(/^#/, "").split("&").forEach(function (part) {
      if (!part) return;
      var i = part.indexOf("="), key, value;
      try {
        key = decodeURIComponent(i < 0 ? part : part.slice(0, i));
        value = i < 0 ? "" : decodeURIComponent(part.slice(i + 1));
      } catch (e) { return; }
      out[key] = value;
    });
    return out;
  }

  function parseState(hash) {
    var s = emptyState(), parts = parseHash(hash);
    Object.keys(parts).forEach(function (key) {
      var value = parts[key];
      if (key === "type" && TYPES.indexOf(value) >= 0) s.type = value;
      else if (key === "view" && VIEWS.indexOf(value) >= 0) s.view = value;
      else if (key === "sort" && /^-?[a-z]+$/.test(value)) s.sort = value;
      else if (FACETS.indexOf(key) >= 0) s[key] = uniq(value.split(",").filter(Boolean));
    });
    return s;
  }

  function formatState(s) {
    var parts = [];
    if (s.type !== "brands") parts.push("type=" + s.type);
    if (s.view !== "list") parts.push("view=" + s.view);
    FACETS.forEach(function (f) {
      if (s[f].length) parts.push(f + "=" + s[f].map(encodeURIComponent).join(","));
    });
    if (s.sort !== "name") parts.push("sort=" + s.sort);
    return parts.length ? "#" + parts.join("&") : "";
  }

  /* Значения, которых нет в данных (старая ссылка, переименованный slug), отбрасываются. */
  function cleanState(ix, s) {
    var known = {
      cat: function (v) { return Object.hasOwn(ix.catName, v); }, owner: function (v) { return Object.hasOwn(ix.bySlug, v); },
      country: function (v) { return Object.hasOwn(ix.data.countries, v); }, ret: function (v) { return Object.hasOwn(ix.data.retailers, v); },
      kind: function (v) { return v === "maker" || v === "pl"; }, lvl: function (v) { return LEVELS.indexOf(v) >= 0; },
      quality: function (v) { return ["conflict", "indirect", "stale"].indexOf(v) >= 0; },
      basis: function (v) { return Object.hasOwn(BASIS, v); },
      shelf: function (v) { return v === "unknown" || v === "fresh"; },
      chg: function (v) { return v === "1"; }
    };
    var out = Object.assign({}, s);
    FACETS.forEach(function (f) { out[f] = s[f].filter(known[f]); });
    return out;
  }

  /* --- фасеты: внутри фасета «ИЛИ», между фасетами «И» --- */

  function withAncestors(ix, cats) {
    var out = [];
    cats.forEach(function (c) { for (var x = c; x && out.indexOf(x) < 0; x = ix.parent[x]) out.push(x); });
    return out;
  }

  function values(ix, b) {
    var basis = (b.basis || []).slice();
    if (!basis.length) basis.push("none");
    else if (!b.tops.length || b.incomplete) basis.push("incomplete");
    return {
      cat: withAncestors(ix, b.cat),
      owner: b.tops.map(function (t) { return ix.orgs[t] ? ix.orgs[t].s : t; }),
      country: uniq(b.tops.map(function (t) { return ix.orgs[t] ? ix.orgs[t].c : ""; }).filter(Boolean)),
      ret: b.ret,
      kind: [b.pl.length ? "pl" : "maker"],
      lvl: [b.lvl],
      basis: basis,
      quality: ["conflict", "indirect", "stale"].filter(function (key) { return b[key]; }),
      shelf: !(b.shelf || []).length ? [] :
        b.tops.some(function (t) { return Object.hasOwn(ix.orgs, t); }) ? ["fresh"] : ["fresh", "unknown"],
      chg: b.chg && b.chg >= ix.cutoff ? ["1"] : []
    };
  }

  function matches(ix, b, state, skip) {
    var v = values(ix, b);
    if ((state.shelf || []).length) v.cat = withAncestors(ix, b.shelf || []);
    if (skip === "shelf" && state.cat.length && !withAncestors(ix, b.shelf || []).some(function (c) {
      return state.cat.indexOf(c) >= 0;
    })) return false;
    return FACETS.every(function (f) {
      return f === skip || !(state[f] || []).length || v[f].some(function (x) { return state[f].indexOf(x) >= 0; });
    });
  }

  function select(ix, state) {
    return ix.brands.filter(function (b) { return matches(ix, b, state, null); });
  }

  /* Счётчик значения — число брендов при всех остальных фасетах (сам фасет не учитывается). */
  function counts(ix, state) {
    var out = {};
    FACETS.forEach(function (f) {
      out[f] = {};
      ix.brands.forEach(function (b) {
        if (!matches(ix, b, state, f)) return;
        values(ix, b)[f].forEach(function (k) { out[f][k] = (out[f][k] || 0) + 1; });
      });
    });
    return out;
  }

  /* --- строки списка и таблиц --- */

  function names(ix, refs) {
    return refs.map(function (r) { return ix.orgs[r] ? ix.orgs[r].n : r; });
  }
  function countryName(ix, code) { return (ix.data.countries || {})[code] || code || ""; }

  /* Цепочка начинается с производителя, а не со знака — бейдж «по производителю», как на карточке.
     Правило то же, что resolve.brand_starts: нет правообладателя подтверждённого знака, есть подтверждённый производитель. */
  function byMaker(ix, b) {
    var own = ix.bySubject["brand:" + b.id] || [];
    var holder = own.some(function (e) {
      return e[1] === "uses_trademark" && e[4] !== "unconfirmed" &&
        (ix.bySubject[e[2]] || []).some(function (h) { return h[1] === "holder" && h[4] !== "unconfirmed"; });
    });
    return !holder && own.some(function (e) { return e[1] === "manufacturer" && e[4] !== "unconfirmed"; });
  }

  function brandRows(ix, brands) {
    return brands.map(function (b) {
      return {
        id: b.id, name: b.n, url: b.u, cat: b.cat.map(function (c) { return ix.catName[c] || c; }).join(", "),
        maker: names(ix, b.makers).join(", "), owner: names(ix, b.tops).join(", "),
        country: values(ix, b).country.map(function (c) { return countryName(ix, c); }).join(", "),
        asof: b.asof || "", lvl: b.lvl, stale: b.stale,
        pl: b.pl.length > 0,
        basis: values(ix, b).basis.map(function (key) { return BASIS[key]; }).join(", "),
        freshness: b.stale ? "Устарело" : ""
      };
    });
  }

  /* Юрлица цепочки бренда: вверх от производителей и правообладателей по подтверждённым связям. */
  function chainOrgs(ix, b) {
    if (b.companies) return b.companies;
    var found = {}, queue = [];
    (ix.bySubject["brand:" + b.id] || []).forEach(function (e) {
      if ((e[1] === "manufacturer" || e[1] === "uses_trademark") && e[4] !== "unconfirmed") queue.push(e[2]);
    });
    while (queue.length) {
      var x = queue.pop();
      if (found[x]) continue;
      if (x.indexOf("org:") === 0) found[x] = true;
      (ix.bySubject[x] || []).forEach(function (e) {
        if (UP[e[1]] && e[4] !== "unconfirmed" && e[2].indexOf("end:") !== 0) queue.push(e[2]);
      });
    }
    return Object.keys(found);
  }

  function companyRows(ix, brands) {
    var count = {};
    brands.forEach(function (b) { chainOrgs(ix, b).forEach(function (r) { count[r] = (count[r] || 0) + 1; }); });
    return Object.keys(count).sort().map(function (r) {
      var o = ix.orgs[r] || { n: r, c: "", u: null, g: null, i: "" };
      return { id: r, name: o.n, url: o.u, country: countryName(ix, o.c), inn: o.i,
               group: o.g && ix.orgs[o.g] ? ix.orgs[o.g].n : "", count: count[r] };
    });
  }

  function groupRows(ix, brands) {
    var count = {};
    brands.forEach(function (b) { b.tops.forEach(function (t) { count[t] = (count[t] || 0) + 1; }); });
    return Object.keys(count).sort().map(function (r) {
      var o = ix.orgs[r] || { n: r, c: "", s: "" };
      return { id: r, name: o.n, url: o.s ? "/group/" + o.s + "/" : null, country: countryName(ix, o.c), count: count[r] };
    });
  }

  function sortRows(rows, sort) {
    var desc = sort.charAt(0) === "-", key = desc ? sort.slice(1) : sort;
    return rows.slice().sort(function (a, b) {
      var x = a[key], y = b[key];
      if (x === "" || x === null || x === undefined) return (y === "" || y === null || y === undefined) ? 0 : 1;
      if (y === "" || y === null || y === undefined) return -1;
      var c = typeof x === "number" ? x - y : String(x).localeCompare(String(y), "ru");
      return (desc ? -c : c) || String(a.id).localeCompare(String(b.id));
    });
  }

  /* CSV для Excel: UTF-8 с BOM, CRLF. Значение, которое Excel может принять за формулу, экранируется апострофом
     (OWASP «CSV Injection»): начало с =, +, -, @, табуляции или \r, а также =, +, -, @ после пробелов. */
  function csv(columns, rows) {
    function esc(v) {
      v = v === null || v === undefined ? "" : String(v);
      if (/^(\s*[=+\-@]|[\t\r])/.test(v)) v = "'" + v;
      return /[",\r\n;]/.test(v) ? '"' + v.replace(/"/g, '""') + '"' : v;
    }
    // «;» — разделитель списков в русской локали: Excel по двойному щелчку делит по нему столбцы, по запятой — нет
    var lines = [columns.map(function (c) { return esc(c.title); }).join(";")];
    rows.forEach(function (r) { lines.push(columns.map(function (c) { return esc(r[c.key]); }).join(";")); });
    return "﻿" + lines.join("\r\n") + "\r\n";
  }

  /* --- граф: узлы {id, t, n, u, c, g, x}, рёбра {s, r, o, p, l} --- */

  function nodeFor(ix, id) {
    if (id.indexOf("brand:") === 0) {
      var b = ix.brandById[id.slice(6)];
      return { id: id, t: "brand", n: b ? b.n : id.slice(6), u: b ? b.u : null, g: b && b.tops.length ? b.tops[0] : null };
    }
    if (id.indexOf("tm:") === 0) return { id: id, t: "tm", n: "№ " + id.slice(3), u: null };
    if (id.indexOf("end:") === 0) {
      var at = id.indexOf("@"), code = id.slice(4, at < 0 ? undefined : at), org = at < 0 ? "" : id.slice(at + 1);
      return { id: id, t: "end", n: ix.data.ends[code] || code, u: null, g: ix.orgs[org] ? ix.orgs[org].g : null };
    }
    var o = ix.orgs[id];
    return o ? { id: id, t: "org", n: o.n, c: o.c, u: o.u, g: o.g, x: o.x } : { id: id, t: "org", n: id, u: null };
  }

  function edgeOf(e) { return { s: e[0], r: e[1], o: e[2], p: e[3], l: e[4] }; }

  function graphOf(ix, ids, edges) {
    return { nodes: Object.keys(ids).sort().map(function (id) {
      var node = nodeFor(ix, id);
      if (node.g && ix.orgs[node.g]) node.gn = ix.orgs[node.g].n;
      return node;
    }), edges: edges.map(edgeOf) };
  }

  /* Граф выборки: бренды, их знаки и производители, вверх — правообладатели, владельцы и концы цепочки. */
  function selectionGraph(ix, brands) {
    var ids = {}, edges = [], seen = {}, queue = [];
    function take(e) {
      var k = e[0] + "|" + e[1] + "|" + e[2];
      if (seen[k]) return;
      seen[k] = true; edges.push(e); ids[e[0]] = true; ids[e[2]] = true; queue.push(e[2]);
    }
    brands.forEach(function (b) {
      ids["brand:" + b.id] = true;
      (ix.bySubject["brand:" + b.id] || []).forEach(function (e) {
        if ((e[1] === "manufacturer" || e[1] === "uses_trademark") && e[4] !== "unconfirmed") take(e);
      });
    });
    while (queue.length) {
      (ix.bySubject[queue.pop()] || []).forEach(function (e) { if (UP[e[1]] && e[4] !== "unconfirmed") take(e); });
    }
    return graphOf(ix, ids, edges);
  }

  /* Соседи узла для «Раскрыть»: все связи с ним в обе стороны, в том числе неподтверждённые. */
  function neighbors(ix, id) {
    var ids = {}, edges = (ix.bySubject[id] || []).concat(ix.byObject[id] || []);
    ids[id] = true;
    edges.forEach(function (e) { ids[e[0]] = true; ids[e[2]] = true; });
    return graphOf(ix, ids, edges);
  }

  function merge(a, b) {
    var nodes = {}, edges = {};
    a.nodes.concat(b.nodes).forEach(function (n) {
      var previous = nodes[n.id];
      nodes[n.id] = previous && previous.u && !n.u ? Object.assign({}, n, { u: previous.u }) : n;
    });
    a.edges.concat(b.edges).forEach(function (e) { edges[e.s + "|" + e.r + "|" + e.o] = e; });
    return { nodes: Object.keys(nodes).sort().map(function (k) { return nodes[k]; }),
             edges: Object.keys(edges).sort().map(function (k) { return edges[k]; }) };
  }

  /* --- сравнение: общий владелец двух брендов по цепочкам из graph.json --- */

  function orgsOf(chain) {
    return chain.filter(function (s) { return s.ref && s.ref.indexOf("org:") === 0 && !s.dashed; })
                .map(function (s) { return s.ref; });
  }

  /* {kind: "top", ref} — совпали верхние владельцы; {kind: "nearest", ref} — общее звено, ближайшее к брендам;
     null — общих владельцев нет. Неподтверждённые звенья не участвуют. */
  function commonOwner(chainsA, chainsB, meta) {
    var orgsA = chainsA.map(orgsOf), orgsB = chainsB.map(orgsOf);
    function tops(chains, orgs) {
      return orgs.map(function (org, i) {
        var m = meta && meta.get(chains[i]);
        if (m && (m.stop_reason || m.conflict)) return null;
        return m && Object.hasOwn(m, "top") ? m.top : org[org.length - 1];
      }).filter(Boolean);
    }
    var topsB = tops(chainsB, orgsB), topsA = tops(chainsA, orgsA).sort();
    for (var i = 0; i < topsA.length; i++) if (topsB.indexOf(topsA[i]) >= 0) return { kind: "top", ref: topsA[i] };
    var allB = [].concat.apply([], orgsB), best = null, rank = Infinity;
    orgsA.forEach(function (chain) {
      chain.forEach(function (ref, pos) { if (allB.indexOf(ref) >= 0 && pos < rank) { best = ref; rank = pos; } });
    });
    return best ? { kind: "nearest", ref: best } : null;
  }

  /* Итог сравнения двух graph.json: {kind, ref, byMaker, top, paths} или null. Сначала совпадение ищется в цепочках
     от товарного знака с обеих сторон — оно говорит об общем праве на марки. Нет такого — в любых цепочках; тогда
     byMaker: хотя бы одна сторона дошла до общего звена от производителя с этикетки (как «по производителю» на
     карточке), а производство марки не доказывает, что права на неё у той же группы.
     kind: "top" — общий верхний владелец; "maker" — у обеих марок один производитель с этикетки (top — их общий
     верхний владелец, если он есть); "nearest" — общее промежуточное звено. paths — шаги каждой стороны от марки
     до совпадения включительно. */
  function compare(a, b) {
    function marks(g) {
      return g.chains.filter(function (c, i) { return ((g.chain_meta || [])[i] || {}).start === "trademark"; });
    }
    function path(chains, ref) {
      for (var i = 0; i < chains.length; i++) {
        for (var k = 0; k < chains[i].length; k++) {
          if (chains[i][k].ref === ref && !chains[i][k].dashed) return chains[i].slice(0, k + 1);
        }
      }
      return [];
    }
    function makerOf(chains) {
      return chains.filter(function (c) { return c[0] && c[0].kind === "manufacturer" && !c[0].dashed; })
                   .map(function (c) { return c[0].ref; });
    }
    var meta = new Map();
    [a, b].forEach(function (g) {
      g.chains.forEach(function (c, i) { meta.set(c, (g.chain_meta || [])[i]); });
    });
    var ca = marks(a), cb = marks(b), res = commonOwner(ca, cb, meta), byMaker = !res, top = null;
    if (byMaker) {
      ca = a.chains; cb = b.chains;
      res = commonOwner(ca, cb, meta);
      if (!res) return null;
      var makersB = makerOf(cb), maker = makerOf(ca).filter(function (r) { return makersB.indexOf(r) >= 0; }).sort()[0];
      if (maker) {
        ca = ca.filter(function (c) { return c[0] && c[0].ref === maker; });
        cb = cb.filter(function (c) { return c[0] && c[0].ref === maker; });
        var up = commonOwner(ca, cb, meta);
        top = up && up.kind === "top" && up.ref !== maker ? up.ref : null;
        res = { kind: "maker", ref: maker };
      }
    }
    return { kind: res.kind, ref: res.ref, byMaker: byMaker, top: top,
             paths: [path(ca, top || res.ref), path(cb, top || res.ref)] };
  }

  return {
    FACETS: FACETS, LEVELS: LEVELS, BASIS: BASIS, index: index, emptyState: emptyState, parseHash: parseHash, parseState: parseState,
    formatState: formatState, cleanState: cleanState, values: values, select: select, counts: counts,
    byMaker: byMaker, brandRows: brandRows, companyRows: companyRows, groupRows: groupRows, sortRows: sortRows, csv: csv,
    nodeFor: nodeFor, selectionGraph: selectionGraph, neighbors: neighbors, merge: merge, orgsOf: orgsOf,
    commonOwner: commonOwner, compare: compare
  };
});
