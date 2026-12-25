"""Regression for #117276: ``aither doctor``'s exit status must agree with its unresolved findings."""
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize("issues,manual,fixed,fix,expected", [
    (["needs repair"], [], 0, False, 1),
    ([], ["manual repair"], 0, False, 1),
    ([], [], 0, False, 0),
    ([], [], 1, True, 0),
    ([], ["remaining repair"], 1, True, 1),
])
def test_doctor_command_reports_remaining_findings(monkeypatch, capsys, issues, manual, fixed, fix, expected):
    from aither_cli import doctor
    from aither_cli.main import cmd_doctor
    from aither_cli.doctor_report import Finding

    def check(should_fix):
        assert should_fix is fix
        return Finding(issues=issues, manual_issues=manual, fixed=fixed)

    monkeypatch.setattr(doctor, "DOCTOR_CHECKS", ((None, check),))
    result = cmd_doctor(SimpleNamespace(fix=fix, ack=None, live=False))
    output = capsys.readouterr().out
    assert result == expected
    for issue in issues + manual:
        assert issue in output


@pytest.mark.parametrize("unresolved", [False, True])
def test_doctor_cli_process_status_matches_summary(unresolved):
    import subprocess
    import sys
    from pathlib import Path

    program = f"""
import sys
import aither_cli.doctor as doctor
from aither_cli.doctor_report import Finding
from aither_cli.main import main
issues = ['fixture unresolved problem'] if {unresolved!r} else []
doctor.DOCTOR_CHECKS = ((None, lambda fix: Finding(issues=issues)),)
sys.argv = ['aither', 'doctor']
main()
"""
    result = subprocess.run(
        [sys.executable, "-c", program],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True, text=True, encoding="utf-8", timeout=30,
        check=False,
    )
    assert result.returncode == int(unresolved), result.stdout + result.stderr
    assert ("fixture unresolved problem" if unresolved else "All checks passed") in result.stdout


def test_doctor_exits_nonzero_on_check_fail_even_without_finding_issues(monkeypatch, capsys):
    from aither_cli import doctor
    from aither_cli.doctor_report import Finding, check_fail
    from aither_cli.main import cmd_doctor

    def failing_check(_should_fix):
        check_fail("Something broke with no issue appended")
        return Finding()

    monkeypatch.setattr(doctor, "DOCTOR_CHECKS", ((None, failing_check),))
    rc_fail = cmd_doctor(SimpleNamespace(fix=False, ack=None, live=False))
    out_fail = capsys.readouterr().out
    assert rc_fail == 1
    assert "All checks passed" not in out_fail

    # Subsequent clean run must not inherit leaked failure state.
    monkeypatch.setattr(doctor, "DOCTOR_CHECKS", ((None, lambda _fix: Finding()),))
    rc_clean = cmd_doctor(SimpleNamespace(fix=False, ack=None, live=False))
    out_clean = capsys.readouterr().out
    assert rc_clean == 0
    assert "All checks passed" in out_clean


def test_doctor_fix_clearing_check_fail_returns_zero(monkeypatch, capsys):
    from aither_cli import doctor
    from aither_cli.doctor_report import Finding, check_fail
    from aither_cli.main import cmd_doctor

    def auto_fixed_check(should_fix):
        check_fail("Missing file")
        return Finding(fixed=1) if should_fix else Finding(issues=["Missing file"])

    monkeypatch.setattr(doctor, "DOCTOR_CHECKS", ((None, auto_fixed_check),))
    assert cmd_doctor(SimpleNamespace(fix=True, ack=None, live=False)) == 0
    capsys.readouterr()


def test_connectivity_fail_probes_always_attach_remediation_issues(monkeypatch):
    import httpx
    from aither_cli import doctor_connectivity as dc

    class _Resp:
        def __init__(self, status_code: int, text: str = ""):
            self.status_code = status_code
            self.text = text

        def json(self):
            return {}

    # 1. _probe_anthropic 401
    monkeypatch.setattr("aither_cli.auth.get_anthropic_key", lambda: "sk-ant-invalid")
    monkeypatch.setattr(dc, "_anthropic_probe_base", lambda: "")
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: _Resp(401))
    res_anth = dc._probe_anthropic()
    assert res_anth.issues, "Expected non-empty issues on Anthropic 401"

    # 2. _probe_openrouter non-mapped 500
    monkeypatch.setattr("aither_cli.auth_openrouter.resolve_openrouter_api_key", lambda: "sk-or-test")
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: _Resp(500))
    res_or = dc._probe_openrouter()
    assert res_or.issues, "Expected non-empty issues on OpenRouter 500"

    # 3. _probe_anthropic_gateway missing key & 401
    res_gw_nokey = dc._probe_anthropic_gateway("Anthropic API", "https://gw.example.test", "")
    assert res_gw_nokey.issues
    monkeypatch.setattr(dc, "_anthropic_messages_probe", lambda *a, **kw: _Resp(401))
    res_gw_401 = dc._probe_anthropic_gateway("Anthropic API", "https://gw.example.test", "secret")
    assert res_gw_401.issues

    # 4. _probe_github_token 500
    monkeypatch.setattr("aither_cli.config.get_env_value", lambda var: "ghp_test" if var == "GITHUB_TOKEN" else None)
    monkeypatch.setattr("aither_cli.config.load_env", dict)
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: _Resp(500))
    res_gh = dc._probe_github_token()
    assert res_gh.issues


def test_sqlite_upgrade_hint_uses_uv_and_pip_commands_not_awsh_update():
    from aither_cli.doctor_platform import _sqlite_upgrade_hint

    uv_hint = _sqlite_upgrade_hint("uv")
    assert "uv tool upgrade awsh-tui" in uv_hint
    assert "awsh --upgrade" in uv_hint
    assert "awsh update" not in uv_hint

    pip_hint = _sqlite_upgrade_hint("pip")
    assert "pip install --upgrade awsh-tui" in pip_hint
    assert "awsh --upgrade" in pip_hint
    assert "awsh update" not in pip_hint


def test_top_level_parser_help_description_is_awsh_v4_mit():
    from aither_cli._parser import build_top_level_parser

    parser, _subparsers, _chat = build_top_level_parser()
    desc = parser.description or ""
    assert "awsh v4" in desc
    assert "MIT" in desc
    assert "awsh v3" not in desc
    assert "Wesyn" not in desc
    assert "MIT fork" not in desc

