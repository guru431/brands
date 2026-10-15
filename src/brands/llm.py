"""Клиент шлюза LiteLLM (роль bulk) и две LLM-задачи. Ответ — строгий JSON; невалидный ответ = отказ."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass

from brands.http import FetchError, Http

DEFAULT_GATEWAY_URL = "http://192.0.2.1:4000/v1"
ROLE = "bulk"
MAX_TEXT = 20000
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)

CHOOSE_SYSTEM = (
    "Ты сопоставляешь название компании с записями реестра юрлиц (ЕГРЮЛ или GLEIF). Выбирай только из перечисленных "
    "кандидатов. Если ни один не подходит уверенно — верни null. Ответ — только JSON вида "
    '{"index": <номер кандидата или null>, "confidence": <число от 0 до 1>, "reason": "<коротко>"}.'
)
EXTRACT_SYSTEM = (
    "Ты извлекаешь из текста факты о владении компанией-субъектом, указанной пользователем. Нужны только "
    "утверждения самого текста: кто владеет субъектом (relation=owner) и обращаются ли акции субъекта на бирже "
    "(relation=listed). Для каждого факта — дословная цитата из текста: одно-два предложения или строка таблицы — "
    "подряд, без изменений, пропусков и многоточий. "
    "Если владелец — человек, укажи object_type=person, а object_name оставь пустым. date — день, с которого "
    "владелец владеет субъектом, если текст его называет; дата отчёта или таблицы («по состоянию на …») — не он, "
    "тогда null. Ничего не додумывай. "
    'Ответ — только JSON вида {"claims": [{"relation": "owner|listed", "object_name": "", '
    '"object_type": "company|person|state|fund", "object_country": "ISO-код страны или null", '
    '"share": <процент или null>, "date": "YYYY-MM-DD или null", "quote": ""}]}.'
)
SHAREHOLDERS_SYSTEM = (
    "Ты читаешь фрагменты пояснений к годовой бухгалтерской отчётности компании-субъекта; в тексте она называется "
    "«Общество». Найди её владельцев: role=direct — непосредственные акционеры (участники) субъекта или его основное "
    "общество; role=ultimate — сторона, обладающая конечным контролем, или бенефициарные владельцы. Дочерние общества "
    "субъекта, аудитор, регистратор и прочие связанные стороны — не владельцы. Для каждого владельца — дословная цитата "
    "из текста: одно-два предложения или строка таблицы — подряд, без изменений, пропусков и многоточий. Если владелец — человек, укажи object_type=person, а object_name "
    "оставь пустым. ИНН указывай, только если он написан в тексте. Ничего не додумывай. Ответ — только JSON вида "
    '{"holders": [{"role": "direct|ultimate", "object_type": "company|person|state|fund", "object_name": "", '
    '"object_country": "ISO-код страны или null", "object_inn": "10 цифр или null", "share": <процент или null>, '
    '"quote": ""}]}.'
)


class LlmError(RuntimeError):
    pass


class LlmBadOutput(LlmError):
    pass


def gateway_base(url: str) -> str:
    base = url.rstrip("/")
    return base if base.endswith("/v1") else base + "/v1"


def parse_json_object(text: str) -> dict:
    cleaned = _FENCE_RE.sub("", (text or "").strip())
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start < 0 or end < start:
        raise LlmBadOutput(f"в ответе нет JSON-объекта: {text[:200]!r}")
    try:
        obj = json.loads(cleaned[start:end + 1])
    except json.JSONDecodeError as exc:
        raise LlmBadOutput(f"битый JSON: {exc}") from exc
    if not isinstance(obj, dict):
        raise LlmBadOutput("ожидался объект JSON")
    return obj


class Llm:
    def __init__(self, http: Http, base_url: str, key: str, role: str = ROLE):
        self.http = http
        self.url = gateway_base(base_url) + "/chat/completions"
        self.key = key
        self.role = role

    def ask_json(self, *, system: str, user: str) -> dict:
        payload = {
            "model": self.role, "temperature": 0, "max_tokens": 1024, "reasoning_effort": "low",
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        try:
            fetched = self.http.post_json(self.url, payload, headers={"Authorization": f"Bearer {self.key}"})
        except FetchError as exc:
            raise LlmError(str(exc)) from exc
        if fetched.status != 200:
            raise LlmError(f"шлюз ответил HTTP {fetched.status}: {fetched.content[:300]!r}")
        try:
            text = fetched.json()["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise LlmBadOutput(f"неожиданный ответ шлюза: {exc}") from exc
        return parse_json_object(text)


def from_env(http: Http) -> Llm:
    from brands.config import secret

    return Llm(http, os.environ.get("LLM_GATEWAY_URL", DEFAULT_GATEWAY_URL), secret("GATEWAY_KEY_BRANDS"))


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _str(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def choose_candidate(llm, *, query: str, context: str, candidates: list[str]) -> tuple[int | None, float]:
    if not candidates:
        return None, 0.0
    listing = "\n".join(f"{i}. {c}" for i, c in enumerate(candidates))
    obj = llm.ask_json(system=CHOOSE_SYSTEM, user=f"Название: {query}\nКонтекст: {context}\nКандидаты:\n{listing}")
    index, confidence = obj.get("index"), obj.get("confidence")
    if index is None:
        return None, 0.0
    if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(candidates):
        raise LlmBadOutput(f"номер кандидата вне списка: {index!r}")
    if not _is_number(confidence) or not 0 <= confidence <= 1:
        raise LlmBadOutput(f"уверенность вне 0..1: {confidence!r}")
    return index, float(confidence)


@dataclass(frozen=True)
class ExtractedClaim:
    relation: str
    object_name: str
    object_type: str
    object_country: str | None
    share: float | None
    date: str | None
    quote: str


def extract_ownership(llm, *, subject: str, text: str) -> list[ExtractedClaim]:
    obj = llm.ask_json(system=EXTRACT_SYSTEM, user=f"Субъект: {subject}\n\nТекст:\n{text[:MAX_TEXT]}")
    raw = obj.get("claims")
    if not isinstance(raw, list):
        raise LlmBadOutput("в ответе нет списка claims")
    out = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        relation, kind = item.get("relation"), item.get("object_type")
        if relation not in ("owner", "listed") or kind not in ("company", "person", "state", "fund"):
            continue
        share = item.get("share")
        date = _str(item.get("date"))
        country = _str(item.get("object_country")).upper()
        out.append(ExtractedClaim(
            relation=relation,
            object_name="" if kind == "person" else _str(item.get("object_name")),  # имя человека не храним
            object_type=kind,
            object_country=country if re.fullmatch(r"[A-Z]{2}", country) else None,
            share=float(share) if _is_number(share) and 0 <= share <= 100 else None,
            date=date if re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) else None,
            quote=_str(item.get("quote")),
        ))
    return out


@dataclass(frozen=True)
class Holder:
    """Владелец из пояснений ГИР БО (этап 2Б): direct — акционер или основное общество, ultimate — конечный контроль."""
    role: str
    object_type: str
    object_name: str
    object_country: str | None
    object_inn: str | None
    share: float | None
    quote: str


def extract_shareholders(llm, *, subject: str, text: str) -> list[Holder]:
    obj = llm.ask_json(system=SHAREHOLDERS_SYSTEM, user=f"Субъект: {subject}\n\nТекст:\n{text[:MAX_TEXT]}")
    raw = obj.get("holders")
    if not isinstance(raw, list):
        raise LlmBadOutput("в ответе нет списка holders")
    out = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        role, kind = item.get("role"), item.get("object_type")
        if role not in ("direct", "ultimate") or kind not in ("company", "person", "state", "fund"):
            continue
        share, inn = item.get("share"), _str(item.get("object_inn"))
        country = _str(item.get("object_country")).upper()
        out.append(Holder(
            role=role,
            object_type=kind,
            object_name="" if kind == "person" else _str(item.get("object_name")),  # имя человека не храним
            object_country=country if re.fullmatch(r"[A-Z]{2}", country) else None,
            object_inn=inn if kind != "person" and re.fullmatch(r"\d{10}", inn) else None,
            share=float(share) if _is_number(share) and 0 <= share <= 100 else None,
            quote=_str(item.get("quote")),
        ))
    return out
