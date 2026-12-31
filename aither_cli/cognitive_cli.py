"""Unified top-level CLI dispatchers for OpenCopilot, Cognitive Bricks, Router, Fusion, and Solve."""

from __future__ import annotations

import importlib
import importlib.util
import inspect
import json
import os
import ssl
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from aither_cli.aither_connect import (
    _alternate_scheme_url,
    _is_tls_scheme_mismatch,
    _should_retry_alternate_scheme,
)


_is_tls_mismatch = _is_tls_scheme_mismatch


def _which_cmd(name: str) -> str | None:
    from aither_platform.resolver import locate_command
    from aither_platform.resolver.known_dirs import user_local_bin

    res = locate_command(name, known_dirs=user_local_bin())
    return res.command[0] if res.found and res.command else None


def _find_spec_safe(name: str) -> Any:
    try:
        return importlib.util.find_spec(name)
    except (ModuleNotFoundError, ValueError):
        return None


def _emit(data: Any, *, as_json: bool = False) -> None:
    if as_json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
    elif isinstance(data, str):
        print(data)
    else:
        print(json.dumps(data, indent=2, ensure_ascii=False))


def _ssl_ctx(url: str) -> ssl.SSLContext | None:
    try:
        from opencopilot.client import _ssl_context_for_url

        return _ssl_context_for_url(url)
    except ImportError:
        from aither_cli.aither_connect import _ssl_context_for_url

        return _ssl_context_for_url(url)


def _http_json_once(
    method: str,
    url: str,
    *,
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 10.0,
) -> tuple[int, Any, BaseException | None]:
    hdrs: dict[str, str] = {
        "Accept": "application/json",
        "User-Agent": "AitherOS-awsh/4.6.2",
    }
    if headers:
        hdrs.update(headers)
    data: bytes | None = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_ctx(url)) as resp:
            raw = resp.read().decode("utf-8", errors="replace").strip()
            body: Any = json.loads(raw) if raw else {"ok": True}
            return resp.status, body, None
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace").strip()
        try:
            body = json.loads(raw) if raw else {"ok": False, "error": str(exc)}
        except ValueError:
            body = {"ok": False, "error": raw[:500] or str(exc)}
        return exc.code, body, exc
    except Exception as exc:
        return 0, {"ok": False, "error": f"{type(exc).__name__}: {exc}", "url": url}, exc


def _aither_cfg_dir() -> str:
    override = os.environ.get("AITHER_HOME_OVERRIDE", "").strip()
    if override:
        return os.path.join(os.path.expanduser(override), ".aither")
    return os.path.expanduser("~/.aither")


def _read_aither_config_dict() -> dict[str, Any]:
    p = os.path.join(_aither_cfg_dir(), "config.json")
    if not os.path.isfile(p):
        return {}
    try:
        data = json.loads(open(p, encoding="utf-8-sig").read())
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _strip_router_suffix(url: Any) -> str:
    cleaned = str(url or "").strip().rstrip("/")
    while cleaned.lower().endswith("/mcp") or cleaned.lower().endswith("/v1"):
        if cleaned.lower().endswith("/mcp"):
            cleaned = cleaned[:-4].rstrip("/")
        elif cleaned.lower().endswith("/v1"):
            cleaned = cleaned[:-3].rstrip("/")
    return cleaned


def _is_local_agent_daemon_url(url: str) -> bool:
    try:
        return urllib.parse.urlparse(url).port == 10001
    except ValueError:
        return False


def _resolve_router_root(explicit_url: str = "") -> str:
    raw = (explicit_url or os.environ.get("AITHER_ROUTER_URL") or os.environ.get("AWROUTER_URL") or "").strip()
    if raw:
        return _strip_router_suffix(raw)
    if not os.environ.get("AITHER_HOME_OVERRIDE", "").strip():
        try:
            from opencopilot.client import probe_router_8150

            res = probe_router_8150("127.0.0.1", 8150, timeout=0.8)
            if res.get("ok") and res.get("base_url"):
                return _strip_router_suffix(res["base_url"])
        except Exception:
            pass
    cfg = _read_aither_config_dict()
    for key in ("gateway_inference_url", "mcp_url", "gateway_api_url", "inference_url", "api_url"):
        cand = _strip_router_suffix(cfg.get(key))
        if not cand or not cand.startswith(("http://", "https://")):
            continue
        if key == "api_url" and _is_local_agent_daemon_url(cand):
            continue
        return cand
    try:
        from plugins.aitheros import _resolve_router_url

        return _strip_router_suffix(_resolve_router_url())
    except Exception:
        return "http://127.0.0.1:8150"


def _router_request(
    method: str,
    path: str,
    *,
    router_url: str = "",
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 10.0,
) -> tuple[int, Any, str]:
    root = _resolve_router_root(router_url)
    url = f"{root}{path}"
    status, body, exc = _http_json_once(method, url, payload=payload, headers=headers, timeout=timeout)
    if (
        status == 0
        and exc is not None
        and _should_retry_alternate_scheme(root, exc, allow_downgrade=(True if router_url else None))
    ):
        alt_root = _alternate_scheme_url(root)
        if alt_root:
            alt_url = f"{alt_root}{path}"
            alt_status, alt_body, _ = _http_json_once(
                method, alt_url, payload=payload, headers=headers, timeout=timeout
            )
            if alt_status != 0:
                return alt_status, alt_body, alt_url
    return status, body, url


