from io import StringIO

import pytest

from src.json_repair.json_parser import JSONParser
from src.json_repair.json_repair import load, repair_json


def test_parse_array() -> None:
    assert repair_json("[", return_objects=True) == []
    assert repair_json("[[1\n\n]") == "[[1]]"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('{"a": ["" ], "b": 1', {"a": [""], "b": 1}),
        ('[true, "" ]', [True, ""]),
        ('["" , 1]', ["", 1]),
        ("[{} ,\n []\n]", [{}, []]),
    ],
)
@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize("skip_json_loads", [False, True])
def test_array_preserves_empty_items_followed_by_whitespace(
    raw: str, expected: object, strict: bool, skip_json_loads: bool
) -> None:
    assert repair_json(raw, return_objects=True, strict=strict, skip_json_loads=skip_json_loads) == expected
    assert load(StringIO(raw), strict=strict, skip_json_loads=skip_json_loads, chunk_length=2) == expected


def test_parse_array_edge_cases() -> None:
    assert repair_json("[{]") == "[]"
    assert repair_json("[") == "[]"
    assert repair_json('["') == "[]"
    assert repair_json("]") == ""
    assert repair_json("[1, 2, 3,") == "[1, 2, 3]"
    assert repair_json("[1, 2, 3, ...]") == "[1, 2, 3]"
    assert repair_json("[1, 2, ... , 3]") == "[1, 2, 3]"
    assert repair_json("[1, 2, '...', 3]") == '[1, 2, "...", 3]'
    assert repair_json("[true, false, null, ...]") == "[true, false, null]"
    assert repair_json('["a" "b" "c" 1') == '["a", "b", "c", 1]'
    assert repair_json('{"employees":["John", "Anna",') == '{"employees": ["John", "Anna"]}'
    assert repair_json('{"employees":["John", "Anna", "Peter') == '{"employees": ["John", "Anna", "Peter"]}'
    assert repair_json('{"key1": {"key2": [1, 2, 3') == '{"key1": {"key2": [1, 2, 3]}}'
    assert repair_json('{"key": ["value]}') == '{"key": ["value"]}'
    assert repair_json('["lorem "ipsum" sic"]') == '["lorem \\"ipsum\\" sic"]'
    assert (
        repair_json('{"key1": ["value1", "value2"}, "key2": ["value3", "value4"]}')
        == '{"key1": ["value1", "value2"], "key2": ["value3", "value4"]}'
    )
    assert (
        repair_json(
            '{"headers": ["A", "B", "C"], "rows": [["r1a", "r1b", "r1c"], ["r2a", "r2b", "r2c"], '
            '"r3a", "r3b", "r3c"], ["r4a", "r4b", "r4c"], ["r5a", "r5b", "r5c"]]}'
        )
        == '{"headers": ["A", "B", "C"], "rows": [["r1a", "r1b", "r1c"], ["r2a", "r2b", "r2c"], '
        '["r3a", "r3b", "r3c"], ["r4a", "r4b", "r4c"], ["r5a", "r5b", "r5c"]]}'
    )
    assert repair_json('{"key": ["value" "value1" "value2"]}') == '{"key": ["value", "value1", "value2"]}'
    assert (
        repair_json('{"key": ["lorem "ipsum" dolor "sit" amet, "consectetur" ", "lorem "ipsum" dolor", "lorem"]}')
        == '{"key": ["lorem \\"ipsum\\" dolor \\"sit\\" amet, \\"consectetur\\" ", "lorem \\"ipsum\\" dolor", "lorem"]}'
    )
    assert repair_json('{"k"e"y": "value"}') == '{"k\\"e\\"y": "value"}'
    assert repair_json('["key":"value"}]') == '[{"key": "value"}]'
    assert repair_json('["key":"value"]') == '[{"key": "value"}]'
    assert repair_json('[ "key":"value"]') == '[{"key": "value"}]'
    assert repair_json('[{"key": "value", "key') == '[{"key": "value"}, ["key"]]'
    assert repair_json("{'key1', 'key2'}") == '["key1", "key2"]'


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            '{"rows": [["a", "b"], "c", "d"], ["e", "f"], ["g", "h", "i"], ["j", "k"]]}',
            {"rows": [["a", "b"], ["c", "d"], ["e", "f"], ["g", "h", "i"], "j", "k"]},
        ),
        (
            '{"a": [[1,2], 3,4], [5,6], "b": [[7], 8], [9], [10,11], [12]}',
            {"a": [[1, 2], [3, 4], [5, 6]], "b": [[7], [8], [9], [10, 11], 12]},
        ),
        ('{"rows": [[1,2], 3], [4,5], [6,7]}', {"rows": [[1, 2], 3, [4, 5], [6, 7]]}),
        ('{"rows": [[], 1,2], [3,4], [5,6]}', {"rows": [[], 1, 2, 3, 4, 5, 6]}),
    ],
)
def test_table_row_continuations_preserve_repair_and_logs(raw: str, expected: object) -> None:
    result = repair_json(raw, return_objects=True, skip_json_loads=True, logging=True)
    assert result[0] == expected
    assert load(StringIO(raw), skip_json_loads=True, logging=True, chunk_length=8) == result


def test_parse_array_closes_before_object_member_after_scalar_items() -> None:
    raw = '{"outer": ["a", "b", "next": "value"}'

    assert repair_json(raw, return_objects=True) == {
        "outer": ["a", "b"],
        "next": "value",
    }


def test_parse_array_contextually_closes_in_strict_mode() -> None:
    assert repair_json('{"outer": ["a", "b", "next": "value"}', return_objects=True, strict=True) == {
        "outer": ["a", "b"],
        "next": "value",
    }


