import re
from bisect import bisect_right
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, cast

from .parse_string_helpers.object_key_context import next_member_after_comma
from .parse_string_helpers.object_value_context import classify_object_value_comma, update_inline_container_stack
from .parse_string_helpers.parse_boolean_or_null import parse_boolean_or_null
from .parse_string_helpers.parse_json_llm_block import parse_json_llm_block
from .utils.constants import STRING_DELIMITERS, JSONReturnType
from .utils.json_context import ContextValues

if TYPE_CHECKING:
    from .json_parser import JSONParser


NO_DIRECT_RESULT = object()
INLINE_CONTAINER_CLOSING_DELIMITERS = {"[": "]", "{": "}", "(": ")"}
INLINE_CONTAINER_OPENERS = tuple(INLINE_CONTAINER_CLOSING_DELIMITERS)
LOW_SMART_QUOTE_SENTINEL = "\0"
# Characters that no string-body heuristic reacts to, so a run of them can be copied at once.
PLAIN_STRING_RUN = re.compile(r"[^\"'\\„“”{}\[\](),:`]+")


@dataclass
class StringParseState:
    missing_quotes: bool = False
    doubled_quotes: bool = False
    lstring_delimiter: str = '"'
    rstring_delimiter: str = '"'
    # Characters are collected in a list because appending to a str attribute copies it every time.
    string_acc: list[str] = field(default_factory=list)
    unmatched_delimiter: bool = False
    closed_inner_delimiter: bool = False
    pending_inline_container: bool = False
    inline_container_stack: list[str] = field(default_factory=list)
    object_value_has_no_future_delimiter: bool = False
    lookahead_cache: dict[tuple[str, ...], tuple[int, int | None]] = field(default_factory=dict)
    object_value_unmatched_opening_braces: int = 0
    # Next unchecked character since the last opening bracket, or None outside a class.
    regex_character_class_scan_index: int | None = None
    regex_character_class_has_whitespace: bool = False


def _outer_rstring_delimiter(state: StringParseState) -> str:
    return state.rstring_delimiter[0]


def _active_rstring_delimiter(state: StringParseState) -> str:
    return state.rstring_delimiter[-1]


def _in_low_smart_quote_span(state: StringParseState) -> bool:
    return _active_rstring_delimiter(state) == LOW_SMART_QUOTE_SENTINEL


def _push_low_smart_quote_span(state: StringParseState) -> None:
    state.rstring_delimiter += LOW_SMART_QUOTE_SENTINEL


def _pop_low_smart_quote_span(state: StringParseState) -> None:
    state.rstring_delimiter = state.rstring_delimiter[:-1]


def _try_parse_simple_quoted_string(self: "JSONParser") -> str | None:
    if self.get_char_at() != '"':
        return None

    start = self.index + 1
    json_str = self.json_str
    if isinstance(json_str, str):
        end = json_str.find('"', start)
        if end == -1:
            return None
        value = json_str[start:end]
        if "\\" in value or "\n" in value or "\r" in value:
            return None
    else:
        end = start
        limit = len(json_str)
        while end < limit:
            char = json_str[end]
            if char == '"':
                break
            if char in {"\\", "\n", "\r"}:
                return None
            end += 1
        if end >= limit:
            return None
        value = json_str[start:end]

    next_index = end + 1
    limit = len(json_str)
    while next_index < limit and self.json_str[next_index].isspace():
        next_index += 1
    next_char = self.json_str[next_index] if next_index < limit else None

    current_context = self.context.current
    if current_context == ContextValues.OBJECT_KEY:
        if next_char != ":" and not (
            next_char == "," and not self.stream_stable and next_member_after_comma(self, next_index - self.index)
        ):
            return None
    elif current_context == ContextValues.OBJECT_VALUE:
        if next_char not in {",", "}", None}:
            return None
    elif current_context == ContextValues.ARRAY:
        if next_char not in {",", "]", None}:
            return None
    elif next_char is not None:
        return None

    self.index = end + 1
    return value


def _append_literal_char(
    self: "JSONParser",
    state: StringParseState,
    current_char: str,
) -> str | None:
    _append_string_content(state, current_char)
    self.index += 1
    return self.get_char_at()


def _append_string_content(state: StringParseState, content: str) -> None:
    start_index = len(state.string_acc)
    state.string_acc.extend(content)
    for offset, char in enumerate(content):
        if char == "{":
            state.object_value_unmatched_opening_braces += 1
        elif char == "}" and state.object_value_unmatched_opening_braces:
            state.object_value_unmatched_opening_braces -= 1
        elif char == "[":
            state.regex_character_class_scan_index = start_index + offset + 1
            state.regex_character_class_has_whitespace = False
        elif char == "]":
            state.regex_character_class_scan_index = None


