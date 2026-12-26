from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..json_parser import JSONParser  # noqa: TID252


def next_member_after_comma(parser: "JSONParser", comma: int) -> bool:
    i = parser.scroll_whitespaces(idx=comma + 1)
    char = parser.get_char_at(i)
    if char == '"':
        i += 1
        start = i
        while (char := parser.get_char_at(i)) is not None and char not in {'"', "\\", "\n", "\r"}:
            if i - start >= 4096:
                return False
            i += 1
        if char != '"':
            return False
        return parser.get_char_at(parser.scroll_whitespaces(idx=i + 1)) == ":"

    if not char or not (char.isalpha() or char == "_"):
        return False
    while (char := parser.get_char_at(i)) is not None and (char.isalnum() or char in {"_", "-"}):
        i += 1
    i = parser.scroll_whitespaces(idx=i)
    if parser.get_char_at(i) != ":":
        return False
    following = parser.get_char_at(i + 1)
    if not following or not following.isspace():
        return False
    value = parser.get_char_at(parser.scroll_whitespaces(idx=i + 1))
    # URI-like bare values are ambiguous; only accept clear value starters.
    return bool(value and (value in {'"', "'", "{", "[", "-"} or value.isdigit()))
