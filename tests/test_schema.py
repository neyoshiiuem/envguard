from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from envguard.schema import (
    Issue,
    SchemaError,
    VarSpec,
    check_value,
    load_schema,
    parse_schema,
    validate,
)


def spec(**kwargs: Any) -> VarSpec:
    return parse_schema({"vars": {"X": kwargs}}).vars["X"]


def codes(issues: list[Issue]) -> dict[str, str]:
    return {i.key: i.code for i in issues}


class TestTypes:
    @pytest.mark.parametrize("value", ["0", "42", "-7", "+3"])
    def test_int_ok(self, value: str) -> None:
        assert check_value(spec(type="int"), value) is None

    @pytest.mark.parametrize("value", ["4.2", "abc", "1e3", " 1"])
    def test_int_bad(self, value: str) -> None:
        assert check_value(spec(type="int"), value) == ("type", "expected an integer")

    def test_int_range(self) -> None:
        s = spec(type="int", min=1, max=10)
        assert check_value(s, "5") is None
        assert check_value(s, "0") == ("range", "must be >= 1")
        assert check_value(s, "11") == ("range", "must be <= 10")

    @pytest.mark.parametrize("value", ["1", "80", "65535"])
    def test_port_ok(self, value: str) -> None:
        assert check_value(spec(type="port"), value) is None

    @pytest.mark.parametrize("value", ["0", "65536", "-1", "http", "80.0"])
    def test_port_bad(self, value: str) -> None:
        result = check_value(spec(type="port"), value)
        assert result is not None
        assert result[0] == "type"

    def test_port_range(self) -> None:
        assert check_value(spec(type="port", min=1024), "80") == ("range", "must be >= 1024")

    @pytest.mark.parametrize("value", ["true", "FALSE", "1", "0", "yes", "No", "on", "off"])
    def test_bool_ok(self, value: str) -> None:
        assert check_value(spec(type="bool"), value) is None

    @pytest.mark.parametrize("value", ["truee", "2", "y", "enabled"])
    def test_bool_bad(self, value: str) -> None:
        assert check_value(spec(type="bool"), value) is not None

    @pytest.mark.parametrize(
        "value",
        ["https://example.com", "postgres://u:p@db:5432/app", "redis://localhost", "file:///tmp/x"],
    )
    def test_url_ok(self, value: str) -> None:
        assert check_value(spec(type="url"), value) is None

    @pytest.mark.parametrize(
        "value", ["example.com", "http://", "http://host:99999", "http://a b.com", "://x"]
    )
    def test_url_bad(self, value: str) -> None:
        assert check_value(spec(type="url"), value) is not None

    def test_url_schemes(self) -> None:
        s = spec(type="url", schemes=["HTTPS"])
        assert check_value(s, "https://x.io") is None
        assert check_value(s, "http://x.io") == ("scheme", "URL scheme must be one of https")

    @pytest.mark.parametrize("value", ["a@b.co", "first.last+tag@sub.example.org"])
    def test_email_ok(self, value: str) -> None:
        assert check_value(spec(type="email"), value) is None

    @pytest.mark.parametrize("value", ["a@b", "@b.co", "a@@b.co", "a b@c.de", "a@b.c."])
    def test_email_bad(self, value: str) -> None:
        assert check_value(spec(type="email"), value) is not None

    def test_enum(self) -> None:
        s = spec(type="enum", choices=["dev", "prod"])
        assert check_value(s, "dev") is None
        assert check_value(s, "PROD") == ("choice", "must be one of: dev, prod")

    def test_enum_case_insensitive(self) -> None:
        assert check_value(spec(type="enum", choices=["dev"], case_sensitive=False), "DEV") is None

    def test_str_constraints(self) -> None:
        s = spec(min_length=3, max_length=5, pattern=r"[a-z]+")
        assert check_value(s, "abcd") is None
        assert check_value(s, "ab") is not None
        assert check_value(s, "abcdef") is not None
        assert check_value(s, "ABC") == ("pattern", "does not match pattern /[a-z]+/")

    def test_pattern_must_match_whole_value(self) -> None:
        assert check_value(spec(pattern=r"\d+"), "123abc") is not None


