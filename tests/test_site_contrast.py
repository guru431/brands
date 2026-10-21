"""Контраст цветов сайта по WCAG 2.2 в обеих темах: токены читаются из static/site.css.

Текст — не меньше 4,5:1 (1.4.3), рамка фокуса и границы элементов управления — не меньше 3:1 (1.4.11).
Пары — там, где цвет стоит текстом или рамкой в site.css; тёмная тема наследует токены, которых не переопределяет."""
import re
from pathlib import Path

import pytest

CSS = (Path(__file__).resolve().parents[1] / "src" / "brands" / "site" / "static" / "site.css").read_text(encoding="utf-8")


def tokens(selector: str) -> dict[str, str]:
    """Цвет (#rrggbb) или ссылка на другой токен (var(--x)) — остальные значения пропускаются."""
    block = re.search(re.escape(selector) + r"\s*\{(.*?)\n\}", CSS, re.S)
    assert block, selector
    return dict(re.findall(r"--([\w-]+):\s*(#[0-9a-fA-F]{6}|var\(--[\w-]+\))\s*;", block.group(1)))


def resolve(t: dict[str, str]) -> dict[str, str]:
    def one(value: str) -> str:
        while value.startswith("var("):
            value = t[value[6:-1]]
        return value
    return {k: one(v) for k, v in t.items()}


LIGHT = tokens(":root")
THEMES = {"light": resolve(LIGHT), "dark": resolve({**LIGHT, **tokens(':root[data-theme="dark"]')})}


def luminance(color: str) -> float:
    def channel(c: int) -> float:
        c /= 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(int(color[i:i + 2], 16)) for i in (1, 3, 5))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def ratio(a: str, b: str) -> float:
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


SURFACES = ("surface", "surface-2", "page")
# текст: основной, вторичный, приглушённый и ссылки — на поверхностях и на подсветке (шапка ответа, строка подсказки)
TEXT = [(fg, bg) for fg in ("ink", "ink-2", "muted", "accent") for bg in SURFACES + ("accent-soft",)]
TEXT += [(f"h{i}-ink", f"h{i}") for i in range(1, 6)]  # число в клетке матрицы
# уровни достоверности (бейджи .lvl-*) и «устарело» (.stale) — текстом на поверхностях
TEXT += [(lvl, bg) for lvl in ("registry", "report", "press", "unconfirmed", "stale") for bg in SURFACES]
TEXT += [("on-accent", "accent"), ("page", "ink")]  # выделенный узел схемы; активная вкладка, сегмент, верх схемы
# рамка фокуса — поверх поверхностей; граница кнопок и полей — на них же
FRAME = [(fg, bg) for fg in ("focus", "control") for bg in SURFACES] + [("focus", "accent-soft")]


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize(("fg", "bg", "need"), [p + (4.5,) for p in TEXT] + [p + (3.0,) for p in FRAME],
                         ids=[f"{a}@{b}" for a, b in TEXT + FRAME])
def test_contrast(theme, fg, bg, need):
    t = THEMES[theme]
    got = ratio(t[fg], t[bg])
    assert got >= need, f"{theme}: --{fg} {t[fg]} на --{bg} {t[bg]} — {got:.2f}:1, нужно {need}:1"


@pytest.mark.parametrize("theme", THEMES)
def test_heat_scale_ordered(theme):
    """Ступени матрицы h1–h5 упорядочены по светлоте (в светлой темнеют, в тёмной светлеют) и различимы соседями."""
    t = THEMES[theme]
    lums = [luminance(t[f"h{i}"]) for i in range(1, 6)]
    if theme == "dark":
        lums.reverse()
    assert lums == sorted(lums, reverse=True) and len(set(lums)) == 5, (theme, lums)
    steps = [ratio(t[f"h{i}"], t[f"h{i + 1}"]) for i in range(1, 5)]
    assert min(steps) >= 1.25, (theme, [round(s, 2) for s in steps])
