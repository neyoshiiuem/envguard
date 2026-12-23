from __future__ import annotations

from pathlib import Path

import pytest

from envguard.dotenv import Entry, ParseError, parse, parse_file, to_dict


def values(text: str) -> dict[str, str]:
    return to_dict(parse(text))


class TestBasics:
    def test_simple_assignment(self) -> None:
        assert parse("KEY=value") == [Entry("KEY", "value", 1)]

    def test_empty_input(self) -> None:
        assert parse("") == []
        assert parse("\n\n   \n") == []

    def test_empty_value(self) -> None:
        assert values("A=\nB=") == {"A": "", "B": ""}

    def test_whitespace_around_equals_and_value(self) -> None:
        assert values("  KEY  =   spaced value   ") == {"KEY": "spaced value"}

    def test_tab_whitespace(self) -> None:
        assert values("\tKEY\t=\tvalue\t") == {"KEY": "value"}

    def test_line_numbers(self) -> None:
        entries = parse("# c\n\nA=1\nB='x\ny'\nC=3\n")
        assert [(e.key, e.line) for e in entries] == [("A", 3), ("B", 4), ("C", 6)]

    def test_duplicates_preserved_and_last_wins(self) -> None:
        entries = parse("A=1\nA=2")
        assert len(entries) == 2
        assert to_dict(entries) == {"A": "2"}

    def test_key_charset(self) -> None:
        assert values("_PRIVATE=1\nlower_case=2\nA1.B2=3") == {
            "_PRIVATE": "1",
            "lower_case": "2",
            "A1.B2": "3",
        }

    def test_value_containing_equals(self) -> None:
        assert values("DSN=a=b=c") == {"DSN": "a=b=c"}

    def test_crlf_and_cr_line_endings(self) -> None:
        assert values("A=1\r\nB=2\rC=3") == {"A": "1", "B": "2", "C": "3"}

    def test_utf8_bom_is_ignored(self) -> None:
        assert values("\ufeffA=1") == {"A": "1"}

    def test_unicode_value(self) -> None:
        assert values("GREETING=xin chào 👋") == {"GREETING": "xin chào 👋"}


class TestExport:
    def test_export_prefix(self) -> None:
        assert values("export KEY=value") == {"KEY": "value"}

    def test_export_with_extra_whitespace(self) -> None:
        assert values("export\t  KEY=value") == {"KEY": "value"}

    def test_key_named_export(self) -> None:
        assert values("export=1") == {"export": "1"}

    def test_key_starting_with_export(self) -> None:
        assert values("EXPORTED=1\nexporter=2") == {"EXPORTED": "1", "exporter": "2"}


class TestComments:
    def test_full_line_comment(self) -> None:
        assert values("# comment\n  # indented comment\nA=1") == {"A": "1"}

    def test_inline_comment_after_unquoted(self) -> None:
        assert values("A=value # comment") == {"A": "value"}

    def test_hash_without_preceding_space_is_part_of_value(self) -> None:
        assert values("COLOR=#fff\nURL=http://x/#frag") == {
            "COLOR": "#fff",
            "URL": "http://x/#frag",
        }

    def test_value_that_is_only_a_comment(self) -> None:
        assert values("A= # nothing here") == {"A": ""}

    def test_inline_comment_after_quoted(self) -> None:
        assert values('A="v # not comment"  # comment') == {"A": "v # not comment"}
        assert values("A='v'# tight comment") == {"A": "v"}


class TestSingleQuotes:
    def test_literal(self) -> None:
        assert values(r"A='raw \n $HOME \"'") == {"A": r"raw \n $HOME \""}

    def test_multiline(self) -> None:
        assert values("A='line1\nline2'\nB=2") == {"A": "line1\nline2", "B": "2"}

    def test_empty(self) -> None:
        assert values("A=''") == {"A": ""}

    def test_preserves_surrounding_spaces(self) -> None:
        assert values("A='  padded  '") == {"A": "  padded  "}

    def test_unterminated(self) -> None:
        with pytest.raises(ParseError, match="unterminated single-quoted") as info:
            parse("OK=1\nA='never closed\nB=2")
        assert info.value.line == 2


class TestDoubleQuotes:
    def test_escapes(self) -> None:
        assert values(r'A="a\nb\tc\rd\"e\\f\$g"') == {"A": 'a\nb\tc\rd"e\\f$g'}

    def test_unknown_escape_kept_verbatim(self) -> None:
        assert values(r'A="C:\path\x"') == {"A": r"C:\path\x"}

    def test_multiline(self) -> None:
        text = 'KEY="-----BEGIN-----\nabc\n-----END-----"\nNEXT=1'
        assert values(text) == {"KEY": "-----BEGIN-----\nabc\n-----END-----", "NEXT": "1"}

    def test_hash_inside_quotes(self) -> None:
        assert values('A="#not a comment"') == {"A": "#not a comment"}

    def test_single_quote_inside_double(self) -> None:
        assert values('A="it\'s"') == {"A": "it's"}

    def test_no_interpolation(self) -> None:
        assert values('A="${HOME}/x"') == {"A": "${HOME}/x"}

    def test_unterminated(self) -> None:
        with pytest.raises(ParseError, match="unterminated double-quoted"):
            parse('A="open')

    def test_trailing_backslash_unterminated(self) -> None:
        with pytest.raises(ParseError, match="unterminated"):
            parse('A="abc\\')


class TestErrors:
    @pytest.mark.parametrize(
        ("text", "message", "line"),
        [
            ("just text", "expected '='", 1),
            ("A=1\n=value", "expected a variable name", 2),
            ("1KEY=x", "expected a variable name", 1),
            ("KEY value", "expected '='", 1),
            ('A="x" trailing', "unexpected characters", 1),
            ("A='x'y", "unexpected characters", 1),
            ("export", "expected '='", 1),
        ],
    )
    def test_malformed(self, text: str, message: str, line: int) -> None:
        with pytest.raises(ParseError, match=message) as info:
            parse(text)
        assert info.value.line == line
        assert str(info.value).startswith(f"line {line}:")


def test_parse_file(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text("export A='1'\nB=\"two\"\n", encoding="utf-8")
    assert to_dict(parse_file(path)) == {"A": "1", "B": "two"}


def test_realistic_file() -> None:
    text = """
# Application
export APP_ENV=production
DEBUG=false   # never true in prod
DATABASE_URL="postgres://app:s3cret@db:5432/app"
PRIVATE_KEY="-----BEGIN KEY-----
MIIB
-----END KEY-----"
GREETING='Hello, $USER'
EMPTY=
"""
    assert values(text) == {
        "APP_ENV": "production",
        "DEBUG": "false",
        "DATABASE_URL": "postgres://app:s3cret@db:5432/app",
        "PRIVATE_KEY": "-----BEGIN KEY-----\nMIIB\n-----END KEY-----",
        "GREETING": "Hello, $USER",
        "EMPTY": "",
    }
