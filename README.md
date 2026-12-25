<p align="center">
  <img src="src/brands/site/static/favicon.svg" alt="" width="72" height="72">
</p>

<h1 align="center">Brands</h1>

<p align="center">
  <strong>Which companies are behind the brands on Magnit’s grocery shelves?</strong><br>
  Scan a barcode, compare two brands and follow the evidence from the product label to the parent company.
</p>

<p align="center">
  <strong>English</strong> · <a href="README.ru.md">Русский</a><br>
  <a href="https://ktovladeet.ru/">Visit the site</a> · <a href="#features">Features</a> ·
  <a href="#screenshots">Screenshots</a> · <a href="#open-data">Open data</a> ·
  <a href="#getting-started">Getting started</a> · <a href="#documentation">Documentation</a>
</p>

[![The two juice brands have different manufacturers. Both paths lead to the same parent, Северная долина](docs/screenshots/compare-graph.png)](docs/screenshots/compare-graph.png)

*The labels on Letosad (Летосад) and Yablomir (Ябломир) juices name different manufacturers. The graph shows that one company, Северная долина, owns 100% of both. The [gallery](docs/screenshots/README.md) shows the working site with fictional brands, companies and products.*

[**Кто владеет**](https://ktovladeet.ru/) (“Who owns it?”) is a non-commercial, Russian-language directory of brands sold by the grocery chain Magnit. Each brand page shows what product labels, public registers and company reports establish, with a source and a date for each link. This repository contains the Python pipeline, the static site it builds and a [demo you can run without API keys](#getting-started).

## Features

### From a label to a parent company

- **Find a brand** by [name](https://ktovladeet.ru/) or [barcode](https://ktovladeet.ru/scan/). Use a supported camera or type the digits. With your consent, the browser sends the code to Open Food Facts and matches the returned brand against the directory.
- **Check what the evidence supports.** A factory can make juice under contract. A chain marked **по производителю** identifies the manufacturer’s corporate group. Establishing trademark ownership requires a separate link to a registered mark. [How the site evaluates evidence](https://ktovladeet.ru/methodology/).
- **[Compare two brands](https://ktovladeet.ru/compare/)** side by side. The site highlights companies they have in common and counts each brand’s products in categories where both appear. You can share a link to the comparison.
- **Check a specific link** against its source, copy its URL or flag an error for review. Subscribe to the RSS feed for a single brand or follow [changes across the directory](https://ktovladeet.ru/changes/).

### From one company to the whole shelf

- Look up a [company](https://ktovladeet.ru/companies/) by name or corporate tax ID. Follow the [ownership map](https://ktovladeet.ru/map/) from a parent company to its subsidiaries and the brands they make.
- Filter the [directory](https://ktovladeet.ru/explore/) by category, group, country or evidence level. Switch between a list, a table and a graph, or download the selection as CSV.
- Compare groups across categories in the [shelf overview](https://ktovladeet.ru/shelf/). **Shelf share** is the percentage of distinct branded products in a category attributed to a group. It measures the range of products in the sampled Magnit catalogue. Sales volumes and physical shelf space are outside the dataset.

In the [demo juice category](docs/screenshots/category.png), Брусничный лес leads all individual brands with 23 products. Group the brands by their manufacturers’ parent company and a different leader emerges. Северная долина accounts for 22 Letosad products and 13 Yablomir products, **35 out of 100, or 35% of the shelf**. The total includes five products from Пять яблок, a brand whose owner is unknown.

## Screenshots

Click any image for the full-size view. The [full gallery](docs/screenshots/README.md) follows the example from barcode lookup to the CSV files and explains how to reproduce the screenshots. The interface is in Russian.

| **Search and category overview** | **Brand profile and sources** |
| :---: | :---: |
| [![Home page with search and the leading groups in each category](docs/screenshots/home.png)](docs/screenshots/home.png) | [![Letosad’s manufacturer, its parent company and the dates of the checks](docs/screenshots/brand.png)](docs/screenshots/brand.png) |
| **Side-by-side comparison** | **One group on the graph** |
| [![Two juice brands with different manufacturers and a shared parent](docs/screenshots/compare.png)](docs/screenshots/compare.png) | [![Six brands, two manufacturers and one parent company](docs/screenshots/graph.png)](docs/screenshots/graph.png) |
| **Ownership map** | **Group profile** |
| [![Five groups and a separate brand with no known owner](docs/screenshots/map.png)](docs/screenshots/map.png) | [![The group has 86 products across five categories](docs/screenshots/group.png)](docs/screenshots/group.png) |
| **Shelf share in juice** | **Comparison across categories** |
| [![How 100 juice products are distributed among groups](docs/screenshots/category.png)](docs/screenshots/category.png) | [![Heatmap of five groups across five drinks categories](docs/screenshots/matrix.png)](docs/screenshots/matrix.png) |
| **Filtered directory** | **Open data** |
| [![Seven juice brands ready for CSV export](docs/screenshots/explore.png)](docs/screenshots/explore.png) | [![Dataset details, row counts and file checksums](docs/screenshots/data.png)](docs/screenshots/data.png) |

<p align="center">
  <a href="docs/screenshots/scan-mobile.png"><img src="docs/screenshots/scan-mobile.png" alt="Barcode lookup on a phone with a sample result for Letosad" width="240"></a>
  <a href="docs/screenshots/brand-mobile.png"><img src="docs/screenshots/brand-mobile.png" alt="Evidence for the brand on a phone" width="240"></a>
  <a href="docs/screenshots/category-mobile.png"><img src="docs/screenshots/category-mobile.png" alt="Juice shelf share on a phone" width="240"></a>
</p>

## Open data

[Download the dataset](https://ktovladeet.ru/data/) under **CC BY 4.0** and credit «Кто владеет», ktovladeet.ru. The [manifest](https://ktovladeet.ru/data/manifest.json) describes each column and lists observation dates, row counts and SHA-256 checksums.

| File | What you can check |
| --- | --- |
| [brands.csv](https://ktovladeet.ru/data/brands.csv) | The groups associated with a brand and where the chain starts (`chain_start`) |
| [orgs.csv](https://ktovladeet.ru/data/orgs.csv) | Registered company names, countries and identifiers |
| [edges.csv](https://ktovladeet.ru/data/edges.csv) | Relationships, ownership percentages, evidence levels and source IDs |
| [sources.csv](https://ktovladeet.ru/data/sources.csv) | Publishers, URLs and retrieval dates |
| [shelf.csv](https://ktovladeet.ru/data/shelf.csv) | Product counts by brand and category |

To reproduce a shelf share, join `shelf.csv` to `brands.csv` on `brand_id = id`. Split each brand’s product count equally among its `top_owner_ids`. Sum the counts for a group and divide by the category total, including products with no known owner. The count covers products seen within 45 days of the latest catalogue observation.

## Getting started

Visit [ktovladeet.ru](https://ktovladeet.ru/) or run the example from the screenshots with **Python 3.13+**. The demo creates a temporary SQLite database, resolves the ownership chains and writes the site to `data/readme-demo`. Building it requires no API keys, production database or calls to public registers.

Clone the repository with `git clone https://github.com/guru431/brands.git`. Run these commands in PowerShell from the repository root.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -c constraints.txt -e ".[dev]"
.venv\Scripts\python tools\capture_screenshots.py --demo
.venv\Scripts\python -m http.server 8765 --bind 127.0.0.1 --directory data\readme-demo
```

On Linux and macOS, create the environment with `python3`, use `.venv/bin/python` for the remaining commands and use forward slashes in paths.

1. Open the [juice comparison](http://127.0.0.1:8765/compare/#a=letosad&b=yablomir) and click **Показать на графе** (Show on graph). Use the theme button at the top right for the dark view above.
2. Open the [group graph](http://127.0.0.1:8765/explore/#view=graph&owner=0000000001) and find the other four brands made by the two manufacturers.
3. Check the 35% shown in the [juice category](http://127.0.0.1:8765/category/juice/) against the [local CSV files](http://127.0.0.1:8765/data/). Look for rows where `category_id` is `juice` in `shelf.csv`.

Stop the server with **Ctrl+C**. The static preview cannot accept correction reports. In a regular browser, barcode lookup contacts Open Food Facts with your consent. The screenshot script supplies a local response.

### Development

```powershell
.venv\Scripts\python -m brands --help
.venv\Scripts\python -m brands check-config
.venv\Scripts\python -m pytest -q
```

The fast suite skips slow, live and manual tests. Run `python -m pytest -q -m "not live and not manual" --timeout=300` for the full offline suite. JavaScript checks use Node.js and the correction form tests use PHP CLI. See the [testing guide](docs/operations.ru.md#тесты) for dependencies and the full suite. [Capturing the gallery](docs/screenshots/README.md#reproduce--повторить-съёмку) also requires Playwright.

## Architecture

<p align="center">
  <img src="docs/stack.svg" alt="Python 3.13+, SQLite, Jinja2, CSV data under CC BY 4.0">
</p>

```mermaid
flowchart LR
    Shelf["Magnit catalogue"] --> Store[("SQLite")]
    Records["Registers and reports"] --> Store
    Store --> Resolve["Resolve ownership"]
    Resolve --> Export["Verified export"]
    Export --> Data["CSV and manifest"]
    Export --> Site["Static site"]
```

The [pipeline](src/brands/sources/) checks manufacturers against declarations of conformity. It traces company ownership through Russia’s corporate register (ЕГРЮЛ), GLEIF, financial statements and annual reports. Rospatent records identify trademark holders by registration number. [The store](src/brands/store.py) records each claim with its source. The dataset excludes individuals’ names and tax IDs.

If the evidence cannot establish who controls a company, the [resolver](src/brands/resolve.py) stops the chain at the last confirmed link. When too many brands change owners at once, the new build waits for review and the [exporter](src/brands/export.py) uses the last accepted build.

The [site builder](src/brands/site/build.py) checks the export, renders HTML with Jinja2 and generates search indexes, the map and RSS feeds. JavaScript ships with the project. There is no separate frontend build.

## Documentation

| Guide | Contents |
| --- | --- |
| [Русское описание](README.ru.md) | Project overview in Russian |
| [Screenshot gallery](docs/screenshots/README.md) | Desktop and mobile views, demo data and capture instructions |
| [Data pipeline](docs/pipeline.ru.md) | Manufacturer checks, brands with identical names and conflicting evidence (Russian) |
| [Site and exports](docs/site.ru.md) | Shelf share, data formats, pages, ownership map and scanner (Russian) |
| [Operations](docs/operations.ru.md) | Configuration, commands, tests and deployment (Russian) |
| [Methodology](https://ktovladeet.ru/methodology/) | Sources, dates and evidence levels (Russian) |

## Contributors

[Codex](https://github.com/codex) and [Claude](https://github.com/claude) assist with this project.
