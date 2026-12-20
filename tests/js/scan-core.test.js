// scan-core.js: ключ сравнения названий (как brands.norm.match_key), контрольная цифра штрихкода, исходы сверки
// ответа Open Food Facts с индексом сайта.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const core = require("../../src/brands/site/static/scan-core.js");
const PAIRS = require("./match-key.json");

const INDEX = {
  dobryy: [{ n: "Добрый", u: "/brand/dobryy/", c: ["Соки, нектары, морсы"], o: [["Coca-Cola HBC AG", "/group/ch-x/"]] }],
  bonaqua: [{ n: "BonAqua", u: "/brand/bonaqua/", c: ["Вода"], o: [] }],
  president: [{ n: "President (молочные продукты)", u: "/brand/president/", c: ["Сыры"], o: [] },
              { n: "President (гигиена и уход)", u: "/brand/president-hygiene/", c: ["Личная гигиена"], o: [] }]
};
INDEX.bonaaqua = INDEX.bonaqua;

test("scan-core: ключ сравнения совпадает с brands.norm.match_key на общих примерах", () => {
  assert.ok(PAIRS.length > 20);
  PAIRS.forEach(([name, key]) => assert.equal(core.matchKey(name), key, name));
});

test("scan-core: штрихкод — 8, 12 или 13 цифр с верной контрольной цифрой", () => {
  ["4607042438776", "86946247", "036000291452"].forEach((code) => assert.equal(core.validCode(code), true, code));
  // опечатка в последней цифре, девять цифр, буквы, пусто
  ["4607042438777", "460704243", "46070424387a6", ""].forEach((code) => assert.equal(core.validCode(code), false, code));
  assert.equal(core.cleanCode(" 4 607042-438776 "), "4607042438776");
});

test("scan-core: UPC-E разворачивается в UPC-A по правилу ZXing — ветки по последней цифре 0–2, 3, 4, 5–9", () => {
  [["04252614", "042100005264"],   // 0–2: две цифры производителя, последняя цифра, 0000, три цифры
   ["01234531", "012300000451"],   // 3: три цифры, 00000, две
   ["01234543", "012340000053"],   // 4: четыре цифры, 00000, одна
   ["06543273", "065432000073"],   // 5–9: пять цифр, 0000, последняя цифра
   ["12345649", "123450000069"]]   // система счисления 1
    .forEach(([upce, upca]) => {
      assert.equal(core.expandUpcE(upce), upca, upce);
      assert.equal(core.validCode(upca), true, upca);
    });
  // система счисления только 0 или 1; не восемь цифр — не UPC-E
  ["24252614", "96385074", "0425261", "042526140", "0425261a"].forEach((code) => assert.equal(core.expandUpcE(code), null, code));
});

test("scan-core: какие коды спросить — формат камеры решает, ручной ввод восьми цифр пробует EAN-8, затем UPC-A", () => {
  const json = (v) => JSON.stringify(v);
  // камера сказала upc_e: проверка и запрос — по развёрнутому UPC-A; уже развёрнутый (12 цифр) — как есть
  assert.equal(json(core.readings("04252614", "upc_e")), json(["042100005264"]));
  assert.equal(json(core.readings("06543273", "upc_e")), json(["065432000073"]));
  assert.equal(json(core.readings("042100005264", "upc_e")), json(["042100005264"]));
  assert.equal(json(core.readings("04252615", "upc_e")), json([]));   // неверная контрольная цифра
  // камера сказала ean_8: сумма EAN-8, без разворота
  assert.equal(json(core.readings("96385074", "ean_8")), json(["96385074"]));
  assert.equal(json(core.readings("04252614", "ean_8")), json([]));
  // ручной ввод: настоящий EAN-8 (система 9 — не UPC-E), UPC-E с неверной суммой EAN-8, верный в обеих трактовках
  assert.equal(json(core.readings("96385074")), json(["96385074"]));
  assert.equal(json(core.readings("04252614")), json(["042100005264"]));
  assert.equal(json(core.readings("06543273")), json(["06543273", "065432000073"]));
  assert.equal(json(core.readings("4607042438776")), json(["4607042438776"]));
  assert.equal(json(core.readings("04252615")), json([]));
  assert.equal(json(core.readings("12345")), json([]));
});

test("scan-core: запрос к Open Food Facts — только поля кода, марки и названия товара", () => {
  assert.equal(core.productUrl("4607042438776"),
    "https://world.openfoodfacts.org/api/v2/product/4607042438776.json?fields=code,brands,product_name");
});

test("scan-core: марка товара находится среди брендов сайта по любому из названий поля brands", () => {
  const found = core.match(INDEX, { status: 1, product: { brands: "Мултон, ДОБРЫЙ", product_name: " Нектар " } });
  assert.deepEqual(found, { state: "found", brand: "ДОБРЫЙ", sourceBrands: "Мултон, ДОБРЫЙ",
                            product: "Нектар", entries: INDEX.dobryy });
  // вариант написания из [brand_variants] — второй ключ того же бренда
  assert.equal(core.match(INDEX, { status: 1, product: { brands: "Bonaaqua" } }).entries[0].n, "BonAqua");
  // тёзки: по одному ключу — все марки с этим названием
  assert.equal(core.match(INDEX, { status: 1, product: { brands: "President" } }).entries.length, 2);
});

test("scan-core: марки нет на сайте, марка не указана, код неизвестен — разные исходы", () => {
  assert.deepEqual(core.match(INDEX, { status: 1, product: { brands: "Lipton", product_name: "Чай" } }),
    { state: "unknown_brand", brand: "Lipton", product: "Чай" });
  assert.deepEqual(core.match(INDEX, { status: 1, product: { brands: " , ", product_name: "Сок" } }),
    { state: "no_brand", product: "Сок" });
  assert.deepEqual(core.match(INDEX, { status: 0, status_verbose: "product not found" }), { state: "unknown_code" });
  assert.deepEqual(core.match(INDEX, null), { state: "unknown_code" });
});

test("scan-core: марка с именем свойства объекта не находит «бренд» в самом индексе", () => {
  ["constructor", "__proto__", "toString", "!!!"].forEach((name) => {
    assert.equal(core.match(INDEX, { status: 1, product: { brands: name } }).state, "unknown_brand", name);
  });
});
