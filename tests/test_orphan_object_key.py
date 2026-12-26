from io import StringIO

import pytest

from src.json_repair.json_parser import JSONParser
from src.json_repair.json_repair import load, repair_json
from src.json_repair.parse_string_helpers.object_key_context import next_member_after_comma


@pytest.mark.parametrize("next_key", ['"b"', "b"])
@pytest.mark.parametrize("skip_json_loads", [False, True])
def test_orphan_key_before_member(next_key: str, skip_json_loads: bool) -> None:
    raw = '{"a": 1, "orphan", ' + next_key + ": 2}"
    expected = {"a": 1, "orphan": "", "b": 2}
    actual, logs = repair_json(raw, return_objects=True, skip_json_loads=skip_json_loads, logging=True)
    assert actual == expected
    assert any("missed a :" in entry["text"] for entry in logs)
    assert load(StringIO(raw), skip_json_loads=skip_json_loads, chunk_length=2) == expected
    with pytest.raises(ValueError, match="Missing ':' after key"):
        repair_json(raw, return_objects=True, skip_json_loads=skip_json_loads, strict=True)


@pytest.mark.parametrize(
    "value",
    [
        "https://example.com",
        "mailto:+tag@example.com",
        "tel:+1-555-0100",
        "file:/tmp/example.txt",
        "urn:1234",
        "tel:-123",
        "http:123",
    ],
)
def test_orphan_key_does_not_split_uri_value(value: str) -> None:
    raw = '{"url", ' + value + ', "valid":2}'
    assert repair_json(raw, return_objects=True, skip_json_loads=True) == {"url": value, "valid": 2}


def test_orphan_key_does_not_change_other_repairs() -> None:
    assert repair_json('{"foo "bar" baz": 1}', return_objects=True) == {'foo "bar" baz': 1}
    assert repair_json('{"key", 105,12,', return_objects=True) == {"key": "105,12"}


def test_orphan_key_respects_stream_stable_and_schema() -> None:
    raw = '{"a":1,"orphan","b":2}'
    assert repair_json(raw, return_objects=True, stream_stable=True) == {"a": 1, 'orphan","b': 2}
    schema = {"type": "object", "properties": {"orphan": {"type": "string"}}}
    assert repair_json(raw, return_objects=True, schema=schema) == {"a": 1, "orphan": "", "b": 2}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (', "key": 1}', True),
        (', "key" 1}', False),
        (', "unterminated', False),
        (', "escaped\\"key": 1}', False),
        (', "' + "x" * 4097 + '": 1}', False),
        (", key: 1}", True),
        (', key: "value"}', True),
        (", key value}", False),
        (", https://example.com}", False),
        (", 12:34}", False),
        (", ", False),
    ],
)
def test_next_member_evidence(raw: str, expected: bool) -> None:
    parser = JSONParser(raw, json_fd=None, logging=False)
    assert next_member_after_comma(parser, 0) is expected
