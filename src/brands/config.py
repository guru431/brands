"""Настройки: config/brands.toml + переменные окружения для путей и секретов."""
from __future__ import annotations

import os
import re
import shlex
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from brands.norm import match_key, org_query
from brands.store import namesake_key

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
class SiteSettings:
    base_url: str
    public: bool
    contact_email: str
    out_dir: Path
    publish_target: str
    publish_port: int
    htpasswd_path: str
    reports_source: str
    known_hosts: str = "/etc/brands/known_hosts"
    remote_configured: bool = False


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
    # читаемые названия юрлиц для сайта: id без «org:» → название (спецификация сайта 3, раздел 3.2)
    display_names: Mapping[str, str]
    retailer_inns: dict[str, tuple[str, ...]]
    retailer_names: dict[str, str]
    host_intervals: dict[str, float]
    breaker_ratio: float
    breaker_min_brands: int
    breaker_shelf_ratio: float
    breaker_assignment_ratio: float
    shelf_drop_ratio: float
    cache_ttl_days: int
    egrul_daily_limit: int
    recheck_max: int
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


def db_path(default: str = "data/brands.sqlite") -> Path:
    return _path("BRANDS_DB", default)


def validate_remote(address: str, key: str) -> str:
    host, _, directory = address.partition(":")
    if not re.fullmatch(r"(?:\w[\w.-]*@)?\w[\w.-]*", host, re.ASCII):
        raise ValueError("[site] ssh_host или BRANDS_SITE_HOST должен содержать хост SSH без пути")
    if not re.fullmatch(r"\w[\w.-]*(?:/\w[\w.-]*)*/?", directory):
        raise ValueError(f"[site] {key} должен указывать подкаталог")
    return address


def _remote(site: dict, key: str, required: bool) -> str:
    directory = site.get(key, "")
    if not directory:
        return ""
    if ":" in directory:
        return validate_remote(directory, key)
    host = os.environ.get("BRANDS_SITE_HOST", site.get("ssh_host", ""))
    if ":" in host:
        raise ValueError("[site] ssh_host должен содержать хост SSH без пути")
    if not required and not host:
        validate_remote(f"offline:{directory}", key)
        return ""
    return validate_remote(f"{host}:{directory}", key)


def ssh_command(site: SiteSettings, key_path: str) -> str:
    return (f"ssh -i {shlex.quote(key_path)} -p {site.publish_port} -o BatchMode=yes -o IdentitiesOnly=yes "
            f"-o ConnectTimeout=30 -o StrictHostKeyChecking=yes -o UserKnownHostsFile={shlex.quote(site.known_hosts)}")


def failure_db_path() -> Path:
    try:
        path = Path(os.environ.get("BRANDS_CONFIG", DEFAULT_CONFIG))
        return db_path(tomllib.loads(path.read_text(encoding="utf-8"))["paths"]["db"])
    except (OSError, ValueError, KeyError, TypeError):
        return db_path()


def _check_tree(categories: dict[str, Category]) -> None:
    """Дерево категорий — два уровня: parent — существующая категория верхнего уровня."""
    for c in categories.values():
        if c.parent is not None and (c.parent not in categories or categories[c.parent].parent is not None):
            raise ValueError(f"категория {c.id}: parent {c.parent!r} — не категория верхнего уровня")


def _count(name: str, value) -> int:
    # bool — подкласс int: «true» в конфиге не должно стать единицей
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name}: нужно целое число не меньше 1, а не {value!r}")
    return value


def _flag(name: str, value) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{name}: ожидается true или false")
    return value


def _girbo(raw: dict) -> GirboSettings:
    return GirboSettings(**{key: _count(f"girbo.{key}", raw.get(key))
                            for key in ("max_orgs", "max_pages", "ocr_workers", "recheck_days")})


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
    out, spellings = {}, {}
    for variant, brand in raw.items():
        if not (isinstance(brand, str) and match_key(brand) and match_key(variant)):
            raise ValueError(f"brand_variants.{variant}: пустое название варианта или бренда")
        if match_key(variant) == match_key(brand):
            raise ValueError(f"brand_variants.{variant}: то же написание, что у бренда, — ключи сравнения равны")
        key = match_key(variant)
        if key in out:
            raise ValueError(f"brand_variants: варианты {spellings[key]!r} и {variant!r} имеют один ключ сравнения")
        out[key], spellings[key] = brand.strip(), variant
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
        out[key] = out.get(key, frozenset()) | frozenset(sections)
    return MappingProxyType(out)


