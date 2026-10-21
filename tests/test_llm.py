import json

import httpx
import pytest

from brands import llm
from brands.http import Http
from fakes import FakeLlm


def gateway(tmp_path, content: str, status: int = 200, seen: dict | None = None) -> llm.Llm:
    def handler(req):
        if seen is not None:
            seen["json"] = json.loads(req.content)
            seen["auth"] = req.headers.get("authorization")
        return httpx.Response(status, json={"choices": [{"message": {"content": content}}]})

    http = Http(tmp_path / "c", {"default": 0.0}, transport=httpx.MockTransport(handler), sleep=lambda s: None)
    return llm.Llm(http, "http://gw:4000", "k")


def test_gateway_base():
    assert llm.gateway_base("http://x:4000") == "http://x:4000/v1"
    assert llm.gateway_base("http://x:4000/v1/") == "http://x:4000/v1"


@pytest.mark.parametrize("text,expected", [
    ('```json\n{"a": 1}\n```', {"a": 1}),
    ('Ответ: {"a": 2} — готово', {"a": 2}),
])
def test_parse_json_object(text, expected):
    assert llm.parse_json_object(text) == expected


@pytest.mark.parametrize("text", ["нет json", "[1, 2]", "{битый"])
def test_parse_json_object_rejects(text):
    with pytest.raises(llm.LlmBadOutput):
        llm.parse_json_object(text)


def test_ask_json_sends_role_key_and_low_reasoning(tmp_path):
    # glm-5.3-flash за ролью bulk при "none" пишет рассуждение в content (проверено 2026-10-08), при "low" — чистый JSON.
    seen = {}
    client = gateway(tmp_path, '{"index": 0, "confidence": 1}', seen=seen)
    assert client.ask_json(system="s", user="u") == {"index": 0, "confidence": 1}
    assert seen["json"]["model"] == "bulk" and seen["json"]["reasoning_effort"] == "low"
    assert seen["json"]["temperature"] == 0 and seen["auth"] == "Bearer k"


def test_ask_json_gateway_error(tmp_path):
    with pytest.raises(llm.LlmError):
        gateway(tmp_path, "{}", status=500).ask_json(system="s", user="u")


def test_extract_ownership_drops_person_names_and_bad_fields():
    fake = FakeLlm(claims=[
        {"relation": "owner", "object_name": "Иванов Иван Иванович", "object_type": "person", "share": 100,
         "quote": "q"},
        {"relation": "owner", "object_name": "Coca-Cola HBC AG", "object_type": "company", "object_country": "ch",
         "share": 150, "date": "2013-05-14", "quote": "q2"},
        {"relation": "sells", "object_name": "X", "object_type": "company", "quote": "q3"},
    ])
    claims = llm.extract_ownership(fake, subject="S", text="t")
    assert len(claims) == 2
    assert claims[0].object_type == "person" and claims[0].object_name == ""
    assert claims[1].object_country == "CH" and claims[1].share is None and claims[1].date == "2013-05-14"


def test_extract_shareholders_keeps_roles_and_drops_person_data():
    fake = FakeLlm(holders=[
        {"role": "direct", "object_type": "person", "object_name": "Петров Пётр Петрович",
         "object_inn": "500000000001", "share": 56.3, "quote": "q1"},
        {"role": "direct", "object_type": "company", "object_name": "АО «Нарт Инвест»", "object_country": "ru",
         "object_inn": "0901000000", "share": 100, "quote": "q2"},
        {"role": "ultimate", "object_type": "company", "object_name": "Lotte Corp.", "object_country": "KR",
         "object_inn": "12345", "share": 250, "quote": "q3"},
        {"role": "subsidiary", "object_type": "company", "object_name": "ООО «Дочка»", "quote": "q4"},
        {"role": "direct", "object_type": "bank", "object_name": "X", "quote": "q5"},
        "мусор",
    ])
    holders = llm.extract_shareholders(fake, subject="АО «Нарзан»", text="t")
    assert [(h.role, h.object_type) for h in holders] == [("direct", "person"), ("direct", "company"),
                                                          ("ultimate", "company")]
    person, nart, lotte = holders
    assert person.object_name == "" and person.object_inn is None and person.share == 56.3
    assert nart.object_country == "RU" and nart.object_inn == "0901000000" and nart.share == 100
    assert lotte.object_inn is None and lotte.share is None
    assert fake.calls[0][0] == llm.SHAREHOLDERS_SYSTEM and "Субъект: АО «Нарзан»" in fake.calls[0][1]


def test_extract_shareholders_without_a_list_is_bad_output():
    class Odd:
        def ask_json(self, *, system, user):
            return {"claims": []}

    with pytest.raises(llm.LlmBadOutput):
        llm.extract_shareholders(Odd(), subject="S", text="t")


def test_extract_shareholders_cuts_text_at_the_limit():
    fake = FakeLlm(holders=[])
    llm.extract_shareholders(fake, subject="S", text="я" * (llm.MAX_TEXT + 500))
    assert fake.calls[0][1].count("я") == llm.MAX_TEXT
