"""Настройки: config/brands.toml + переменные окружения для путей и секретов."""
from __future__ import annotations

import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from brands.norm import match_key, norm_name, org_query

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = ROOT / "config" / "brands.toml"


class MissingSecret(RuntimeError):
    pass


@dataclass(frozen=True)
class Category:
    id: str
    name: str
    parent: str | None


@dataclass(frozen=True)
class Profile:
    """Профиль раздела верхнего уровня для шага manufacturers (спецификация 2А, раздел 3): префиксы ОКВЭД, при которых
    точное совпадение принимается без LLM, подсказка LLM и сокращения этикеток раздела. abbreviations — слова внутри
    названия («Балтика ПК»), full_names — названия, которые этикетка пишет одним сокращением («МПК»)."""
    id: str
    name: str
    okved: tuple[str, ...]
    context: str
    abbreviations: Mapping[str, str]
    full_names: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))


@dataclass(frozen=True)
class SiteSettings:
    base_url: str
    public: bool
    contact_email: str
    out_dir: Path
    publish_target: str
    publish_port: int
    htpasswd_path: str
    reports_source: str


@dataclass(frozen=True)
class GirboSettings:
    """Шаг girbo — пояснения ГИР БО (спецификация 2026-10-11-brands-stage2b-girbo, раздел 7)."""
    max_orgs: int
    max_pages: int
    ocr_workers: int
    recheck_days: int


@dataclass(frozen=True)
class Settings:
    db_path: Path
    cache_dir: Path
    export_dir: Path
    reports_dir: Path
    # зеркало реестра деклараций (шаг declarations): отдельная база, ~1,4 ГБ
    declarations_path: Path
    owner_pages_path: Path
    magnit_shops: tuple[str, ...]
    magnit_shop_type: str
    magnit_max_pages: int
    magnit_categories: dict[str, str]
    # подписи магазинов для сайта (блок «Выборка»): код → «город, регион»; магазин без подписи показывается кодом
    magnit_shop_names: Mapping[str, str]
    generic_brand_names: frozenset[str]
    # (производитель с этикетки — org_query, бренд — match_key): ошибки карточек, звено «бренд → производитель» не ставится
    label_errors: frozenset[tuple[str, str]]
    # варианты написания одной марки в каталоге: ключ сравнения варианта (match_key) → название бренда
    brand_variants: Mapping[str, str]
    # тёзки — одно название, разные марки: ключ сравнения названия → разделы верхнего уровня, где под ним другая марка
    brand_namesakes: Mapping[str, frozenset[str]]
    categories: dict[str, Category]
    # профили разделов верхнего уровня (по id категории без parent, в порядке [categories]) и общие сокращения этикеток
    profiles: dict[str, Profile]
    label_abbreviations: dict[str, str]
    # читаемые названия юрлиц для сайта: id без «org:» → название (спецификация сайта 3, раздел 3.2)
    display_names: Mapping[str, str]
    retailer_inns: dict[str, tuple[str, ...]]
    retailer_names: dict[str, str]
    host_intervals: dict[str, float]
    breaker_ratio: float
    breaker_min_brands: int
    egrul_daily_limit: int
    recheck_max: int
    llm_min_confidence: float
    stale_days: int
    gaps_max_orgs: int
    trademark_web_confirm: bool
    girbo: GirboSettings
    site: SiteSettings

    def section_of(self, category_id: str) -> str:
        """Раздел верхнего уровня категории (дерево — два уровня); категория, которой нет в конфиге, — сама себе раздел."""
        category = self.categories.get(category_id)
        return (category.parent or category.id) if category else category_id

    def namesake_section(self, key: str, category_id: str) -> str | None:
        """Раздел, где под названием с ключом сравнения key другая марка ([brand_namesakes]); иначе None."""
        section = self.section_of(category_id)
        return section if section in self.brand_namesakes.get(key, ()) else None


def _path(env: str, value: str) -> Path:
    path = Path(os.environ.get(env, value))
    return path if path.is_absolute() else ROOT / path