def _invoke_main_callable(fn: Any, module_cli: str, binary_names: tuple[str, ...], argv: list[str]) -> int:
    try:
        sig = inspect.signature(fn)
        takes_positional = any(
            p.kind in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.VAR_POSITIONAL,
            )
            for p in sig.parameters.values()
        )
    except (ValueError, TypeError):
        takes_positional = True

    if takes_positional:
        rc = fn(argv)
    else:
        prog = binary_names[0] if binary_names else module_cli
        old_argv = sys.argv
        try:
            sys.argv = [prog, *argv]
            rc = fn()
        finally:
            sys.argv = old_argv
    return int(rc) if isinstance(rc, int) else 0


def _exec_python_or_bin(
    *,
    module_cli: str,
    binary_names: tuple[str, ...],
    argv: list[str],
    install_hint: str,
) -> int:
    mod_top = module_cli.split(".", 1)[0]
    if mod_top in sys.modules or _find_spec_safe(mod_top) is not None:
        mod = None
        try:
            mod = importlib.import_module(module_cli)
        except ImportError:
            mod = None
        if mod is not None:
            fn = getattr(mod, "main", None)
            if callable(fn):
                try:
                    return _invoke_main_callable(fn, module_cli, binary_names, argv)
                except SystemExit as exc:
                    return int(exc.code) if isinstance(exc.code, int) else (1 if exc.code else 0)
                except Exception as exc:
                    print(f"Error running {module_cli}: {exc}", file=sys.stderr)
                    return 1

    for name in binary_names:
        exe = _which_cmd(name)
        if exe:
            proc = subprocess.run([exe, *argv], check=False)
            return int(proc.returncode)

    label = binary_names[0] if binary_names else module_cli
    print(f"Error: {label} is not installed. {install_hint}", file=sys.stderr)
    return 2


def cmd_guard(args: Any) -> int:
    """Run ``opencopilot.guard`` repository / diff security scan."""
    try:
        from opencopilot.guard import run_guard
    except ImportError:
        print("Error: openaw-copilot is not installed. Run: pip install 'openaw-copilot>=0.4.0'", file=sys.stderr)
        return 2

    exit_code, _report, rendered = run_guard(
        getattr(args, "path", "."),
        diff_range=getattr(args, "diff_range", None),
        fmt=getattr(args, "fmt", "text"),
        sarif_path=getattr(args, "sarif_path", None),
        fail_on=getattr(args, "fail_on", "high"),
        llm_url=getattr(args, "llm_url", None),
        llm_model=getattr(args, "llm_model", None) or os.environ.get("AITHER_LLM_MODEL") or "default",
    )
    print(rendered)
    return int(exit_code)


def cmd_shield(args: Any) -> int:
    """Run ``opencopilot.shield`` prompt-injection firewall, redactor, or tool guard."""
    try:
        from opencopilot.shield import run_shield
    except ImportError:
        print("Error: openaw-copilot is not installed. Run: pip install 'openaw-copilot>=0.4.0'", file=sys.stderr)
        return 2

    exit_code, _payload, rendered = run_shield(
        getattr(args, "text", None),
        redact=bool(getattr(args, "redact", False)),
        tool=getattr(args, "tool", None),
        as_json=bool(getattr(args, "as_json", False)),
    )
    print(rendered)
    return int(exit_code)


def _print_bricks_status(report: dict[str, Any]) -> None:
    print(
        f"Aither Cognitive Stack: {report.get('ready_count', 0)}/{report.get('total_count', 0)} ready "
        f"(PyPI: {report.get('pypi_ready_count', 0)}/{report.get('pypi_total_count', 0)})"
    )
    bricks = report.get("bricks") if isinstance(report.get("bricks"), dict) else {}
    for bid, info in bricks.items():
        if not isinstance(info, dict):
            continue
        is_pypi = bool(info.get("pypi_published"))
        mark = "OK  " if info.get("ready") else "MISS"
        origin = "PYPI" if is_pypi else "MONO"
        ver = f" v{info['version']}" if info.get("version") else ""
        cli = f" ({info['cli']})" if info.get("cli") else (" (monorepo/source-only)" if not is_pypi and not info.get("ready") else "")
        print(f"  [{mark}] [{origin}] {bid:11s}{ver}{cli}")
    pypi_ready = int(report.get("pypi_ready_count") or 0)
    pypi_total = int(report.get("pypi_total_count") or 0)
    install_cmd = str(report.get("install_cmd") or "").strip()
    if pypi_ready < pypi_total and install_cmd:
        print(f"PyPI install: {install_cmd}")
    planes = report.get("planes") if isinstance(report.get("planes"), dict) else {}
    if planes:
        print("Planes:")
        for pname, pinfo in planes.items():
            if isinstance(pinfo, dict):
                up = "UP" if pinfo.get("ok") else "DOWN"
                print(f"  - {pname:14s}: {up:4s} ({pinfo.get('url', '')})")