class TestParseSchema:
    def test_defaults(self) -> None:
        s = spec()
        assert s.type == "str"
        assert s.required is True

    def test_default_makes_optional(self) -> None:
        assert spec(default="x").required is False

    def test_explicit_required_wins(self) -> None:
        assert spec(default="x", required=True).required is True

    @pytest.mark.parametrize(("raw", "expected"), [(True, "true"), (8080, "8080"), ("a", "a")])
    def test_default_coercion(self, raw: object, expected: str) -> None:
        kind = {"true": "bool", "8080": "port", "a": "str"}[expected]
        assert spec(type=kind, default=raw).default == expected

    @pytest.mark.parametrize(
        ("raw", "message"),
        [
            ({"type": "float"}, "type must be one of"),
            ({"type": "enum"}, "enum requires"),
            ({"choices": ["a"]}, "only valid for type"),
            ({"pattern": "("}, "not a valid regex"),
            ({"bogus": 1}, "unknown field"),
            ({"required": "yes"}, "wrong type"),
            ({"min": True}, "wrong type"),
            ({"schemes": [1]}, "list of strings"),
            ({"type": "port", "default": "http"}, "default 'http' is invalid"),
            ({"default": [1]}, "default must be"),
        ],
    )
    def test_invalid(self, raw: dict[str, Any], message: str) -> None:
        with pytest.raises(SchemaError, match=message):
            parse_schema({"vars": {"X": raw}})

    @pytest.mark.parametrize(
        ("data", "message"),
        [
            ({"nope": {}}, "unknown top-level"),
            ({"vars": []}, r"\[vars\] must be a table"),
            ({"vars": {"X": "str"}}, "vars.X must be a table"),
            ({"settings": []}, r"\[settings\] must be a table"),
            ({"settings": {"allow_unknown": "no"}}, "allow_unknown must be a boolean"),
        ],
    )
    def test_invalid_structure(self, data: dict[str, Any], message: str) -> None:
        with pytest.raises(SchemaError, match=message):
            parse_schema(data)

    def test_load_schema(self, tmp_path: Path) -> None:
        path = tmp_path / "env.schema.toml"
        path.write_text('[vars.PORT]\ntype = "port"\ndefault = 8000\n', encoding="utf-8")
        schema = load_schema(path)
        assert schema.vars["PORT"].default == "8000"
        assert schema.allow_unknown is True

    def test_load_schema_bad_toml(self, tmp_path: Path) -> None:
        path = tmp_path / "env.schema.toml"
        path.write_text("[vars\n", encoding="utf-8")
        with pytest.raises(SchemaError, match="invalid TOML"):
            load_schema(path)


class TestValidate:
    SCHEMA = parse_schema(
        {
            "vars": {
                "DATABASE_URL": {"type": "url"},
                "PORT": {"type": "port", "default": 8000},
                "DEBUG": {"type": "bool", "required": False},
                "LOG_LEVEL": {"type": "enum", "choices": ["debug", "info"]},
                "SUFFIX": {"allow_empty": True},
            }
        }
    )

    def test_valid(self) -> None:
        env = {"DATABASE_URL": "postgres://db/app", "LOG_LEVEL": "info", "SUFFIX": ""}
        assert validate(self.SCHEMA, env) == []

    def test_missing_and_invalid(self) -> None:
        env = {"PORT": "http", "DEBUG": "maybe", "LOG_LEVEL": "info", "SUFFIX": "x"}
        assert codes(validate(self.SCHEMA, env)) == {
            "DATABASE_URL": "missing",
            "PORT": "type",
            "DEBUG": "type",
        }

    def test_empty_required_value(self) -> None:
        env = {"DATABASE_URL": "", "LOG_LEVEL": "info", "SUFFIX": ""}
        assert codes(validate(self.SCHEMA, env)) == {"DATABASE_URL": "empty"}

    def test_empty_optional_value_is_ignored(self) -> None:
        env = {"DATABASE_URL": "x://y", "LOG_LEVEL": "info", "SUFFIX": "", "DEBUG": ""}
        assert validate(self.SCHEMA, env) == []

    def test_messages_never_contain_values(self) -> None:
        secret = "hunter2-very-secret"
        schema = parse_schema({"vars": {"N": {"type": "int"}}})
        issues = validate(schema, {"N": secret})
        assert issues
        assert all(secret not in i.message for i in issues)

    def test_unknown_keys(self) -> None:
        schema = parse_schema({"settings": {"allow_unknown": False}, "vars": {"A": {}}})
        assert codes(validate(schema, {"A": "1", "B": "2"})) == {"B": "unknown"}