def _abbreviations(raw: dict, where: str) -> dict[str, str]:
    """Сокращения сравниваются со словами org_query: ключ и раскрытие приводятся так же (нижний регистр, «е» вместо
    «ё»). Ключ — одно слово: раскрытие идёт по словам названия."""
    out = {}
    for key, value in raw.items():
        if not (isinstance(value, str) and value):
            raise ValueError(f"{where}: раскрытие сокращения — непустая строка")
        short = norm_name(key)
        if len(short.split()) != 1:
            raise ValueError(f"{where}: сокращение {key!r} — одно слово")
        out[short] = norm_name(value)
    return out


def _check_tree(categories: dict[str, Category]) -> None:
    """Дерево категорий — два уровня: parent — существующая категория верхнего уровня."""
    for c in categories.values():
        if c.parent is not None and (c.parent not in categories or categories[c.parent].parent is not None):
            raise ValueError(f"категория {c.id}: parent {c.parent!r} — не категория верхнего уровня")


def _profiles(raw: dict, categories: dict[str, Category]) -> dict[str, Profile]:
    tops = [c.id for c in categories.values() if c.parent is None]
    wrong = sorted(set(raw) - set(tops))
    if wrong:
        raise ValueError(f"profiles: не категории верхнего уровня: {wrong}")
    missing = [t for t in tops if t not in raw]
    if missing:
        raise ValueError(f"profiles: нет профиля у категорий верхнего уровня: {missing}")
    profiles = {}
    for cid in tops:
        p = raw[cid]
        okved, context = p.get("okved"), p.get("context")
        # пустой префикс сделал бы правдоподобным любой ОКВЭД, строка вместо списка — префиксы из её символов
        if not (isinstance(okved, list) and okved and all(isinstance(o, str) and o for o in okved)):
            raise ValueError(f"profiles.{cid}: okved — непустой список непустых строк")
        if not (isinstance(context, str) and context.strip()):
            raise ValueError(f"profiles.{cid}: пустой context")
        profiles[cid] = Profile(
            cid, categories[cid].name, tuple(okved), context,
            MappingProxyType(_abbreviations(p.get("abbreviations", {}), f"profiles.{cid}")),
            MappingProxyType(_abbreviations(p.get("full_names", {}), f"profiles.{cid}.full_names")))
    return profiles


def _girbo(raw: dict) -> GirboSettings:
    values = {}
    for key in ("max_orgs", "max_pages", "ocr_workers", "recheck_days"):
        value = raw.get(key)
        # bool — подкласс int: «true» в конфиге не должно стать единицей
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"girbo.{key}: нужно целое число не меньше 1, а не {value!r}")
        values[key] = value
    return GirboSettings(**values)


def _display_names(raw: dict) -> Mapping[str, str]:
    for key, value in raw.items():
        if not (isinstance(value, str) and value.strip()):
            raise ValueError(f"display_names.{key}: название — непустая строка")
        if key.startswith("org:") or ":" not in key:
            raise ValueError(f"display_names.{key}: ключ — id юрлица без «org:», например ru:7705034202")
    return MappingProxyType({str(k): v.strip() for k, v in raw.items()})


def _shop_names(raw: dict) -> Mapping[str, str]:
    for key, value in raw.items():
        if not (isinstance(value, str) and value.strip()):
            raise ValueError(f"magnit.shop_names.{key}: подпись магазина — непустая строка")
    return MappingProxyType({str(k): v.strip() for k, v in raw.items()})


def _brand_variants(raw: dict) -> Mapping[str, str]:
    """[brand_variants]: «вариант» = «бренд» → ключ сравнения варианта → название бренда."""
    out = {}
    for variant, brand in raw.items():
        if not (isinstance(brand, str) and match_key(brand) and match_key(variant)):
            raise ValueError(f"brand_variants.{variant}: пустое название варианта или бренда")
        if match_key(variant) == match_key(brand):
            raise ValueError(f"brand_variants.{variant}: то же написание, что у бренда, — ключи сравнения равны")
        out[match_key(variant)] = brand.strip()
    for brand in out.values():
        if match_key(brand) in out:  # цепочка «вариант варианта» слила бы бренды в зависимости от порядка строк
            raise ValueError(f"brand_variants: бренд {brand!r} сам записан вариантом")
    return MappingProxyType(out)


