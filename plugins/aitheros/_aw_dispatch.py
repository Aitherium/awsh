"""Table-driven native ``aw*`` ecosystem brick dispatcher for ``plugins/aitheros``.

Keeps ``plugins/aitheros/__init__.py`` compact while exposing verified CLI/HTTP contracts across
the core cognitive bricks (``awgraph``, ``awgit``, ``awm``, ``awrepl``, ``awrecurse``, ``awrise``,
``awpredict``, ``awmodel``, ``awneuron``, ``awharness``, ``awengine``, ``awflow``, ``awgov``,
``awwall``, ``awtoll``, ``awrun``, ``awseal``, ``awdive``, ``microsec``, ``prospector``, ``bricks``)
and the full Aitherium ecosystem (security, runtime, memory, cognition, comms, net-mesh, agent-ux,
storage, web-info, senses, devtools, ml-eval) through the single narrow-waist ``aither_aw`` tool.
"""

from __future__ import annotations

import ast
import importlib.metadata
import importlib.util
import json
import os
import shutil
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from plugins.aitheros._opencopilot_compat import (
    BRICK_ALIASES,
    COGNITIVE_BRICKS,
    attest_latest_receipt,
    format_receipt_attestation,
    install_command,
    install_plan,
    microsec_triage,
    probe_bricks,
    render_future_pruning_tree,
    run_brick,
)

_ALLOWED_COGNITIVE_BRICK_IDS: frozenset[str] = frozenset(spec[0] for spec in COGNITIVE_BRICKS)


@dataclass(frozen=True)
class AwDispatchDeps:
    """Runtime callbacks bound at call time from ``plugins.aitheros`` (preserves test monkeypatching)."""

    cli_exec: Callable[..., dict[str, Any]]
    http_json: Callable[..., dict[str, Any]]
    verify_futures: Callable[..., dict[str, Any]]
    mcts_verify: Callable[..., dict[str, Any]]
    resolve_wm_url: Callable[[Any], str]
    aither_home: Callable[[], str]


@dataclass(frozen=True)
class EcosystemBrickSpec:
    """Read-only descriptor for an installable Aitherium ``aw*`` ecosystem brick."""

    layer: str
    binary: str
    module_fallback: str
    default_action: str
    allowed_actions: tuple[str, ...]
    json_actions: frozenset[str] = frozenset()
    json_before_subcmd: bool = False


#: Strict allowlist of registered Aitherium ecosystem bricks (no arbitrary binary execution).
ECOSYSTEM_BRICKS: dict[str, EcosystemBrickSpec] = {
    # Security plane
    "awdit": EcosystemBrickSpec("security", "awdit", "awdit.cli", "verify", ("verify", "tail", "append"), frozenset({"verify"})),
    "awiam": EcosystemBrickSpec("security", "awiam", "awiam.cli", "list", ("list", "resolve", "add", "deactivate", "issue", "revoke")),
    "awbac": EcosystemBrickSpec("security", "awbac", "awbac.cli", "check", ("check", "explain")),
    "awpermit": EcosystemBrickSpec("security", "awpermit", "awpermit.cli", "verify", ("verify", "mint", "keyset", "request")),
    "awblackbox": EcosystemBrickSpec("security", "awblackbox", "awblackbox.cli", "status", ("status", "verify", "replay", "ci-gate", "capture")),
    # Runtime plane
    "awpool": EcosystemBrickSpec("runtime", "awpool", "awpool.cli", "status", ("status", "peers", "pick", "posture", "warm", "park"), frozenset({"status", "peers", "pick"})),
    "awcap": EcosystemBrickSpec("runtime", "awcap", "awcap.cli", "doctor", ("doctor", "check", "index", "scaffold")),
    "awedgerunner": EcosystemBrickSpec("runtime", "awedgerunner", "awedgerunner.cli", "targets", ("targets", "pool", "consent", "lease", "credit")),
    "awact": EcosystemBrickSpec("runtime", "awact", "awact.cli", "doctor", ("doctor", "evaluate", "triage", "workflow")),
    "awboot": EcosystemBrickSpec("runtime", "awboot", "awboot.cli", "doctor", ("doctor", "host", "image", "events"), frozenset({"doctor", "host", "image", "events"}), json_before_subcmd=True),
    "awrouter": EcosystemBrickSpec("runtime", "awrouter", "awrouter.cli", "backends", ("backends", "resolve", "fit", "bricks", "self-test")),
    # Memory & Knowledge plane
    "awbrain": EcosystemBrickSpec("memory", "awbrain", "awbrain.cli", "status", ("status", "ask", "harvest", "verify", "trace", "connect"), frozenset({"status", "ask", "verify", "trace"}), json_before_subcmd=True),
    "awindex": EcosystemBrickSpec("memory", "awindex", "awindex.cli", "search", ("resolve", "search", "show", "neighbours", "check")),
    "awkno": EcosystemBrickSpec("memory", "awkno", "awkno.cli", "list", ("list", "search", "guide", "law", "doctor", "apropos", "topic"), frozenset({"list", "search", "guide", "law"})),
    # Cognition plane
    "awprism": EcosystemBrickSpec("cognition", "awprism", "awprism.cli", "health", ("diagnose", "health"), frozenset({"diagnose", "health"}), json_before_subcmd=True),
    "awdecide": EcosystemBrickSpec("cognition", "awdecide", "awdecide.cli", "reliability", ("reliability", "ask", "resolve")),
    "awdelphi": EcosystemBrickSpec("cognition", "awdelphi", "awdelphi.cli", "list", ("list", "status", "show", "run", "cancel", "self-test"), frozenset({"list", "status", "show", "run", "cancel"})),
    "awprove": EcosystemBrickSpec("cognition", "awprove", "awprove.cli", "self-test", ("self-test", "check", "run", "pin")),
    "awreason": EcosystemBrickSpec("cognition", "awreason", "awreason.cli", "health", ("health", "stats", "ask", "sessions", "session", "tree"), frozenset({"health", "stats", "ask", "sessions", "session", "tree"}), json_before_subcmd=True),
    # Comms plane
    "awmail": EcosystemBrickSpec("comms", "awmail", "awmail.cli", "doctor", ("doctor", "inbox", "send", "reply")),
    "awsuite": EcosystemBrickSpec("comms", "awsuite", "awsuite.cli", "doctor", ("doctor", "tools", "auth", "mail", "drive", "cal", "docs", "sheets")),
    "awcrowd": EcosystemBrickSpec("comms", "awcrowd", "awcrowd.cli", "sources", ("sources", "query", "aggregate", "decide", "export")),
    "awdiscourse": EcosystemBrickSpec("comms", "awdiscourse", "awdiscourse.cli", "info", ("info", "search", "latest", "categories", "topic", "draft-reply", "self-test")),
    "awstream": EcosystemBrickSpec("comms", "awstream", "awstream.cli", "status", ("doctor", "status", "scene", "hud")),
    "awdeck": EcosystemBrickSpec("comms", "awdeck", "awdeck.cli", "doctor", ("doctor", "render", "self-test")),
    "awdiscord": EcosystemBrickSpec("comms", "awdiscord", "awdiscord.cli", "doctor", ("doctor", "plugins", "whoami")),
    # Net & Mesh plane
    "awtunnel": EcosystemBrickSpec("net-mesh", "awtunnel", "awtunnel.cli", "status", ("validate", "status", "check"), frozenset({"validate", "status"})),
    "awnet": EcosystemBrickSpec("net-mesh", "awnet", "awnet.cli", "list", ("check", "list", "get"), frozenset({"check", "list", "get"})),
    "awport": EcosystemBrickSpec("net-mesh", "awport", "awport.cli", "ls", ("ls", "verify", "firewall-status", "firewall-rules", "mesh-ip"), frozenset({"ls", "verify", "firewall-status", "mesh-ip"})),
    "awnest": EcosystemBrickSpec("net-mesh", "awnest", "awnest.cli", "challenge", ("challenge", "verify", "gate", "alignment")),
    "awnode": EcosystemBrickSpec("net-mesh", "awnode", "awnode.cli", "status", ("status", "presence", "doctor"), frozenset({"doctor"})),
    "awrelay": EcosystemBrickSpec("net-mesh", "awrelay", "awrelay.cli", "inbox", ("inbox", "channels", "presence", "history", "search", "send", "unread", "signing-keygen"), frozenset({"inbox", "channels", "presence", "history", "search", "unread"}), json_before_subcmd=True),
    "awlert": EcosystemBrickSpec("net-mesh", "awlert", "awlert.cli", "status", ("status", "verify", "tail"), frozenset({"status", "verify"})),
    # Agent UX plane
    "awask": EcosystemBrickSpec("agent-ux", "awask", "awask.entry", "list", ("list", "show", "answer", "ask", "cancel"), frozenset({"list"})),
    "awfocus": EcosystemBrickSpec("agent-ux", "awfocus", "awfocus.cli", "list", ("list", "search", "ask"), frozenset({"list", "search"})),
    "awsettings": EcosystemBrickSpec("agent-ux", "awsettings", "awsettings.cli", "status", ("status", "list", "get", "set", "domains", "antigravity", "preflight")),
    "awspace": EcosystemBrickSpec("agent-ux", "awspace", "awspace.cli", "doctor", ("doctor", "templates", "verify", "card")),
    "awsprite": EcosystemBrickSpec("agent-ux", "awsprite", "awsprite.cli", "status", ("status", "list", "knowledge", "talk", "teach", "export"), frozenset({"status", "list", "knowledge"}), json_before_subcmd=True),
    "awnboard": EcosystemBrickSpec("agent-ux", "awnboard", "awnboard.cli", "list", ("list", "history", "hash", "read")),
    # Storage plane
    "awstorage": EcosystemBrickSpec("storage", "awstorage", "awstorage.cli", "inventory", ("inventory", "scan", "diff", "audit", "suggest", "whoami")),
    "awshare": EcosystemBrickSpec("storage", "awshare", "awshare.cli", "doctor", ("doctor", "inspect", "publish", "fetch", "dedupe", "snapshot", "restore")),
    "awrecover": EcosystemBrickSpec("storage", "awrecover", "awrecover.cli", "list", ("doctor", "list", "verify", "history", "find", "remote-list")),
    "awrtifact": EcosystemBrickSpec("storage", "awrtifact", "awrtifact.cli", "verify", ("verify", "plan")),
    "awpack": EcosystemBrickSpec("storage", "awpack", "awpack.cli", "list", ("list", "search", "show", "verify")),
    # Web & Info plane
    "awfind": EcosystemBrickSpec("web-info", "awfind", "awfind.cli", "q", ("q", "find", "deep", "contents", "similar", "answer", "providers", "stats"), frozenset({"q", "find", "deep", "contents", "similar", "answer", "providers", "stats"}), json_before_subcmd=True),
    "awbrowse": EcosystemBrickSpec("web-info", "awbrowse", "awbrowse.cli", "get", ("get", "shot", "open", "observe", "act", "console", "network", "close", "sessions", "state", "doctor")),
    "awresearch": EcosystemBrickSpec("web-info", "awresearch", "awresearch.cli", "ask", ("ask", "run", "research")),
    "awclassify": EcosystemBrickSpec("web-info", "awclassify", "awclassify.cli", "classify", ("classify", "taxonomy"), frozenset({"classify", "taxonomy"})),
    "awmine": EcosystemBrickSpec("web-info", "awmine", "awmine.cli", "report", ("report", "run", "export", "merge", "share"), frozenset({"report"})),
    "awgather": EcosystemBrickSpec("web-info", "awgather", "awgather.cli", "list", ("list", "show", "create", "rsvp", "cancel", "link", "sync", "tick"), frozenset({"list", "show", "sync", "tick", "create", "rsvp", "cancel"})),
    "awtax": EcosystemBrickSpec("web-info", "awtax", "awtax.cli", "parse", ("parse", "inspect")),
    # Senses plane
    "awvision": EcosystemBrickSpec("senses", "awvision", "awvision.cli", "describe", ("describe", "ask", "compare", "see")),
    "awscreen": EcosystemBrickSpec("senses", "awscreen", "awscreen.cli", "state", ("state", "find"), frozenset({"state"})),
    "awvoice": EcosystemBrickSpec("senses", "awvoice", "awvoice.cli", "voices", ("voices", "say", "verify")),
    "awcams": EcosystemBrickSpec("senses", "awcams", "awcams.cli", "cameras", ("cameras", "events", "config")),
    "awmusic": EcosystemBrickSpec("senses", "awmusic", "awmusic.cli", "health", ("health", "library"), frozenset({"library"})),
    "awavatar": EcosystemBrickSpec("senses", "awavatar", "awavatar.cli", "forge-catalog", ("forge-catalog", "check-local", "validate-spec", "validate-world", "validate-pack", "validate-presence")),
    "awexpress": EcosystemBrickSpec("senses", "awexpress", "awexpress.cli", "list", ("list", "pick")),
    "awxr": EcosystemBrickSpec("senses", "awxr", "awxr.cli", "doctor", ("doctor", "status", "hud")),
    # Devtools & ML-Eval planes
    "awreport": EcosystemBrickSpec("devtools", "awreport", "awreport.cli", "verify", ("verify", "bug", "feature", "feedback")),
    "awpatch": EcosystemBrickSpec("devtools", "awpatch", "awpatch.cli", "status", ("status", "verify", "microsec-scan")),
    "awbench": EcosystemBrickSpec("devtools", "awbench", "awbench.cli", "doctor", ("doctor", "items", "run", "compare")),
    "awscope": EcosystemBrickSpec("devtools", "awscope", "awscope.cli", "tree", ("tree", "check", "path", "member", "link"), frozenset({"tree", "check", "path"}), json_before_subcmd=True),
    "awplay": EcosystemBrickSpec("devtools", "awplay", "awplay.cli", "doctor", ("doctor", "probe")),
    "awrena": EcosystemBrickSpec("devtools", "awrena", "awrena.cli", "judge", ("judge",)),
    "awembed": EcosystemBrickSpec("ml-eval", "awembed", "awembed.cli", "probe", ("probe", "eval", "compare", "corpus")),
    "awswarm": EcosystemBrickSpec("ml-eval", "awswarm", "awswarm.cli", "verify", ("verify", "assess", "needed"), frozenset({"verify", "assess", "needed"}), json_before_subcmd=True),
    "awevolve": EcosystemBrickSpec("ml-eval", "awevolve", "awevolve.cli", "status", ("status", "check", "lineage", "run")),
    "awgym": EcosystemBrickSpec("ml-eval", "awgym", "awgym.cli", "status", ("status", "score")),
}


