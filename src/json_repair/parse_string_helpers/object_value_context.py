import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Literal

from ..utils.constants import STRING_DELIMITERS  # noqa: TID252

if TYPE_CHECKING:
    from ..json_parser import JSONParser  # noqa: TID252


ObjectValueCommaClassification = Literal["container", "member", "string", "string_no_future_delimiter"]


def _bare_member_has_recoverable_value(
    parser: "JSONParser",
    value_idx: int,
    skip_to_character: Callable[[str | list[str], int], int],
) -> bool:
    value_start_idx = parser.scroll_whitespaces(idx=value_idx)
    value_start = parser.get_char_at(value_start_idx)
    if value_start in {*STRING_DELIMITERS, "{", "[", "-"}:
        return True
    if value_start and value_start.isdigit():
        return True

    for literal in ["true", "false", "null"]:
        if all(parser.get_char_at(value_start_idx + offset) == char for offset, char in enumerate(literal)):
            value_end = parser.get_char_at(value_start_idx + len(literal))
            if value_end is None or value_end.isspace() or value_end in {",", "}", "]"}:
                return True

    # An unquoted value is only a safe member boundary when its object closes
    # before the current string can close. Otherwise prose such as
    # `, floof: explanation` is more likely to belong to the string.
    value_end_idx = skip_to_character([*STRING_DELIMITERS, "}"], value_start_idx)
    return parser.get_char_at(value_end_idx) == "}"


def classify_object_value_comma(
    parser: "JSONParser",
    cached_skip_to_character: Callable[[str | list[str], int], int] | None = None,
    *,
    missing_quotes: bool = False,
) -> ObjectValueCommaClassification:
    skip_to_character = cached_skip_to_character or parser.skip_to_character
    next_idx = parser.scroll_whitespaces(idx=1)
    next_c = parser.get_char_at(next_idx)
    if next_c in {"}", None}:
        return "member"

    if next_c in STRING_DELIMITERS:
        key_end_idx = parser.skip_to_character(character=next_c, idx=next_idx + 1)
        if not parser.get_char_at(key_end_idx):
            return "string"
        key_end_idx = parser.scroll_whitespaces(idx=key_end_idx + 1)
        return "member" if parser.get_char_at(key_end_idx) == ":" else "string"

    if next_c == "`":
        bare_key_idx = next_idx + 1
        while True:
            key_char = parser.get_char_at(bare_key_idx)
            if not key_char or not (key_char.isalnum() or key_char in {"_", "-"}):
                break
            bare_key_idx += 1
        bare_key_idx = parser.scroll_whitespaces(idx=bare_key_idx)
        return "member" if parser.get_char_at(bare_key_idx) == ":" else "string"

    if next_c and (next_c.isalnum() or next_c == "_"):
        bare_key_idx = next_idx
        while True:
            key_char = parser.get_char_at(bare_key_idx)
            if not key_char or not (key_char.isalnum() or key_char in {"_", "-"}):
                break
            bare_key_idx += 1
        bare_key_idx = parser.scroll_whitespaces(idx=bare_key_idx)
        if parser.get_char_at(bare_key_idx) == ":" and (
            (missing_quotes and _multiline_member_chain(parser, next_idx, bare_key_idx + 1))
            or _bare_member_has_recoverable_value(parser, bare_key_idx + 1, skip_to_character)
        ):
            return "member"

    if next_c in {"{", "["}:
        return "container"

    next_special_idx = skip_to_character([*STRING_DELIMITERS, "{", "["], next_idx)
    next_special = parser.get_char_at(next_special_idx)
    if not next_special:
        return "string_no_future_delimiter"
    if next_special in {"{", "["}:
        return "string"

    key_end_idx = skip_to_character(next_special, next_special_idx + 1)
    if not parser.get_char_at(key_end_idx):
        return "string"
    key_end_idx = parser.scroll_whitespaces(idx=key_end_idx + 1)
    return "member" if parser.get_char_at(key_end_idx) == ":" else "string"