def load(path: Path | None = None, *, require_remote: bool = True) -> Settings:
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
    namesakes = _brand_namesakes(data.get("brand_namesakes", {}), categories, variants)
    errors = set()
    for entry in magnit.get("label_errors", []):
        if not isinstance(entry, list) or len(entry) not in (2, 3) or not all(isinstance(s, str) and s for s in entry):
            raise ValueError("magnit.label_errors: нужны изготовитель, марка и необязательный раздел тёзки")
        maker, brand = entry[:2]
        key = match_key(brand)
        section = entry[2] if len(entry) == 3 else None
        if section and section not in namesakes.get(key, ()):
            raise ValueError("magnit.label_errors: неизвестный раздел тёзки")
        errors.add((org_query(maker), namesake_key(key, section)))
    def ratio(key, default):
        value = rules.get(key, default)
        if type(value) not in (int, float) or not 0 <= value <= 1:
            raise ValueError(f"rules.{key}: ожидается число от 0 до 1")
        return value

    return Settings(
        db_path=db_path(paths["db"]),
        cache_dir=_path("BRANDS_CACHE", paths["cache"]),
        export_dir=_path("BRANDS_EXPORT", paths["export"]),
        reports_dir=_path("BRANDS_REPORTS", paths["reports"]),
        declarations_path=_path("BRANDS_DECLARATIONS", paths.get("declarations", "data/declarations.sqlite")),
        owner_pages_path=_path("BRANDS_OWNER_PAGES", paths.get("owner_pages", "config/owner-pages.toml")),
        magnit_shops=tuple(magnit["shops"]),
        magnit_shop_type=magnit["shop_type"],
        magnit_max_pages=_count("magnit.max_pages", magnit["max_pages"]),  # 0 — шаг shelf не прочёл бы ни страницы
        magnit_categories=dict(magnit["categories"]),
        magnit_shop_names=_shop_names(magnit.get("shop_names", {})),
        generic_brand_names=frozenset(magnit["generic_brand_names"]),
        label_errors=frozenset(errors),
        brand_variants=variants,
        brand_namesakes=namesakes,
        categories=categories,
        display_names=_display_names(data.get("display_names", {})),
        retailer_inns={k: tuple(v["inns"]) for k, v in data["retailers"].items()},
        retailer_names={k: v["name"] for k, v in data["retailers"].items()},
        host_intervals={k: float(v) for k, v in data["intervals"].items()},
        breaker_ratio=ratio("breaker_ratio", 0.05),
        breaker_shelf_ratio=ratio("breaker_shelf_ratio", 0.1),
        breaker_assignment_ratio=ratio("breaker_assignment_ratio", 0.1),
        shelf_drop_ratio=ratio("shelf_drop_ratio", 0.3),
        cache_ttl_days=_count("rules.cache_ttl_days", rules.get("cache_ttl_days", 35)),
        breaker_min_brands=_count("rules.breaker_min_brands", rules["breaker_min_brands"]),
        egrul_daily_limit=_count("rules.egrul_daily_limit", rules["egrul_daily_limit"]),
        recheck_max=_count("rules.recheck_max", rules["recheck_max"]),
        stale_days=_count("rules.stale_days", rules["stale_days"]),
        gaps_max_orgs=_count("rules.gaps_max_orgs", rules["gaps_max_orgs"]),
        trademark_web_confirm=_flag("rules.trademark_web_confirm", rules["trademark_web_confirm"]),
        girbo=_girbo(data.get("girbo", {})),  # секция обязательна: без неё _count назовёт первый недостающий ключ
        site=SiteSettings(
            base_url=site["base_url"].rstrip("/"),
            public=_flag("site.public", site["public"]),
            contact_email=site.get("contact_email", ""),
            out_dir=_path("BRANDS_SITE", site["out"]),
            publish_target=_remote(site, "publish_target", require_remote),
            remote_configured=bool(site.get("publish_target") or site.get("reports_source")),
            known_hosts=os.environ.get("BRANDS_KNOWN_HOSTS", site.get("known_hosts", "/etc/brands/known_hosts")),
            publish_port=int(site.get("publish_port", 22)),
            htpasswd_path=site.get("htpasswd_path", ""),
            reports_source=_remote(site, "reports_source", require_remote),
        ),
    )


def secret(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise MissingSecret(f"не задана переменная окружения {name}")
    return value