def _normalize_bricks_report(report: dict[str, Any]) -> dict[str, Any]:
    """Supplement PATH discovery with ~/.local/bin (user_local_bin) without mutating upstream metadata."""
    bricks = report.get("bricks")
    if not isinstance(bricks, dict):
        return report
    ready_n = 0
    pypi_ready_n = 0
    pypi_total_n = 0
    for bid, info in bricks.items():
        if not isinstance(info, dict):
            continue
        if not info.get("cli"):
            hit = _which_cmd(bid)
            if hit:
                info["cli"] = hit
                info["ready"] = True
        is_ready = bool(info.get("ready") or info.get("importable") or info.get("cli"))
        info["ready"] = is_ready
        if is_ready:
            ready_n += 1
        if info.get("pypi_published"):
            pypi_total_n += 1
            if is_ready:
                pypi_ready_n += 1
    report["ready_count"] = ready_n
    report["total_count"] = len(bricks)
    report["pypi_ready_count"] = pypi_ready_n
    report["pypi_total_count"] = pypi_total_n
    report["ok"] = ready_n > 0
    return report


def _run_allowed_brick(oc_bricks: Any, args: Any, as_json: bool) -> int:
    """Validate brick against COGNITIVE_BRICKS/BRICK_ALIASES before invoking oc_bricks.run_brick."""
    brick = str(getattr(args, "brick", "") or "").strip().lower()
    action = str(getattr(args, "action", "status") or "status").strip()
    target = str(getattr(args, "target", "") or "").strip()
    aliases = getattr(oc_bricks, "BRICK_ALIASES", {})
    allowed = {spec[0] for spec in getattr(oc_bricks, "COGNITIVE_BRICKS", ())}
    canon = aliases.get(brick, brick) if isinstance(aliases, dict) else brick
    if allowed and canon not in allowed:
        _emit({"ok": False, "brick": brick, "error": f"Unknown or disallowed brick: {brick}"}, as_json=as_json or True)
        return 2
    res = oc_bricks.run_brick(canon, action=action, target=target)
    _emit(res, as_json=as_json or True)
    return 0 if res.get("ok") else 1


