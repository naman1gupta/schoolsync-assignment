"""The strict COPY text reader the golden tests rely on."""

from __future__ import annotations

import pytest

from tests.golden.seed import UnhandledEscape, row_values, unescape


@pytest.mark.parametrize(
    ("field", "text"),
    [
        ("plain", "plain"),
        ("\\N", None),
        ("a\\tb", "a\tb"),
        ("a\\nb\\rc", "a\nb\rc"),
        ("\\b\\f\\v", "\b\f\v"),
        ("back\\\\slash", "back\\slash"),
        ('{"k": "a\\\\"b"}', '{"k": "a\\"b"}'),  # a JSON escape, its backslash doubled by COPY
        ("\\303\\251l\\303\\250ve", "élève"),  # octal escapes are bytes of the UTF-8 text
        ("\\xc3\\xa9", "é"),
        ("\\1012", "A2"),  # at most three octal digits
        ("\\x41\\x4", "A\x04"),  # one or two hex digits
        ("é\\t", "é\t"),
    ],
)
def test_unescape(field: str, text: str | None) -> None:
    assert unescape(field) == text


@pytest.mark.parametrize("field", ["a\\q", "\\N\\N", "ends with \\", "\\xg", "\\."])
def test_an_escape_this_reader_does_not_handle_fails_loudly(field: str) -> None:
    with pytest.raises(UnhandledEscape):
        unescape(field)


def test_bytes_that_are_not_utf8_fail_loudly() -> None:
    with pytest.raises(UnicodeDecodeError):
        unescape("\\350ve")


def test_row_data_reads_strings_and_nulls_only() -> None:
    assert row_values('{"Roll_No": "000417", "House": null}') == {"Roll_No": "000417", "House": None}
    with pytest.raises(ValueError, match="only handles strings"):
        row_values('{"Marks": 56}')
    with pytest.raises(ValueError, match="not a JSON object"):
        row_values("[1]")