def _parse_json_list_arg(raw: Any) -> list[Any] | None:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    return raw if isinstance(raw, list) and raw else None


def _diagnose_paths_inproc(paths: list[str], cwd: str) -> dict[str, Any]:
    """Fast zero-subprocess syntax/AST/symbol diagnostics for one or more file paths."""
    try:
        from tools.file_operations_lint import diagnose_file_inproc
    except Exception:
        diagnose_file_inproc = None

    results: list[dict[str, Any]] = []
    all_ok = True
    for raw in paths:
        full = raw if os.path.isabs(raw) else os.path.join(cwd, raw)
        if diagnose_file_inproc is not None:
            item = diagnose_file_inproc(full)
        else:
            try:
                src = open(full, encoding="utf-8-sig", errors="surrogateescape").read()
                if full.endswith(".py"):
                    ast.parse(src.encode("utf-8", "surrogateescape"), filename=full)
                elif full.endswith(".json"):
                    json.loads(src)
                item = {"ok": True, "path": full}
            except Exception as exc:
                item = {"ok": False, "path": full, "error": f"{type(exc).__name__}: {exc}"}
        if not item.get("ok", True):
            all_ok = False
        results.append(item)
    return {"ok": all_ok, "tool": "awgraph", "action": "diagnose", "files": results}


def _catalog_ecosystem_bricks() -> dict[str, Any]:
    """Inventory all registered Aitherium ``aw*`` ecosystem bricks installed locally."""
    by_layer: dict[str, list[dict[str, Any]]] = {}
    ready = 0
    for name, spec in sorted(ECOSYSTEM_BRICKS.items()):
        mod_root = spec.module_fallback.split(".")[0]
        try:
            importable = importlib.util.find_spec(mod_root) is not None
        except (ImportError, ValueError):
            importable = False
        cli_path = shutil.which(spec.binary) or ""
        version = ""
        if importable:
            try:
                version = importlib.metadata.version(name)
            except importlib.metadata.PackageNotFoundError:
                version = ""
        is_ready = bool(importable or cli_path)
        if is_ready:
            ready += 1
        by_layer.setdefault(spec.layer, []).append(
            {
                "id": name,
                "ready": is_ready,
                "importable": importable,
                "cli": cli_path,
                "version": version,
                "default_action": spec.default_action,
            }
        )
    return {
        "ok": True,
        "tool": "bricks",
        "action": "catalog",
        "ready_count": ready,
        "total_count": len(ECOSYSTEM_BRICKS),
        "layers": by_layer,
    }


