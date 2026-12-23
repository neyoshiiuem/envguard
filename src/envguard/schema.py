"""Schema loading (``env.schema.toml``) and validation of environment values."""

from __future__ import annotations

import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

__all__ = [
    "TYPES",
    "Issue",
    "Schema",
    "SchemaError",
    "VarSpec",
    "check_value",
    "load_schema",
    "parse_schema",
    "validate",
]

VarType = Literal["str", "int", "bool", "url", "email", "enum", "port"]
TYPES: tuple[VarType, ...] = ("str", "int", "bool", "url", "email", "enum", "port")

TRUE_VALUES = frozenset({"true", "1", "yes", "on"})
FALSE_VALUES = frozenset({"false", "0", "no", "off"})
_INT_RE = re.compile(r"[+-]?\d+")
_EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s.]+")

_KNOWN_FIELDS = {
    "type",
    "required",
    "default",
    "description",
    "pattern",
    "choices",
    "case_sensitive",
    "min",
    "max",
    "min_length",
    "max_length",
    "schemes",
    "allow_empty",
}


class SchemaError(ValueError):
    """The schema file itself is invalid."""


@dataclass(frozen=True, slots=True)
class VarSpec:
    name: str
    type: VarType = "str"
    required: bool = True
    default: str | None = None
    description: str = ""
    pattern: re.Pattern[str] | None = None
    choices: tuple[str, ...] = ()
    case_sensitive: bool = True
    min: int | None = None
    max: int | None = None
    min_length: int | None = None
    max_length: int | None = None
    schemes: tuple[str, ...] = ()
    allow_empty: bool = False


@dataclass(frozen=True, slots=True)
class Schema:
    vars: dict[str, VarSpec]
    allow_unknown: bool = True


@dataclass(frozen=True, slots=True)
class Issue:
    """A single validation finding for one variable."""

    key: str
    code: str
    message: str


def load_schema(path: str | Path) -> Schema:
    try:
        with open(path, "rb") as fh:
            data = tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise SchemaError(f"{path}: invalid TOML: {exc}") from exc
    return parse_schema(data)


def parse_schema(data: Mapping[str, Any]) -> Schema:
    unknown_top = set(data) - {"vars", "settings"}
    if unknown_top:
        raise SchemaError(f"unknown top-level table(s): {', '.join(sorted(unknown_top))}")
    settings = data.get("settings", {})
    if not isinstance(settings, dict):
        raise SchemaError("[settings] must be a table")
    allow_unknown = settings.get("allow_unknown", True)
    if not isinstance(allow_unknown, bool):
        raise SchemaError("settings.allow_unknown must be a boolean")
    raw_vars = data.get("vars", {})
    if not isinstance(raw_vars, dict):
        raise SchemaError("[vars] must be a table")
    specs = {name: _parse_var(name, raw) for name, raw in raw_vars.items()}
    return Schema(vars=specs, allow_unknown=allow_unknown)


def _parse_var(name: str, raw: Any) -> VarSpec:
    where = f"vars.{name}"
    if not isinstance(raw, dict):
        raise SchemaError(f"{where} must be a table")
    unknown = set(raw) - _KNOWN_FIELDS
    if unknown:
        raise SchemaError(f"{where}: unknown field(s): {', '.join(sorted(unknown))}")

    type_ = raw.get("type", "str")
    if type_ not in TYPES:
        raise SchemaError(f"{where}: type must be one of {', '.join(TYPES)}, got {type_!r}")

    def get(key: str, kind: type | tuple[type, ...], default: Any = None) -> Any:
        value = raw.get(key, default)
        # bool is a subclass of int; don't accept `min = true`.
        if value is not None and (
            not isinstance(value, kind) or (isinstance(value, bool) and kind is int)
        ):
            raise SchemaError(f"{where}.{key} has the wrong type")
        return value

    def str_list(key: str) -> tuple[str, ...]:
        value = get(key, list, [])
        if not all(isinstance(item, str) for item in value):
            raise SchemaError(f"{where}.{key} must be a list of strings")
        return tuple(value)

    pattern_src = get("pattern", str)
    try:
        pattern = re.compile(pattern_src) if pattern_src is not None else None
    except re.error as exc:
        raise SchemaError(f"{where}.pattern is not a valid regex: {exc}") from exc

    choices = str_list("choices")
    if type_ == "enum" and not choices:
        raise SchemaError(f"{where}: enum requires a non-empty 'choices' list")
    if choices and type_ != "enum":
        raise SchemaError(f"{where}: 'choices' is only valid for type = \"enum\"")

    default = raw.get("default")
    if default is not None:
        if isinstance(default, bool):
            default = "true" if default else "false"
        elif isinstance(default, int | float | str):
            default = str(default)
        else:
            raise SchemaError(f"{where}.default must be a string, number or boolean")

    has_default = default is not None
    spec = VarSpec(
        name=name,
        type=type_,
        required=get("required", bool, not has_default),
        default=default,
        description=get("description", str, ""),
        pattern=pattern,
        choices=choices,
        case_sensitive=get("case_sensitive", bool, True),
        min=get("min", int),
        max=get("max", int),
        min_length=get("min_length", int),
        max_length=get("max_length", int),
        schemes=tuple(s.lower() for s in str_list("schemes")),
        allow_empty=get("allow_empty", bool, False),
    )
    if spec.default is not None:
        problem = check_value(spec, spec.default)
        if problem is not None:
            raise SchemaError(f"{where}: default {spec.default!r} is invalid: {problem[1]}")
    return spec