def cmd_bricks(args: Any) -> int:
    """Unified cognitive-brick inspector, verifier, and ``adk bricks`` dispatcher."""
    subcmd = getattr(args, "bricks_command", None) or "status"
    as_json = bool(getattr(args, "json", False))

    if subcmd in ("list", "outdated", "upgrade", "rollback", "history", "os", "test"):
        argv = [subcmd]
        if as_json:
            argv.append("--json")
        argv.extend(list(getattr(args, "extra_args", None) or []))
        has_adk_bricks = "adk.bricks" in sys.modules or (
            ("adk" in sys.modules or _find_spec_safe("adk") is not None)
            and _find_spec_safe("adk.bricks") is not None
        )
        if has_adk_bricks:
            try:
                mod_bricks = importlib.import_module("adk.bricks")
                if callable(getattr(mod_bricks, "main", None)):
                    return _exec_python_or_bin(
                        module_cli="adk.bricks",
                        binary_names=(),
                        argv=argv,
                        install_hint="Install awdk (`pip install awdk`) for brick package management.",
                    )
            except ImportError:
                pass
        return _exec_python_or_bin(
            module_cli="adk.cli",
            binary_names=("adk",),
            argv=["bricks", *argv],
            install_hint="Install awdk (`pip install awdk`) for brick package management.",
        )

    try:
        from opencopilot import bricks as oc_bricks
    except ImportError:
        print("Error: openaw-copilot is not installed. Run: pip install 'openaw-copilot>=0.4.0'", file=sys.stderr)
        return 2

    if subcmd in ("status", "probe"):
        no_planes = bool(getattr(args, "no_planes", False))
        report = _normalize_bricks_report(oc_bricks.probe_bricks(probe_planes=not no_planes))
        if as_json:
            _emit(report, as_json=True)
        else:
            _print_bricks_status(report)
        return 0

    if subcmd in ("install-plan", "install_plan"):
        include_opt = bool(getattr(args, "include_optional", False))
        plan = oc_bricks.install_plan()
        if include_opt:
            plan["install_cmd_with_optional"] = oc_bricks.install_command(include_optional=True)
        if as_json:
            _emit(plan, as_json=True)
        else:
            print(f"PyPI install: {plan['install_cmd']}")
            opt_ids = [b["id"] for b in plan.get("optional_monorepo_bricks", [])]
            if opt_ids:
                print(f"Optional monorepo bricks (not on PyPI): {', '.join(opt_ids)}")
        return 0

    if subcmd == "triage":
        target = str(getattr(args, "payload", "") or getattr(args, "target_opt", "") or getattr(args, "target", "") or "")
        if not target and not sys.stdin.isatty():
            target = sys.stdin.read()
        res = oc_bricks.microsec_triage(target, upper_verdict=True)
        if as_json:
            _emit(res, as_json=True)
        else:
            print(f"MicroSec verdict: {res['verdict']} (findings={len(res.get('findings', []))})")
            for f in res.get("findings", []):
                print(f"  - [{f.get('severity', 'high')}] {f.get('rule_id')}: {f.get('matched')}")
        return 0 if res.get("ok") else 1

    if subcmd == "verify":
        goal = str(getattr(args, "goal_opt", "") or getattr(args, "goal", "") or "Verify futures").strip()
        cand_file = str(getattr(args, "candidates_file", "") or "").strip()
        if cand_file:
            try:
                with open(cand_file, encoding="utf-8-sig") as fh:
                    raw_cands = json.loads(fh.read())
            except Exception as exc:
                err = {"ok": False, "error": f"Failed to read candidates file {cand_file}: {exc}"}
                _emit(err, as_json=as_json)
                return 2
        else:
            try:
                raw_cands = json.loads(str(getattr(args, "candidates_json", "[]") or "[]"))
            except ValueError as exc:
                err = {"ok": False, "error": f"Invalid --candidates-json: {exc}"}
                _emit(err, as_json=as_json)
                return 2
        if not isinstance(raw_cands, list) or not raw_cands:
            err = {"ok": False, "error": "Provide non-empty --candidates-json or --candidates-file list"}
            _emit(err, as_json=as_json)
            return 2
        dossier = oc_bricks.verify_futures(
            goal,
            raw_cands,
            cwd=str(getattr(args, "cwd", ".") or "."),
            allow_shell_probes=not bool(getattr(args, "no_shell", False)),
            enable_neurons=not bool(getattr(args, "no_neurons", False)),
            enable_fuzz=bool(getattr(args, "fuzz", False)),
            use_cache=not bool(getattr(args, "no_cache", False)),
        )
        if getattr(args, "tree", False) or not as_json:
            tree = oc_bricks.render_pruning_tree(dossier)
            if as_json:
                dossier["pruning_tree"] = tree
                _emit(dossier, as_json=True)
            else:
                print(tree)
        else:
            _emit(dossier, as_json=True)
        return 0 if dossier.get("ok", True) else 1

    if subcmd == "attest":
        att = oc_bricks.attest_latest_receipt(ledger_path=getattr(args, "ledger", None))
        if as_json:
            _emit(att, as_json=True)
        elif att.get("ok"):
            print(att.get("summary") or att.get("markdown") or json.dumps(att))
        else:
            print(f"Error: {att.get('error', 'attestation failed')}", file=sys.stderr)
        return 0 if att.get("ok") else 1

    if subcmd == "receipts":
        rec = oc_bricks.list_receipts(limit=int(getattr(args, "limit", 20) or 20))
        _emit(rec, as_json=as_json)
        return 0 if rec.get("ok") else 1

    if subcmd == "run":
        return _run_allowed_brick(oc_bricks, args, as_json)

    print(f"Unknown bricks subcommand: {subcmd}", file=sys.stderr)
    return 2


def _build_awrouter_argv(subcmd: str, args: Any) -> list[str]:
    argv = [subcmd]
    if subcmd == "resolve":
        argv.append(str(args.model))
        if getattr(args, "tier", None):
            argv.extend(["--tier", str(args.tier)])
        if getattr(args, "thinking", False):
            argv.append("--thinking")
        if getattr(args, "requires", None):
            argv.extend(["--requires", *[str(x) for x in args.requires]])
        if getattr(args, "prompt_chars", None) is not None:
            argv.extend(["--prompt-chars", str(args.prompt_chars)])
        if getattr(args, "cost_weight", None) is not None:
            argv.extend(["--cost-weight", str(args.cost_weight)])
        if getattr(args, "latency_weight", None) is not None:
            argv.extend(["--latency-weight", str(args.latency_weight)])
        if getattr(args, "priority", None):
            argv.extend(["--priority", str(args.priority)])
    elif subcmd == "fit":
        argv.extend(["--prompt-chars", str(args.prompt_chars), "--window", str(args.window)])
        if getattr(args, "output", None) is not None:
            argv.extend(["--output", str(args.output)])
    elif subcmd == "serve":
        if getattr(args, "host", None):
            argv.extend(["--host", str(args.host)])
        if getattr(args, "port", None) is not None:
            argv.extend(["--port", str(args.port)])
        if getattr(args, "max_priority", None):
            argv.extend(["--max-priority", str(args.max_priority)])
        if getattr(args, "forward", False):
            argv.append("--forward")
        if getattr(args, "timeout", None) is not None:
            argv.extend(["--timeout", str(args.timeout)])

    if subcmd in ("resolve", "backends", "serve"):
        if getattr(args, "config", None):
            argv.extend(["--config", str(args.config)])
        if getattr(args, "enable_lumo", False):
            argv.append("--enable-lumo")
    if getattr(args, "json", False) and subcmd in ("resolve", "backends"):
        argv.append("--json")
    return argv