def _dispatch_custom_ecosystem_brick(
    tool: str,
    spec: EcosystemBrickSpec,
    act: str,
    target: str,
    paths: list[str],
    extra: dict[str, Any],
    *,
    cwd: str,
    timeout: float,
    deps: AwDispatchDeps,
) -> dict[str, Any] | None:
    """Handle ecosystem bricks whose CLI flags diverge from ``<subcmd> [target] [--json]``."""
    if tool == "awkno":
        if act == "apropos":
            argv = ["-k", target, "--plain"] if target else ["list", "--plain"]
        elif act == "topic" and target:
            argv = [target, "--plain"]
        elif act in ("list", "search", "guide", "law", "doctor"):
            want_json = act in spec.json_actions and extra.get("json") is not False
            argv = [act] + ([target] if target else []) + (["--json"] if want_json else ["--plain"])
        else:
            argv = ["list", "--plain"]
        return deps.cli_exec(spec.binary, argv, cwd=cwd, timeout=timeout, module_fallback=spec.module_fallback)

    if tool == "awresearch":
        question = str(extra.get("question") or target or "").strip()
        if not question:
            return {"ok": False, "tool": tool, "error": "Provide research question in 'target' or args.question"}
        argv = ["--question", question, "--output", str(extra.get("output") or "json")]
        if extra.get("depth"):
            argv.extend(["--depth", str(extra["depth"])])
        return deps.cli_exec(spec.binary, argv, cwd=cwd, timeout=max(timeout, 60.0), module_fallback=spec.module_fallback)

    if tool == "awscreen":
        if act == "state":
            return deps.cli_exec(spec.binary, ["state", "--no-inspect", "--json"], cwd=cwd, timeout=timeout, module_fallback=spec.module_fallback)
        if act == "find":
            img = str(extra.get("image") or (paths[0] if paths else "") or "").strip()
            desc = str(extra.get("description") or target or "").strip()
            if not img or not desc:
                return {"ok": False, "tool": tool, "error": "Provide image path (paths[0]/args.image) and description (target/args.description) for awscreen find"}
            return deps.cli_exec(spec.binary, ["--format", "json", img, desc], cwd=cwd, timeout=timeout, module_fallback=spec.module_fallback)

    if tool == "awtax":
        pdf_target = target or (paths[0] if paths else "")
        if not pdf_target:
            return {"ok": False, "tool": tool, "error": "Provide document path in 'target' or 'paths' for awtax"}
        return deps.cli_exec(spec.binary, [pdf_target], cwd=cwd, timeout=timeout, module_fallback=spec.module_fallback)

    if tool == "awsuite" and act == "auth":
        sub = str(extra.get("subaction") or target or "status").strip()
        return deps.cli_exec(spec.binary, ["auth", sub], cwd=cwd, timeout=timeout, module_fallback=spec.module_fallback)

    return None


def _dispatch_ecosystem_brick(
    tool: str,
    action: str,
    target: str,
    paths: list[str],
    extra: dict[str, Any],
    *,
    cwd: str,
    timeout: float,
    deps: AwDispatchDeps,
) -> dict[str, Any]:
    """Execute a registered ecosystem brick safely via its verified CLI contract."""
    spec = ECOSYSTEM_BRICKS[tool]
    act = (action or spec.default_action).strip().lower()
    if act in ("self-test", "selftest"):
        return deps.cli_exec(spec.binary, ["--self-test"], cwd=cwd, timeout=timeout, module_fallback=spec.module_fallback)

    custom = _dispatch_custom_ecosystem_brick(tool, spec, act, target, paths, extra, cwd=cwd, timeout=timeout, deps=deps)
    if custom is not None:
        return custom

    if act not in spec.allowed_actions:
        return {
            "ok": False,
            "tool": tool,
            "error": f"Unknown {tool} action: {act}. Expected one of {', '.join(spec.allowed_actions)}, self-test.",
        }

    argv: list[str] = []
    want_json = act in spec.json_actions and extra.get("json") is not False
    if want_json and spec.json_before_subcmd:
        argv.append("--json")
    argv.append(act)
    if target:
        argv.append(target)
    if paths:
        argv.extend(paths)
    extra_argv = extra.get("argv")
    if isinstance(extra_argv, list):
        argv.extend(str(a) for a in extra_argv)
    if want_json and not spec.json_before_subcmd and "--json" not in argv:
        argv.append("--json")
    return deps.cli_exec(spec.binary, argv, cwd=cwd, timeout=timeout, module_fallback=spec.module_fallback)


def _handle_awgraph(action: str, target: str, paths: list[str], extra: dict[str, Any], cwd: str, timeout: float, deps: AwDispatchDeps) -> dict[str, Any]:
    act = action or "query"
    if act == "diagnose":
        diag_paths = list(paths)
        if target and target not in diag_paths:
            diag_paths.insert(0, target)
        if not diag_paths:
            return {"ok": False, "error": "Provide 'target' or 'paths' for awgraph diagnose"}
        return _diagnose_paths_inproc(diag_paths, cwd)
    if act == "query":
        if not target:
            return {"ok": False, "error": "Provide 'target' query text for awgraph query"}
        argv = ["query", target, "--json", "--path", cwd]
        if extra.get("k") is not None:
            argv.extend(["-k", str(int(extra["k"]))])
        if extra.get("hints"):
            argv.extend(["--hints", str(extra["hints"])])
        if extra.get("local"):
            argv.append("--local")
        return deps.cli_exec("awgraph", argv, cwd=cwd, timeout=timeout, module_fallback="awgraph.cli")
    if act in ("callers", "calls", "impact", "symbols"):
        if not target and act != "symbols":
            return {"ok": False, "error": f"Provide 'target' symbol name for awgraph {act}"}
        argv = [act] + ([target] if target else []) + ["--json", "--path", cwd]
        return deps.cli_exec("awgraph", argv, cwd=cwd, timeout=timeout, module_fallback="awgraph.cli")
    if act == "stats":
        return deps.cli_exec("awgraph", ["stats", "--json", "--path", cwd], cwd=cwd, timeout=timeout, module_fallback="awgraph.cli")
    if act == "index":
        # awgraph index takes positional `path` (not --path)
        return deps.cli_exec("awgraph", ["index", target or cwd], cwd=cwd, timeout=max(timeout, 60.0), module_fallback="awgraph.cli")
    return {"ok": False, "error": f"Unknown awgraph action: {act}"}


def _handle_awgit(action: str, target: str, paths: list[str], extra: dict[str, Any], cwd: str, timeout: float, deps: AwDispatchDeps) -> dict[str, Any]:
    act = action or "state"
    if act in ("state", "status", "lease-check", "oplog"):
        return deps.cli_exec("awgit", [act], cwd=cwd, timeout=timeout, module_fallback="awgit.cli")
    if act in ("lease", "lease-acquire", "lease-release", "lease-list"):
        if act == "lease-list" or (act == "lease" and not paths and not target):
            return deps.cli_exec("awgit", ["lease", "list"], cwd=cwd, timeout=timeout, module_fallback="awgit.cli")
        sub = "release" if act == "lease-release" else str(extra.get("subaction") or "acquire")
        lease_targets = list(paths) + ([target] if target and target not in paths else [])
        if sub in ("acquire", "release", "heartbeat") and not lease_targets:
            return {"ok": False, "error": f"Provide 'paths' for awgit lease {sub}"}
        return deps.cli_exec("awgit", ["lease", sub, *lease_targets], cwd=cwd, timeout=timeout, module_fallback="awgit.cli")
    if act == "blob-commit":
        commit_paths = list(paths)
        if not commit_paths:
            return {"ok": False, "error": "Provide non-empty 'paths' for awgit blob-commit"}
        msg = str(extra.get("message") or target or "").strip()
        if not msg:
            return {"ok": False, "error": "Provide commit message in 'target' or args.message"}
        argv = ["blob-commit", "-m", msg]
        for key, flag in (("base", "--base"), ("branch", "--branch")):
            if extra.get(key):
                argv.extend([flag, str(extra[key])])
        if extra.get("advance"):
            argv.append("--advance")
        if extra.get("advance_retries") is not None:
            argv.extend(["--advance-retries", str(int(extra["advance_retries"]))])
        if extra.get("push"):
            argv.append("--push")
        argv.extend(commit_paths)
        return deps.cli_exec("awgit", argv, cwd=cwd, timeout=max(timeout, 60.0), module_fallback="awgit.cli")
    if act == "diff":
        return deps.cli_exec("awgit", ["diff", *([target] if target else []), *paths], cwd=cwd, timeout=timeout, module_fallback="awgit.cli")
    if act in ("wt", "worktree"):
        sub = str(extra.get("subaction") or target or "list").strip()
        wt_argv = ["wt", sub] + ([str(extra["name"])] if extra.get("name") else [])
        return deps.cli_exec("awgit", wt_argv, cwd=cwd, timeout=timeout, module_fallback="awgit.cli")
    return {"ok": False, "error": f"Unknown awgit action: {act}"}


