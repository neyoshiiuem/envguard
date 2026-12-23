"""Command-line interface for envguard.

Exit codes:
    0  everything is fine
    1  problems were found (validation errors, missing keys, secrets)
    2  envguard could not run (bad arguments, unreadable file, invalid schema)
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, TextIO

from envguard import __version__
from envguard.dotenv import Entry, ParseError, parse_file, to_dict
from envguard.infer import render_schema
from envguard.scanner import scan_entries
from envguard.schema import SchemaError, load_schema, validate
from envguard.style import Style, should_color

EXIT_OK = 0
EXIT_PROBLEMS = 1
EXIT_ERROR = 2


class UsageError(Exception):
    """A user-facing error that maps to exit code 2."""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="envguard",
        description="Validate .env files against a schema and catch config mistakes before deploy.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--format", choices=("text", "json"), default="text", help="output format (default: text)"
    )
    common.add_argument(
        "--color",
        choices=("auto", "always", "never"),
        default="auto",
        help="colorize text output (default: auto; honours NO_COLOR and FORCE_COLOR)",
    )

    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    check = sub.add_parser("check", parents=[common], help="validate a .env file against a schema")
    check.add_argument("env_file", nargs="?", default=".env", help="dotenv file (default: .env)")
    check.add_argument(
        "-s", "--schema", default="env.schema.toml", help="schema file (default: env.schema.toml)"
    )

    diff = sub.add_parser("diff", parents=[common], help="compare keys between two dotenv files")
    diff.add_argument("env_file", help="the file in use, e.g. .env")
    diff.add_argument("example_file", help="the reference file, e.g. .env.example")
    diff.add_argument(
        "--strict", action="store_true", help="also fail when env_file has keys the example lacks"
    )

    init = sub.add_parser("init", parents=[common], help="generate a schema from a .env.example")
    init.add_argument(
        "example_file", nargs="?", default=".env.example", help="source (default: .env.example)"
    )
    init.add_argument(
        "-o", "--output", default="env.schema.toml", help="output path, or '-' for stdout"
    )
    init.add_argument("-f", "--force", action="store_true", help="overwrite an existing schema")

    scan = sub.add_parser("scan", parents=[common], help="flag secrets that look real")
    scan.add_argument("files", nargs="*", default=[".env"], help="dotenv files (default: .env)")
    scan.add_argument(
        "--min-entropy",
        type=float,
        default=4.0,
        help="entropy threshold in bits/char for unknown formats (default: 4.0)",
    )
    return parser


def main(argv: Sequence[str] | None = None, stdout: TextIO | None = None) -> int:
    out = stdout if stdout is not None else sys.stdout
    args = build_parser().parse_args(argv)
    style = Style(should_color(args.color, out)) if args.format == "text" else Style(False)
    handlers = {"check": cmd_check, "diff": cmd_diff, "init": cmd_init, "scan": cmd_scan}
    try:
        return handlers[args.command](args, out, style)
    except UsageError as exc:
        print(f"envguard: error: {exc}", file=sys.stderr)
        return EXIT_ERROR


def _read_env(path: str) -> list[Entry]:
    try:
        return parse_file(path)
    except FileNotFoundError:
        raise UsageError(f"{path}: file not found") from None
    except ParseError as exc:
        raise UsageError(f"{path}: {exc}") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise UsageError(f"{path}: cannot read file: {exc}") from None


def _emit_json(out: TextIO, payload: dict[str, Any]) -> None:
    out.write(json.dumps(payload, indent=2) + "\n")


def cmd_check(args: argparse.Namespace, out: TextIO, style: Style) -> int:
    try:
        schema = load_schema(args.schema)
    except FileNotFoundError:
        raise UsageError(
            f"{args.schema}: schema not found (create one with `envguard init`)"
        ) from None
    except SchemaError as exc:
        raise UsageError(f"{args.schema}: {exc}") from None
    env = to_dict(_read_env(args.env_file))
    issues = validate(schema, env)

    if args.format == "json":
        _emit_json(
            out,
            {
                "file": args.env_file,
                "schema": args.schema,
                "ok": not issues,
                "checked": len(schema.vars),
                "issues": [{"key": i.key, "code": i.code, "message": i.message} for i in issues],
            },
        )
    else:
        for issue in issues:
            mark = style("✗", "red")
            code = style(f"[{issue.code}]", "dim")
            out.write(f"{mark} {style(issue.key, 'bold')}: {issue.message} {code}\n")
        if issues:
            noun = "problem" if len(issues) == 1 else "problems"
            out.write(style(f"{len(issues)} {noun} in {args.env_file}", "red", "bold") + "\n")
        else:
            out.write(
                style("✓", "green")
                + f" {args.env_file} matches {args.schema} ({len(schema.vars)} variables)\n"
            )
    return EXIT_PROBLEMS if issues else EXIT_OK


def cmd_diff(args: argparse.Namespace, out: TextIO, style: Style) -> int:
    # dicts keep file order and give O(1) membership tests.
    env_keys = to_dict(_read_env(args.env_file))
    example_keys = to_dict(_read_env(args.example_file))
    missing = [k for k in example_keys if k not in env_keys]
    extra = [k for k in env_keys if k not in example_keys]
    failed = bool(missing) or (args.strict and bool(extra))

    if args.format == "json":
        _emit_json(
            out,
            {
                "env_file": args.env_file,
                "example_file": args.example_file,
                "ok": not failed,
                "missing": missing,
                "extra": extra,
            },
        )
        return EXIT_PROBLEMS if failed else EXIT_OK

    if missing:
        out.write(
            style(f"Missing from {args.env_file} (defined in {args.example_file}):", "bold") + "\n"
        )
        out.writelines(f"  {style('-', 'red')} {key}\n" for key in missing)
    if extra:
        out.write(style(f"Not in {args.example_file} (only in {args.env_file}):", "bold") + "\n")
        out.writelines(f"  {style('+', 'yellow')} {key}\n" for key in extra)
    if not missing and not extra:
        out.write(
            style("✓", "green") + f" {args.env_file} and {args.example_file} define the same keys\n"
        )
    else:
        out.write(f"{len(missing)} missing, {len(extra)} extra\n")
    return EXIT_PROBLEMS if failed else EXIT_OK


def cmd_init(args: argparse.Namespace, out: TextIO, style: Style) -> int:
    entries = _read_env(args.example_file)
    rendered = render_schema(entries)
    if args.output == "-":
        out.write(rendered)
        return EXIT_OK
    target = Path(args.output)
    if target.exists() and not args.force:
        raise UsageError(f"{target} already exists (use --force to overwrite)")
    target.write_text(rendered, encoding="utf-8")
    keys = len({e.key for e in entries})
    if args.format == "json":
        _emit_json(out, {"output": str(target), "variables": keys})
    else:
        out.write(
            style("✓", "green")
            + f" wrote {target} with {keys} variables from {args.example_file}\n"
        )
    return EXIT_OK


def cmd_scan(args: argparse.Namespace, out: TextIO, style: Style) -> int:
    results = {
        path: scan_entries(_read_env(path), min_entropy=args.min_entropy) for path in args.files
    }
    total = sum(len(findings) for findings in results.values())

    if args.format == "json":
        _emit_json(
            out,
            {
                "ok": total == 0,
                "findings": [
                    {
                        "file": path,
                        "line": f.line,
                        "key": f.key,
                        "reason": f.reason,
                        "confidence": f.confidence,
                        "masked": f.masked,
                    }
                    for path, findings in results.items()
                    for f in findings
                ],
            },
        )
        return EXIT_PROBLEMS if total else EXIT_OK

    for path, findings in results.items():
        for f in findings:
            color = "red" if f.confidence == "high" else "yellow"
            out.write(
                f"{style(f'{path}:{f.line}', 'bold')} {style(f.key, color)} = {f.masked}\n"
                f"    {f.reason} {style(f'({f.confidence} confidence)', 'dim')}\n"
            )
    if total:
        noun = "secret" if total == 1 else "secrets"
        out.write(style(f"{total} likely {noun} found", "red", "bold") + "\n")
    else:
        files = ", ".join(args.files)
        out.write(style("✓", "green") + f" no likely secrets in {files}\n")
    return EXIT_PROBLEMS if total else EXIT_OK


def main_entry() -> None:
    """Console-script entry point."""
    sys.exit(main())