def test_parse_array_python_tuple_literals() -> None:
    assert repair_json('("a", "b", "c")', return_objects=True) == ["a", "b", "c"]
    assert repair_json("((1, 2), (3, 4))", return_objects=True) == [[1, 2], [3, 4]]
    assert repair_json('{"coords": (1, 2), "ok": true}', return_objects=True) == {"coords": [1, 2], "ok": True}
    assert repair_json('{"empty": ()}', return_objects=True) == {"empty": []}


def test_parse_array_python_tuple_literals_accept_boolean_and_null_values() -> None:
    assert repair_json("(true, false, null)", return_objects=True, skip_json_loads=True) == [True, False, None]
    assert repair_json("(True, False, None)", return_objects=True, skip_json_loads=True) == [True, False, None]
    assert repair_json('{"coords": (True, None)}', return_objects=True, skip_json_loads=True) == {
        "coords": [True, None]
    }


def test_parse_array_parenthesized_scalar_keeps_scalar_shape() -> None:
    assert repair_json("(1)", return_objects=True) == 1
    assert repair_json('("x")', return_objects=True) == "x"
    assert repair_json('{"scalar_group": (1)}', return_objects=True) == {"scalar_group": 1}
    assert repair_json('{"string_group": ("x")}', return_objects=True) == {"string_group": "x"}


def test_parse_array_mismatched_parenthesis_still_logs_missing_bracket() -> None:
    repaired, logs = repair_json("[1, 2)", return_objects=True, logging=True)

    assert repaired == [1, 2]
    assert any("closing ]" in entry["text"] for entry in logs)


def test_parenthesized_tuple_classifier_handles_nested_delimiters_and_missing_close() -> None:
    parser = JSONParser('({"text": "a\\\\b", "items": [1]})', json_fd=None, logging=False)
    assert parser.parenthesized_is_explicit_tuple() is False

    parser = JSONParser("(1", json_fd=None, logging=False)
    assert parser.parenthesized_is_explicit_tuple() is False


def test_top_level_parenthesized_value_gate_rejects_prose_and_accepts_standalone_jsonish_values() -> None:
    parser = JSONParser("(", json_fd=None, logging=False)
    assert parser.top_level_parenthesized_can_start_value() is False

    parser = JSONParser('(note)\n{"key": 1}', json_fd=None, logging=False)
    assert parser.top_level_parenthesized_can_start_value() is False

    parser = JSONParser("(1", json_fd=None, logging=False)
    assert parser.top_level_parenthesized_can_start_value() is True

    parser = JSONParser('(["a\\\\b"], {"k": 1})\n', json_fd=None, logging=False)
    assert parser.top_level_parenthesized_can_start_value() is True


@pytest.mark.parametrize("buffered", [False, True])
@pytest.mark.parametrize(
    ("raw", "is_tuple", "starts_value"),
    [
        ('("a,b")', False, True),
        ('("a,\\"b", 2)', True, True),
        ("([)], x) prose", True, True),
        ("([1, 2]) prose", False, False),
    ],
)
def test_parenthesized_classifiers_preserve_quote_and_nesting_rules(
    raw: str, is_tuple: bool, starts_value: bool, buffered: bool
) -> None:
    parser = (
        JSONParser("", json_fd=StringIO(raw), logging=False, json_fd_chunk_length=2)
        if buffered
        else JSONParser(raw, json_fd=None, logging=False)
    )
    assert parser.parenthesized_is_explicit_tuple() is is_tuple
    assert parser.top_level_parenthesized_can_start_value() is starts_value


def test_parse_array_inner_quotes_across_items() -> None:
    assert (
        repair_json('["he said "hi" to me", "she said "bye" too", "the 12" pipe", "ok"]')
        == '["he said ", "hi\\" to me\\"", "she said ", "bye\\" too\\"", "the 12", "pipe", "ok"]'
    )
    assert (
        repair_json('{"quotes": ["he said "hi" to me", "the 12" pipe"], "next": ["a "b" c"]}')
        == '{"quotes": ["he said ", "hi\\" to me\\"", "the 12", "pipe"], "next": ["a \\"b\\" c"]}'
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('{"a": ["one "two" three", "four"], "a": ["five "six" seven"]}', {"a": ['five "six" seven']}),
        ("['one 'two' three', 'four'], [\"five \"six\" seven\"]", [["one 'two' three", "four"], ['five "six" seven']]),
        ('["a "b" c] suffix", "d "e" f",]', ["a ", "b", "c"]),
    ],
)
def test_array_inner_quotes_across_boundaries_and_buffered_input(raw: str, expected: object) -> None:
    result = repair_json(raw, return_objects=True, skip_json_loads=True, logging=True)
    assert result[0] == expected
    assert load(StringIO(raw), skip_json_loads=True, logging=True, chunk_length=4) == result


def test_parse_array_missing_quotes() -> None:
    assert repair_json('["value1" value2", "value3"]') == '["value1", "value2", "value3"]'
    assert (
        repair_json('{"bad_one":["Lorem Ipsum", "consectetur" comment" ], "good_one":[ "elit", "sed", "tempor"]}')
        == '{"bad_one": ["Lorem Ipsum", "consectetur", "comment"], "good_one": ["elit", "sed", "tempor"]}'
    )
    assert (
        repair_json('{"bad_one": ["Lorem Ipsum","consectetur" comment],"good_one": ["elit","sed","tempor"]}')
        == '{"bad_one": ["Lorem Ipsum", "consectetur", "comment"], "good_one": ["elit", "sed", "tempor"]}'
    )