def _resolve_awflow_journal_dir(extra: dict[str, Any], aither_home: Callable[[], str]) -> str:
    """Resolve awflow journal root honoring AWFLOW_JOURNAL_ROOT -> standard awflow roots -> aither home."""
    if extra.get("journal_dir"):
        return os.path.expanduser(str(extra["journal_dir"]))
    env_root = os.environ.get("AWFLOW_JOURNAL_ROOT", "").strip()
    if env_root:
        return os.path.expanduser(env_root)
    candidates = (
        "/data/workflows",
        os.path.expanduser("~/awflow"),
        os.path.expanduser("~/.awflow"),
        os.path.join(aither_home(), "awflow"),
    )
    for cand in candidates:
        if os.path.isdir(cand):
            return cand
    return os.path.join(aither_home(), "awflow")


def _handle_awflow(action: str, target: str, _paths: list[str], extra: dict[str, Any], cwd: str, timeout: float, deps: AwDispatchDeps) -> dict[str, Any]:
    act = action or "status"
    if act == "self-test":
        return deps.cli_exec("awflow", ["--self-test"], cwd=cwd, timeout=timeout, module_fallback="awflow")
    if act == "status":
        spec = importlib.util.find_spec("awflow")
        journal_dir = _resolve_awflow_journal_dir(extra, deps.aither_home)
        journals: list[str] = []
        if os.path.isdir(journal_dir):
            try:
                journals = sorted(os.listdir(journal_dir))[-20:]
            except OSError:
                journals = []
        return {
            "ok": spec is not None or shutil.which("awflow") is not None,
            "tool": "awflow",
            "installed": spec is not None or shutil.which("awflow") is not None,
            "cli": shutil.which("awflow") or "",
            "journal_dir": journal_dir,
            "recent_journals": journals,
        }
    if act == "list":
        jdir = _resolve_awflow_journal_dir(extra, deps.aither_home)
        return deps.cli_exec("awflow", ["--list", "--journal-dir", jdir, "--json"], cwd=cwd, timeout=timeout, module_fallback="awflow")
    if act == "inspect":
        if not target:
            return {"ok": False, "error": "Provide run_id in 'target' for awflow inspect"}
        jdir = _resolve_awflow_journal_dir(extra, deps.aither_home)
        return deps.cli_exec("awflow", ["--inspect", target, "--journal-dir", jdir, "--json"], cwd=cwd, timeout=timeout, module_fallback="awflow")
    if act == "run":
        if not target:
            return {"ok": False, "error": "Provide workflow script path in 'target' for awflow run"}
        script = target if os.path.isabs(target) else os.path.join(cwd, target)
        if not os.path.isfile(script):
            return {"ok": False, "error": f"Workflow script not found: {script}"}
        run_args = [str(a) for a in (extra.get("argv") or [])] if isinstance(extra.get("argv"), list) else []
        return deps.cli_exec(sys.executable, [script, *run_args], cwd=cwd, timeout=max(timeout, 120.0))
    return {"ok": False, "error": f"Unknown awflow action: {act}"}


def _handle_awgov(action: str, target: str, _paths: list[str], extra: dict[str, Any], cwd: str, timeout: float, deps: AwDispatchDeps) -> dict[str, Any]:
    act = action or "check"
    if act == "self-test":
        return deps.cli_exec("awgov", ["--self-test"], cwd=cwd, timeout=timeout, module_fallback="awgov.cli")
    if act == "proposals":
        return deps.cli_exec("awgov", ["proposals"], cwd=cwd, timeout=timeout, module_fallback="awgov.cli")
    if act in ("check", "status"):
        argv = ["check"]
        tool_name = str(extra.get("tool_name") or extra.get("tool") or target or "").strip()
        if tool_name:
            argv.extend(["--tool", tool_name])
        tool_input = extra.get("tool_input") if isinstance(extra.get("tool_input"), dict) else {}
        cmd_val = str(extra.get("command") or tool_input.get("command") or "").strip()
        path_val = str(extra.get("path") or tool_input.get("path") or "").strip()
        principal = str(extra.get("principal") or "").strip()
        if cmd_val:
            argv.extend(["--command", cmd_val])
        if path_val:
            argv.extend(["--path", path_val])
        if principal:
            argv.extend(["--principal", principal])
        if extra.get("cwd"):
            argv.extend(["--cwd", str(extra["cwd"])])
        res = deps.cli_exec("awgov", argv, cwd=cwd, timeout=timeout, module_fallback="awgov.cli")
        if not res.get("ok") and "not installed" in str(res.get("error") or ""):
            res["action"] = act
        return res
    return {"ok": False, "error": f"Unknown awgov action: {act}"}


def _handle_awwall(action: str, target: str, _paths: list[str], extra: dict[str, Any], cwd: str, timeout: float, deps: AwDispatchDeps) -> dict[str, Any]:
    act = action or "check"
    policy_prefix = ["--policy-file", str(extra["policy_file"])] if extra.get("policy_file") else []
    if act in ("check", "explain"):
        if not target:
            return {"ok": False, "error": f"Provide host/URL in 'target' for awwall {act}"}
        return deps.cli_exec("awwall", [*policy_prefix, act, target], cwd=cwd, timeout=timeout, module_fallback="awwall.cli")
    if act in ("list", "status"):
        return deps.cli_exec("awwall", [*policy_prefix, act], cwd=cwd, timeout=timeout, module_fallback="awwall.cli")
    if act == "emit":
        fmt = str(extra.get("format") or target or "json").strip()
        return deps.cli_exec("awwall", [*policy_prefix, "emit", "--format", fmt], cwd=cwd, timeout=timeout, module_fallback="awwall.cli")
    return {"ok": False, "error": f"Unknown awwall action: {act}"}


def _handle_awrun(action: str, target: str, paths: list[str], extra: dict[str, Any], cwd: str, timeout: float, deps: AwDispatchDeps) -> dict[str, Any]:
    act = action or "queue"
    if act in ("queue", "ps", "capacity"):
        return deps.cli_exec("awrun", [act], cwd=cwd, timeout=timeout, module_fallback="awrun.cli")
    if act in ("status", "cancel"):
        if not target:
            if act == "status":
                return deps.cli_exec("awrun", ["queue"], cwd=cwd, timeout=timeout, module_fallback="awrun.cli")
            return {"ok": False, "error": "Provide run_id in 'target' for awrun cancel"}
        return deps.cli_exec("awrun", [act, target], cwd=cwd, timeout=timeout, module_fallback="awrun.cli")
    if act == "submit":
        kind = str(extra.get("kind") or "agent").strip()
        argv = ["submit", "--json", "--kind", kind]
        task_str = str(extra.get("task") or target or "").strip()
        if task_str:
            argv.extend(["--task", task_str])
        if extra.get("priority") is not None:
            argv.extend(["--priority", str(extra["priority"])])
        if paths:
            argv.extend(["--paths", *paths])
        return deps.cli_exec("awrun", argv, cwd=cwd, timeout=timeout, module_fallback="awrun.cli")
    return {"ok": False, "error": f"Unknown awrun action: {act}"}


def _handle_awseal(action: str, target: str, _paths: list[str], extra: dict[str, Any], cwd: str, timeout: float, deps: AwDispatchDeps) -> dict[str, Any]:
    act = action or "verify"
    if act == "pubkey":
        return deps.cli_exec("awseal", ["pubkey"], cwd=cwd, timeout=timeout, module_fallback="awseal.cli")
    if act == "verify":
        argv = ["verify", target or cwd]
        if extra.get("key"):
            argv.extend(["--key", str(extra["key"])])
        return deps.cli_exec("awseal", argv, cwd=cwd, timeout=timeout, module_fallback="awseal.cli")
    if act == "sign":
        argv = ["sign", target or cwd]
        if extra.get("subject"):
            argv.extend(["--subject", str(extra["subject"])])
        return deps.cli_exec("awseal", argv, cwd=cwd, timeout=timeout, module_fallback="awseal.cli")
    return {"ok": False, "error": f"Unknown awseal action: {act}"}


