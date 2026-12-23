from __future__ import annotations

import io
import tomllib

import pytest

from envguard.dotenv import Entry, parse
from envguard.infer import infer_type, render_schema
from envguard.scanner import mask, scan_entries, shannon_entropy
from envguard.schema import parse_schema, validate
from envguard.style import Style, should_color


class TestInfer:
    @pytest.mark.parametrize(
        ("key", "value", "expected"),
        [
            ("PORT", "8000", "port"),
            ("DB_PORT", "5432", "port"),
            ("SUPPORT", "5432", "int"),
            ("WORKERS", "4", "int"),
            ("PORT", "99999", "int"),
            ("DEBUG", "false", "bool"),
            ("FLAG", "1", "int"),
            ("ADMIN", "ops@example.com", "email"),
            ("API", "https://api.example.com", "url"),
            ("HOST", "localhost:8000", "str"),
            ("NAME", "my-app", "str"),
            ("SECRET", "", "str"),
            ("PORT", "", "port"),
            ("TOKEN", "<your-token>", "str"),
        ],
    )
    def test_infer_type(self, key: str, value: str, expected: str) -> None:
        assert infer_type(key, value) == expected

    def test_render_schema_roundtrips(self) -> None:
        entries = parse(
            'PORT=8000\nDEBUG=false\nSECRET_KEY=changeme\nAPP_NAME="my \\"app\\""\n'
            "PORT=9000\nNEEDED=\n"
        )
        rendered = render_schema(entries)
        schema = parse_schema(tomllib.loads(rendered))
        assert list(schema.vars) == ["PORT", "DEBUG", "SECRET_KEY", "APP_NAME", "NEEDED"]
        assert schema.vars["PORT"].default == "8000"
        assert schema.vars["SECRET_KEY"].required
        assert schema.vars["APP_NAME"].default == 'my "app"'
        # The generated schema accepts the example it was generated from (minus placeholders).
        assert validate(schema, {"SECRET_KEY": "real", "NEEDED": "x"}) == []

    def test_render_quotes_dotted_keys(self) -> None:
        rendered = render_schema([Entry("a.b", "1", 1)])
        assert tomllib.loads(rendered)["vars"]["a.b"]["type"] == "int"


AWS = "AKIA" + "IOSFODNN7EXAMPLE"
GH = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"


class TestScanner:
    def test_entropy(self) -> None:
        assert shannon_entropy("") == 0.0
        assert shannon_entropy("aaaa") == 0.0
        assert shannon_entropy("abcd") == pytest.approx(2.0)

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("abc", "***"),
            ("abcdefgh", "********"),
            ("abcdefghij", "ab******ij"),
            (AWS, "AKIA************MPLE"),
        ],
    )
    def test_mask(self, value: str, expected: str) -> None:
        assert mask(value) == expected

    @pytest.mark.parametrize(
        ("value", "reason"),
        [
            (AWS, "AWS access key ID"),
            (GH, "GitHub token"),
            ("sk-" + "proj-abcdefghijklmnopqrstuv12345", "OpenAI-style API key"),
            ("sk-ant-" + "api03-abcdefghijklmnopqrstuvwxyz", "Anthropic API key"),
            ("sk_live_" + "4eC39HqLyjWDarjtT1zdp7dc", "Stripe secret key"),
            ("xoxb-" + "123456789012-abcdefghij", "Slack token"),
            (
                "-----BEGIN RSA PRIVATE KEY-----\nMIIE\n-----END RSA PRIVATE KEY-----",
                "Private key block",
            ),
        ],
    )
    def test_known_prefixes(self, value: str, reason: str) -> None:
        (finding,) = scan_entries([Entry("K", value, 3)])
        assert finding.reason == reason
        assert finding.confidence == "high"
        assert finding.line == 3
        assert value not in finding.masked

    def test_url_credentials_masked_in_place(self) -> None:
        (finding,) = scan_entries([Entry("DB", "postgres://app:s3cr3tpw@db:5432/app", 1)])
        assert finding.reason == "Credentials in URL"
        assert finding.masked == "postgres://app:********@db:5432/app"

    def test_high_entropy_value(self) -> None:
        (finding,) = scan_entries([Entry("SESSION_KEY", "Zx9#qL2!vR8@mN4$wT6%yB1^", 1)])
        assert finding.confidence == "medium"
        assert finding.reason.startswith("high-entropy value")

    def test_secret_name_lowers_threshold(self) -> None:
        value = "q8Fz2LmK9xTb4Rw1"  # 16 chars: too short for an arbitrary key
        assert scan_entries([Entry("SOME_ID", value, 1)]) == []
        assert len(scan_entries([Entry("API_TOKEN", value, 1)])) == 1

    @pytest.mark.parametrize(
        ("key", "value"),
        [
            ("SECRET_KEY", "changeme"),
            ("TOKEN", "<your-token>"),
            ("PASSWORD", ""),
            ("API_KEY", "${API_KEY}"),
            ("APP_NAME", "my-application-name-is-long"),
            ("DATABASE_URL", "postgres://localhost:5432/app"),
            ("GIT_SHA", "3f786850e387550fdab836ed7e6dc881de23001b"),
            ("MOTD", "Welcome to the staging environment, friends"),
            ("PASSWORD", "hunter2"),
        ],
    )
    def test_no_false_positive(self, key: str, value: str) -> None:
        assert scan_entries([Entry(key, value, 1)]) == []


class _Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


class TestStyle:
    @pytest.mark.parametrize(
        ("mode", "tty", "env", "expected"),
        [
            ("always", False, {"NO_COLOR": "1"}, True),
            ("never", True, {}, False),
            ("auto", True, {}, True),
            ("auto", False, {}, False),
            ("auto", True, {"NO_COLOR": "1"}, False),
            ("auto", True, {"NO_COLOR": ""}, True),
            ("auto", False, {"FORCE_COLOR": "1"}, True),
            ("auto", True, {"TERM": "dumb"}, False),
        ],
    )
    def test_should_color(self, mode: str, tty: bool, env: dict[str, str], expected: bool) -> None:
        stream = _Tty() if tty else io.StringIO()
        assert should_color(mode, stream, env) is expected  # type: ignore[arg-type]

    def test_style(self) -> None:
        assert Style(False)("x", "red") == "x"
        assert Style(True)("x") == "x"
        assert Style(True)("x", "red", "bold") == "\033[31;1mx\033[0m"