def cmd_router(args: Any) -> int:
    """Inspect :8150 Aither Router (HTTP/HTTPS) or delegate to ``awrouter`` / ``adk router``."""
    subcmd = getattr(args, "router_command", None) or "health"
    as_json = bool(getattr(args, "json", False))
    router_url = str(getattr(args, "router_url", "") or "").strip()

    if subcmd in ("resolve", "backends", "fit", "serve", "self-test"):
        return _exec_python_or_bin(
            module_cli="awrouter.cli",
            binary_names=("awrouter", "aither-router"),
            argv=_build_awrouter_argv(subcmd, args),
            install_hint="Run: pip install awrouter",
        )

    if subcmd in ("up", "connect", "calibrate"):
        extra = list(getattr(args, "adk_args", None) or [])
        return _exec_python_or_bin(
            module_cli="adk.cli",
            binary_names=("adk",),
            argv=["router", subcmd, *extra],
            install_hint="Run: pip install awdk",
        )

    if subcmd == "discover":
        found: list[dict[str, Any]] = []
        try:
            from opencopilot.client import probe_router_8150

            hosts = ["127.0.0.1"]
            mesh_host = os.environ.get("AITHER_MESH_ROUTER_HOST", "").strip()
            if mesh_host and mesh_host not in hosts:
                hosts.append(mesh_host)
            for h in hosts:
                res = probe_router_8150(h, 8150, timeout=0.8)
                found.append({"host": h, **res})
        except Exception as exc:
            found.append({"host": "127.0.0.1", "ok": False, "error": str(exc)})
        out = {"ok": any(item.get("ok") for item in found), "endpoints": found}
        if as_json:
            _emit(out, as_json=True)
        else:
            for item in found:
                state = "LIVE" if item.get("ok") else "DOWN"
                print(f"[{state}] {item.get('base_url') or item.get('url')} ({item.get('service', '')})")
        return 0 if out["ok"] else 1

    if subcmd in ("policy", "usage"):
        path = "/v1/fusion/policy" if subcmd == "policy" else "/v1/fusion/usage"
        status, body, url = _router_request("GET", path, router_url=router_url, timeout=10.0)
        if status == 0 or status >= 400:
            _emit({"ok": False, "status": status, "url": url, "error": body}, as_json=as_json)
            return 1
        _emit(body, as_json=as_json)
        return 0

    if subcmd == "bricks":
        status, body, _url = _router_request("GET", "/v1/fusion/cognitive-stack", router_url=router_url, timeout=3.0)
        if 200 <= status < 300 and isinstance(body, dict) and body.get("ok") and isinstance(body.get("bricks"), dict):
            _emit(body, as_json=as_json)
            return 0
        try:
            from opencopilot.bricks import probe_bricks

            report = probe_bricks(probe_planes=True)
            _emit(report, as_json=as_json)
            return 0 if report.get("ok", True) is not False else 1
        except Exception as exc:
            _emit({"ok": False, "error": str(exc)}, as_json=as_json)
            return 1

    if subcmd == "posture":
        try:
            from plugins import aitheros as aitheros_plugin

            raw = aitheros_plugin._handle_router(
                {"action": "posture", **({"router_url": router_url} if router_url else {})}
            )
            parsed = json.loads(raw)
            _emit(parsed, as_json=as_json)
            return 0 if (isinstance(parsed, dict) and parsed.get("ok", True) is not False) else 1
        except Exception as exc:
            _emit({"ok": False, "error": str(exc)}, as_json=as_json)
            return 1

    if subcmd == "models":
        status, body, url = _router_request("GET", "/v1/models", router_url=router_url, timeout=10.0)
        if status == 0 or status >= 400:
            _emit({"ok": False, "status": status, "url": url, "error": body}, as_json=as_json)
            return 1
        items = body.get("data") if isinstance(body, dict) and isinstance(body.get("data"), list) else []
        if as_json:
            _emit({"ok": True, "url": url, "count": len(items), "data": items}, as_json=True)
        else:
            print(f"Aither Router models ({len(items)}) via {url}:")
            for m in items[:40]:
                if isinstance(m, dict):
                    print(f"  - {m.get('id')}")
        return 0

    if subcmd == "status":
        h_status, h_body, h_url = _router_request("GET", "/health", router_url=router_url, timeout=4.0)
        m_status, m_body, _ = _router_request("GET", "/v1/models", router_url=router_url, timeout=6.0)
        b_status, b_body, _ = _router_request("GET", "/llm/backends/snapshot", router_url=router_url, timeout=4.0)
        model_count = len(m_body.get("data") or []) if isinstance(m_body, dict) and isinstance(m_body.get("data"), list) else 0
        out = {
            "ok": 200 <= h_status < 300,
            "url": h_url,
            "health": h_body,
            "model_count": model_count,
            "models_status": m_status,
            "backends_snapshot_status": b_status,
            "backends": b_body if 200 <= b_status < 300 else None,
            "awrouter_installed": _find_spec_safe("awrouter") is not None or bool(_which_cmd("awrouter")),
        }
        _emit(out, as_json=as_json)
        return 0 if out["ok"] else 1

    # Default: health
    status, body, url = _router_request("GET", "/health", router_url=router_url, timeout=4.0)
    ok = (200 <= status < 300) and (not isinstance(body, dict) or body.get("ok", True) is not False)
    out = {**(body if isinstance(body, dict) else {"body": body}), "ok": ok, "http_status": status, "url": url}
    if as_json:
        _emit(out, as_json=True)
    else:
        state = "HEALTHY" if ok else f"UNREACHABLE (status={status})"
        svc = out.get("service") or "aither-router"
        print(f"Aither Router [{state}] {url} ({svc})")
    return 0 if ok else 1


