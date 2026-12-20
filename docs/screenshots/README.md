# Brands screenshots · Скриншоты «Кто владеет»

[English overview](../../README.md) · [Русское описание](../../README.ru.md)

These are browser captures of the Russian interface in dark mode. The fictional catalogue contains 22 brands, 11 companies and 317 products. The demo uses the same ownership resolver, CSV export and page templates as the public site.

На снимках русский интерфейс в тёмной теме. В вымышленном каталоге 22 марки, 11 компаний и 317 товаров. Демо использует те же правила построения цепочек, выгрузку CSV и шаблоны страниц, что и публичный сайт.

## Gallery · Галерея

| Screen / Экран | What to look for / Что показано |
| --- | --- |
| [Group graph / Граф группы](graph.png) | Six brands, two manufacturers and one parent company / Шесть марок, два изготовителя и одна материнская компания |
| [Home / Главная](home.png) | Search, coverage and category leaders / Поиск, охват каталога и лидеры в категориях |
| [Brand / Марка](brand.png) | Evidence for Летосад and the date of each check / Основание ответа для «Летосада» и даты проверок |
| [Comparison / Сравнение](compare.png) | Two juice brands with different manufacturers in the same group / Две марки сока от разных производителей одной группы |
| [Map / Карта](map.png) | Five groups and a separate area for a brand with no known owner / Пять групп и отдельный блок для марки без установленного владельца |
| [Group / Группа](group.png) | Северная долина across five drink categories / Доля «Северной долины» в пяти категориях напитков |
| [Category / Категория](category.png) | How 100 juice products split between groups, including five unassigned items / Распределение 100 товаров в соках, включая пять без установленной группы |
| [Heatmap / Матрица](matrix.png) | Each group's share of the catalogue by category / Доля полки каждой группы по категориям |
| [Directory / Каталог](explore.png) | Filtered table of juice brands ready to export / Таблица марок сока для выгрузки в CSV |
| [Mobile profile / Карточка на телефоне](brand-mobile.png) | What the label establishes and where the evidence ends / Что известно по этикетке и где заканчивается цепочка |
| [Mobile scanner / Сканер на телефоне](scan-mobile.png) | Manual barcode input and a simulated match for Летосад / Ручной ввод штрихкода и демонстрационный результат для «Летосада» |

The [manifest](manifest.json) records the route, viewport, theme and language of each PNG. Desktop views use **1440 × 1000** pixels. Phone views use **390 × 844** with touch emulation.

В [манифесте](manifest.json) указаны путь страницы, размер окна, тема и язык для каждого PNG. Настольные снимки сделаны при **1440 × 1000** пикселей, мобильные при **390 × 844** с эмуляцией касаний.

## Reproduce · Повторить съёмку

Start with the [development environment](../../README.md#getting-started). On Windows the script uses Microsoft Edge. On Linux and macOS, install Chromium with `.venv/bin/python -m playwright install chromium` after installing Playwright.

Подготовьте [окружение проекта](../../README.ru.md#начало-работы). В Windows скрипт использует Microsoft Edge. В Linux и macOS после установки Playwright установите Chromium командой `.venv/bin/python -m playwright install chromium`.

```powershell
.venv\Scripts\python -m pip install playwright
.venv\Scripts\python tools\capture_screenshots.py
```

The [capture script](../../tools/capture_screenshots.py) builds a fresh temporary site, serves files directly to the browser and blocks external requests. A local fixture answers the scanner lookup. The script checks screen readiness, theme, language, horizontal overflow and browser errors before saving the viewport. Use `--output <directory>` to write a separate set of images.

[Скрипт съёмки](../../tools/capture_screenshots.py) собирает временный сайт, передаёт файлы прямо в браузер и блокирует внешние запросы. На запрос сканера отвечает локальная заглушка. Перед сохранением снимка скрипт проверяет готовность экрана, тему, язык, выход страницы за ширину окна и ошибки браузера. Чтобы сохранить снимки отдельно, укажите `--output <каталог>`.
