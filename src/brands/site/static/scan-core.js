/* «Кто владеет»: чистые функции сканера штрихкода — без DOM.
   В браузере — window.ScanCore, в Node — require(): так их проверяют тесты (tests/js). */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.ScanCore = factory();
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  var OFF = "https://world.openfoodfacts.org";
  var TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z", "и": "i",
    "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s",
    "т": "t", "у": "u", "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya"
  };

  /* Ключ сравнения названий — тот же, что brands.norm.match_key: по нему собран /scan/brands.json.
     Общие примеры для обеих функций — tests/js/match-key.json. */
  function matchKey(name) {
    var text = String(name || "").replace(/[®™©]/g, "").normalize("NFKC").toLowerCase(), out = "";
    for (var i = 0; i < text.length; i++) out += text[i] in TRANSLIT ? TRANSLIT[text[i]] : text[i];
    return out.replace(/[^a-z0-9]/g, "");
  }

  function cleanCode(text) { return String(text || "").replace(/[\s-]/g, ""); }

  /* Штрихкод товара: 8, 12 или 13 цифр (EAN-8, UPC-A, EAN-13) с верной контрольной цифрой. Остальное к Open Food
     Facts не уходит: опечатка и мусор с камеры — не сканирование. */
  function validCode(code) {
    if (!/^(\d{8}|\d{12}|\d{13})$/.test(code)) return false;
    var sum = 0;
    for (var i = code.length - 2, weight = 3; i >= 0; i--, weight = 4 - weight) sum += Number(code[i]) * weight;
    return (10 - sum % 10) % 10 === Number(code[code.length - 1]);
  }

  /* UPC-E (8 цифр: система счисления 0 или 1, шесть цифр, контрольная) → UPC-A (12 цифр); не UPC-E — null.
     Правило — ZXing UPCEReader.convertUPCEtoUPCA: вставка нулей зависит от последней из шести цифр. Контрольная цифра
     переносится как есть: проверяет её validCode уже у UPC-A. */
  function expandUpcE(code) {
    if (!/^[01]\d{7}$/.test(code)) return null;
    var d = code.slice(1, 7), last = d[5], body;
    if (last <= "2") body = d.slice(0, 2) + last + "0000" + d.slice(2, 5);
    else if (last === "3") body = d.slice(0, 3) + "00000" + d.slice(3, 5);
    else if (last === "4") body = d.slice(0, 4) + "00000" + d[4];
    else body = d.slice(0, 5) + "0000" + last;
    return code[0] + body + code[7];
  }

  /* Какие коды спросить у Open Food Facts, по порядку; пусто — это не штрихкод товара. Формат камеры (BarcodeDetector)
     решает сам: upc_e — проверка и запрос по развёрнутому UPC-A. Восемь цифр ручного ввода — сначала EAN-8 (если его
     сумма верна), затем UPC-A из UPC-E: код бывает верен в обеих трактовках, и угадывать по длине нельзя. */
  function readings(code, format) {
    var upca = code.length === 8 ? expandUpcE(code) : null;
    if (format === "upc_e" && code.length === 8) return upca && validCode(upca) ? [upca] : [];
    var out = validCode(code) ? [code] : [];
    if (!format && upca && validCode(upca)) out.push(upca);
    return out;
  }

  /* Только нужные поля; запрос шлёт scan.js без cookie и без адреса страницы. */
  function sameCode(request, returned) {
    var value = String(returned);
    if (!/^\d{8,14}$/.test(value)) return false;
    if (request.padStart(14, "0") === value.padStart(14, "0")) return true;
    return value.length === 8 && request.length >= 12 && expandUpcE(value) === request.slice(-12) &&
      (request.length === 12 || request[0] === "0");
  }

  function productUrl(code) { return OFF + "/api/v2/product/" + code + ".json?fields=code,brands,product_name"; }

  /* Исход сверки ответа Open Food Facts с индексом сайта (ключ названия → марки):
     found — бренд есть на сайте (entries — все марки с этим названием: у тёзок их несколько); unknown_brand — марки
     у нас нет; no_brand — у товара в OFF марка не указана; unknown_code — OFF не знает код. */
  function match(index, data) {
    var product = data && data.status === 1 && data.product;
    if (!product) return { state: "unknown_code" };
    var title = String(product.product_name || "").trim();
    var names = String(product.brands || "").split(",").map(function (n) { return n.trim(); }).filter(Boolean);
    if (!names.length) return { state: "no_brand", product: title };
    var entries = [], labels = [], seen = new Set();
    for (var i = 0; i < names.length; i++) {
      var key = matchKey(names[i]);
      if (Object.prototype.hasOwnProperty.call(index, key)) {
        labels.push(names[i]);
        index[key].forEach(function (entry) {
          if (!seen.has(entry.u)) { seen.add(entry.u); entries.push(entry); }
        });
      }
    }
    if (entries.length) {
      var found = { state: "found", brand: labels.join(", "), product: title, entries: entries };
      if (labels.length !== names.length) found.sourceBrands = names.join(", ");
      return found;
    }
    return { state: "unknown_brand", brand: names.join(", "), product: title };
  }

  return { matchKey: matchKey, cleanCode: cleanCode, validCode: validCode, expandUpcE: expandUpcE, readings: readings,
           sameCode: sameCode, productUrl: productUrl, match: match };
});
