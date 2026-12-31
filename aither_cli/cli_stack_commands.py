"""Cross-platform AitherOS stack slash commands for awsh.

Works identically on:
  - awnix (Linux/Hyprland):           :9446 /api/stack/* + :47931 + :8362 + local CLIs
  - Windows overlay / WSL2 / macOS /
    regular Linux (GNOME/KDE/X11):    :47931 AitherDesk bridge + :8362 adk-harness + CLIs
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import urllib.error
import urllib.request
from typing import Any

AVATAR_CMD_MAP = {
    "toggle": "avatar.toggle",
    "dock": "avatar.dock",
    "frame": "avatar.frame-all",
    "stage": "stage.open",
    "cast": "cast.open",
    "row": "stage.row",
    "arc": "stage.arc",
    "pair": "stage.pair",
    "focus": "stage.focus",
    "reset": "stage.reset",
}


def _stack_url() -> str:
    return (os.environ.get("AWNIX_MC_URL") or "http://127.0.0.1:9446").rstrip("/")


def _desk_url() -> str:
    return (
        os.environ.get("AWDESK_BRIDGE_URL")
        or f"http://127.0.0.1:{os.environ.get('AWDESK_BRIDGE_PORT', '47931')}"
    ).rstrip("/")


def _harness_url() -> str:
    return (os.environ.get("AITHER_HARNESS_URL") or "http://127.0.0.1:8362").rstrip("/")


def _say(*lines: str) -> None:
    try:
        from aither_cli.cli_commands_session_tools import _cp
        _cp(*lines)
    except (ImportError, AttributeError):
        for line in lines:
            print(line)


def _http_json(method: str, url: str, body: dict[str, Any] | None = None, timeout: float = 2.0) -> tuple[bool, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return True, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        return False, {"error": raw or f"HTTP {exc.code}"}
    except (urllib.error.URLError, OSError, ValueError, TimeoutError) as exc:
        return False, {"error": str(exc)}


def _run_cli(argv: list[str], timeout: float = 6.0) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except FileNotFoundError:
        return 127, "", f"CLI not found: {argv[0]}"
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout after {timeout}s"
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, "", str(exc)


def _parts(cmd_original: str) -> list[str]:
    try:
        toks = shlex.split((cmd_original or "").strip())
    except ValueError:
        toks = (cmd_original or "").strip().split()
    return toks[1:] if len(toks) > 1 else []


def _desk_cmd(cid: str, args: dict[str, Any] | None = None) -> tuple[bool, Any]:
    body: dict[str, Any] = {"id": cid}
    if args:
        body["args"] = args
    ok, res = _http_json("POST", f"{_desk_url()}/commands/run", body, timeout=2.5)
    if ok:
        return True, res
    return _http_json("POST", f"{_stack_url()}/api/stack/desk/cmd", body, timeout=2.0)


def handle_desk_extended(cli: Any, cmd_original: str) -> bool:
    """Handle extended /desk verbs; returns True if handled, False to fall back to cockpit."""
    args = _parts(cmd_original)
    if not args:
        return False
    sub = args[0].lower()
    rest = args[1:]
    if sub in {"open", "app", "show"}:
        ok, _ = _http_json("POST", f"{_desk_url()}/desktop/app", {}, timeout=2.5)
        _say(f"  ◈ awdesk app: {'raised' if ok else 'bridge offline (:47931)'}")
        return True
    if sub == "overlay":
        ok, _ = _http_json("POST", f"{_desk_url()}/desktop/overlay", {}, timeout=2.5)
        _say(f"  ◈ awdesk overlay: {'toggled' if ok else 'bridge offline (:47931)'}")
        return True
    if sub == "clear":
        ok, _ = _desk_cmd("desk.overlays.clear")
        _say(f"  ◈ awdesk overlays: {'cleared' if ok else 'bridge offline (:47931)'}")
        return True
    if sub == "speak":
        msg = " ".join(rest).strip()
        if not msg:
            _say("  Usage: /desk speak <message>")
            return True
        ok, _ = _http_json("POST", f"{_desk_url()}/speak", {"text": msg}, timeout=3.0)
        _say(f"  ◈ awdesk speak: {'sent' if ok else 'bridge offline (:47931)'}")
        return True
    if sub == "browser":
        handle_browser_stack_command(cli, "/browser open " + " ".join(rest))
        return True
    if sub == "terminal":
        ok, _ = _http_json("POST", f"{_desk_url()}/terminal/open", {"new_tab": "--new-tab" in rest}, timeout=2.5)
        _say(f"  ◈ AitherShell terminal: {'opened' if ok else 'bridge offline (:47931)'}")
        return True
    if sub == "cmd" and rest:
        ok, res = _desk_cmd(rest[0])
        _say(f"  ◈ awdesk cmd '{rest[0]}': {'ok' if ok else res}")
        return True
    return False


def handle_avatar_command(_cli: Any, cmd_original: str) -> None:
    """Handle /avatar [status|toggle|dock|stage|cast|frame|row|arc|pair|focus|reset|speak <msg>]."""
    args = _parts(cmd_original)
    sub = args[0].lower() if args else "status"
    rest = args[1:]
    if sub == "status":
        ok, h = _http_json("GET", f"{_desk_url()}/health", timeout=2.0)
        if not ok or not isinstance(h, dict):
            _say("  ◈ awavatar / awdesk (:47931): offline")
            return
        av = h.get("avatar") or {}
        st = h.get("stage") or {}
        _say(
            f"  ◈ awdesk avatar:  x={av.get('x')} y={av.get('y')} {av.get('width')}x{av.get('height')}",
            f"  ◈ stage:          onStage={len(st.get('onStage') or [])} speaking={bool(st.get('speaking'))}",
            f"  ◈ awavatar CLI:   {'installed' if shutil.which('awavatar') else 'not in PATH'}",
            "  Actions: /avatar toggle | dock | stage | cast | frame | row | arc | pair | focus | reset | speak <msg>",
        )
        return
    if sub == "speak":
        msg = " ".join(rest).strip()
        if not msg:
            _say("  Usage: /avatar speak <message>")
            return
        ok, _ = _http_json("POST", f"{_desk_url()}/speak", {"text": msg}, timeout=3.0)
        _say(f"  ◈ avatar speak: {'sent' if ok else 'awdesk offline (:47931)'}")
        return
    cid = AVATAR_CMD_MAP.get(sub)
    if not cid:
        _say("  Usage: /avatar [status|toggle|dock|stage|cast|frame|row|arc|pair|focus|reset|speak <msg>]")
        return
    ok, _ = _desk_cmd(cid)
    _say(f"  ◈ avatar {sub} ({cid}): {'ok' if ok else 'awdesk offline (:47931)'}")


def handle_ask_command(_cli: Any, cmd_original: str) -> None:
    """Handle /ask (alias /decisions) [list|open|now|answer <id> <choice> [note]]."""
    args = _parts(cmd_original)
    sub = args[0].lower() if args else "list"
    rest = args[1:]
    if sub in {"open", "inbox"}:
        ok, _ = _desk_cmd("inbox.open")
        _say(f"  ◈ Decision Inbox: {'opened' if ok else 'awdesk offline (:47931)'}")
        return
    if sub == "now":
        ok, _ = _desk_cmd("inbox.now")
        _say(f"  ◈ Now card view: {'opened' if ok else 'awdesk offline (:47931)'}")
        return
    if sub == "answer":
        if len(rest) < 2:
            _say("  Usage: /ask answer <card_id> <choice> [note...]")
            return
        cid, choice = rest[0], rest[1]
        note = " ".join(rest[2:]).strip()
        body = {"id": cid, "choice": choice, "note": note}
        for url in (
            f"{_stack_url()}/api/stack/decisions/answer",
            f"{_desk_url()}/decisions/{cid}/answer",
            f"{_desk_url()}/decisions/answer",
            f"{_harness_url()}/decisions/{cid}/answer",
        ):
            ok, _ = _http_json("POST", url, body, timeout=2.5)
            if ok:
                _say(f"  ◈ Answered decision {cid} → {choice}")
                return
        awask_bin = shutil.which("awask")
        if awask_bin:
            argv = [awask_bin, "answer", cid, choice] + (["--note", note] if note else [])
            rc, out, err = _run_cli(argv, timeout=6.0)
            if rc == 0:
                _say(f"  ◈ Answered decision {cid} → {choice} (via awask CLI)")
                return
            _say(f"  ◈ awask answer failed: {err or out or f'exit {rc}'}")
            return
        _say(f"  ◈ Failed to deliver answer for {cid} (checked :9446, :47931, :8362, awask CLI)")
        return

    cards: list[dict[str, Any]] = []
    for url in (f"{_stack_url()}/api/stack/decisions", f"{_desk_url()}/decisions", f"{_harness_url()}/decisions"):
        ok, data = _http_json("GET", url, timeout=1.8)
        if ok and isinstance(data, dict) and isinstance(data.get("decisions"), list):
            cards = data["decisions"]
            break
    if not cards and shutil.which("awask"):
        rc, out, _ = _run_cli(["awask", "list", "--json"], timeout=4.0)
        if rc == 0 and out:
            try:
                parsed = json.loads(out)
                if isinstance(parsed, list):
                    cards = [c for c in parsed if isinstance(c, dict)]
                elif isinstance(parsed, dict) and isinstance(parsed.get("cards"), list):
                    cards = [c for c in parsed["cards"] if isinstance(c, dict)]
            except (json.JSONDecodeError, ValueError):
                cards = []
    if not cards:
        _say("  ◈ No open decision cards.")
        return
    lines = [f"  ◈ Open Decision Cards ({len(cards)}):"]
    for c in cards[:12]:
        opts = ", ".join(str(o.get("key")) for o in (c.get("options") or []) if isinstance(o, dict))
        opt_s = f" [{opts}]" if opts else (f" [secret:{c.get('secretName')}]" if c.get("secretName") else "")
        lines.append(f"    • {c.get('id')}  {c.get('title')}{opt_s}")
    lines.append("  Use: /ask open  |  /ask answer <id> <choice> [note]")
    _say(*lines)


def handle_decide_command(_cli: Any, cmd_original: str) -> None:
    """Handle /decide [reliability|ask ...] — cross-platform awdecide Brier ledger & probes."""
    args = _parts(cmd_original) or ["reliability"]
    exe = shutil.which("awdecide")
    if not exe:
        _say("  ◈ awdecide CLI not found in PATH.")
        return
    rc, out, err = _run_cli([exe, *args], timeout=8.0)
    text = out or err or f"(exit {rc})"
    _say(*(f"  {ln}" for ln in text.splitlines()[:30]))


def handle_rise_command(_cli: Any, cmd_original: str) -> None:
    """Handle /rise (aliases /routine, /routines, /wakes) [list|run <name>|enable|disable|explain]."""
    args = _parts(cmd_original)
    sub = args[0].lower() if args else "list"
    rest = args[1:]

    if sub in {"run", "enable", "disable", "explain"} and rest:
        name = rest[0]
        ok, res = _http_json("POST", f"{_stack_url()}/api/stack/routines/action", {"action": sub, "name": name}, timeout=3.5)
        if ok and isinstance(res, dict) and res.get("ok"):
            detail = res.get("output") or ("started" if res.get("started") else "ok")
            _say(f"  ◈ awrise {sub} {name}: {detail}")
            return
        exe = shutil.which("awrise")
        if exe:
            rc, out, err = _run_cli([exe, sub, "--name", name], timeout=6.0)
            _say(*(f"  {ln}" for ln in (out or err or f"exit {rc}").splitlines()[:25]))
            return
        _say(f"  ◈ Could not run awrise {sub} {name} (awrise CLI / :9446 unavailable)")
        return

    items: list[dict[str, Any]] = []
    ok, data = _http_json("GET", f"{_stack_url()}/api/stack/routines", timeout=1.8)
    if ok and isinstance(data, dict) and isinstance(data.get("routines"), list):
        items = data["routines"]
    if not items:
        ok, data = _http_json("GET", f"{_desk_url()}/wakes", timeout=1.8)
        if ok and isinstance(data, dict):
            raw = data.get("wakes") or data.get("jobs") or []
            if isinstance(raw, list):
                items = raw
    if not items and shutil.which("awrise"):
        rc, out, _ = _run_cli(["awrise", "list", "--json"], timeout=4.0)
        if rc == 0 and out:
            try:
                parsed = json.loads(out)
                if isinstance(parsed, dict):
                    items = [{"name": k, **v} for k, v in parsed.items() if isinstance(v, dict)]
            except (json.JSONDecodeError, ValueError):
                items = []
    if not items:
        _say("  ◈ No awrise/awroutine schedules found.")
        return
    lines = [f"  ◈ Scheduled Routines ({len(items)}):"]
    for r in items[:20]:
        fail = int(r.get("consecutive_failures") or 0)
        state = "disabled" if r.get("enabled") is False else (f"FAIL x{fail}" if fail else str(r.get("last_state") or "ok"))
        sched = f"every {r.get('every')}" if r.get("every") else (f"at {r.get('at')}" if r.get("at") else "")
        lines.append(f"    • {r.get('name'):30s} [{state:9s}] {sched}")
    lines.append("  Use: /rise run <name> | /rise enable <name> | /rise disable <name> | /rise explain <name>")
    _say(*lines)


def handle_settings_command(_cli: Any, cmd_original: str) -> None:
    """Handle /settings [status|list|get <k>|set <k> <v>|sync|open]."""
    args = _parts(cmd_original)
    sub = args[0].lower() if args else "list"
    if sub == "open":
        ok, _ = _http_json("POST", f"{_stack_url()}/api/stack/settings/action", {"action": "open"}, timeout=2.0)
        if not ok:
            ok, _ = _desk_cmd("settings.open")
        _say(f"  ◈ Settings UI: {'opened' if ok else 'awdesk/:9446 offline'}")
        return
    if sub == "sync":
        ok, _ = _desk_cmd("aw.settings.sync")
        _say(f"  ◈ aw.settings.sync: {'triggered' if ok else 'awdesk offline (:47931)'}")
        return
    exe = shutil.which("awsettings")
    if not exe:
        _say("  ◈ awsettings CLI not found in PATH.")
        return
    rc, out, err = _run_cli([exe, *(args or ["list"])], timeout=5.0)
    text = out or err or f"(exit {rc})"
    _say(*(f"  {ln}" for ln in text.splitlines()[:30]))


def handle_rails_command(_cli: Any, cmd_original: str) -> None:
    """Handle /rails [status|left|right|both] [desk|edge|float|toggle] — cross-platform rail docking."""
    args = _parts(cmd_original)
    if not args or args[0].lower() == "status":
        ok, data = _http_json("GET", f"{_stack_url()}/api/stack/rails", timeout=1.5)
        if ok and isinstance(data, dict):
            _say(
                f"  ◈ OS Rails (awnix :9446): left={data.get('left_mode')} | right={data.get('right_mode')} | running={data.get('running')}",
                "  Use: /rails left|right|both desk|edge|float|toggle",
            )
            return
        ok, _dh = _http_json("GET", f"{_desk_url()}/health", timeout=1.5)
        _say(
            f"  ◈ AitherDesk Rails (:47931): {'online (cross-platform pane bridge)' if ok else 'offline'}",
            "  Use: /rails left|right desk|edge|float",
        )
        return

    side = args[0].lower()
    mode = args[1].lower() if len(args) > 1 else "toggle"
    if side not in {"left", "right", "both", "all"} or mode not in {"desk", "edge", "float", "toggle"}:
        _say("  Usage: /rails [status | left|right|both desk|edge|float|toggle]")
        return

    ok, res = _http_json("POST", f"{_stack_url()}/api/stack/rails/mode", {"side": side, "mode": mode}, timeout=2.0)
    if ok and isinstance(res, dict) and res.get("ok"):
        _say(f"  ◈ Rails updated: left={res.get('left_mode')} | right={res.get('right_mode')}")
        return

    pane = "dock" if side == "left" else "panel"
    cid = "layout.detach-pane" if mode == "float" else ("layout.attach-pane" if mode == "desk" else "rail.pin")
    ok, _ = _desk_cmd(cid, {"pane": pane})
    _say(f"  ◈ AitherDesk rail ({side} → {mode}, {cid}): {'ok' if ok else 'awdesk offline (:47931)'}")


def handle_browser_stack_command(_cli: Any, cmd_original: str) -> bool:
    """Handle sovereign browser subcommands on /browser: open|chuzz|obscura|sync|default."""
    args = _parts(cmd_original)
    if not args:
        return False
    sub = args[0].lower()
    rest = args[1:]
    if sub not in {"open", "chuzz", "obscura", "sync", "sync-chrome", "default"}:
        return False
    if sub == "obscura":
        ok, obs = _http_json("GET", f"{_desk_url()}/obscura/status", timeout=2.0)
        if not ok or not isinstance(obs, dict):
            _say("  ◈ Obscura stealth (:3000 via :47931): offline")
            return True
        tabs = obs.get("tabs") or []
        _say(
            f"  ◈ Obscura: reachable={obs.get('reachable')} | url={obs.get('url')} | tools={obs.get('toolsCount', 0)} | tabs={len(tabs)}",
        )
        for t in tabs[:5]:
            _say(f"    • [{t.get('tabId', t.get('id'))}] {t.get('title') or ''} ({t.get('url') or ''})")
        return True
    if sub in {"sync", "sync-chrome"}:
        route = "/obscura/sync-from-chrome" if sub == "sync-chrome" else "/obscura/sync-session"
        ok, _ = _http_json("POST", f"{_desk_url()}{route}", {}, timeout=3.0)
        _say(f"  ◈ Obscura {sub}: {'ok' if ok else 'awdesk offline (:47931)'}")
        return True
    if sub == "chuzz":
        url = rest[0] if rest else ""
        chuzz_bin = shutil.which("chuzz-gui") or os.path.expanduser("~/.local/bin/chuzz-gui")
        if os.path.isfile(chuzz_bin) and os.access(chuzz_bin, os.X_OK):
            cmd = [chuzz_bin, url] if url else [chuzz_bin]
            # detached-spawn: ok — standalone GUI browser must outlive the CLI command turn
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            _say(f"  ◈ Launched Chuzz{' -> ' + url if url else ''}")
        else:
            _say("  ◈ chuzz-gui not found in PATH or ~/.local/bin/chuzz-gui")
        return True
    if sub == "default":
        eng = rest[0].lower() if rest else ""
        if eng not in {"aitherbrowser", "chuzz", "chromium"}:
            _say("  Usage: /browser default <aitherbrowser|chuzz|chromium>")
            return True
        ok, res = _http_json("POST", f"{_stack_url()}/api/stack/browser/action", {"action": "default", "engine": eng}, timeout=2.0)
        _say(f"  ◈ Default browser → {eng}: {'saved' if ok and res.get('ok') else 'saved via awdesk CLI required on non-awnix'}")
        return True
    if sub == "open":
        url = rest[0] if rest else ""
        if url:
            ok, _ = _http_json("POST", f"{_desk_url()}/browser/open", {"url": url}, timeout=2.5)
        else:
            ok, _ = _desk_cmd("browser.open")
        _say(f"  ◈ AitherBrowser: {'opened' + (' ' + url if url else '') if ok else 'awdesk offline (:47931)'}")
        return True
    return False


def handle_attention_command(_cli: Any, cmd_original: str) -> None:
    """Handle /attention [status|lease <surface>|ack <fingerprint>] — deduplicated Attention Bus."""
    args = _parts(cmd_original)
    sub = args[0].lower() if args else "status"
    if sub == "lease" and len(args) >= 2:
        ok, res = _http_json("POST", f"{_stack_url()}/api/stack/attention/lease", {"surface": args[1].lower()}, timeout=2.0)
        _say(f"  ◈ Attention primary surface → {args[1]}: {'ok' if ok and res.get('ok') else res}")
        return
    if sub == "ack" and len(args) >= 2:
        ok, res = _http_json("POST", f"{_stack_url()}/api/stack/attention/ack", {"fingerprint": args[1]}, timeout=2.0)
        _say(f"  ◈ Attention muted {args[1]}: {'ok' if ok and res.get('ok') else res}")
        return
    ok, data = _http_json("GET", f"{_stack_url()}/api/stack/attention", timeout=2.5)
    if not ok or not isinstance(data, dict):
        _say("  ◈ Unified Attention Bus (:9446) unreachable — run /ask or /decide directly.")
        return
    lease = data.get("lease") or {}
    brier = ((data.get("awdecide") or {}).get("summary") or {})
    awl = data.get("awlert") or {}
    lines = [
        f"  ◈ Attention Bus: {data.get('count', 0)} active ({data.get('decision_count', 0)} decisions · {data.get('failing_wakes', 0)} failing wakes)",
        f"    Primary Desk: {lease.get('primary_surface', 'awcopilot')} (compact_left_rail={lease.get('compact_left_rail')})",
        f"    Brier Ledger: resolved={brier.get('resolved', 0)} · pending={brier.get('pending', 0)} · brier={brier.get('brier', '-')}",
        f"    awlert/awdit: ok={awl.get('awdit_ok')} · records={awl.get('awdit_records')}",
    ]
    for it in (data.get("items") or [])[:10]:
        lines.append(f"    • [{it.get('source')}/{it.get('kind')}] {it.get('title')} ({it.get('fingerprint')})")
    _say(*lines)


def _aither_home_dir() -> str:
    try:
        from aither_constants import get_aither_home

        return str(get_aither_home())
    except ImportError:
        return os.path.expanduser("~/.aither")  # health: allow HX001 -- standalone fallback outside aither_constants


def _display_home() -> str:
    try:
        from aither_constants import display_aither_home

        return str(display_aither_home())
    except ImportError:
        return "~/.aither"


def _local_work_fallback() -> bool:
    """Fall back to local awrun + awrise CLIs when :9446 Mission Control is unreachable."""
    awrun_bin = shutil.which("awrun")
    awrise_bin = shutil.which("awrise")
    if not awrun_bin and not awrise_bin:
        return False
    lines = ["  ◈ Unified Work (local CLI fallback — :9446 offline):"]
    if awrun_bin:
        rc, out, _ = _run_cli([awrun_bin, "queue", "--json"], timeout=4.0)
        if rc == 0 and out:
            try:
                parsed = json.loads(out)
                runs = parsed if isinstance(parsed, list) else (parsed.get("runs") or [] if isinstance(parsed, dict) else [])
                lines.append(f"    • awrun queue: {len(runs)} item(s)")
            except (json.JSONDecodeError, ValueError):
                lines.append(f"    • awrun queue: {out.splitlines()[0][:80]}")
    if awrise_bin:
        rc, out, _ = _run_cli([awrise_bin, "list", "--json"], timeout=4.0)
        if rc == 0 and out:
            try:
                parsed = json.loads(out)
                count = len(parsed) if isinstance(parsed, (dict, list)) else 0
                lines.append(f"    • awrise routines: {count}")
            except (json.JSONDecodeError, ValueError):
                lines.append(f"    • awrise routines: {out.splitlines()[0][:80]}")
    _say(*lines)
    return True


def handle_work_command(_cli: Any, cmd_original: str) -> None:
    """Handle /work — unified Expeditions + awrun + awflow + awrise live work stream."""
    ok, data = _http_json("GET", f"{_stack_url()}/api/stack/work", timeout=2.5)
    if not ok or not isinstance(data, dict):
        if not _local_work_fallback():
            _say("  ◈ /api/stack/work (:9446) unreachable — try awrun queue / awrise list.")
        return
    awr = data.get("awrun") or {}
    lines = [
        f"  ◈ Unified Work ({data.get('count', 0)} items): "
        f"awrun(q={awr.get('queued', 0)},r={awr.get('running', 0)},s={awr.get('suspended', 0)}) · "
        f"awflow={data.get('awflow_count', 0)} · awrise={data.get('awrise_count', 0)} (failing={data.get('failing_wakes', 0)})"
    ]
    for it in (data.get("items") or [])[:12]:
        lines.append(f"    • [{it.get('kind'):10s}] {str(it.get('title') or '')[:42]:42s} ({it.get('status')})")
    _say(*lines)


def handle_notebooks_command(_cli: Any, cmd_original: str) -> None:
    """Handle /notebooks — offline-first sealed .anb Agent Notebooks index."""
    ok, data = _http_json("GET", f"{_stack_url()}/api/stack/notebooks", timeout=2.5)
    if not ok or not isinstance(data, dict):
        idx_path = os.path.join(_aither_home_dir(), "briefs", "index.json")
        if os.path.isfile(idx_path):
            try:
                raw = json.loads(open(idx_path, encoding="utf-8-sig").read())
                rows_local = raw if isinstance(raw, list) else (raw.get("notebooks") or [] if isinstance(raw, dict) else [])
                data = {"notebooks": rows_local, "index_readable": True}
            except (OSError, ValueError):
                _say(f"  ◈ /api/stack/notebooks (:9446) unreachable and {idx_path} unreadable.")
                return
        else:
            _say("  ◈ /api/stack/notebooks (:9446) unreachable.")
            return
    rows = data.get("notebooks") or []
    lines = [f"  ◈ Agent Notebooks ({len(rows)} local · index_readable={data.get('index_readable')}):"]
    for r in rows[:12]:
        lines.append(f"    • {r.get('notebook') or r.get('id')} — {r.get('title') or r.get('name') or ''} [{r.get('created', '')[:16]}]")
    if not rows:
        lines.append(f"    (none indexed yet — runs emitted by awrun/awflow register in {_display_home()}/briefs/index.json)")
    _say(*lines)


def _local_audit_fallback() -> bool:
    """Fall back to local awseal pubkey + awdit verify when :9446 is unreachable."""
    awseal_bin = shutil.which("awseal")
    awdit_bin = shutil.which("awdit")
    if not awseal_bin and not awdit_bin:
        return False
    pubkey = ""
    if awseal_bin:
        rc, out, _ = _run_cli([awseal_bin, "pubkey"], timeout=4.0)
        if rc == 0 and out:
            pubkey = out.splitlines()[0].strip()[:16]
    audit_log = os.path.join(_aither_home_dir(), "audit.jsonl")
    awdit_state = "no-local-log"
    if awdit_bin and os.path.isfile(audit_log):
        rc, _out, _ = _run_cli([awdit_bin, "verify", "--json", audit_log], timeout=4.0)
        awdit_state = "ok" if rc == 0 else (f"corrupt(rc={rc})" if rc == 1 else f"unjudged(rc={rc})")
    _say(f"  ◈ Audit & Provenance (local CLI): awdit={awdit_state} · awseal={pubkey or 'unavailable'}")
    return True


def handle_audit_command(_cli: Any, cmd_original: str) -> None:
    """Handle /audit — live awdit hash-chain + awseal Ed25519 verification."""
    ok, data = _http_json("GET", f"{_stack_url()}/api/stack/audit", timeout=2.5)
    if not ok or not isinstance(data, dict):
        if not _local_audit_fallback():
            _say("  ◈ /api/stack/audit (:9446) unreachable.")
        return
    lines = [
        f"  ◈ Audit & Provenance: awdit_ok={data.get('awdit_ok')} · records={data.get('awdit_records')} · awseal={str(data.get('awseal_pubkey') or '')[:16]}",
    ]
    for rec in (data.get("recent") or [])[-6:]:
        lines.append(f"    • {rec[:120]}")
    _say(*lines)


def handle_twins_command(_cli: Any, cmd_original: str) -> None:
    """Handle /twins — managed agent digital twins (Genesis + awrun ps) & active workspace binding."""
    ok, data = _http_json("GET", f"{_stack_url()}/api/stack/twins", timeout=2.5)
    if not ok or not isinstance(data, dict):
        awrun_bin = shutil.which("awrun")
        if awrun_bin:
            rc, out, _ = _run_cli([awrun_bin, "ps", "--json"], timeout=4.0)
            if rc == 0 and out:
                try:
                    parsed = json.loads(out)
                    deps_local = parsed if isinstance(parsed, list) else (parsed.get("deployments") or [] if isinstance(parsed, dict) else [])
                    data = {"deployments": deps_local, "genesis_twins": [], "active_workspace": {"name": "local"}}
                except (json.JSONDecodeError, ValueError):
                    data = None
        if not isinstance(data, dict):
            _say("  ◈ /api/stack/twins (:9446) unreachable.")
            return
    ws = data.get("active_workspace") or {}
    deps = data.get("deployments") or []
    gtwins = data.get("genesis_twins") or []
    lines = [
        f"  ◈ Digital Twins ({len(gtwins)} Genesis · {len(deps)} awrun) · Workspace: {ws.get('name') or ws.get('id') or 'local'} ({ws.get('tenant_id') or '-'})",
    ]
    for tw in gtwins[:8]:
        lines.append(f"    • [genesis] {tw.get('name') or tw.get('id')} ({tw.get('status') or 'active'})")
    for d in deps[:8]:
        lines.append(f"    • {d.get('id')} {d.get('agent')} [{d.get('target')}/{d.get('status')}] {d.get('endpoint') or ''}")
    if not deps and not gtwins:
        lines.append("    Deploy one with: awrun deploy <agent> --target genesis-twin|mesh-node|local")
    _say(*lines)


def handle_kno_command(_cli: Any, cmd_original: str) -> None:
    """Handle /kno [query] — offline Aither World lookup via :9446/api/stack/kno or awkno."""
    parts = _parts(cmd_original)
    query = " ".join(parts).strip()
    ok, data = _http_json("POST", f"{_stack_url()}/api/stack/kno", {"q": query}, timeout=4.0)
    if ok and isinstance(data, dict) and data.get("output"):
        out = str(data.get("output") or "").strip().splitlines()[:20]
        _say(f"  ◈ awkno ({query or 'index'}):", *[f"    {ln}" for ln in out])
        return
    awkno_bin = shutil.which("awkno") or os.path.expanduser("~/.local/bin/awkno")
    rc, out, err = _run_cli([awkno_bin, "-k", query, "--plain"] if query else [awkno_bin, "--plain"], timeout=4.0)
    if rc == 0 and out:
        _say(f"  ◈ awkno ({query or 'index'}):", *[f"    {ln}" for ln in out.splitlines()[:20]])
    else:
        _say(f"  ◈ awkno unavailable: {err or 'not installed'}")


def handle_replay_command(_cli: Any, cmd_original: str) -> None:
    """Handle /replay <notebook_id> [--local] — replay a sealed .anb notebook via Genesis or awrun."""
    args = [p for p in _parts(cmd_original) if p]
    if not args:
        _say("  Usage: /replay <notebook_id> [--local]")
        return
    nid = args[0]
    local_only = "--local" in args or "--local-only" in args
    ok, data = _http_json(
        "POST",
        f"{_stack_url()}/api/stack/notebooks/replay",
        {"notebook_id": nid, "local_only": local_only},
        timeout=8.0,
    )
    if ok and isinstance(data, dict) and data.get("ok"):
        _say(f"  ◈ Replayed {nid} via {data.get('mode')}: {data.get('run_id') or data.get('genesis_notebook_id')}")
        return
    awrun_bin = shutil.which("awrun") or os.path.expanduser("~/.local/bin/awrun")
    cmd = [awrun_bin, "replay", nid, "--json"] + (["--local-only"] if local_only else [])
    rc, out, err = _run_cli(cmd, timeout=8.0)
    _say(f"  ◈ /replay {nid}: {out or err or f'exit {rc}'}")


class CLIStackCommandsMixin:
    """Mixin adding cross-platform /avatar, /ask, /decide, /rise, /settings, /rails, /attention, /work, /notebooks, /audit, /twins, /kno, /replay handlers."""

    def _handle_avatar_command(self, cmd_original: str) -> None:
        handle_avatar_command(self, cmd_original)

    def _handle_ask_command(self, cmd_original: str) -> None:
        handle_ask_command(self, cmd_original)

    def _handle_decide_command(self, cmd_original: str) -> None:
        handle_decide_command(self, cmd_original)

    def _handle_rise_command(self, cmd_original: str) -> None:
        handle_rise_command(self, cmd_original)

    def _handle_settings_command(self, cmd_original: str) -> None:
        handle_settings_command(self, cmd_original)

    def _handle_rails_command(self, cmd_original: str) -> None:
        handle_rails_command(self, cmd_original)

    def _handle_attention_command(self, cmd_original: str) -> None:
        handle_attention_command(self, cmd_original)

    def _handle_work_command(self, cmd_original: str) -> None:
        handle_work_command(self, cmd_original)

    def _handle_notebooks_command(self, cmd_original: str) -> None:
        handle_notebooks_command(self, cmd_original)

    def _handle_audit_command(self, cmd_original: str) -> None:
        handle_audit_command(self, cmd_original)

    def _handle_twins_command(self, cmd_original: str) -> None:
        handle_twins_command(self, cmd_original)

    def _handle_kno_command(self, cmd_original: str) -> None:
        handle_kno_command(self, cmd_original)

    def _handle_replay_command(self, cmd_original: str) -> None:
        handle_replay_command(self, cmd_original)

    def _handle_relay_command(self, cmd_original: str) -> None:
        from aither_cli.cli_relay_messenger import handle_relay_command
        handle_relay_command(self, cmd_original)

    def _handle_dm_command(self, cmd_original: str) -> None:
        from aither_cli.cli_relay_messenger import handle_dm_command
        handle_dm_command(self, cmd_original)

    def _handle_forum_command(self, cmd_original: str) -> None:
        from aither_cli.cli_relay_messenger import handle_forum_command
        handle_forum_command(self, cmd_original)

    def _handle_aitherchat_command(self, cmd_original: str) -> None:
        from aither_cli.cli_relay_messenger import handle_aitherchat_command
        handle_aitherchat_command(self, cmd_original)
