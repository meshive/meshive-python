import shutil
import subprocess
import sys
import sysconfig

import pytest

import meshive
from meshive.cli.main import build_parser, main


def test_parser_has_version_action():
    parser = build_parser()
    actions = {a.dest: a for a in parser._actions}
    assert "version" in actions


def test_version_flag_prints_version_and_exits(capsys):
    with pytest.raises(SystemExit) as exc_info:
        main(["--version"])
    assert exc_info.value.code == 0

    captured = capsys.readouterr()
    assert meshive.__version__ in captured.out


def test_no_args_prints_help(capsys):
    exit_code = main([])
    assert exit_code == 0

    captured = capsys.readouterr()
    assert "meshive" in captured.out.lower()
    assert "--version" in captured.out


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_help_flag_prints_help_and_exits(flag, capsys):
    with pytest.raises(SystemExit) as exc_info:
        main([flag])
    assert exc_info.value.code == 0

    captured = capsys.readouterr()
    assert "usage:" in captured.out
    assert "--version" in captured.out
    assert "Meshive GPU Cloud CLI" in captured.out
    assert "Examples:" in captured.out


def test_unknown_argument_exits_with_error(capsys):
    with pytest.raises(SystemExit) as exc_info:
        main(["nonexistent-command"])
    assert exc_info.value.code != 0


def test_console_script_runs():
    """End-to-end: the installed `meshive` console script works."""
    # Looked up where this interpreter's scripts are installed (not always the interpreter's own folder),
    # under the name the platform gives it (meshive.exe on Windows).
    scripts = sysconfig.get_path("scripts")
    script = shutil.which("meshive", path=scripts)
    if script is None:
        pytest.skip(f"console script not found in {scripts}")
    result = subprocess.run(
        [script, "--version"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert meshive.__version__ in result.stdout


def test_module_invocation_runs():
    """End-to-end: `python -m meshive --version` works."""
    result = subprocess.run(
        [sys.executable, "-m", "meshive", "--version"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert meshive.__version__ in result.stdout


# --- Amount display: same values as the web console ------------------------------------------------
# The rules follow the web console:
#   hourly rates ($/hr) → 3 decimals, always
#   other amounts       → 2 decimals
# Rounding must match the console too (Intl.NumberFormat, halfExpand) — Python float formatting is
# half-even plus binary error, so it differs at boundaries.
@pytest.mark.parametrize("value,expected", [
    ("0.06770833", "$0.068"),      # workspace hourly total
    ("2.10000000", "$2.100"),      # raw server Numeric(20,8)
    ("0.00097222", "$0.001"),      # nfs 10 GiB — with 2 decimals it would be "$0.00"
    ("0", "$0.000"),
    ("-12.5", "-$12.500"),         # negatives are '-$' (refund ledger rows)
    (None, "-"),
    ("", "-"),
    ("nonsense", "-"),
])
def test_money_hourly_matches_console_three_digits(value, expected):
    from meshive.cli import _format as fmt
    assert fmt.money_hourly(value) == expected


@pytest.mark.parametrize("value,expected", [
    ("2.10000000", "$2.10"),
    ("0.015", "$0.02"),            # halfExpand — same direction as the console Intl
    ("1234.5678", "$1,234.57"),
    ("-12.5", "-$12.50"),
    (None, "-"),
])
def test_money_matches_console_two_digits(value, expected):
    from meshive.cli import _format as fmt
    assert fmt.money(value) == expected


@pytest.mark.parametrize("value,expected", [
    (0.015, "$0.015"), ("0.0125", "$0.0125"), ("0.06000000", "$0.06"), ("1", "$1.00"),
    ("0.10", "$0.10"), (None, "-"),
])
def test_money_per_gib_keeps_sub_cent_prices_apart(value, expected):
    from meshive.cli import _format as fmt
    assert fmt.money_per_gib(value) == expected


@pytest.mark.parametrize("platform, git_bash, code_page, written", [
    ("win32", False, "cp1252", b"? pod ??"),                              # an English or European Windows
    ("win32", False, "cp949", "\u25cf pod \uc2e4\ud5d8".encode("cp949")),      # a Korean one has these characters
    ("win32", True, "cp1252", "\u25cf pod \uc2e4\ud5d8".encode("utf-8")),
    ("win32", True, "cp949", "\u25cf pod \uc2e4\ud5d8".encode("utf-8")),
    ("linux", False, "utf-8", "\u25cf pod \uc2e4\ud5d8".encode("utf-8")),
])
def test_output_into_a_pipe_never_fails_on_a_character(monkeypatch, platform, git_bash, code_page, written):
    """`meshive pods | cat` ended in "'charmap' codec can't encode character" on Windows."""
    import io
    from importlib import import_module
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)
    monkeypatch.setenv("MSYSTEM", "MINGW64") if git_bash else monkeypatch.delenv("MSYSTEM", raising=False)
    raw = io.BytesIO()
    monkeypatch.setattr("sys.stdout", io.TextIOWrapper(raw, encoding=code_page, newline=""))
    import_module("meshive.cli.main")._make_output_safe(platform=platform)
    print("\u25cf pod \uc2e4\ud5d8", end="", flush=True)
    assert raw.getvalue() == written