def _awdive_annotate(dive_base: str, target: str, opts: dict[str, Any], deps: AwDispatchDeps) -> dict[str, Any]:
    shapes = opts.get("shapes")
    if shapes is None and target:
        try:
            shapes = json.loads(target)
        except ValueError:
            return {"ok": False, "error": "Provide shapes array in args.shapes or JSON in target"}
    if isinstance(shapes, dict):
        shapes = [shapes]
    if not isinstance(shapes, list):
        return {"ok": False, "error": "Provide shapes list in args.shapes for awdive annotate"}
    return deps.http_json("POST", f"{dive_base}/annotate", payload={"shapes": shapes}, timeout=10.0)


def _awdive_goal_action(dive_base: str, act: str, target: str, opts: dict[str, Any], deps: AwDispatchDeps) -> dict[str, Any]:
    goal_str = str(opts.get("goal") or target or "").strip()
    if not goal_str:
        return {"ok": False, "error": f"Provide goal in 'target' for awdive {act}"}
    if act == "swarm":
        payload_s: dict[str, Any] = {"goal": goal_str, "route": str(opts.get("route") or "auto")}
        for key in ("spirit", "mode"):
            if opts.get(key):
                payload_s[key] = str(opts[key])
        return deps.http_json("POST", f"{dive_base}/swarm", payload=payload_s, timeout=45.0)
    payload_d: dict[str, Any] = {"goal": goal_str}
    for flag in ("sandbox", "dry_run"):
        if opts.get(flag):
            payload_d[flag] = True
    return deps.http_json("POST", f"{dive_base}/{act}", payload=payload_d, timeout=30.0)


def _handle_awdive(action: str, target: str, _paths: list[str], extra: dict[str, Any], _cwd: str, _timeout: float, deps: AwDispatchDeps) -> dict[str, Any]:
    opts: dict[str, Any] = extra if isinstance(extra, dict) else {}
    act = (action or "status").strip().lower()
    dive_base = (os.environ.get("AWDIVE_URL") or f"http://127.0.0.1:{os.environ.get('AWDIVE_PORT', '9452')}").rstrip("/")
    if act in ("health", "status", "integrations"):
        return deps.http_json("GET", f"{dive_base}/{act}", timeout=10.0)
    if act == "observe":
        inc = "1" if opts.get("include_image", False) else "0"
        fresh = "1" if opts.get("fresh", False) else "0"
        max_el = int(opts.get("max_elements") or 40)
        return deps.http_json("GET", f"{dive_base}/observe?include_image={inc}&fresh={fresh}&max_elements={max_el}", timeout=15.0)
    if act == "omnivision":
        if opts.get("push") or target:
            payload_o = {"push": True, "kind": str(opts.get("kind") or "observation"), "summary": str(opts.get("summary") or target)}
            return deps.http_json("POST", f"{dive_base}/omnivision", payload=payload_o, timeout=10.0)
        return deps.http_json("GET", f"{dive_base}/omnivision?limit={int(opts.get('limit') or 5)}", timeout=10.0)
    if act in ("run", "guide", "background", "swarm"):
        return _awdive_goal_action(dive_base, act, target, opts, deps)
    if act == "annotate":
        return _awdive_annotate(dive_base, target, opts, deps)
    if act == "instant":
        cmd_str = str(opts.get("command") or target or "").strip()
        if not cmd_str:
            return {"ok": False, "error": "Provide command phrase in 'target' for awdive instant"}
        payload_i: dict[str, Any] = {"command": cmd_str, **({"dry_run": True} if opts.get("dry_run") else {})}
        return deps.http_json("POST", f"{dive_base}/instant", payload=payload_i, timeout=10.0)
    if act in ("stop", "clear", "toggle", "show", "hide"):
        return deps.http_json("POST", f"{dive_base}/{act}", payload={}, timeout=10.0)
    return {"ok": False, "error": f"Unknown awdive action: {act}"}


def _handle_awpredict(action: str, target: str, paths: list[str], extra: dict[str, Any], opts: dict[str, Any], cwd: str, timeout: float, deps: AwDispatchDeps) -> dict[str, Any]:
    act = (action or "status").strip().lower()
    wm_url = deps.resolve_wm_url(extra.get("fast_url"))
    if act in ("status", "health"):
        return deps.http_json("GET", f"{wm_url}/health", timeout=3.0)
    if act in ("rollout", "imagine"):
        payload_wm = {
            "state": extra.get("state") or [0.1, 0.2, 0.3, 0.4],
            "actions": extra.get("actions") or [[0.5, 0.0, 0.0, 0.0], [-0.5, 0.0, 0.0, 0.0]],
            "horizon": int(extra.get("horizon") or 4),
            "num_modes": int(extra.get("num_modes") or 4),
            "cvar_alpha": float(extra.get("cvar_alpha") or 0.25),
        }
        return deps.http_json("POST", f"{wm_url}/v1/worldmodel/rollout", payload=payload_wm, timeout=5.0)
    if act == "engines":
        return deps.cli_exec("awpredict", ["--json", "engines"], cwd=cwd, timeout=timeout, module_fallback="awpredict.cli")
    if act == "conforms":
        mod = str(extra.get("module") or "").strip()
        cls_name = str(extra.get("name") or "").strip()
        if (not mod or not cls_name) and ":" in target:
            mod, _, cls_name = target.partition(":")
            mod, cls_name = mod.strip(), cls_name.strip()
        if not mod or not cls_name:
            return {"ok": False, "error": "Provide 'module:Class' in target (or args.module + args.name) for awpredict conforms"}
        argv = ["--json", "conforms", "--module", mod, "--name", cls_name]
        if extra.get("protocol"):
            argv.extend(["--protocol", str(extra["protocol"])])
        return deps.cli_exec("awpredict", argv, cwd=cwd, timeout=timeout, module_fallback="awpredict.cli")
    if act in ("verify", "verify_futures"):
        goal_str = str(opts.get("goal") or target or "").strip()
        candidates = _parse_json_list_arg(opts.get("candidates"))
        if not goal_str or not candidates:
            return {"ok": False, "error": "Provide goal (target/args.goal) and non-empty args.candidates list for verify_futures"}
        return deps.verify_futures(goal_str, candidates, opts, cwd=cwd, timeout=timeout)
    if act in ("mcts_verify", "mcts-verify"):
        goal_str = str(opts.get("goal") or target or "").strip()
        branches = _parse_json_list_arg(opts.get("branches") or opts.get("candidates"))
        if not goal_str or not branches:
            return {"ok": False, "error": "Provide goal (target/args.goal) and non-empty args.branches list for mcts_verify"}
        return deps.mcts_verify(goal_str, branches, opts, cwd=cwd, timeout=timeout)
    if act in ("explore", "system_seed", "seed"):
        from agent.system_explorer import (
            explore_workspace_prospector,
            format_system_exploration_block,
            run_system_exploration,
        )

        budget = int(extra.get("budget") or opts.get("budget") or 32)
        refresh = bool(extra.get("refresh") or opts.get("refresh") or extra.get("force"))
        if act in ("system_seed", "seed"):
            seed = run_system_exploration(cwd=cwd, budget=budget, force=refresh, goal=target or "")
            seed["summary"] = format_system_exploration_block(seed)
            return seed
        root_dir = str(extra.get("root") or (paths[0] if paths else "") or cwd).strip()
        return explore_workspace_prospector(root=root_dir, budget=budget, goal=target or "")
    return {"ok": False, "error": f"Unknown awpredict action: {act}"}


def _handle_awm(action: str, target: str, _paths: list[str], extra: dict[str, Any], cwd: str, timeout: float, deps: AwDispatchDeps) -> dict[str, Any]:
    act = (action or "recall").strip().lower()
    if act in ("status", "doctor"):
        has_pkg = importlib.util.find_spec("awm") is not None
        return {
            "ok": has_pkg or shutil.which("awm") is not None,
            "tool": "awm",
            "importable": has_pkg,
            "cli": shutil.which("awm") or "",
        }
    if act == "recall":
        argv = ["recall", "--json"]
        q = str(extra.get("query") or target or "").strip()
        if q:
            argv.extend(["--query", q])
        if extra.get("scope"):
            argv.extend(["--scope", str(extra["scope"])])
        if extra.get("kind"):
            argv.extend(["--kind", str(extra["kind"])])
        if extra.get("limit") is not None:
            argv.extend(["--limit", str(int(extra["limit"]))])
        if extra.get("graph"):
            argv.extend(["--graph", str(extra["graph"])])
        if extra.get("as_of"):
            argv.extend(["--as-of", str(extra["as_of"])])
        return deps.cli_exec("awm", argv, cwd=cwd, timeout=timeout, module_fallback="awm.cli")
    if act == "remember":
        scope = str(extra.get("scope") or "").strip()
        key = str(extra.get("key") or target or "").strip()
        val = str(extra.get("value") or "").strip()
        if not scope or not key or not val:
            return {"ok": False, "tool": "awm", "error": "Provide args.scope, args.key (or target), and args.value for awm remember"}
        argv = ["remember", "--scope", scope, "--key", key, "--value", val]
        if extra.get("kind"):
            argv.extend(["--kind", str(extra["kind"])])
        return deps.cli_exec("awm", argv, cwd=cwd, timeout=timeout, module_fallback="awm.cli")
    if act == "history":
        key = str(extra.get("key") or target or "").strip()
        if not key:
            return {"ok": False, "tool": "awm", "error": "Provide key in 'target' or args.key for awm history"}
        argv = ["history", "--json"]
        if extra.get("scope"):
            argv.extend(["--scope", str(extra["scope"])])
        argv.append(key)
        return deps.cli_exec("awm", argv, cwd=cwd, timeout=timeout, module_fallback="awm.cli")
    if act in ("entity", "world", "forget", "land", "sync", "backup", "restore"):
        argv = [act]
        if target:
            argv.append(target)
        if extra.get("scope"):
            argv.extend(["--scope", str(extra["scope"])])
        return deps.cli_exec("awm", argv, cwd=cwd, timeout=timeout, module_fallback="awm.cli")
    return {"ok": False, "tool": "awm", "error": f"Unknown awm action: {act}"}


