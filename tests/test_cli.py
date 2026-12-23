from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from envguard import __version__
from envguard.cli import EXIT_ERROR, EXIT_OK, EXIT_PROBLEMS, main

SCHEMA = """
[settings]
allow_unknown = false

[vars.DATABASE_URL]
type = "url"
schemes = ["postgres", "postgresql"]

[vars.PORT]
type = "port"
default = 8000

[vars.DEBUG]
type = "bool"
default = false

[vars.LOG_LEVEL]
type = "enum"
choices = ["debug", "info", "warning", "error"]

[vars.ADMIN_EMAIL]
type = "email"
required = false
"""


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    (tmp_path / "env.schema.toml").write_text(SCHEMA, encoding="utf-8")
    return tmp_path


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    code = main(list(argv), stdout=out)
    return code, out.getvalue()


def run_json(*argv: str) -> tuple[int, Any]:
    code, output = run(*argv, "--format", "json")
    return code, json.loads(output)


class TestCheck:
    def test_valid(self, project: Path) -> None:
        (project / ".env").write_text("DATABASE_URL=postgres://db/app\nLOG_LEVEL=info\n")
        code, output = run("check")
        assert code == EXIT_OK
        assert output == "✓ .env matches env.schema.toml (5 variables)\n"

    def test_problems(self, project: Path) -> None:
        (project / ".env").write_text(
            "DATABASE_URL=mysql://db/app\nPORT=http\nLOG_LEVEL=verbose\nEXTRA=1\n"
        )
        code, output = run("check")
        assert code == EXIT_PROBLEMS
        assert "✗ DATABASE_URL: URL scheme must be one of postgres, postgresql [scheme]" in output
        assert "✗ PORT:" in output
        assert "✗ EXTRA: variable is not declared in the schema [unknown]" in output
        assert output.endswith("4 problems in .env\n")
        assert "\033[" not in output  # StringIO is not a TTY

    def test_json(self, project: Path) -> None:
        (project / "prod.env").write_text("DATABASE_URL=postgres://db/app\n")
        code, data = run_json("check", "prod.env")
        assert code == EXIT_PROBLEMS
        assert data["ok"] is False
        assert data["checked"] == 5
        assert data["issues"] == [
            {
                "key": "LOG_LEVEL",
                "code": "missing",
                "message": "required variable is not set",
            }
        ]

    def test_custom_schema_path(self, project: Path) -> None:
        (project / "other.toml").write_text("[vars.A]\n")
        (project / ".env").write_text("A=1\n")
        assert run("check", "--schema", "other.toml")[0] == EXIT_OK

    def test_color_always(self, project: Path) -> None:
        (project / ".env").write_text("PORT=0\n")
        _, output = run("check", "--color", "always")
        assert "\033[31m✗\033[0m" in output

    def test_force_color_env(self, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("FORCE_COLOR", "1")
        (project / ".env").write_text("PORT=0\n")
        assert "\033[" in run("check")[1]

    def test_json_never_colored(self, project: Path) -> None:
        (project / ".env").write_text("PORT=0\n")
        code, output = run("check", "--format", "json", "--color", "always")
        assert "\033[" not in output
        assert code == EXIT_PROBLEMS

    @pytest.mark.parametrize(
        ("setup", "argv", "message"),
        [
            ({}, ["check"], ".env: file not found"),
            ({".env": "A=1"}, ["check", "-s", "missing.toml"], "schema not found"),
            (
                {".env": "A=1", "bad.toml": "[vars.A]\ntype='x'"},
                ["check", "-s", "bad.toml"],
                "type must be one of",
            ),
            ({".env": "A='open"}, ["check"], ".env: line 1: unterminated"),
            ({".env": b"\xff\xfe\x00"}, ["check"], "cannot read file"),
        ],
    )
    def test_errors_exit_2(
        self,
        project: Path,
        capsys: pytest.CaptureFixture[str],
        setup: dict[str, str | bytes],
        argv: list[str],
        message: str,
    ) -> None:
        for name, content in setup.items():
            path = project / name
            if isinstance(content, bytes):
                path.write_bytes(content)
            else:
                path.write_text(content)
        code, _ = run(*argv)
        assert code == EXIT_ERROR
        assert message in capsys.readouterr().err


class TestDiff:
    def test_same(self, project: Path) -> None:
        (project / ".env").write_text("A=1\nB=2\n")
        (project / ".env.example").write_text("B=\nA=\n")
        code, output = run("diff", ".env", ".env.example")
        assert code == EXIT_OK
        assert "define the same keys" in output

    def test_missing_and_extra(self, project: Path) -> None:
        (project / ".env").write_text("A=1\nLOCAL_ONLY=2\n")
        (project / ".env.example").write_text("A=\nB=\nC=\n")
        code, output = run("diff", ".env", ".env.example")
        assert code == EXIT_PROBLEMS
        assert output == (
            "Missing from .env (defined in .env.example):\n"
            "  - B\n"
            "  - C\n"
            "Not in .env.example (only in .env):\n"
            "  + LOCAL_ONLY\n"
            "2 missing, 1 extra\n"
        )

    def test_extra_only_passes_unless_strict(self, project: Path) -> None:
        (project / ".env").write_text("A=1\nX=2\n")
        (project / ".env.example").write_text("A=\n")
        assert run("diff", ".env", ".env.example")[0] == EXIT_OK
        assert run("diff", ".env", ".env.example", "--strict")[0] == EXIT_PROBLEMS

    def test_json(self, project: Path) -> None:
        (project / ".env").write_text("A=1\nX=2\n")
        (project / ".env.example").write_text("A=\nB=\n")
        code, data = run_json("diff", ".env", ".env.example")
        assert code == EXIT_PROBLEMS
        assert data == {
            "env_file": ".env",
            "example_file": ".env.example",
            "ok": False,
            "missing": ["B"],
            "extra": ["X"],
        }


class TestInit:
    EXAMPLE = "PORT=8000\nDEBUG=false\nDATABASE_URL=\nADMIN_EMAIL=ops@example.com\n"

    def test_writes_schema_that_check_accepts(self, project: Path) -> None:
        (project / ".env.example").write_text(self.EXAMPLE)
        code, output = run("init", "-o", "generated.toml")
        assert code == EXIT_OK
        assert output == "✓ wrote generated.toml with 4 variables from .env.example\n"
        text = (project / "generated.toml").read_text()
        assert '[vars.PORT]\ntype = "port"\ndefault = "8000"' in text
        assert '[vars.DATABASE_URL]\ntype = "str"\nrequired = true' in text
        (project / ".env").write_text("DATABASE_URL=postgres://db\n")
        assert run("check", "-s", "generated.toml")[0] == EXIT_OK

    def test_refuses_to_overwrite(self, project: Path, capsys: pytest.CaptureFixture[str]) -> None:
        (project / ".env.example").write_text(self.EXAMPLE)
        assert run("init")[0] == EXIT_ERROR
        assert "already exists" in capsys.readouterr().err
        assert run("init", "--force")[0] == EXIT_OK

    def test_stdout(self, project: Path) -> None:
        (project / "example.env").write_text("A=1\n")
        code, output = run("init", "example.env", "-o", "-")
        assert code == EXIT_OK
        assert '[vars.A]\ntype = "int"' in output

    def test_json(self, project: Path) -> None:
        (project / ".env.example").write_text(self.EXAMPLE)
        code, data = run_json("init", "-o", "x.toml")
        assert (code, data) == (EXIT_OK, {"output": "x.toml", "variables": 4})


class TestScan:
    AWS = "AKIA" + "IOSFODNN7EXAMPLE"

    def test_clean(self, project: Path) -> None:
        (project / ".env").write_text("DEBUG=true\nSECRET_KEY=changeme\n")
        code, output = run("scan")
        assert code == EXIT_OK
        assert output == "✓ no likely secrets in .env\n"

    def test_findings_are_masked(self, project: Path) -> None:
        (project / ".env").write_text(f"DEBUG=true\nAWS_ACCESS_KEY_ID={self.AWS}\n")
        code, output = run("scan")
        assert code == EXIT_PROBLEMS
        assert self.AWS not in output
        assert ".env:2 AWS_ACCESS_KEY_ID = AKIA************MPLE" in output
        assert output.endswith("1 likely secret found\n")

    def test_multiple_files_json(self, project: Path) -> None:
        (project / "a.env").write_text(f"K={self.AWS}\n")
        (project / "b.env").write_text("DB=postgres://u:longpassword@db/app\n")
        code, data = run_json("scan", "a.env", "b.env")
        assert code == EXIT_PROBLEMS
        assert [(f["file"], f["key"], f["confidence"]) for f in data["findings"]] == [
            ("a.env", "K", "high"),
            ("b.env", "DB", "high"),
        ]
        assert self.AWS not in json.dumps(data)

    def test_min_entropy_flag(self, project: Path) -> None:
        (project / ".env").write_text("SESSION=Zx9qL2vR8mN4wT6yB1cD\n")
        assert run("scan")[0] == EXIT_PROBLEMS
        assert run("scan", "--min-entropy", "5")[0] == EXIT_OK


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as info:
        main(["--version"])
    assert info.value.code == 0
    assert capsys.readouterr().out.strip() == f"envguard {__version__}"


def test_no_command_is_usage_error() -> None:
    with pytest.raises(SystemExit) as info:
        main([])
    assert info.value.code == 2


def test_python_dash_m(project: Path) -> None:
    (project / ".env").write_text("A=1\n")
    (project / ".env.example").write_text("A=\n")
    result = subprocess.run(
        [sys.executable, "-m", "envguard", "diff", ".env", ".env.example"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert "define the same keys" in result.stdout
