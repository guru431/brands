<p align="center">
  <img src="src/brands/site/static/favicon.svg" alt="Brands" width="88" height="88">
</p>

<h1 align="center">Brands</h1>

<p align="center">
  <strong>Who owns the brands on Russian grocery shelves?</strong><br>
  Trace a label to a corporate group, compare two brands and check the source for each link.
</p>

<p align="center">
  <a href="README.md"><strong>English</strong></a> · <a href="README.ru.md">Русский</a><br>
  <a href="https://ktovladeet.ru/">ktovladeet.ru</a> · <a href="#features">Features</a> ·
  <a href="#screenshots">Screenshots</a> · <a href="#getting-started">Getting started</a> ·
  <a href="#documentation">Documentation</a>
</p>

<p align="center">
  <img src="docs/stack.svg" alt="Python 3.13+, SQLite, Jinja2, CSV data under CC BY 4.0">
</p>

[![Six brands lead to two manufacturers and one parent company in the interactive graph](docs/screenshots/graph.png)](docs/screenshots/graph.png)

[**Кто владеет**](https://ktovladeet.ru/) (“Who owns it?”) is a non-commercial, Russian-language directory of grocery brands. This repository contains the Python data pipeline and the static site it builds from public records and the Magnit grocery catalogue.

In the demo above, the juice brands **Летосад** and **Ябломир** list different manufacturers. Both manufacturers belong to **Северная долина**. The graph shows how the companies are connected. Establishing who owns the trademarks requires separate evidence.

> The screenshots show the Russian interface in dark mode with fictional brands, companies and product counts. [Try the same example locally](#getting-started).

## Features

### Follow a brand

- [Search](https://ktovladeet.ru/) by brand, company or corporate tax ID. Check the product category when two brands share a name.
- Open a brand page to see where the chain starts, the source and date for each link, and why the trail ends. Flag a specific link for review or follow changes via RSS.
- [Compare two brands](https://ktovladeet.ru/compare/) side by side. Highlight a shared manufacturer or parent company and copy a link to the comparison.
- [Scan a barcode](https://ktovladeet.ru/scan/) with a supported camera or enter the digits. With your consent, the browser sends the code to Open Food Facts and matches the returned brand against the site's index.

### Explore the shelf

- Use the [ownership map](https://ktovladeet.ru/map/) to move from a group to its subsidiaries and brands. Open a group profile to see where its products appear.
- [Filter the directory](https://ktovladeet.ru/explore/) by category, group, country or evidence level. Switch between a list, a table and a graph, or download the selection as CSV.
- Compare groups across categories in the [shelf overview](https://ktovladeet.ru/shelf/). **Shelf share** counts distinct branded products in the sampled Magnit catalogue. Sales volumes and physical shelf space are outside the dataset.

In the [demo juice category](docs/screenshots/category.png), Летосад has 22 products and Ябломир has 13. Together they account for **35 of 100 products**, giving their manufacturers' group a **35% shelf share**. The total includes five products whose group is unknown. The calculation uses products seen within 45 days of the latest catalogue observation.

### Check the evidence and reuse the data

The pipeline checks the manufacturer on a label against declarations of conformity. It follows company ownership through Russia's corporate register (ЕГРЮЛ), GLEIF, financial statements and company reports. Rospatent records identify trademark holders by registration number. Linking a brand to that number requires separate verification, so the site marks chains that start with the manufacturer. [Read the methodology](https://ktovladeet.ru/methodology/).

The [open dataset](https://ktovladeet.ru/data/) is published under **CC BY 4.0** with attribution to «Кто владеет», ktovladeet.ru. The [manifest](https://ktovladeet.ru/data/manifest.json) lists the schema, observation dates, row counts and SHA-256 checksums.

| File | What to look for |
| --- | --- |
| [brands.csv](https://ktovladeet.ru/data/brands.csv) | Brand names, categories, top groups and the starting point of each chain |
| [orgs.csv](https://ktovladeet.ru/data/orgs.csv) | Companies, countries and registration identifiers |
| [edges.csv](https://ktovladeet.ru/data/edges.csv) | Relationships, ownership percentages, evidence levels and source IDs |
| [sources.csv](https://ktovladeet.ru/data/sources.csv) | Publishers, URLs and retrieval dates |
| [shelf.csv](https://ktovladeet.ru/data/shelf.csv) | Product counts by brand and category |

## Screenshots

Click any image for the full-size view. The [gallery](docs/screenshots/README.md) includes the steps to reproduce all 11 screenshots.

| Search and category overview | Brand and sources |
| --- | --- |
| [![Home page with search and category leaders](docs/screenshots/home.png)](docs/screenshots/home.png) | [![Летосад profile with evidence and dates](docs/screenshots/brand.png)](docs/screenshots/brand.png) |
| Side-by-side comparison | Ownership map |
| [![Two juice brands with a shared parent company](docs/screenshots/compare.png)](docs/screenshots/compare.png) | [![Five groups, their manufacturers and brands](docs/screenshots/map.png)](docs/screenshots/map.png) |
| Group profile | Filtered directory |
| [![One group's brands and presence across categories](docs/screenshots/group.png)](docs/screenshots/group.png) | [![Juice brands filtered for CSV export](docs/screenshots/explore.png)](docs/screenshots/explore.png) |
| Shelf share in one category | Shelf share across categories |
| [![Breakdown of 100 juice products by group](docs/screenshots/category.png)](docs/screenshots/category.png) | [![Heatmap of five groups across five drink categories](docs/screenshots/matrix.png)](docs/screenshots/matrix.png) |

<p align="center">
  <a href="docs/screenshots/brand-mobile.png"><img src="docs/screenshots/brand-mobile.png" alt="Brand profile on a phone" width="260"></a>
  &nbsp;
  <a href="docs/screenshots/scan-mobile.png"><img src="docs/screenshots/scan-mobile.png" alt="Barcode lookup with a simulated product result on a phone" width="260"></a>
</p>

## Getting started

Visit [ktovladeet.ru](https://ktovladeet.ru/) for the public directory. To explore the example above, start in the repository root with **Python 3.13 or later**. The demo builds from a temporary SQLite database without API keys or live data collection.

```powershell
git clone https://github.com/guru431/brands.git
cd brands
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
.venv\Scripts\python tools\capture_screenshots.py --demo
.venv\Scripts\python -m http.server 8765 --bind 127.0.0.1 --directory data\readme-demo
```

On Linux or macOS, use `python3` to create the environment, `.venv/bin/python` for subsequent commands and forward slashes in paths.

1. Open the [local comparison](http://127.0.0.1:8765/compare/#a=letosad&b=yablomir) and look for the highlighted company in both chains.
2. Open the [group graph](http://127.0.0.1:8765/explore/#view=graph&owner=0000000001) to see all six brands. Use the theme button at the top right to switch to dark mode.
3. Check the [juice category](http://127.0.0.1:8765/category/juice/) against the [local CSV files](http://127.0.0.1:8765/data/).

The static preview cannot accept correction reports. In a normal browser the scanner contacts Open Food Facts with consent. The [screenshot script](docs/screenshots/README.md) simulates that response locally.

### Development

Stop the preview with **Ctrl+C**. Run the fast tests and list the pipeline commands from the repository root.

```powershell
.venv\Scripts\python -m pytest -q
.venv\Scripts\python -m brands --help
```

The fast suite excludes integration and manual checks. The site uses Jinja2 templates and bundled JavaScript. No frontend build step is required.

## Architecture

```mermaid
flowchart LR
    Shelf["Magnit catalogue"] --> Store[("SQLite")]
    Records["Registers and reports"] --> Store
    Store --> Resolve["Resolve ownership"]
    Resolve --> Export["Verified export"]
    Export --> Data["CSV and manifest"]
    Export --> Site["Static site"]
```

[Source adapters](src/brands/sources/) read public records through [brands.http](src/brands/http.py). [brands.store](src/brands/store.py) records each claim with its source. The ownership dataset excludes individuals' names and tax IDs.

If sources disagree on who controls a company, [resolve](src/brands/resolve.py) stops the chain there. It also holds unusually large changes for review. The [site builder](src/brands/site/build.py) checks the [export](src/brands/export.py) before generating pages, search indexes, RSS feeds and the ownership map.

## Documentation

| Guide | Contents |
| --- | --- |
| [Русское описание](README.ru.md) | Full overview in Russian |
| [Screenshot gallery](docs/screenshots/README.md) | Desktop and mobile views, demo data and reproduction |
| [Operations](docs/operations.ru.md) | Local configuration, tests and deployment examples (Russian) |
| [Data pipeline](docs/pipeline.ru.md) | Sources, evidence and ownership resolution (Russian) |
| [Site guide](docs/site.ru.md) | Shelf metrics, exports, pages and scanner (Russian) |