def _quote_belongs_to_regex_character_class(
    self: "JSONParser",
    state: StringParseState,
) -> bool:
    """Check whether the current quote is inside a compact ``[...]`` character class.

    Returns:
        Whether the quote is inside a compact character class.
    """
    start = state.regex_character_class_scan_index
    if start is None or state.regex_character_class_has_whitespace:
        return False
    state.regex_character_class_has_whitespace = any(char.isspace() for char in state.string_acc[start:])
    state.regex_character_class_scan_index = len(state.string_acc)
    if state.regex_character_class_has_whitespace:
        return False

    closing_bracket_idx = _cached_skip_to_character(self, state, "]", idx=1)
    return self.get_char_at(closing_bracket_idx) == "]"


def _replace_trailing_backslash(state: StringParseState, content: str) -> None:
    # A backslash never changes the brace/bracket state, so only the replacement needs scanning.
    state.string_acc.pop()
    _append_string_content(state, content)


def _cached_skip_to_character(
    self: "JSONParser",
    state: StringParseState,
    character: str | list[str],
    idx: int = 0,
) -> int:
    targets = (character,) if isinstance(character, str) else tuple(character)
    start_index = self.index + idx
    cached = state.lookahead_cache.get(targets)
    if cached is not None:
        cached_start, cached_match = cached
        if cached_match is None and start_index >= cached_start:
            return len(self.json_str) - self.index
        if cached_match is not None and cached_start <= start_index <= cached_match:
            return cached_match - self.index

    match_offset = self.skip_to_character(character, idx)
    match = self.get_char_at(match_offset)
    if not match:
        state.lookahead_cache[targets] = (start_index, None)
        return match_offset

    match_index = self.index + match_offset
    if match_index == 0 or self.json_str[match_index - 1] != "\\":
        state.lookahead_cache[targets] = (start_index, match_index)
    return match_offset


def _prepare_string_entry(
    self: "JSONParser",
) -> tuple[StringParseState | None, object]:
    char = self.get_char_at()
    if char in {"#", "/"}:
        return None, self.parse_comment()

    while char and char not in STRING_DELIMITERS and not char.isalnum():
        self.index += 1
        char = self.get_char_at()

    if not char:
        return None, ""

    fast_path_value = _try_parse_simple_quoted_string(self)
    if fast_path_value is not None:
        return None, fast_path_value

    state = StringParseState()

    if char == "'":
        state.lstring_delimiter = state.rstring_delimiter = "'"
    elif char == "“":
        state.lstring_delimiter = "“"
        state.rstring_delimiter = "”"
    elif char.isalnum():
        if char.lower() in {"t", "f", "n"} and self.context.current != ContextValues.OBJECT_KEY:
            found_literal, value = parse_boolean_or_null(self)
            if found_literal:
                return state, value
        self.log(
            "While parsing a string, we found a literal instead of a quote",
        )
        state.missing_quotes = True

    if not state.missing_quotes:
        self.index += 1
    if self.get_char_at() == "`":
        ret_val = parse_json_llm_block(self)
        if ret_val is not False:
            return state, ret_val
        self.log(
            "While parsing a string, we found code fences but they did not enclose valid JSON, continuing parsing the string",
        )

    if self.get_char_at() == state.lstring_delimiter:
        return state, _handle_doubled_quote_entry(self, state)

    return state, NO_DIRECT_RESULT