def _resolve_fusion_bearer() -> str:
    try:
        from plugins.aitheros import _resolve_aither_bearer

        tok = _resolve_aither_bearer(
            ("AITHER_AUTH_TOKEN", "AITHER_ACCESS_TOKEN", "AITHER_GATEWAY_TOKEN", "AITHER_API_KEY"),
            include_gateway_token_file=False,
        )
        if tok:
            return tok
    except Exception:
        pass
    for env_k in ("AITHER_AUTH_TOKEN", "AITHER_ACCESS_TOKEN", "AITHER_GATEWAY_TOKEN", "AITHER_API_KEY"):
        val = os.environ.get(env_k, "").strip()
        if val and not val.startswith("aither_root_local"):
            return val
    aither_dir = _aither_cfg_dir()
    sb_path = os.path.join(aither_dir, "session-bearer")
    if os.path.isfile(sb_path):
        try:
            tok = open(sb_path, encoding="utf-8-sig").read().strip()
            if tok and not tok.startswith("aither_root_local"):
                return tok
        except Exception:
            pass
    auth_path = os.path.join(aither_dir, "auth.json")
    if os.path.isfile(auth_path):
        try:
            raw = json.loads(open(auth_path, encoding="utf-8-sig").read())
            if isinstance(raw, dict):
                for k in ("access_token", "token", "gateway_token", "api_key", "bearer"):
                    v = str(raw.get(k) or "").strip()
                    if v and not v.startswith("aither_root_local"):
                        return v
                profs = raw.get("profiles") if isinstance(raw.get("profiles"), dict) else {}
                order = [
                    raw.get("active_profile"),
                    "portal",
                    "cloud",
                    "api.aitherium.com",
                    "idp.aitherium.com",
                    "mcp.aitherium.com",
                    "gateway.aitherium.com",
                ] + list(profs.keys())
                for pname in order:
                    pobj = profs.get(pname) if isinstance(pname, str) and pname != "local" else None
                    if isinstance(pobj, dict):
                        for k in ("access_token", "token", "gateway_token", "api_key", "bearer"):
                            v = str(pobj.get(k) or "").strip()
                            if v and not v.startswith("aither_root_local"):
                                return v
        except Exception:
            pass
    cfg = _read_aither_config_dict()
    for k in ("api_key", "access_token", "token"):
        v = str(cfg.get(k) or "").strip()
        if v and not v.startswith("aither_root_local"):
            return v
    return ""


def _fusion_headers(args: Any) -> dict[str, str]:
    hdrs: dict[str, str] = {}
    tenant = str(getattr(args, "tenant", "") or "").strip()
    workspace = str(getattr(args, "workspace", "") or "").strip()
    if tenant:
        hdrs["X-Tenant-Id"] = tenant
    if workspace:
        hdrs["X-Workspace-Id"] = workspace
    tok = _resolve_fusion_bearer()
    if tok:
        hdrs["Authorization"] = f"Bearer {tok}"
    return hdrs