def _handle_awrepl(action: str, target: str, _paths: list[str], extra: dict[str, Any], cwd: str, timeout: float, deps: AwDispatchDeps) -> dict[str, Any]:
    act = (action or "run").strip().lower()
    if act == "status":
        has_pkg = importlib.util.find_spec("awrepl") is not None
        return {
            "ok": has_pkg or shutil.which("awrepl") is not None,
            "tool": "awrepl",
            "importable": has_pkg,
            "cli": shutil.which("awrepl") or "",
        }
    if act == "self-test":
        return deps.cli_exec("awrepl", ["--self-test"], cwd=cwd, timeout=timeout, module_fallback="awrepl.cli")
    if act in ("run", "eval"):
        code = str(extra.get("code") or target or "").strip()
        if not code:
            return {"ok": False, "error": "Provide Python snippet in 'target' or args.code for awrepl"}
        argv: list[str] = ["--json"]
        if extra.get("session"):
            argv.extend(["--session", str(extra["session"])])
        argv.extend(["run", code])
        return deps.cli_exec("awrepl", argv, cwd=cwd, timeout=timeout, module_fallback="awrepl.cli")
    return {"ok": False, "error": f"Unknown awrepl action: {act}. Use run, status, or self-test."}


def _handle_awrise(tool: str, action: str, target: str, _paths: list[str], extra: dict[str, Any], cwd: str, timeout: float, deps: AwDispatchDeps) -> dict[str, Any]:
    act = (action or "list").strip().lower()
    if act == "list":
        argv = ["list"] + (["--json"] if extra.get("json") is not False else [])
        return deps.cli_exec("awrise", argv, cwd=cwd, timeout=timeout, module_fallback="awrise.cli")
    if act in ("status", "checks", "run-due"):
        return deps.cli_exec("awrise", [act], cwd=cwd, timeout=timeout, module_fallback="awrise.cli")
    if act == "history":
        argv = ["history"] + (["--job", target] if target else [])
        return deps.cli_exec("awrise", argv, cwd=cwd, timeout=timeout, module_fallback="awrise.cli")
    if act in ("enable", "disable", "run", "explain", "predict"):
        if not target:
            return {"ok": False, "error": f"Provide wake/routine name in 'target' for {tool} {act}"}
        return deps.cli_exec("awrise", [act, "--name", target], cwd=cwd, timeout=timeout, module_fallback="awrise.cli")
    if act == "add":
        name = str(extra.get("name") or target or "").strip()
        every = str(extra.get("every") or extra.get("cron") or "").strip()
        run_cmd = str(extra.get("run") or extra.get("command") or extra.get("prompt") or "").strip()
        if not name or not every or not run_cmd:
            return {
                "ok": False,
                "error": "Provide name, args.every (or cron), and args.run (or args.prompt) for awrise/awroutine add",
            }
        argv = [
            "add",
            "--name",
            name,
            "--every",
            every,
            "--executor",
            str(extra.get("executor") or "agent"),
            "--run",
            run_cmd,
        ]
        if extra.get("at"):
            argv.extend(["--at", str(extra["at"])])
        return deps.cli_exec("awrise", argv, cwd=cwd, timeout=timeout, module_fallback="awrise.cli")
    return {"ok": False, "error": f"Unknown {tool} action: {act}"}


def _awmodel_http_action(act: str, target: str, extra: dict[str, Any], timeout: float, deps: AwDispatchDeps) -> dict[str, Any]:
    wm_url = deps.resolve_wm_url(extra.get("fast_url"))
    if act == "dream":
        dream_payload: dict[str, Any] = {}
        if extra.get("epochs") is not None:
            dream_payload["epochs"] = int(extra["epochs"])
        if extra.get("min_surprise") is not None:
            dream_payload["min_surprise"] = float(extra["min_surprise"])
        return deps.http_json("POST", f"{wm_url}/v1/worldmodel/dream", payload=dream_payload, timeout=max(timeout, 15.0))
    if act == "federate":
        fed_payload: dict[str, Any] = {}
        raw_peers = extra.get("peer_urls")
        if isinstance(raw_peers, str) and raw_peers.strip():
            fed_payload["peer_urls"] = [u.strip() for u in raw_peers.split(",") if u.strip()]
        elif isinstance(raw_peers, list):
            fed_payload["peer_urls"] = [str(u).strip() for u in raw_peers if str(u).strip()]
        elif target and target.startswith(("http://", "https://")):
            fed_payload["peer_urls"] = [target]
        if isinstance(extra.get("peers"), list):
            fed_payload["peers"] = extra["peers"]
        if extra.get("local_weight") is not None:
            fed_payload["local_weight"] = float(extra["local_weight"])
        return deps.http_json("POST", f"{wm_url}/v1/worldmodel/federate", payload=fed_payload, timeout=max(timeout, 15.0))
    cal_url = f"{wm_url}/v1/worldmodel/calibration"
    cal = deps.http_json("GET", cal_url, timeout=min(max(timeout, 2.0), 10.0))
    cal_ok = isinstance(cal, dict) and cal.get("ok") is not False and "error" not in cal
    return {
        "ok": cal_ok,
        "tool": "awmodel",
        "action": "observatory",
        "observatory_url": f"{wm_url}/",
        "url": f"{wm_url}/",
        "calibration_url": cal_url,
        "healthy": cal_ok,
        "calibration": cal,
    }


def _awmodel_attest_action(cwd: str, timeout: float, deps: AwDispatchDeps) -> dict[str, Any]:
    rec_res = deps.cli_exec("awmodel", ["receipts", "--limit", "1", "--json"], cwd=cwd, timeout=timeout, module_fallback="awmodel.cli")
    if not rec_res.get("ok"):
        if "not installed" in str(rec_res.get("error") or ""):
            return attest_latest_receipt()
        return {"ok": False, "tool": "awmodel", "action": "attest", "error": rec_res.get("error") or rec_res.get("stderr") or "awmodel receipts failed"}
    data = rec_res.get("data")
    receipts = data.get("receipts") if isinstance(data, dict) and isinstance(data.get("receipts"), list) else (data if isinstance(data, list) else [])
    if not receipts or not isinstance(receipts[0], dict):
        return {"ok": False, "tool": "awmodel", "action": "attest", "error": "No signed verification receipts found in ledger"}
    return format_receipt_attestation(receipts[0])


def _awmodel_verify_pr_action(target: str, extra: dict[str, Any], cwd: str, timeout: float, deps: AwDispatchDeps) -> dict[str, Any]:
    pr_target = str(target or extra.get("target") or extra.get("pr") or extra.get("diff") or "").strip()
    if not pr_target:
        return {"ok": False, "error": "Provide target (PR number, diff file, or git ref) for awmodel verify_pr"}
    argv = ["verify-pr", pr_target, "--cwd", cwd]
    for key, flag in (("repo", "--repo"), ("goal", "--goal")):
        if extra.get(key):
            argv.extend([flag, str(extra[key])])
    if extra.get("enable_fuzz") or extra.get("fuzz"):
        argv.append("--fuzz")
    if extra.get("use_cache") is False or extra.get("no_cache"):
        argv.append("--no-cache")
    if extra.get("attest"):
        argv.append("--attest")
    argv.append("--json")
    res = deps.cli_exec("awmodel", argv, cwd=cwd, timeout=max(timeout, 30.0), module_fallback="awmodel.cli")
    if isinstance(res.get("data"), dict) and isinstance(res["data"].get("futures"), list):
        res["pruning_tree"] = render_future_pruning_tree(res["data"])
    return res