def _handle_doubled_quote_entry(self: "JSONParser", state: StringParseState) -> object:
    if (
        (self.context.current == ContextValues.OBJECT_KEY and self.get_char_at(1) == ":")
        or (self.context.current == ContextValues.OBJECT_VALUE and self.get_char_at(1) in {",", "}"})
        or (self.context.current == ContextValues.ARRAY and self.get_char_at(1) in {",", "]"})
    ):
        self.index += 1
        return ""
    if self.get_char_at(1) == state.lstring_delimiter:
        self.log(
            "While parsing a string, we found a doubled quote and then a quote again, ignoring it",
        )
        if self.strict:
            raise ValueError("Found doubled quotes followed by another quote.")
        return ""
    i = self.skip_to_character(character=state.rstring_delimiter, idx=1)
    if self.get_char_at(i + 1) == state.rstring_delimiter:
        self.log(
            "While parsing a string, we found a valid starting doubled quote",
        )
        state.doubled_quotes = True
        self.index += 1
    else:
        if self.get_char_at(i) == state.rstring_delimiter:
            outer_quote_idx = self.skip_to_character(character=state.rstring_delimiter, idx=i + 1)
            after_outer_quote_idx = self.scroll_whitespaces(idx=outer_quote_idx + 1)
            after_outer_quote = self.get_char_at(after_outer_quote_idx)
            if (
                self.context.current == ContextValues.OBJECT_VALUE
                and not _only_whitespace_until(self, i)
                and self.get_char_at(outer_quote_idx) == state.rstring_delimiter
                and after_outer_quote in {",", "}", None}
            ):
                self.log(
                    "While parsing a string, we found a leading quote that starts a quoted span, keeping it",
                )
                _append_string_content(state, state.lstring_delimiter)
                state.unmatched_delimiter = True
                self.index += 1
                return NO_DIRECT_RESULT
        i = self.scroll_whitespaces(idx=1)
        next_c = self.get_char_at(i)
        if next_c in {*STRING_DELIMITERS, "{", "["}:
            self.log(
                "While parsing a string, we found a doubled quote but also another quote afterwards, ignoring it",
            )
            if self.strict:
                raise ValueError(
                    "Found doubled quotes followed by another quote while parsing a string.",
                )
            self.index += 1
            return ""
        if next_c not in {",", "]", "}"}:
            self.log(
                "While parsing a string, we found a doubled quote but it was a mistake, removing one quote",
            )
            self.index += 1

    return NO_DIRECT_RESULT