def cmd_fusion(args: Any) -> int:
    """Operate AitherOS Fusion presets, policy, usage, setup, keys, and runs over :8150 / ``adk fusion``."""
    subcmd = getattr(args, "fusion_command", None) or "status"
    as_json = bool(getattr(args, "json", False))
    router_url = str(getattr(args, "router_url", "") or "").strip()
    hdrs = _fusion_headers(args)

    if subcmd in ("status", "setup", "set", "key"):
        import shlex as _shlex
        from aither_cli.cli_fusion_command import run_fusion_command

        if subcmd == "status":
            arg_str = "status"
        elif subcmd == "setup":
            arg_str = "setup"
        elif subcmd == "set":
            tier = str(getattr(args, "tier", "") or "").strip()
            binding = str(getattr(args, "binding", "") or "").strip()
            arg_str = f"set {_shlex.quote(tier)} {_shlex.quote(binding)}"
        else:
            prov = str(getattr(args, "provider", "") or "").strip()
            from_file = str(getattr(args, "from_file", "") or "").strip()
            arg_str = f"key {_shlex.quote(prov)}" + (f" --from-file {_shlex.quote(from_file)}" if from_file else "")

        res = run_fusion_command(arg_str, emit=(lambda _m: None) if as_json else print, sync_router=True)
        if as_json:
            _emit(res, as_json=True)
        return 0 if res.get("ok") else 1

    if subcmd == "presets":
        status, body, url = _router_request(
            "GET", "/v1/fusion/presets", router_url=router_url, headers=hdrs or None, timeout=10.0
        )
        if status == 0 or status >= 400:
            _emit({"ok": False, "status": status, "url": url, "error": body}, as_json=as_json)
            return 2 if status == 0 else 1
        _emit(body, as_json=as_json)
        return 0

    if subcmd == "policy":
        updates: dict[str, Any] = {}
        preset = str(getattr(args, "preset", "") or "").strip().lower()
        if preset:
            updates["preset"] = preset
        if getattr(args, "allow_cloud_egress", None) is not None:
            updates["allow_cloud_egress"] = bool(args.allow_cloud_egress)
        if getattr(args, "max_task_usd", None) is not None:
            updates["max_task_usd"] = float(args.max_task_usd)
        if getattr(args, "daily_cap_usd", None) is not None:
            updates["daily_cap_usd"] = float(args.daily_cap_usd)
        method = "PUT" if updates else "GET"
        status, body, url = _router_request(
            method,
            "/v1/fusion/policy",
            router_url=router_url,
            payload=updates if updates else None,
            headers=hdrs or None,
            timeout=15.0,
        )
        if status == 0 or status >= 400:
            _emit({"ok": False, "status": status, "url": url, "error": body}, as_json=as_json)
            return 2 if status == 0 else 1
        _emit(body, as_json=as_json)
        return 0

    if subcmd == "usage":
        status, body, url = _router_request(
            "GET", "/v1/fusion/usage", router_url=router_url, headers=hdrs or None, timeout=10.0
        )
        if status == 0 or status >= 400:
            _emit({"ok": False, "status": status, "url": url, "error": body}, as_json=as_json)
            return 2 if status == 0 else 1
        _emit(body, as_json=as_json)
        return 0

    if subcmd == "run":
        task = str(getattr(args, "task", "") or "").strip()
        if not task:
            _emit({"ok": False, "error": "Missing required task prompt"}, as_json=as_json)
            return 2
        mode = str(getattr(args, "mode", "code_edit") or "code_edit").strip().lower()
        preset = str(getattr(args, "preset", "sovereign") or "sovereign").strip().lower()
        cwd = os.path.abspath(str(getattr(args, "cwd", ".") or "."))
        budget_s = float(getattr(args, "budget_seconds", 600.0) or 600.0)

        if mode in ("research", "writing", "legal_research", "legal"):
            try:
                from plugins.aitheros import _handle_fusion

                raw = _handle_fusion(
                    {
                        "task": task,
                        "preset": preset,
                        "mode": mode,
                        "workspace_dir": cwd,
                        "budget_seconds": budget_s,
                    }
                )
                parsed = json.loads(raw)
                _emit(parsed, as_json=as_json)
                return 0 if parsed.get("ok", True) is not False else 1
            except Exception as exc:
                _emit({"ok": False, "error": str(exc)}, as_json=as_json)
                return 1

        payload = {
            "task": task,
            "preset": preset,
            "mode": mode,
            "workspace_dir": cwd,
            "budget_seconds": budget_s,
        }
        status, body, url = _router_request(
            "POST",
            "/v1/fusion/run",
            router_url=router_url,
            payload=payload,
            headers=hdrs or None,
            timeout=min(max(budget_s, 30.0), 600.0),
        )
        if status == 0 or status >= 400:
            # Optional fallback to `adk fusion run` if :8150 Fusion endpoint is unavailable
            if (
                status == 0
                or status in (404, 405, 501, 502, 503)
                or bool(getattr(args, "harness_url", ""))
            ):
                has_adk_mod = "adk" in sys.modules or _find_spec_safe("adk") is not None
                if has_adk_mod or _which_cmd("adk"):
                    adk_argv = ["fusion"]
                    if router_url:
                        adk_argv.extend(["--router-url", router_url])
                    if getattr(args, "harness_url", ""):
                        adk_argv.extend(["--harness-url", str(args.harness_url)])
                    if getattr(args, "tenant", ""):
                        adk_argv.extend(["--tenant", str(args.tenant)])
                    if getattr(args, "workspace", ""):
                        adk_argv.extend(["--workspace", str(args.workspace)])
                    if as_json:
                        adk_argv.append("--json")
                    adk_argv.extend([
                        "run",
                        task,
                        "--preset",
                        preset,
                        "--mode",
                        mode if mode in ("code_edit", "qa") else "code_edit",
                        "--cwd",
                        cwd,
                        "--budget-seconds",
                        str(budget_s),
                    ])
                    return _exec_python_or_bin(
                        module_cli="adk.cli",
                        binary_names=("adk",),
                        argv=adk_argv,
                        install_hint="Install awdk (`pip install awdk`).",
                    )
            _emit({"ok": False, "status": status, "url": url, "error": body}, as_json=as_json)
            return 2 if status == 0 else 1
        _emit(body, as_json=as_json)
        return 0 if (not isinstance(body, dict) or body.get("ok", True) is not False) else 1

    print(f"Unknown fusion subcommand: {subcmd}", file=sys.stderr)
    return 2