def _handle_awmodel(action: str, target: str, _paths: list[str], extra: dict[str, Any], opts: dict[str, Any], cwd: str, timeout: float, deps: AwDispatchDeps) -> dict[str, Any]:
    act = (action or "status").strip().lower()
    if act in ("status", "doctor"):
        return deps.cli_exec("awmodel", [act, "--json"], cwd=cwd, timeout=timeout, module_fallback="awmodel.cli")
    if act == "imagine":
        state_s = json.dumps(extra.get("state") or [0.1, 0.2, 0.3, 0.4])
        acts_s = json.dumps(extra.get("actions") or [[0.5, 0.0, 0.0, 0.0], [-0.5, 0.0, 0.0, 0.0]])
        return deps.cli_exec("awmodel", ["imagine", "--state", state_s, "--actions", acts_s, "--json"], cwd=cwd, timeout=timeout, module_fallback="awmodel.cli")
    if act == "predict":
        act_name = str(extra.get("action_name") or target or "noop")
        state_json = json.dumps(extra.get("state_slots") or {})
        return deps.cli_exec("awmodel", ["predict", "--state-json", state_json, "--action", act_name, "--json"], cwd=cwd, timeout=timeout, module_fallback="awmodel.cli")
    if act == "receipts":
        argv = ["receipts", "--json"]
        if extra.get("limit") is not None:
            argv.extend(["--limit", str(int(extra["limit"]))])
        return deps.cli_exec("awmodel", argv, cwd=cwd, timeout=timeout, module_fallback="awmodel.cli")
    if act in ("dream", "federate", "observatory"):
        return _awmodel_http_action(act, target, extra, timeout, deps)
    if act == "attest":
        return _awmodel_attest_action(cwd, timeout, deps)
    if act in ("verify", "verify_futures"):
        goal_str = str(opts.get("goal") or target or "").strip()
        candidates = _parse_json_list_arg(opts.get("candidates"))
        if not goal_str or not candidates:
            return {"ok": False, "error": "Provide goal (target/args.goal) and non-empty args.candidates list for awmodel verify_futures"}
        return deps.verify_futures(goal_str, candidates, opts, cwd=cwd, timeout=timeout)
    if act in ("mcts_verify", "mcts-verify"):
        goal_str = str(opts.get("goal") or target or "").strip()
        branches = _parse_json_list_arg(opts.get("branches") or opts.get("candidates"))
        if not goal_str or not branches:
            return {"ok": False, "error": "Provide goal (target/args.goal) and non-empty args.branches list for awmodel mcts_verify"}
        return deps.mcts_verify(goal_str, branches, opts, cwd=cwd, timeout=timeout)
    if act in ("verify_pr", "verify-pr"):
        return _awmodel_verify_pr_action(target, extra, cwd, timeout, deps)
    return {"ok": False, "error": f"Unknown awmodel action: {act}"}


def _handle_awneuron(action: str, target: str, _paths: list[str], extra: dict[str, Any], cwd: str, timeout: float, deps: AwDispatchDeps) -> dict[str, Any]:
    act = (action or "fire").strip().lower()
    if act in ("list", "doctor"):
        return deps.cli_exec("awneuron", [act, "--json"], cwd=cwd, timeout=timeout, module_fallback="awneuron.cli")
    if act in ("fire", "swarm"):
        q = str(extra.get("query") or target or "status").strip()
        argv = ["fire", q, "--cwd", cwd, "--json"]
        if extra.get("only"):
            argv.extend(["--only", ",".join(extra["only"]) if isinstance(extra["only"], list) else str(extra["only"])])
        if extra.get("all"):
            argv.append("--all")
        return deps.cli_exec("awneuron", argv, cwd=cwd, timeout=timeout, module_fallback="awneuron.cli")
    if act == "fuzz":
        code_str = str(extra.get("code") or target or "").strip()
        if not code_str:
            return {"ok": False, "error": "Provide Python snippet in 'target' or args.code for awneuron fuzz"}
        argv = ["fuzz", "--code", code_str, "--json"]
        if extra.get("callable"):
            argv.extend(["--callable", str(extra["callable"])])
        return deps.cli_exec("awneuron", argv, cwd=cwd, timeout=timeout, module_fallback="awneuron.cli")
    if act in ("evolve_rules", "evolve-rules"):
        try:
            from awneuron.rule_evolution import RuleEvolutionEngine

            engine_kwargs = {k: str(extra[k]) for k in ("store_path", "ledger_path") if extra.get(k)}
            engine = RuleEvolutionEngine(**engine_kwargs)
            evolve_kwargs = {"min_surprise": float(extra["min_surprise"])} if extra.get("min_surprise") is not None else {}
            report = engine.evolve_from_ledger(**evolve_kwargs)
            out: dict[str, Any] = dict(report.to_dict()) if hasattr(report, "to_dict") and callable(report.to_dict) else (dict(report) if isinstance(report, dict) else {"result": report})
            out.setdefault("ok", True)
            out.setdefault("tool", "awneuron")
            out.setdefault("action", "evolve_rules")
            return out
        except (ImportError, OSError, ValueError, RuntimeError, TypeError) as exc:
            return {"ok": False, "tool": "awneuron", "action": "evolve_rules", "error": f"{type(exc).__name__}: {exc}"}
    return {"ok": False, "error": f"Unknown awneuron action: {act}"}


def _handle_bricks(action: str, target: str, paths: list[str], extra: dict[str, Any], opts: dict[str, Any], cwd: str, timeout: float, deps: AwDispatchDeps) -> dict[str, Any]:
    act = (action or "status").strip().lower()
    if act in ("status", "probe"):
        probe_planes = bool(opts["probe_planes"]) if "probe_planes" in opts else (not bool(opts.get("no_planes", False)))
        return probe_bricks(probe_planes=probe_planes)
    if act in ("catalog", "list"):
        return _catalog_ecosystem_bricks()
    if act in ("install-plan", "install_plan"):
        plan = install_plan()
        if opts.get("include_optional"):
            plan["install_cmd_with_optional"] = install_command(include_optional=True)
        return plan
    if act == "triage":
        return microsec_triage(str(opts.get("payload") or target or ""), upper_verdict=True)
    if act in ("verify", "verify_futures"):
        goal_str = str(opts.get("goal") or target or "").strip()
        candidates = _parse_json_list_arg(opts.get("candidates"))
        if not goal_str or not candidates:
            return {"ok": False, "error": "Provide goal (target/args.goal) and non-empty candidates list for bricks verify"}
        return deps.verify_futures(goal_str, candidates, opts, cwd=cwd, timeout=timeout)
    if act == "run":
        brick = str(opts.get("brick") or target or "").strip().lower()
        if not brick:
            return {"ok": False, "error": "Provide brick name in 'target' or args.brick for bricks run"}
        brick_action = str(opts.get("brick_action") or opts.get("subaction") or "").strip()
        brick_target = str(opts.get("brick_target") or "").strip()
        canon = BRICK_ALIASES.get(brick, brick)
        if brick in ECOSYSTEM_BRICKS:
            return _dispatch_ecosystem_brick(brick, brick_action, brick_target, paths, extra, cwd=cwd, timeout=timeout, deps=deps)
        if canon in ECOSYSTEM_BRICKS:
            return _dispatch_ecosystem_brick(canon, brick_action, brick_target, paths, extra, cwd=cwd, timeout=timeout, deps=deps)
        if canon not in _ALLOWED_COGNITIVE_BRICK_IDS:
            return {
                "ok": False,
                "brick": brick,
                "error": f"Unknown or disallowed brick: {brick}. Use tool='bricks', action='catalog' to list registered bricks.",
            }
        return run_brick(canon, action=brick_action or "status", target=brick_target)
    return {"ok": False, "error": f"Unknown bricks action: {act}"}


def _handle_awtoll(action: str, target: str, _paths: list[str], extra: dict[str, Any], cwd: str, timeout: float, deps: AwDispatchDeps) -> dict[str, Any]:
    act = "scan" if action == "report" else (action or "scan")
    if act not in ("scan", "repeats", "check", "trend"):
        return {"ok": False, "error": f"Unknown awtoll action: {act}"}
    argv = [act]
    root_val = str(extra.get("root") or (target if act != "trend" else "") or "").strip()
    hist_val = str(extra.get("history") or (target if act == "trend" else "") or "").strip()
    if act == "trend" and hist_val:
        argv.extend(["--history", hist_val])
    elif act != "trend" and root_val:
        argv.extend(["--root", root_val])
    return deps.cli_exec("awtoll", argv, cwd=cwd, timeout=timeout, module_fallback="awtoll.cli")


