"""Minimal ANSI styling that honours NO_COLOR, FORCE_COLOR and non-TTY output."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Literal, TextIO

ColorMode = Literal["auto", "always", "never"]

_CODES = {"red": "31", "green": "32", "yellow": "33", "cyan": "36", "bold": "1", "dim": "2"}


def should_color(mode: ColorMode, stream: TextIO, env: Mapping[str, str] | None = None) -> bool:
    if mode != "auto":
        return mode == "always"
    env = os.environ if env is None else env
    # https://no-color.org: any non-empty value disables colour.
    if env.get("NO_COLOR"):
        return False
    if env.get("FORCE_COLOR"):
        return True
    if env.get("TERM") == "dumb":
        return False
    isatty = getattr(stream, "isatty", None)
    return bool(isatty and isatty())


class Style:
    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled

    def __call__(self, text: str, *styles: str) -> str:
        if not self.enabled or not styles:
            return text
        codes = ";".join(_CODES[s] for s in styles)
        return f"\033[{codes}m{text}\033[0m"