def _multiline_member_chain(parser: "JSONParser", key_idx: int, value_idx: int) -> bool:
    cached = parser.multiline_member_scan
    if cached is None or cached[0] is not parser.json_str:
        cached = (parser.json_str, {})
        parser.multiline_member_scan = cached
    results = cached[1]
    visited: list[int] = []

    def scan(comma_idx: int, next_key: int, value_start: int) -> bool:
        while True:
            absolute_comma = parser.index + comma_idx
            if absolute_comma in results:
                return results[absolute_comma]
            visited.append(absolute_comma)
            # Separate lines and a recognizable following member distinguish this from prose.
            if not any(parser.get_char_at(j) in {"\n", "\r"} for j in range(comma_idx + 1, next_key)):
                return False
            i = value_start
            has_value = False
            while (char := parser.get_char_at(i)) is not None and char not in {
                ",",
                "\n",
                "\r",
                *STRING_DELIMITERS,
                "{",
                "[",
                "}",
            }:
                has_value |= not char.isspace()
                i += 1
            if parser.get_char_at(i) != "," or not has_value:
                return False
            comma_idx = i
            next_key = parser.scroll_whitespaces(idx=i + 1)
            i = next_key
            while (char := parser.get_char_at(i)) is not None and (char.isalnum() or char in {"_", "-"}):
                i += 1
            if i == next_key:
                return False
            i = parser.scroll_whitespaces(idx=i)
            if parser.get_char_at(i) != ":":
                return False
            value_start = parser.scroll_whitespaces(idx=i + 1)
            if parser.get_char_at(value_start) in {'"', "{", "["}:
                if not any(parser.get_char_at(j) in {"\n", "\r"} for j in range(comma_idx + 1, next_key)):
                    return False
                # Bound speculative parsing and retain existing behavior if inconclusive.
                start = parser.index + value_start
                fragment = parser.json_str[start : start + 4096]
                try:
                    _, end = json.JSONDecoder().raw_decode(fragment)
                except (ValueError, RecursionError):
                    return False
                return _valid_member_continuation(fragment, end)

    result = scan(0, key_idx, value_idx)
    results.update(dict.fromkeys(visited, result))
    return result


def _valid_member_continuation(fragment: str, offset: int) -> bool:
    decoder = json.JSONDecoder()
    while True:
        while offset < len(fragment) and fragment[offset].isspace():
            offset += 1
        if offset == len(fragment):
            return False
        if fragment[offset] == "}":
            return True
        if fragment[offset] != ",":
            return False
        offset += 1
        while offset < len(fragment) and fragment[offset].isspace():
            offset += 1
        if offset == len(fragment):
            return False
        if fragment[offset] == '"':
            try:
                _, offset = decoder.raw_decode(fragment, offset)
            except (ValueError, RecursionError):
                return False
        else:
            start = offset
            while offset < len(fragment) and (fragment[offset].isalnum() or fragment[offset] in {"_", "-"}):
                offset += 1
            if offset == start:
                return False
        while offset < len(fragment) and fragment[offset].isspace():
            offset += 1
        if offset == len(fragment) or fragment[offset] != ":":
            return False
        offset += 1
        while offset < len(fragment) and fragment[offset].isspace():
            offset += 1
        try:
            _, offset = decoder.raw_decode(fragment, offset)
        except (ValueError, RecursionError):
            return False


def update_inline_container_stack(
    char: str,
    pending_inline_container: bool,
    inline_container_stack: list[str],
) -> tuple[bool, bool]:
    if char in {"{", "["}:
        if pending_inline_container:
            inline_container_stack.append(char)
            return False, False
        if inline_container_stack:
            inline_container_stack.append(char)

    if inline_container_stack and (
        (char == "}" and inline_container_stack[-1] == "{") or (char == "]" and inline_container_stack[-1] == "[")
    ):
        inline_container_stack.pop()
        return pending_inline_container, True

    return pending_inline_container, False