def _normalize_escape_sequence(
    self: "JSONParser",
    state: StringParseState,
    char: str,
) -> tuple[bool, str | None]:
    self.log("Found a stray escape sequence, normalizing it")
    active_rstring_delimiter = _active_rstring_delimiter(state)
    if _in_low_smart_quote_span(state) and char == '"':
        _replace_trailing_backslash(state, char)
        _pop_low_smart_quote_span(state)
        self.index += 1
        return True, self.get_char_at()
    if char == "\\":
        run_start = self.index - 1
        run_end = self.index + 1
        while run_end < len(self.json_str) and self.json_str[run_end] == "\\":
            run_end += 1
        run_length = run_end - run_start
        next_char = self.get_char_at(run_end - self.index)
        after_quote = self.get_char_at(self.scroll_whitespaces(idx=run_end - self.index + 1))
        if run_length % 2 == 0 and (next_char != active_rstring_delimiter or after_quote in {",", ":", "}", "]", None}):
            _replace_trailing_backslash(state, "\\" * (run_length // 2))
            self.index = run_end
            return True, self.get_char_at()
    if char in {active_rstring_delimiter, "t", "n", "r", "b", "\\"}:
        escape_seqs = {"t": "\t", "n": "\n", "r": "\r", "b": "\b"}
        _replace_trailing_backslash(state, escape_seqs.get(char, char))
        self.index += 1
        next_char = self.get_char_at()
        while (
            next_char
            and state.string_acc
            and state.string_acc[-1] == "\\"
            and next_char in {active_rstring_delimiter, "\\"}
        ):
            _replace_trailing_backslash(state, next_char)
            self.index += 1
            next_char = self.get_char_at()
        return True, next_char
    if char in {"u", "x"}:
        num_chars = 4 if char == "u" else 2
        next_chars = self.json_str[self.index + 1 : self.index + 1 + num_chars]
        if len(next_chars) == num_chars and all(c in "0123456789abcdefABCDEF" for c in next_chars):
            self.log("Found a unicode escape sequence, normalizing it")
            _replace_trailing_backslash(state, chr(int(next_chars, 16)))
            self.index += 1 + num_chars
            return True, self.get_char_at()
    elif char == "„" or (char in STRING_DELIMITERS and char != active_rstring_delimiter):
        self.log("Found a delimiter that was escaped but shouldn't be escaped, removing the escape")
        _replace_trailing_backslash(state, char)
        self.index += 1
        return True, self.get_char_at()
    return False, char


def _brace_before_code_fence_belongs_to_string(
    self: "JSONParser",
    state: StringParseState,
    fence_idx: int,
) -> bool:
    # Distinguish trailing wrapper fences from literal fenced snippets inside the current string.
    quote_search_idx = fence_idx + 3
    next_content_idx = _scroll_comment_prefixed_member_start(self, quote_search_idx)
    keep_post_fence_container = False
    if self.get_char_at(next_content_idx) in INLINE_CONTAINER_OPENERS:
        container_end_idx = _skip_inline_container(self, next_content_idx)
        if container_end_idx is not None:
            if _post_fence_container_starts_next_member(self, container_end_idx):
                return False
            keep_post_fence_container = True
            quote_search_idx = container_end_idx

    outer_rstring_delimiter = _outer_rstring_delimiter(state)
    quote_idx = self.skip_to_character(character=outer_rstring_delimiter, idx=quote_search_idx)
    while self.get_char_at(quote_idx) == outer_rstring_delimiter:
        after_quote_idx = self.scroll_whitespaces(idx=quote_idx + 1)
        after_quote = self.get_char_at(after_quote_idx)
        if after_quote in {",", "}", "]", None}:
            if keep_post_fence_container:
                state.pending_inline_container = True
            return True
        quote_idx = self.skip_to_character(character=outer_rstring_delimiter, idx=quote_idx + 1)
    return False


def _matching_string_delimiter(delimiter: str) -> str:
    return "”" if delimiter == "“" else delimiter


def _bare_key_is_followed_by_colon(
    self: "JSONParser",
    key_idx: int,
) -> bool:
    key_char = self.get_char_at(key_idx)
    if not key_char or not (key_char.isalnum() or key_char == "_"):
        return False

    while True:
        key_char = self.get_char_at(key_idx)
        if not key_char or not (key_char.isalnum() or key_char in {"_", "-"}):
            break
        key_idx += 1

    key_idx = self.scroll_whitespaces(idx=key_idx)
    return self.get_char_at(key_idx) == ":"


def _post_fence_container_starts_next_member(
    self: "JSONParser",
    container_end_idx: int,
) -> bool:
    after_container_idx = self.scroll_whitespaces(idx=container_end_idx)
    after_container = self.get_char_at(after_container_idx)
    if after_container in {"}", None}:
        return True
    if after_container != ",":
        return False

    next_member_idx = _scroll_comment_prefixed_member_start(self, after_container_idx + 1)
    return self.get_char_at(next_member_idx) in {"}", None} or _object_member_starts_at(self, next_member_idx)


def _starts_nested_inline_container(
    self: "JSONParser",
    idx: int,
) -> bool:
    opening_delimiter = self.get_char_at(idx)
    prev_idx = idx - 1
    while prev_idx >= 0:
        prev_char = self.get_char_at(prev_idx)
        if prev_char is None:
            return True
        if not prev_char.isspace():
            if prev_char in INLINE_CONTAINER_OPENERS:
                return True
            if prev_char not in {",", ":"}:
                return False

            next_idx = self.scroll_whitespaces(idx=idx + 1)
            next_char = self.get_char_at(next_idx)
            if opening_delimiter in {"[", "("}:
                return next_char in {"]", ")", *STRING_DELIMITERS, "-", *INLINE_CONTAINER_OPENERS, "t", "f", "n"} or (
                    next_char is not None and next_char.isdigit()
                )
            if opening_delimiter != "{":
                return False
            if next_char in {"}", *STRING_DELIMITERS}:
                return True
            return prev_char == ":" and _bare_key_is_followed_by_colon(self, next_idx)
        prev_idx -= 1
    return True


def _skip_inline_container(
    self: "JSONParser",
    idx: int,
) -> int | None:
    opening_delimiter = self.get_char_at(idx)
    if opening_delimiter not in INLINE_CONTAINER_CLOSING_DELIMITERS:
        return idx

    stack = [INLINE_CONTAINER_CLOSING_DELIMITERS[opening_delimiter]]
    i = idx + 1
    while stack:
        char = self.get_char_at(i)
        if not char:
            return None
        if char in STRING_DELIMITERS:
            end_delimiter = _matching_string_delimiter(char)
            i = self.skip_to_character(character=end_delimiter, idx=i + 1)
            if self.get_char_at(i) != end_delimiter:
                return None
        elif char in INLINE_CONTAINER_CLOSING_DELIMITERS and _starts_nested_inline_container(self, i):
            stack.append(INLINE_CONTAINER_CLOSING_DELIMITERS[char])
        elif char == stack[-1]:
            stack.pop()
            if not stack:
                return i + 1
        i += 1

    return None  # pragma: no cover


def _scroll_comment_prefixed_member_start(
    self: "JSONParser",
    idx: int,
) -> int:
    idx = self.scroll_whitespaces(idx=idx)
    while True:
        char = self.get_char_at(idx)
        if char == "#":
            while char and char not in {"\n", "\r"}:
                idx += 1
                char = self.get_char_at(idx)
            idx = self.scroll_whitespaces(idx=idx)
            continue
        if char == "/":
            next_char = self.get_char_at(idx + 1)
            if next_char == "/":
                idx += 2
                char = self.get_char_at(idx)
                while char and char not in {"\n", "\r"}:
                    idx += 1
                    char = self.get_char_at(idx)
                idx = self.scroll_whitespaces(idx=idx)
                continue
            if next_char == "*":
                idx += 2
                while True:
                    char = self.get_char_at(idx)
                    if not char:
                        return idx
                    if char == "*" and self.get_char_at(idx + 1) == "/":
                        idx += 2
                        break
                    idx += 1
                idx = self.scroll_whitespaces(idx=idx)
                continue
        return idx


def _quoted_object_member_follows(
    self: "JSONParser",
    quote_idx: int,
) -> bool:
    comma_idx = self.scroll_whitespaces(idx=quote_idx + 1)
    if self.get_char_at(comma_idx) != ",":
        return False

    next_member_idx = _scroll_comment_prefixed_member_start(self, comma_idx + 1)
    return _object_member_starts_at(self, next_member_idx)


def _object_member_starts_at(
    self: "JSONParser",
    next_member_idx: int,
) -> bool:
    if self.get_char_at(next_member_idx) in {"}", None}:
        return False

    next_member = self.get_char_at(next_member_idx)
    if next_member in STRING_DELIMITERS:
        key_end_delimiter = _matching_string_delimiter(next_member)
        key_end_idx = self.skip_to_character(character=key_end_delimiter, idx=next_member_idx + 1)
        if self.get_char_at(key_end_idx) != key_end_delimiter:
            return False
        after_key_idx = self.scroll_whitespaces(idx=key_end_idx + 1)
        return self.get_char_at(after_key_idx) == ":"

    if next_member and (next_member.isalnum() or next_member == "_"):
        return _bare_key_is_followed_by_colon(self, next_member_idx)

    return False


def _handle_right_delimiter_candidate(
    self: "JSONParser",
    state: StringParseState,
    char: str,
) -> tuple[bool, str | None, bool]:
    outer_rstring_delimiter = _outer_rstring_delimiter(state)

    if state.doubled_quotes and self.get_char_at(1) == outer_rstring_delimiter:
        self.log("While parsing a string, we found a doubled quote, ignoring it")
        self.index += 1
        return True, char, False

    if state.missing_quotes and self.context.current == ContextValues.OBJECT_VALUE:
        i = 1
        next_c = self.get_char_at(i)
        while next_c and next_c not in {
            outer_rstring_delimiter,
            state.lstring_delimiter,
        }:
            i += 1
            next_c = self.get_char_at(i)
        if next_c:
            i += 1
            i = self.scroll_whitespaces(idx=i)
            if self.get_char_at(i) == ":":
                self.index -= 1
                next_char = self.get_char_at()
                self.log(
                    "In a string with missing quotes and object value context, I found a delimeter but it turns out it was the beginning on the next key. Stopping here.",
                )
                return False, next_char, True
        return False, char, False

    if state.unmatched_delimiter:
        state.unmatched_delimiter = False
        state.closed_inner_delimiter = True
        next_char = _append_literal_char(self, state, char)
        return True, next_char, False

    i = 1
    next_c = self.get_char_at(i)
    check_comma_in_object_value = True
    while next_c and next_c not in {
        outer_rstring_delimiter,
        state.lstring_delimiter,
    }:
        if check_comma_in_object_value and next_c.isalpha():
            check_comma_in_object_value = False
        if (
            (ContextValues.OBJECT_KEY in self.context.context and next_c in {":", "}"})
            or (ContextValues.OBJECT_VALUE in self.context.context and next_c == "}")
            or (ContextValues.ARRAY in self.context.context and next_c in {"]", ","})
            or (check_comma_in_object_value and self.context.current == ContextValues.OBJECT_VALUE and next_c == ",")
        ):
            break
        i += 1
        next_c = self.get_char_at(i)
    if next_c == "," and self.context.current == ContextValues.OBJECT_VALUE:
        i += 1
        i = self.skip_to_character(character=outer_rstring_delimiter, idx=i)
        next_c = self.get_char_at(i)
        i += 1
        i = self.scroll_whitespaces(idx=i)
        next_c = self.get_char_at(i)
        if next_c in {"}", ","}:
            self.log(
                "While parsing a string, we found a misplaced quote that would have closed the string but has a different meaning here, ignoring it",
            )
            next_char = _append_literal_char(self, state, char)
            return True, next_char, False
    elif next_c == outer_rstring_delimiter and self.get_char_at(i - 1) != "\\":
        if _only_whitespace_until(self, i) and not (
            self.context.current == ContextValues.OBJECT_VALUE and _quoted_object_member_follows(self, i)
        ):
            return False, char, True
        if self.context.current == ContextValues.OBJECT_VALUE:
            if _quoted_object_member_follows(self, i):
                self.log(
                    "While parsing a string, we found a misplaced quote that would have closed the string but has a different meaning here, ignoring it",
                )
                next_char = _append_literal_char(self, state, char)
                return True, next_char, False
            i = self.skip_to_character(character=outer_rstring_delimiter, idx=i + 1)
            i += 1
            next_c = self.get_char_at(i)
            while next_c and next_c != ":":
                if next_c in {",", "]", "}"} or (next_c == outer_rstring_delimiter and self.get_char_at(i - 1) != "\\"):
                    break
                i += 1
                next_c = self.get_char_at(i)
            if next_c != ":":
                self.log(
                    "While parsing a string, we found a misplaced quote that would have closed the string but has a different meaning here, ignoring it",
                )
                state.unmatched_delimiter = not state.unmatched_delimiter
                next_char = _append_literal_char(self, state, char)
                return True, next_char, False
        elif self.context.current == ContextValues.ARRAY:
            if _array_quotes_pair_up(self, outer_rstring_delimiter, i):
                self.log(
                    "While parsing a string in Array context, we detected a quoted section that would have closed the string but has a different meaning here, ignoring it",
                )
                state.unmatched_delimiter = not state.unmatched_delimiter
                next_char = _append_literal_char(self, state, char)
                return True, next_char, False
            return False, char, True
        elif self.context.current == ContextValues.OBJECT_KEY:
            self.log(
                "While parsing a string in Object Key context, we detected a quoted section that would have closed the string but has a different meaning here, ignoring it",
            )
            next_char = _append_literal_char(self, state, char)
            return True, next_char, False

    return False, char, False


def _object_value_brace_ends_string(self: "JSONParser", state: StringParseState) -> bool:
    rstring_delimiter_missing = True
    self.skip_whitespaces()
    if self.get_char_at(1) == "\\":
        rstring_delimiter_missing = False
    i = _cached_skip_to_character(self, state, _outer_rstring_delimiter(state), idx=1)
    next_c = self.get_char_at(i)
    if next_c:
        i = self.scroll_whitespaces(idx=i + 1)
        next_c = self.get_char_at(i)
        if not next_c or next_c in {",", "}"}:
            rstring_delimiter_missing = False
        else:
            i = self.skip_to_character(character=state.lstring_delimiter, idx=i)
            next_c = self.get_char_at(i)
            if not next_c:
                rstring_delimiter_missing = False
            else:
                i = self.scroll_whitespaces(idx=i + 1)
                next_c = self.get_char_at(i)
                if next_c and next_c != ":":
                    rstring_delimiter_missing = False
    else:
        i = _cached_skip_to_character(self, state, ":", idx=1)
        if self.get_char_at(i):
            return True
        i = self.scroll_whitespaces(idx=1)
        j = self.skip_to_character(character="}", idx=i)
        if j - i > 1:
            rstring_delimiter_missing = False
    if rstring_delimiter_missing:
        self.log(
            "While parsing a string missing the left delimiter in object value context, we found a , or } and we couldn't determine that a right delimiter was present. Stopping here",
        )
    return rstring_delimiter_missing


def _scan_string_body(
    self: "JSONParser",
    state: StringParseState,
) -> str | None:
    outer_rstring_delimiter = _outer_rstring_delimiter(state)

    def cached_skip_to_character(character: str | list[str], idx: int = 0) -> int:
        return _cached_skip_to_character(self, state, character, idx)

    char = self.get_char_at()
    while char and (char != outer_rstring_delimiter or _in_low_smart_quote_span(state)):
        if state.missing_quotes:
            if self.context.current == ContextValues.OBJECT_KEY and (char == ":" or char.isspace()):
                self.log(
                    "While parsing a string missing the left delimiter in object key context, we found a :, stopping here",
                )
                break
            if self.context.current == ContextValues.ARRAY and char in {"]", ","}:
                self.log(
                    "While parsing a string missing the left delimiter in array context, we found a ] or ,, stopping here",
                )
                break
        if char == "„" and (not state.string_acc or state.string_acc[-1] != "\\"):
            _push_low_smart_quote_span(state)
            char = _append_literal_char(self, state, char)
            continue
        if _in_low_smart_quote_span(state) and char == "”":
            _pop_low_smart_quote_span(state)
            char = _append_literal_char(self, state, char)
            continue
        if (
            (
                state.pending_inline_container
                or (
                    self.context.current == ContextValues.OBJECT_VALUE
                    and char == "{"
                    and self.get_char_at(-1) != "\\"
                    and _bare_key_is_followed_by_colon(self, self.scroll_whitespaces(idx=1))
                )
            )
            and char in INLINE_CONTAINER_OPENERS
            and (not state.string_acc or state.string_acc[-1] != "\\")
        ):
            container_end_idx = _skip_inline_container(self, 0)
            if container_end_idx is not None:
                self.log(
                    "While parsing a string in object value context, we found a balanced inline container that belongs to the string, keeping it",
                )
                state.pending_inline_container = False
                state.inline_container_stack.clear()
                _append_string_content(state, self.json_str[self.index : self.index + container_end_idx])
                self.index += container_end_idx
                char = self.get_char_at()
                continue
        if (
            not self.stream_stable
            and self.context.current == ContextValues.OBJECT_VALUE
            and char == ","
            and not state.pending_inline_container
            and not state.inline_container_stack
        ):
            comma_classification = (
                "string"
                if state.object_value_has_no_future_delimiter
                else classify_object_value_comma(
                    self,
                    cached_skip_to_character,
                    missing_quotes=state.missing_quotes,
                )
            )
            if comma_classification == "member":
                self.log(
                    "While parsing a string missing the right delimiter in object value context, we found a comma that starts the next object member. Stopping here",
                )
                break
            if comma_classification == "string_no_future_delimiter":
                state.object_value_has_no_future_delimiter = True
            state.pending_inline_container = comma_classification == "container"
            self.log(
                "While parsing a string in object value context, we found a comma that belongs to the string, keeping it",
            )
            char = _append_literal_char(self, state, char)
            continue
        state.pending_inline_container, keep_inline_container_char = update_inline_container_stack(
            char,
            state.pending_inline_container,
            state.inline_container_stack,
        )
        if keep_inline_container_char:
            char = _append_literal_char(self, state, char)
            continue
        if (
            not self.stream_stable
            and self.context.current == ContextValues.OBJECT_VALUE
            and char == "}"
            and state.closed_inner_delimiter
            and not state.object_value_unmatched_opening_braces
            and state.string_acc
            and state.string_acc[-1] == outer_rstring_delimiter
            and ContextValues.ARRAY in self.context.context
            and self.get_char_at(array_end := self.scroll_whitespaces(idx=1)) == "]"
            and self.get_char_at(self.scroll_whitespaces(idx=array_end + 1)) is None
        ):
            self.log("While parsing a string, inferred a missing closing quote before the object end")
            break
        if (
            not self.stream_stable
            and self.context.current == ContextValues.OBJECT_VALUE
            and char == "}"
            and (not state.string_acc or state.string_acc[-1] != outer_rstring_delimiter)
        ):
            if state.object_value_unmatched_opening_braces:
                char = _append_literal_char(self, state, char)
                continue
            if _object_value_brace_ends_string(self, state):
                break
        if (
            not self.stream_stable
            and char == "]"
            and ContextValues.ARRAY in self.context.context
            and (not state.string_acc or state.string_acc[-1] != outer_rstring_delimiter)
        ):
            i = _cached_skip_to_character(self, state, outer_rstring_delimiter)
            if not self.get_char_at(i):
                break
        if self.context.current == ContextValues.OBJECT_VALUE and char == "}":
            i = self.scroll_whitespaces(idx=1)
            next_c = self.get_char_at(i)
            if next_c == "`" and self.get_char_at(i + 1) == "`" and self.get_char_at(i + 2) == "`":
                if _brace_before_code_fence_belongs_to_string(self, state, i):
                    self.log(
                        "While parsing a string in object value context, we found a literal fenced snippet after }, keeping it in the string",
                    )
                    char = _append_literal_char(self, state, char)
                    continue
                self.log(
                    "While parsing a string in object value context, we found a } that closes the object before code fences, stopping here",
                )
                break
            if not next_c:
                self.log(
                    "While parsing a string in object value context, we found a } that closes the object, stopping here",
                )
                break
        assert char is not None
        _append_string_content(state, char)
        self.index += 1
        if (
            char != "\\"
            and not (state.missing_quotes and self.context.current == ContextValues.OBJECT_KEY)
            and isinstance(self.json_str, str)
            and (plain_run := PLAIN_STRING_RUN.match(self.json_str, self.index))
        ):
            state.string_acc.extend(plain_run.group())
            self.index = plain_run.end()
        char = self.get_char_at()
        if char is None:
            if self.stream_stable and state.string_acc and state.string_acc[-1] == "\\":
                state.string_acc.pop()
            break
        if state.string_acc and state.string_acc[-1] == "\\":
            handled_escape, char = _normalize_escape_sequence(self, state, char)
            if handled_escape:
                continue
        if char == ":" and not state.missing_quotes and self.context.current == ContextValues.OBJECT_KEY:
            i = self.skip_to_character(character=state.lstring_delimiter, idx=1)
            next_c = self.get_char_at(i)
            if next_c:
                i += 1
                i = self.skip_to_character(character=outer_rstring_delimiter, idx=i)
                next_c = self.get_char_at(i)
                if next_c:
                    i += 1
                    i = self.scroll_whitespaces(idx=i)
                    ch = self.get_char_at(i)
                    if ch in {",", "}"}:
                        self.log(
                            f"While parsing a string missing the right delimiter in object key context, we found a {ch} stopping here",
                        )
                        break
            else:
                self.log(
                    "While parsing a string missing the right delimiter in object key context, we found a :, stopping here",
                )
                break
        if _in_low_smart_quote_span(state) and char == '"':
            _pop_low_smart_quote_span(state)
            char = _append_literal_char(self, state, char)
            continue
        if (
            char == outer_rstring_delimiter
            and self.context.current == ContextValues.OBJECT_VALUE
            and _quote_belongs_to_regex_character_class(self, state)
        ):
            self.log(
                "While parsing a string, we found a bare quote inside a regex character class, keeping it",
            )
            assert char is not None
            char = _append_literal_char(self, state, char)
            continue
        if char == outer_rstring_delimiter and state.string_acc and state.string_acc[-1] != "\\":
            assert char is not None
            handled_delimiter, char, should_break = _handle_right_delimiter_candidate(self, state, char)
            if should_break:
                break
            if handled_delimiter:
                continue
    return char


def _finalize_string_result(
    self: "JSONParser",
    state: StringParseState,
    char: str | None,
) -> str:
    outer_rstring_delimiter = _outer_rstring_delimiter(state)
    if char and state.missing_quotes and self.context.current == ContextValues.OBJECT_KEY and char.isspace():
        self.log(
            "While parsing a string, handling an extreme corner case in which the LLM added a comment instead of valid string, invalidate the string and return an empty value",
        )
        self.skip_whitespaces()
        if self.get_char_at() not in {":", ","}:
            return ""

    string_acc = "".join(state.string_acc)
    if char != outer_rstring_delimiter:
        if not self.stream_stable:
            self.log(
                "While parsing a string, we missed the closing quote, ignoring",
            )
            string_acc = string_acc.rstrip()
    else:
        self.index += 1

    if not self.stream_stable and (state.missing_quotes or (string_acc and string_acc[-1] == "\n")):
        string_acc = string_acc.rstrip()

    return string_acc


def parse_string(self: "JSONParser") -> JSONReturnType:
    state, direct_result = _prepare_string_entry(self)
    if direct_result is not NO_DIRECT_RESULT:
        return cast("JSONReturnType", direct_result)
    assert state is not None

    char = _scan_string_body(self, state)
    return _finalize_string_result(self, state, char)


def _array_quotes_pair_up(self: "JSONParser", delimiter: str, quote_idx: int) -> bool:
    """Return whether the quotes from ``quote_idx`` up to the next ``]`` come in pairs.

    Returns:
        Whether the remaining quotes occur in pairs.
    """
    quote_index = self.index + quote_idx
    scan = self.array_quote_scan
    # Every quote after quote_index up to the same ] was already found by an earlier scan, so reuse it.
    # Without this, each quote in a long array of strings rescans to the end of the array.
    if not (
        scan is not None and scan[0] is self.json_str and scan[1] == delimiter and scan[2] <= quote_index < scan[3]
    ):
        positions = []
        i = quote_idx
        while True:
            i = self.skip_to_character(character=[delimiter, "]"], idx=i + 1)
            if self.get_char_at(i) != delimiter:
                break
            positions.append(self.index + i)
        scan = (self.json_str, delimiter, quote_index, self.index + i, positions)
        self.array_quote_scan = scan
    following_quotes = len(scan[4]) - bisect_right(scan[4], quote_index)
    return following_quotes % 2 == 1


def _only_whitespace_until(self: "JSONParser", end: int) -> bool:
    for j in range(1, end):
        c = self.get_char_at(j)
        if c is not None and not c.isspace():
            return False
    return True