def check_value(spec: VarSpec, value: str) -> tuple[str, str] | None:
    """Return ``(code, message)`` if ``value`` violates ``spec``, else ``None``."""
    checker = _CHECKERS[spec.type]
    problem = checker(spec, value)
    if problem is not None:
        return problem
    if spec.min_length is not None and len(value) < spec.min_length:
        return "too_short", f"must be at least {spec.min_length} characters, got {len(value)}"
    if spec.max_length is not None and len(value) > spec.max_length:
        return "too_long", f"must be at most {spec.max_length} characters, got {len(value)}"
    if spec.pattern is not None and spec.pattern.fullmatch(value) is None:
        return "pattern", f"does not match pattern /{spec.pattern.pattern}/"
    return None


def _check_str(spec: VarSpec, value: str) -> tuple[str, str] | None:
    return None


def _check_int(spec: VarSpec, value: str) -> tuple[str, str] | None:
    if _INT_RE.fullmatch(value) is None:
        return "type", "expected an integer"
    return _check_range(spec, int(value))


def _check_port(spec: VarSpec, value: str) -> tuple[str, str] | None:
    if not value.isdigit() or not 1 <= int(value) <= 65535:
        return "type", "expected a port number between 1 and 65535"
    return _check_range(spec, int(value))


def _check_range(spec: VarSpec, number: int) -> tuple[str, str] | None:
    if spec.min is not None and number < spec.min:
        return "range", f"must be >= {spec.min}"
    if spec.max is not None and number > spec.max:
        return "range", f"must be <= {spec.max}"
    return None


def _check_bool(spec: VarSpec, value: str) -> tuple[str, str] | None:
    if value.lower() not in TRUE_VALUES | FALSE_VALUES:
        return "type", "expected a boolean (true/false, 1/0, yes/no, on/off)"
    return None


def _check_url(spec: VarSpec, value: str) -> tuple[str, str] | None:
    try:
        parts = urlsplit(value)
        _ = parts.port  # raises ValueError for an out-of-range or non-numeric port
    except ValueError:
        return "type", "expected a URL"
    if not parts.scheme or not (parts.netloc or parts.path) or " " in value:
        return "type", "expected a URL like scheme://host/path"
    if spec.schemes and parts.scheme.lower() not in spec.schemes:
        return "scheme", f"URL scheme must be one of {', '.join(spec.schemes)}"
    return None


def _check_email(spec: VarSpec, value: str) -> tuple[str, str] | None:
    if _EMAIL_RE.fullmatch(value) is None:
        return "type", "expected an email address"
    return None


def _check_enum(spec: VarSpec, value: str) -> tuple[str, str] | None:
    if spec.case_sensitive:
        ok = value in spec.choices
    else:
        ok = value.lower() in {c.lower() for c in spec.choices}
    if not ok:
        return "choice", f"must be one of: {', '.join(spec.choices)}"
    return None


_CHECKERS = {
    "str": _check_str,
    "int": _check_int,
    "port": _check_port,
    "bool": _check_bool,
    "url": _check_url,
    "email": _check_email,
    "enum": _check_enum,
}


def validate(schema: Schema, env: Mapping[str, str]) -> list[Issue]:
    """Validate ``env`` against ``schema`` and return all issues found.

    Values are never included in messages so output is safe to paste into CI logs.
    """
    issues: list[Issue] = []
    for name, spec in schema.vars.items():
        value = env.get(name)
        if value is None:
            if spec.required:
                issues.append(Issue(name, "missing", "required variable is not set"))
            continue
        if value == "":
            # An empty value counts as "unset" unless the schema explicitly allows it.
            if spec.required and not spec.allow_empty:
                issues.append(Issue(name, "empty", "required variable is empty"))
            continue
        problem = check_value(spec, value)
        if problem is not None:
            code, message = problem
            issues.append(Issue(name, code, message))
    if not schema.allow_unknown:
        for name in env:
            if name not in schema.vars:
                issues.append(Issue(name, "unknown", "variable is not declared in the schema"))
    return issues