def _brand_namesakes(raw: dict, categories: dict[str, Category],
                     variants: Mapping[str, str]) -> Mapping[str, frozenset[str]]:
    """[brand_namesakes]: «название» = ["раздел", …] → ключ сравнения названия → разделы верхнего уровня, где под этим
    названием другая марка (по бренду на раздел)."""
    out = {}
    for name, sections in raw.items():
        key = match_key(name)
        if not key:
            raise ValueError(f"brand_namesakes.{name}: пустое название")
        if not (isinstance(sections, list) and sections and all(isinstance(s, str) for s in sections)):
            raise ValueError(f"brand_namesakes.{name}: нужен непустой список разделов")
        wrong = sorted(s for s in sections if s not in categories or categories[s].parent is not None)
        if wrong:
            raise ValueError(f"brand_namesakes.{name}: не разделы верхнего уровня: {wrong}")
        if key in variants:  # карточка варианта получает название бренда раньше, чем проверяется тёзка
            raise ValueError(f"brand_namesakes.{name}: название записано вариантом в [brand_variants]")
        out[key] = frozenset(sections)
    return MappingProxyType(out)


def load(path: Path | None = None) -> Settings:
    cfg_path = path or Path(os.environ.get("BRANDS_CONFIG", DEFAULT_CONFIG))
    data = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    paths, magnit, rules, site = data["paths"], data["magnit"], data["rules"], data["site"]
    categories = {
        cid: Category(cid, c["name"], c.get("parent")) for cid, c in data["categories"].items()
    }
    unknown = sorted(set(magnit["categories"].values()) - set(categories))
    if unknown:
        raise ValueError(f"magnit.categories ссылается на неизвестные категории: {unknown}")
    _check_tree(categories)
    variants = _brand_variants(data.get("brand_variants", {}))
    return Settings(
        db_path=_path("BRANDS_DB", paths["db"]),
        cache_dir=_path("BRANDS_CACHE", paths["cache"]),
        export_dir=_path("BRANDS_EXPORT", paths["export"]),
        reports_dir=_path("BRANDS_REPORTS", paths["reports"]),
        declarations_path=_path("BRANDS_DECLARATIONS", paths.get("declarations", "data/declarations.sqlite")),
        owner_pages_path=_path("BRANDS_OWNER_PAGES", paths.get("owner_pages", "config/owner-pages.toml")),
        magnit_shops=tuple(magnit["shops"]),
        magnit_shop_type=magnit["shop_type"],
        magnit_max_pages=int(magnit["max_pages"]),
        magnit_categories=dict(magnit["categories"]),
        magnit_shop_names=_shop_names(magnit.get("shop_names", {})),
        generic_brand_names=frozenset(magnit["generic_brand_names"]),
        label_errors=frozenset((org_query(maker), match_key(brand)) for maker, brand in magnit.get("label_errors", [])),
        brand_variants=variants,
        brand_namesakes=_brand_namesakes(data.get("brand_namesakes", {}), categories, variants),
        categories=categories,
        profiles=_profiles(data.get("profiles", {}), categories),
        label_abbreviations=_abbreviations(data.get("label_abbreviations", {}), "label_abbreviations"),
        display_names=_display_names(data.get("display_names", {})),
        retailer_inns={k: tuple(v["inns"]) for k, v in data["retailers"].items()},
        retailer_names={k: v["name"] for k, v in data["retailers"].items()},
        host_intervals={k: float(v) for k, v in data["intervals"].items()},
        breaker_ratio=float(rules["breaker_ratio"]),
        breaker_min_brands=int(rules["breaker_min_brands"]),
        egrul_daily_limit=int(rules["egrul_daily_limit"]),
        recheck_max=int(rules["recheck_max"]),
        llm_min_confidence=float(rules["llm_min_confidence"]),
        stale_days=int(rules["stale_days"]),
        gaps_max_orgs=int(rules["gaps_max_orgs"]),
        trademark_web_confirm=bool(rules["trademark_web_confirm"]),
        girbo=_girbo(data.get("girbo", {})),
        site=SiteSettings(
            base_url=site["base_url"].rstrip("/"),
            public=bool(site["public"]),
            contact_email=site.get("contact_email", ""),
            out_dir=_path("BRANDS_SITE", site["out"]),
            publish_target=site.get("publish_target", ""),
            publish_port=int(site.get("publish_port", 22)),
            htpasswd_path=site.get("htpasswd_path", ""),
            reports_source=site.get("reports_source", ""),
        ),
    )


def secret(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise MissingSecret(f"не задана переменная окружения {name}")
    return value
