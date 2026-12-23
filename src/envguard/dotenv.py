"""A strict, dependency-free parser for ``.env`` files.

Supported syntax::

    # full-line comment
    KEY=value                  # unquoted; trailing ` # comment` is stripped
    export KEY=value           # optional `export ` prefix
    KEY = value                # whitespace around `=` is allowed
    KEY='literal $value \\n'   # single quotes: no escapes, may span lines
    KEY="line\\nbreak \\"q\\""  # double quotes: \\n \\t \\r \\" \\\\ \\$ escapes, may span lines
    KEY=                       # empty value

Variable interpolation (``${OTHER}``) is intentionally *not* performed: values
are returned exactly as written so they can be validated, not executed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

__all__ = ["Entry", "ParseError", "parse", "parse_file", "to_dict"]

_KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*")
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "$": "$"}
_INLINE_WS = " \t"


@dataclass(frozen=True, slots=True)
class Entry:
    """A single ``KEY=value`` assignment and the line it starts on (1-based)."""

    key: str
    value: str
    line: int


class ParseError(ValueError):
    """Raised for malformed input. ``line`` is 1-based."""

    def __init__(self, message: str, line: int) -> None:
        super().__init__(f"line {line}: {message}")
        self.message = message
        self.line = line


def parse(text: str) -> list[Entry]:
    """Parse dotenv ``text`` into entries, preserving order and duplicates."""
    if text.startswith("\ufeff"):
        text = text[1:]
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return _Parser(text).run()


def parse_file(path: str | Path) -> list[Entry]:
    """Read and parse a dotenv file as UTF-8."""
    return parse(Path(path).read_text(encoding="utf-8"))


def to_dict(entries: list[Entry]) -> dict[str, str]:
    """Collapse entries into a mapping; later duplicates win, like shells do."""
    return {entry.key: entry.value for entry in entries}


class _Parser:
    def __init__(self, text: str) -> None:
        self.text = text
        self.pos = 0

    def run(self) -> list[Entry]:
        entries: list[Entry] = []
        text = self.text
        while True:
            self._skip_inline_ws()
            if self.pos >= len(text):
                return entries
            char = text[self.pos]
            if char == "\n":
                self.pos += 1
                continue
            if char == "#":
                self._skip_to_eol()
                continue
            entries.append(self._assignment())
            self._expect_eol()

    def _assignment(self) -> Entry:
        line = self._line()
        text = self.text
        if text.startswith("export", self.pos) and text[self.pos + 6 : self.pos + 7] in (" ", "\t"):
            self.pos += 6
            self._skip_inline_ws()
        match = _KEY_RE.match(text, self.pos)
        if match is None:
            raise ParseError("expected a variable name", line)
        key = match.group()
        self.pos = match.end()
        self._skip_inline_ws()
        if self.pos >= len(text) or text[self.pos] != "=":
            raise ParseError(f"expected '=' after {key!r}", line)
        self.pos += 1
        self._skip_inline_ws()
        return Entry(key, self._value(line), line)

    def _value(self, line: int) -> str:
        if self.pos >= len(self.text):
            return ""
        char = self.text[self.pos]
        if char == '"':
            return self._double_quoted(line)
        if char == "'":
            return self._single_quoted(line)
        return self._unquoted()

    def _double_quoted(self, line: int) -> str:
        text = self.text
        self.pos += 1
        out: list[str] = []
        while self.pos < len(text):
            char = text[self.pos]
            if char == '"':
                self.pos += 1
                return "".join(out)
            if char == "\\" and self.pos + 1 < len(text):
                nxt = text[self.pos + 1]
                out.append(_ESCAPES.get(nxt, "\\" + nxt))
                self.pos += 2
                continue
            out.append(char)
            self.pos += 1
        raise ParseError("unterminated double-quoted value", line)

    def _single_quoted(self, line: int) -> str:
        end = self.text.find("'", self.pos + 1)
        if end == -1:
            raise ParseError("unterminated single-quoted value", line)
        value = self.text[self.pos + 1 : end]
        self.pos = end + 1
        return value

    def _unquoted(self) -> str:
        text = self.text
        end = text.find("\n", self.pos)
        if end == -1:
            end = len(text)
        # Include the preceding character (the '=' or skipped whitespace) so a
        # '#' starts a comment only when preceded by whitespace. That way
        # `COLOR=#fff` and `URL=http://x/#frag` survive but `A= # note` is empty.
        before = text[self.pos - 1]
        raw = text[self.pos : end]
        for i, char in enumerate(raw):
            prev = raw[i - 1] if i else before
            if char == "#" and prev in _INLINE_WS:
                raw = raw[:i]
                break
        self.pos = end
        return raw.rstrip(_INLINE_WS)

    def _expect_eol(self) -> None:
        self._skip_inline_ws()
        if self.pos >= len(self.text):
            return
        char = self.text[self.pos]
        if char == "#":
            self._skip_to_eol()
        elif char != "\n":
            raise ParseError("unexpected characters after value", self._line())

    def _skip_inline_ws(self) -> None:
        text = self.text
        while self.pos < len(text) and text[self.pos] in _INLINE_WS:
            self.pos += 1

    def _skip_to_eol(self) -> None:
        end = self.text.find("\n", self.pos)
        self.pos = len(self.text) if end == -1 else end

    def _line(self) -> int:
        return self.text.count("\n", 0, self.pos) + 1