def _build_adk_solve_argv(args: Any, prompt_text: str, *, as_json: bool) -> list[str]:
    adk_argv = ["solve"]
    if prompt_text:
        adk_argv.append(prompt_text)
    if getattr(args, "fusion", False):
        adk_argv.append("--fusion")
    for flag, attr in (
        ("--work-dir", "cwd"),
        ("--env", "env"),
        ("--preset", "preset"),
        ("--root", "root"),
        ("--task", "task"),
        ("--goal", "goal"),
        ("--test-cmd", "test_cmd"),
        ("--test-timeout", "test_timeout"),
        ("--game", "game"),
        ("--seed", "seed"),
        ("--env-dir", "env_dir"),
        ("--spec", "spec"),
        ("--mode", "mode"),
        ("--prism", "prism"),
        ("--budget", "budget"),
        ("--backend", "backend"),
    ):
        val = getattr(args, attr, None)
        if val is not None:
            adk_argv.extend([flag, str(val)])
    if as_json:
        adk_argv.append("--json")
    return adk_argv


def cmd_solve(args: Any) -> int:
    """Solve a prompt via :8362 ``POST /solve`` or delegate to ``adk solve``."""
    use_adk = (
        bool(getattr(args, "adk", False))
        or bool(getattr(args, "env", None))
        or bool(getattr(args, "fusion", False))
    )
    prompt_text = str(getattr(args, "prompt", "") or "").strip()
    as_json = bool(getattr(args, "json", False))

    if use_adk:
        return _exec_python_or_bin(
            module_cli="adk.cli",
            binary_names=("adk",),
            argv=_build_adk_solve_argv(args, prompt_text, as_json=as_json),
            install_hint="Install awdk (`pip install awdk`) to run `adk solve`.",
        )

    if not prompt_text:
        print("Usage: awsh solve <prompt> [options]  (or: awsh solve --env <env> ...)", file=sys.stderr)
        return 2

    awsh_url = str(getattr(args, "awsh_url", "") or "").strip().rstrip("/")
    timeout_s = max(10, min(600, int(getattr(args, "timeout", 90) or 90)))
    cwd_val = os.path.abspath(str(getattr(args, "cwd", None) or os.getcwd()))
    harness_val = str(getattr(args, "harness", "awdk") or "awdk")

    payload: dict[str, Any] = {
        "prompt": prompt_text,
        "cwd": cwd_val,
        "harness": harness_val,
        "timeout": timeout_s,
    }
    if getattr(args, "model_profile", None):
        payload["model_profile"] = str(args.model_profile)
    if getattr(args, "verify_cmd", None):
        payload["verify_cmd"] = str(args.verify_cmd)

    try:
        from plugins import aitheros as aitheros_plugin

        base = awsh_url or aitheros_plugin._AWSH_URL()
        tok = aitheros_plugin._awsh_bearer()
    except Exception:
        base = awsh_url or os.environ.get("AITHER_AWSH_URL", "").strip().rstrip("/") or "http://127.0.0.1:8362"
        tok = (os.environ.get("AWSH_TOKEN") or os.environ.get("AITHER_HARNESS_TOKEN") or "").strip()

    hdrs = {"Authorization": f"Bearer {tok}"} if tok else None
    solve_url = f"{base}/solve"
    status, body, _exc = _http_json_once(
        "POST", solve_url, payload=payload, headers=hdrs, timeout=float(timeout_s + 15)
    )
    if status in (404, 405, 501):
        try:
            from plugins import aitheros as aitheros_plugin

            raw = aitheros_plugin._handle_awsh(
                {
                    "action": "solve",
                    "awsh_url": base,
                    "skip_direct_solve": True,
                    "prompt": prompt_text,
                    "cwd": cwd_val,
                    "harness": harness_val,
                    "timeout": timeout_s,
                    **({"model_profile": args.model_profile} if getattr(args, "model_profile", None) else {}),
                    **({"verify_cmd": args.verify_cmd} if getattr(args, "verify_cmd", None) else {}),
                }
            )
            parsed = json.loads(raw)
            _emit(parsed, as_json=as_json)
            return 0 if parsed.get("ok", True) is not False else 1
        except Exception as exc:
            _emit({"ok": False, "error": str(exc)}, as_json=as_json)
            return 1

    if status == 0 and not awsh_url:
        has_adk_mod = "adk" in sys.modules or _find_spec_safe("adk") is not None
        if has_adk_mod or _which_cmd("adk"):
            adk_argv = ["solve", prompt_text, "--fusion", "--work-dir", cwd_val]
            if getattr(args, "preset", None):
                adk_argv.extend(["--preset", str(args.preset)])
            if as_json:
                adk_argv.append("--json")
            return _exec_python_or_bin(
                module_cli="adk.cli",
                binary_names=("adk",),
                argv=adk_argv,
                install_hint="Install awdk (`pip install awdk`).",
            )

    if status == 0 or status >= 400:
        _emit({"ok": False, "status": status, "url": solve_url, "error": body}, as_json=as_json)
        return 2 if status == 0 else 1

    _emit(body, as_json=as_json)
    return 0 if (not isinstance(body, dict) or body.get("ok", True) is not False) else 1