def _handle_prospector(action: str, target: str, paths: list[str], extra: dict[str, Any], opts: dict[str, Any], cwd: str, _timeout: float, _deps: AwDispatchDeps) -> dict[str, Any]:
    from agent.system_explorer import (
        explore_workspace_prospector,
        format_system_exploration_block,
        probe_host_topology,
        run_system_exploration,
    )

    act = (action or "system_seed").strip().lower()
    budget = int(extra.get("budget") or opts.get("budget") or 32)
    refresh = bool(extra.get("refresh") or opts.get("refresh") or extra.get("force"))
    if act in ("system_seed", "seed", "status"):
        seed = run_system_exploration(cwd=cwd, budget=budget, force=refresh, goal=target or "")
        seed["summary"] = format_system_exploration_block(seed)
        return seed
    if act in ("explore", "localize", "map"):
        root_dir = str(extra.get("root") or (paths[0] if paths else "") or cwd).strip()
        return explore_workspace_prospector(root=root_dir, budget=budget, goal=target or "")
    if act in ("host", "topology", "drives", "volumes"):
        return {"ok": True, "topology": probe_host_topology()}
    return {"ok": False, "error": f"Unknown prospector action: {act}. Use system_seed, explore, localize, topology, or status."}


def _handle_awrecurse(action: str, target: str, paths: list[str], extra: dict[str, Any], cwd: str, timeout: float, deps: AwDispatchDeps) -> dict[str, Any]:
    act = (action or "ask").strip().lower()
    if act == "status":
        has_pkg = importlib.util.find_spec("awrecurse") is not None
        return {"ok": has_pkg or shutil.which("awrecurse") is not None, "tool": "awrecurse", "importable": has_pkg, "cli": shutil.which("awrecurse") or ""}
    if act == "health":
        return deps.cli_exec("awrecurse", ["health"], cwd=cwd, timeout=timeout, module_fallback="awrecurse.cli")
    file_path = str(extra.get("file") or (paths[0] if paths else "") or "").strip()
    query_str = str(extra.get("query") or target or "").strip()
    if not file_path or not query_str:
        return {"ok": False, "error": "Provide file in paths[0]/args.file and question in target/args.query"}
    argv = ["ask", "--file", file_path, "--query", query_str]
    if extra.get("chunk_size") is not None:
        argv.extend(["--chunk-size", str(int(extra["chunk_size"]))])
    if extra.get("max_iterations") is not None:
        argv.extend(["--max-iterations", str(int(extra["max_iterations"]))])
    return deps.cli_exec("awrecurse", argv, cwd=cwd, timeout=max(timeout, 60.0), module_fallback="awrecurse.cli")


def _handle_microsec(action: str, target: str, _paths: list[str], extra: dict[str, Any], cwd: str, timeout: float, deps: AwDispatchDeps) -> dict[str, Any]:
    act = (action or "triage").strip().lower()
    if act == "status":
        bin_path = shutil.which("awzeal-microsec") or shutil.which("awnix-microsec-verify") or ""
        return {"ok": bool(bin_path or importlib.util.find_spec("awpatch") is not None), "tool": "microsec", "binary": bin_path, "awpatch_installed": importlib.util.find_spec("awpatch") is not None}
    if act == "verify":
        verify_exe = shutil.which("awnix-microsec-verify")
        if verify_exe:
            return deps.cli_exec(verify_exe, ["--json"], cwd=cwd, timeout=timeout)
        if shutil.which("awpatch") or importlib.util.find_spec("awpatch") is not None:
            argv = ["verify"] + ([target] if target else [])
            return deps.cli_exec("awpatch", argv, cwd=cwd, timeout=timeout, module_fallback="awpatch.cli")
        return {"ok": False, "error": "awnix-microsec-verify and awpatch are not installed"}
    return microsec_triage(str(extra.get("payload") or target or ""), upper_verdict=True)


def _handle_awharness(action: str, _target: str, _paths: list[str], extra: dict[str, Any], cwd: str, timeout: float, deps: AwDispatchDeps) -> dict[str, Any]:
    act = (action or "status").strip().lower()
    if act in ("parts", "status", "doctor"):
        return deps.cli_exec("awharness", [act, "--json"], cwd=cwd, timeout=timeout, module_fallback="awharness.cli")
    if act == "up":
        argv = ["up", "--json"] + (["--dry-run"] if extra.get("dry_run") else [])
        return deps.cli_exec("awharness", argv, cwd=cwd, timeout=max(timeout, 30.0), module_fallback="awharness.cli")
    return {"ok": False, "error": f"Unknown awharness action: {act}"}


def _handle_awengine(action: str, target: str, _paths: list[str], extra: dict[str, Any], cwd: str, timeout: float, deps: AwDispatchDeps) -> dict[str, Any]:
    act = (action or "status").strip().lower()
    if act in ("status", "doctor"):
        return deps.cli_exec("awengine", [act, "--json"], cwd=cwd, timeout=timeout, module_fallback="awengine.cli")
    if act == "tick":
        argv = ["tick", "--world", str(extra.get("world") or target or "default"), "--steps", str(int(extra.get("steps") or 1)), "--json"]
        return deps.cli_exec("awengine", argv, cwd=cwd, timeout=timeout, module_fallback="awengine.cli")
    if act == "dream":
        argv = ["dream", "--query", str(extra.get("query") or target or "forecast system state"), "--horizon", str(int(extra.get("horizon") or 4)), "--json"]
        return deps.cli_exec("awengine", argv, cwd=cwd, timeout=timeout, module_fallback="awengine.cli")
    return {"ok": False, "error": f"Unknown awengine action: {act}"}


_SIMPLE_HANDLERS: dict[str, Callable[..., dict[str, Any]]] = {
    "awgraph": _handle_awgraph,
    "awgit": _handle_awgit,
    "awflow": _handle_awflow,
    "awgov": _handle_awgov,
    "awwall": _handle_awwall,
    "awtoll": _handle_awtoll,
    "awrun": _handle_awrun,
    "awseal": _handle_awseal,
    "awdive": _handle_awdive,
    "awm": _handle_awm,
    "awrepl": _handle_awrepl,
    "awrecurse": _handle_awrecurse,
    "microsec": _handle_microsec,
    "awneuron": _handle_awneuron,
    "awharness": _handle_awharness,
    "awengine": _handle_awengine,
}

_OPTS_HANDLERS: dict[str, Callable[..., dict[str, Any]]] = {
    "awpredict": _handle_awpredict,
    "prospector": _handle_prospector,
    "awmodel": _handle_awmodel,
    "bricks": _handle_bricks,
}


def dispatch_aw_tool(args: dict[str, Any], deps: AwDispatchDeps) -> dict[str, Any]:
    """Dispatch ``aither_aw`` across primary cognitive bricks and the full Aitherium ecosystem."""
    tool = str(args.get("tool") or "").strip().lower()
    action = str(args.get("action") or "").strip().lower()
    target = str(args.get("target") or "").strip()
    raw_paths = args.get("paths")
    paths = [str(p).strip() for p in raw_paths if str(p).strip()] if isinstance(raw_paths, list) else []
    extra = args.get("args") if isinstance(args.get("args"), dict) else {}
    opts = {**args, **extra}
    cwd = str(opts.get("cwd") or os.getcwd())
    timeout = float(opts.get("timeout") or 30.0)

    if tool in _SIMPLE_HANDLERS:
        return _SIMPLE_HANDLERS[tool](action, target, paths, extra, cwd, timeout, deps)
    if tool in _OPTS_HANDLERS:
        return _OPTS_HANDLERS[tool](action, target, paths, extra, opts, cwd, timeout, deps)
    if tool in ("awrise", "awroutine"):
        return _handle_awrise(tool, action, target, paths, extra, cwd, timeout, deps)
    if tool in ECOSYSTEM_BRICKS:
        return _dispatch_ecosystem_brick(tool, action, target, paths, extra, cwd=cwd, timeout=timeout, deps=deps)
    return {
        "ok": False,
        "error": (
            f"Unknown aw* tool: {tool}. Expected one of awpredict, prospector, awm, awgraph, "
            "awrepl, awrecurse, awgit, awrise, awroutine, microsec, awneuron, awmodel, awharness, "
            "awengine, awflow, awgov, awwall, awtoll, awrun, awseal, awdive, bricks (or any "
            "registered ecosystem brick via tool='bricks', action='catalog')."
        ),
    }
