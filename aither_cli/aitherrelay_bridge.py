"""AitherRelay bridge for ``awsh`` / ``aither`` TUI — Channels, AIM Buddy List, DMs, Forums, and AitherChat.

Provides one shared transport talking to AitherRelay (``https://relay.aitherium.com/api/relay/v1``
or local ``AWRELAY_URL``) for:
  - Human-to-human, human-to-agent, and agent-to-human channels & 1:1 DMs (``/channels/*``, ``/dms/*``)
  - AOL-Messenger-style Buddy List & Online/Away/Busy presence (``/presence``, ``~/.aither/relay_presence.json``)
  - Threaded discussion forums (``/forum/categories``, ``/forum/threads/*``)
  - Direct AitherChat turns (Genesis ``/v1/chat`` or local Aither Router ``:8150/v1/chat/completions``)

Never disables TLS certificate verification on remote hosts; loopback self-signed certs
and AitherNet internal CA bundles are supported cleanly.
"""

from __future__ import annotations

import json
import os
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_RELAY_URL = "https://relay.aitherium.com/api/relay/v1"
AIM_STATUSES: tuple[str, ...] = ("online", "away", "busy")

_SAFE_NICK_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,96}$")
_SAFE_CHANNEL_RE = re.compile(r"^#?[A-Za-z0-9._-]{1,64}$")

BUILTIN_FORUM_CATEGORIES: tuple[dict[str, str], ...] = (
    {"id": "general", "name": "General", "description": "Company & community announcements"},
    {"id": "ideas", "name": "Ideas", "description": "Proposals, workflows, and improvements"},
    {"id": "support", "name": "Support", "description": "Questions and troubleshooting"},
    {"id": "agents", "name": "Agents", "description": "AI staff coordination and reviews"},
)


def aither_home() -> Path:
    try:
        from aither_constants import get_aither_home
        return Path(get_aither_home())
    except ImportError:
        return Path.home() / ".aither"  # health: allow HX001 -- standalone fallback outside aither_constants


def resolve_relay_url(home: Path | None = None) -> str:
    for key in ("AWRELAY_URL", "AITHER_RELAY_URL"):
        val = (os.environ.get(key) or "").strip().rstrip("/")
        if val:
            return val
    cfg = (home or aither_home()) / "relay.json"
    if cfg.is_file():
        try:
            data = json.loads(cfg.read_text(encoding="utf-8-sig"))
            val = str(data.get("url") or data.get("relay_url") or "").strip().rstrip("/")
            if val:
                return val
        except (OSError, ValueError):
            pass
    return DEFAULT_RELAY_URL


DEFAULT_CONTROL_PLANE = "https://api.aitherium.com"
GENESIS_PROXY_PREFIX = "/api/genesis"
MCP_GATEWAY_HOSTS: frozenset[str] = frozenset({"mcp.aitherium.com", "gateway.aitherium.com"})
MCP_GATEWAY_LOCAL_PORT = 8182


def names_mcp_gateway(url: str) -> bool:
    """True when *url* targets an MCP-only gateway (never a Genesis HTTP API base)."""
    try:
        parts = urllib.parse.urlsplit((url or "").strip())
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return False
    if not host:
        return False
    hosts = set(MCP_GATEWAY_HOSTS)
    for var in ("AITHER_MCP_URL", "AITHER_MCP_GATEWAY_URL"):
        try:
            other = urllib.parse.urlsplit((os.environ.get(var) or "").strip())
            if other.hostname:
                other_host = other.hostname.lower()
                hosts.add(other_host)
                if other.port and host == other_host and port == other.port:
                    return True
        except ValueError:
            continue
    if host in ("127.0.0.1", "localhost", "::1"):
        return port == MCP_GATEWAY_LOCAL_PORT
    return host in hosts


def resolve_genesis_url(home: Path | None = None) -> str:
    """Resolve canonical AitherGenesis API base URL (aligned with ``awdk/adk/control_plane.py``).

    Precedence:
      1. ``AITHER_GENESIS_URL`` -> ``AITHER_API_URL`` (rejecting MCP-only hosts/ports such as ``:8182``).
      2. ``relay.json`` / ``auth.json`` ``genesis_url`` (also guarded against MCP-only endpoints).
      3. ``(AITHER_PORTAL_URL | AITHER_ELYSIUM_URL | https://api.aitherium.com) + /api/genesis``.
    """
    for env_key in ("AITHER_GENESIS_URL", "AITHER_API_URL"):
        explicit = (os.environ.get(env_key) or "").strip()
        if explicit and not names_mcp_gateway(explicit):
            return explicit.rstrip("/")

    base = home or aither_home()
    for fname in ("relay.json", "auth.json"):
        cfg_file = base / fname
        if not cfg_file.is_file():
            continue
        try:
            data = json.loads(cfg_file.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        direct = str(data.get("genesis_url") or "").strip()
        if direct and not names_mcp_gateway(direct):
            return direct.rstrip("/")
        profiles = data.get("profiles")
        if isinstance(profiles, dict):
            active = data.get("active_profile")
            keys = ([active] if isinstance(active, str) and active in profiles else []) + list(profiles.keys())
            for k in keys:
                prof = profiles.get(k)
                if isinstance(prof, dict):
                    cand = str(prof.get("genesis_url") or "").strip()
                    if cand and not names_mcp_gateway(cand):
                        return cand.rstrip("/")

    portal = (
        os.environ.get("AITHER_PORTAL_URL")
        or os.environ.get("AITHER_ELYSIUM_URL")  # health: allow HX002 -- cross-repo awdk/adk/control_plane.py Genesis portal env contract
        or DEFAULT_CONTROL_PLANE
    ).strip().rstrip("/")
    return f"{portal}{GENESIS_PROXY_PREFIX}"


def resolve_relay_token(home: Path | None = None) -> str:
    for key in ("AWRELAY_TOKEN", "AITHER_RELAY_TOKEN"):
        val = (os.environ.get(key) or "").strip()
        if val:
            return val
    base = home or aither_home()
    bearer_file = base / "session-bearer"
    if bearer_file.is_file():
        try:
            val = bearer_file.read_text(encoding="utf-8-sig").strip()
            if val:
                return val
        except OSError:
            pass
    auth_file = base / "auth.json"
    if auth_file.is_file():
        try:
            data = json.loads(auth_file.read_text(encoding="utf-8-sig"))
            for key in ("relay_token", "access_token", "token", "bearer"):
                val = str(data.get(key) or "").strip()
                if val:
                    return val
        except (OSError, ValueError):
            pass
    return ""


def resolve_relay_nick(home: Path | None = None) -> str:
    for key in ("AWRELAY_NICK", "AITHER_RELAY_NICK"):
        val = (os.environ.get(key) or "").strip()
        if val and _SAFE_NICK_RE.match(val):
            return val
    auth_file = (home or aither_home()) / "auth.json"
    if auth_file.is_file():
        try:
            data = json.loads(auth_file.read_text(encoding="utf-8-sig"))
            for key in ("nick", "username", "handle"):
                val = str(data.get(key) or "").strip()
                if val and _SAFE_NICK_RE.match(val):
                    return val
        except (OSError, ValueError):
            pass
    fallback = (os.environ.get("USER") or os.environ.get("USERNAME") or "operator").strip()
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "-", fallback)[:32] or "operator"
    return cleaned


def normalize_channel(channel: str) -> str:
    raw = (channel or "").strip()
    if not raw or not _SAFE_CHANNEL_RE.match(raw):
        raise ValueError(f"invalid channel name: {channel!r}")
    return raw if raw.startswith("#") else f"#{raw}"


def validate_nick(nick: str) -> str:
    clean = (nick or "").strip().lstrip("@")
    if not clean or not _SAFE_NICK_RE.match(clean):
        raise ValueError(f"invalid nick: {nick!r}")
    return clean


def validate_id(value: str, label: str = "id") -> str:
    clean = (value or "").strip()
    if not clean or not _SAFE_ID_RE.match(clean):
        raise ValueError(f"invalid {label}: {value!r}")
    return clean


def _is_loopback_url(url: str) -> bool:
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return host in {"127.0.0.1", "localhost", "::1"}


def _ssl_context_for(url: str) -> ssl.SSLContext | None:
    if not url.startswith("https://"):
        return None
    if _is_loopback_url(url):
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    ca_bundle = (os.environ.get("AITHER_CA_BUNDLE") or "").strip()
    if ca_bundle and Path(ca_bundle).is_file():
        return ssl.create_default_context(cafile=ca_bundle)
    return ssl.create_default_context()


def _humanity_attestation(home: Path | None = None) -> str:
    path = (home or aither_home()) / "humanity-attestation"
    if not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8-sig").strip()
    except OSError:
        return ""


def load_aim_presence(home: Path | None = None) -> dict[str, Any]:
    path = (home or aither_home()) / "relay_presence.json"
    default = {"status": "online", "away_message": "", "updated_at": 0.0}
    if not path.is_file():
        return default
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        status = str(data.get("status") or "online").lower()
        if status not in AIM_STATUSES:
            status = "online"
        return {
            "status": status,
            "away_message": str(data.get("away_message") or "")[:160],
            "updated_at": float(data.get("updated_at") or 0.0),
        }
    except (OSError, ValueError, TypeError):
        return default


def save_aim_presence(status: str, away_message: str = "", home: Path | None = None) -> dict[str, Any]:
    clean_status = (status or "online").strip().lower()
    if clean_status not in AIM_STATUSES:
        raise ValueError(f"status must be one of {', '.join(AIM_STATUSES)}")
    payload = {
        "status": clean_status,
        "away_message": (away_message or "").strip()[:160],
        "updated_at": time.time(),
    }
    base = home or aither_home()
    base.mkdir(parents=True, exist_ok=True)
    path = base / "relay_presence.json"
    tmp = base / f".relay_presence.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)
    return payload


def board_for_channel(channel: str) -> str:
    """Map a relay channel (#general, #support, #awdk-forum) to its AitherRelay forum category id."""
    slug = (channel or "").strip().lstrip("#@").lower()
    base = slug.removesuffix("-forum")
    known = {
        "general", "ideas", "support", "agents",
        "awnix", "awdk", "awsh", "awconnect", "awstack",
        "showcase", "rfc", "devagents", "ainews", "technews", "projects",
    }
    return base if base in known else "general"


@dataclass
class RelayBuddySnapshot:
    online: bool = False
    relay_url: str = DEFAULT_RELAY_URL
    nick: str = "operator"
    aim_status: str = "online"
    away_message: str = ""
    channels: list[dict[str, Any]] = field(default_factory=list)
    people: list[dict[str, Any]] = field(default_factory=list)
    agents: list[dict[str, Any]] = field(default_factory=list)
    dm_partners: list[dict[str, Any]] = field(default_factory=list)
    forum_categories: list[dict[str, Any]] = field(default_factory=list)
    error: str = ""


class AitherRelayClient:
    """Lightweight stdlib HTTP client for AitherRelay channels, DMs, forums, presence, and AitherChat."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        token: str | None = None,
        nick: str | None = None,
        home: Path | None = None,
        genesis_url: str | None = None,
        router_url: str | None = None,
        timeout: float = 4.0,
    ) -> None:
        self.home = home or aither_home()
        self.base_url = (base_url or resolve_relay_url(self.home)).rstrip("/")
        self.token = token if token is not None else resolve_relay_token(self.home)
        self.nick = nick or resolve_relay_nick(self.home)
        explicit_genesis = (genesis_url or "").strip()
        if explicit_genesis and not names_mcp_gateway(explicit_genesis):
            self.genesis_url = explicit_genesis.rstrip("/")
        else:
            self.genesis_url = resolve_genesis_url(self.home)
        self.router_url = (router_url or os.environ.get("AITHER_ROUTER_URL") or "http://127.0.0.1:8150").rstrip("/").removesuffix("/v1")
        self.timeout = timeout

    def _request(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
        absolute_url: str | None = None,
        timeout: float | None = None,
    ) -> tuple[bool, int, Any]:
        url = absolute_url or f"{self.base_url}{path}"
        headers = {"Accept": "application/json", "User-Agent": "awsh-aitherrelay/1.0"}
        if self.token and not absolute_url:
            headers["Authorization"] = f"Bearer {self.token}"
        if extra_headers:
            headers.update(extra_headers)
        body: bytes | None = None
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        ctx = _ssl_context_for(url)
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout, context=ctx) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                data = json.loads(raw) if raw.strip() else {}
                return True, int(getattr(resp, "status", 200)), data
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                err_data = json.loads(raw) if raw.strip() else {"detail": f"HTTP {exc.code}"}
            except ValueError:
                err_data = {"detail": raw or f"HTTP {exc.code}"}
            return False, int(exc.code), err_data
        except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
            return False, 0, {"detail": str(exc)}

    # ── Presence (AIM style) ─────────────────────────────────────────────

    def set_presence(self, status: str, away_message: str = "") -> tuple[bool, dict[str, Any]]:
        saved = save_aim_presence(status, away_message, home=self.home)
        ok, _, _ = self._request(
            "POST",
            "/presence",
            payload={
                "nick": self.nick,
                "status": saved["status"],
                "away_message": saved["away_message"],
            },
            timeout=2.5,
        )
        return ok, saved

    # ── Channels ─────────────────────────────────────────────────────────

    def list_channels(self) -> tuple[bool, list[dict[str, Any]], str]:
        ok, code, data = self._request("GET", "/channels")
        if not ok:
            return False, [], str(data.get("detail") or f"HTTP {code}")
        raw = data.get("channels") if isinstance(data, dict) else data
        if not isinstance(raw, list):
            return True, [], ""
        channels: list[dict[str, Any]] = []
        for item in raw:
            if isinstance(item, str):
                channels.append({"name": item if item.startswith("#") else f"#{item}", "here": 0})
            elif isinstance(item, dict):
                name = str(item.get("name") or item.get("channel") or "").strip()
                if not name:
                    continue
                if not name.startswith("#"):
                    name = f"#{name}"
                channels.append(
                    {
                        "name": name,
                        "topic": str(item.get("topic") or ""),
                        "here": int(item.get("here") or item.get("member_count") or item.get("online") or 0),
                    }
                )
        return True, channels, ""

    def fetch_channel_messages(self, channel: str, *, limit: int = 40) -> tuple[bool, list[dict[str, Any]], str]:
        ch = normalize_channel(channel)
        encoded = urllib.parse.quote(ch, safe="")
        ok, code, data = self._request("GET", f"/channels/{encoded}/messages?limit={max(1, min(limit, 100))}")
        if not ok:
            return False, [], str(data.get("detail") or f"HTTP {code}")
        rows = data.get("messages") if isinstance(data, dict) else data
        return True, (rows if isinstance(rows, list) else []), ""

    def send_channel_message(self, channel: str, content: str) -> tuple[bool, dict[str, Any], str]:
        ch = normalize_channel(channel)
        text = (content or "").strip()
        if not text:
            return False, {}, "message content cannot be empty"
        encoded = urllib.parse.quote(ch, safe="")
        extra: dict[str, str] = {}
        att = _humanity_attestation(self.home)
        if att:
            extra["X-Door-Attestation"] = att
        ok, code, data = self._request(
            "POST",
            f"/channels/{encoded}/messages",
            payload={"nick": self.nick, "content": text},
            extra_headers=extra,
        )
        if not ok:
            return False, {}, str(data.get("detail") or f"HTTP {code}")
        return True, (data if isinstance(data, dict) else {"ok": True}), ""

    # ── Direct Messages (Human<->Human, Human<->Agent, Agent<->Human) ────

    def list_dm_partners(self) -> tuple[bool, list[dict[str, Any]], str]:
        q = urllib.parse.urlencode({"nick": self.nick})
        ok, code, data = self._request("GET", f"/dms/partners?{q}")
        if not ok:
            return False, [], str(data.get("detail") or f"HTTP {code}")
        partners = data.get("partners") if isinstance(data, dict) else data
        return True, (partners if isinstance(partners, list) else []), ""

    def fetch_dm_messages(self, partner: str, *, limit: int = 50) -> tuple[bool, list[dict[str, Any]], str]:
        target = validate_nick(partner)
        q = urllib.parse.urlencode({"nick": self.nick, "limit": max(1, min(limit, 100))})
        ok, code, data = self._request("GET", f"/dms/{urllib.parse.quote(target, safe='')}?{q}")
        if not ok:
            return False, [], str(data.get("detail") or f"HTTP {code}")
        msgs = data.get("messages") if isinstance(data, dict) else data
        return True, (msgs if isinstance(msgs, list) else []), ""

    def send_dm(self, partner: str, content: str) -> tuple[bool, dict[str, Any], str]:
        target = validate_nick(partner)
        text = (content or "").strip()
        if not text:
            return False, {}, "DM content cannot be empty"
        q = urllib.parse.urlencode({"nick": self.nick})
        ok, code, data = self._request(
            "POST",
            f"/dms?{q}",
            payload={"to_nick": target, "content": text},
        )
        if not ok:
            return False, {}, str(data.get("detail") or f"HTTP {code}")
        return True, (data if isinstance(data, dict) else {"ok": True}), ""

    # ── Forums (/v1/forum/*) ─────────────────────────────────────────────

    def list_forum_categories(self) -> tuple[bool, list[dict[str, Any]], str]:
        ok, code, data = self._request("GET", "/forum/categories")
        if not ok:
            return False, list(BUILTIN_FORUM_CATEGORIES), str(data.get("detail") or f"HTTP {code}")
        cats = data.get("categories") if isinstance(data, dict) else data
        if not isinstance(cats, list) or not cats:
            return True, list(BUILTIN_FORUM_CATEGORIES), ""
        return True, cats, ""

    def list_forum_threads(self, category_id: str) -> tuple[bool, list[dict[str, Any]], str]:
        cat = validate_id(category_id, "category_id")
        ok, code, data = self._request("GET", f"/forum/categories/{urllib.parse.quote(cat, safe='')}/threads")
        if not ok:
            return False, [], str(data.get("detail") or f"HTTP {code}")
        threads = data.get("threads") if isinstance(data, dict) else data
        return True, (threads if isinstance(threads, list) else []), ""

    def read_forum_thread(self, thread_id: str) -> tuple[bool, dict[str, Any], list[dict[str, Any]], str]:
        tid = validate_id(thread_id, "thread_id")
        ok, code, data = self._request("GET", f"/forum/threads/{urllib.parse.quote(tid, safe='')}")
        if not ok:
            return False, {}, [], str(data.get("detail") or f"HTTP {code}")
        if not isinstance(data, dict):
            return True, {}, [], ""
        thread = data.get("thread") if isinstance(data.get("thread"), dict) else data
        posts = data.get("posts") if isinstance(data.get("posts"), list) else []
        return True, thread, posts, ""

    def create_forum_thread(
        self, category_id: str, title: str, content: str
    ) -> tuple[bool, dict[str, Any], str]:
        cat = validate_id(category_id, "category_id")
        clean_title = (title or "").strip()
        clean_body = (content or "").strip()
        if not clean_title or not clean_body:
            return False, {}, "both thread title and body are required"
        ok, code, data = self._request(
            "POST",
            "/forum/threads",
            payload={
                "category_id": cat,
                "title": clean_title,
                "content": clean_body,
                "author": self.nick,
            },
        )
        if not ok:
            return False, {}, str(data.get("detail") or f"HTTP {code}")
        return True, (data if isinstance(data, dict) else {"ok": True}), ""

    def reply_forum_thread(self, thread_id: str, content: str) -> tuple[bool, dict[str, Any], str]:
        tid = validate_id(thread_id, "thread_id")
        clean_body = (content or "").strip()
        if not clean_body:
            return False, {}, "reply body cannot be empty"
        ok, code, data = self._request(
            "POST",
            f"/forum/threads/{urllib.parse.quote(tid, safe='')}/posts",
            payload={"content": clean_body, "author": self.nick},
        )
        if not ok:
            return False, {}, str(data.get("detail") or f"HTTP {code}")
        return True, (data if isinstance(data, dict) else {"ok": True}), ""

    # ── Buddy List Snapshot (AIM style) ──────────────────────────────────

    def fetch_buddy_snapshot(self) -> RelayBuddySnapshot:
        pres = load_aim_presence(self.home)
        snap = RelayBuddySnapshot(
            relay_url=self.base_url,
            nick=self.nick,
            aim_status=pres["status"],
            away_message=pres["away_message"],
        )
        ch_ok, channels, ch_err = self.list_channels()
        dm_ok, partners, _ = self.list_dm_partners()
        cat_ok, categories, _ = self.list_forum_categories()

        snap.online = ch_ok or dm_ok or cat_ok
        snap.channels = channels
        snap.dm_partners = partners
        snap.forum_categories = categories
        if not snap.online:
            snap.error = ch_err or "AitherRelay unreachable"

        # Best-effort presence roster (humans + agents)
        p_ok, _, p_data = self._request("GET", "/presence", timeout=2.5)
        people: list[dict[str, Any]] = []
        agents: list[dict[str, Any]] = []
        seen_people: set[str] = {self.nick.lower()}
        seen_agents: set[str] = set()

        if p_ok and isinstance(p_data, dict):
            users = p_data.get("users") or p_data.get("presence") or []
            if isinstance(users, dict):
                iter_users = [{"nick": k, **(v if isinstance(v, dict) else {"status": v})} for k, v in users.items()]
            elif isinstance(users, list):
                iter_users = [u for u in users if isinstance(u, dict)]
            else:
                iter_users = []
            for entry in iter_users:
                nick = str(entry.get("nick") or entry.get("name") or "").strip()
                if not nick:
                    continue
                is_agent = bool(entry.get("is_agent") or entry.get("agent") or entry.get("kind") == "agent")
                status = str(entry.get("status") or ("online" if entry.get("online", True) else "offline")).lower()
                row = {"nick": nick, "status": status, "online": status != "offline", "is_agent": is_agent}
                if is_agent:
                    if nick.lower() not in seen_agents:
                        seen_agents.add(nick.lower())
                        agents.append(row)
                else:
                    if nick.lower() not in seen_people:
                        seen_people.add(nick.lower())
                        people.append(row)

        # Fold DM partners into People/Agents so AIM Buddy List is populated even if /presence is quiet
        for pt in partners:
            if not isinstance(pt, dict):
                continue
            nick = str(pt.get("nick") or pt.get("partner") or "").strip()
            if not nick:
                continue
            is_agent = bool(pt.get("is_agent") or pt.get("agent"))
            row = {
                "nick": nick,
                "status": "online" if pt.get("online") else "offline",
                "online": bool(pt.get("online")),
                "is_agent": is_agent,
                "unread": int(pt.get("unread") or 0),
            }
            if is_agent:
                if nick.lower() not in seen_agents:
                    seen_agents.add(nick.lower())
                    agents.append(row)
            else:
                if nick.lower() not in seen_people:
                    seen_people.add(nick.lower())
                    people.append(row)

        snap.people = sorted(people, key=lambda r: (not r["online"], r["nick"].lower()))
        snap.agents = sorted(agents, key=lambda r: (not r["online"], r["nick"].lower()))
        return snap

    # ── AitherChat (Local-First Router or Genesis AitherChat) ────────────

    def send_aitherchat_message(
        self,
        prompt: str,
        *,
        history: list[dict[str, str]] | None = None,
        model: str = "",
    ) -> tuple[bool, str, str]:
        text = (prompt or "").strip()
        if not text:
            return False, "", "prompt cannot be empty"

        # 1. Try local/configured AitherGenesis AitherChat endpoint (never hit MCP-only hosts/ports)
        genesis_base = self.genesis_url
        headers: dict[str, str] = {}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if genesis_base and not names_mcp_gateway(genesis_base):
            ok, _, data = self._request(
                "POST",
                "",
                absolute_url=f"{genesis_base}/v1/chat",
                payload={"message": text, "nick": self.nick, "history": history or []},
                extra_headers=headers,
                timeout=15.0,
            )
            if ok and isinstance(data, dict):
                reply = str(data.get("reply") or data.get("response") or data.get("content") or "").strip()
                if reply:
                    return True, reply, "aitherchat"

        # 2. Fall back to local Aither Router (:8150 OpenAI-compatible, $0 sovereign local-first)
        router_base = self.router_url
        messages = [*(history or []), {"role": "user", "content": text}]
        ok2, code2, data2 = self._request(
            "POST",
            "",
            absolute_url=f"{router_base}/v1/chat/completions",
            payload={"model": model or "aither-orchestrator", "messages": messages, "stream": False},
            extra_headers=headers,
            timeout=20.0,
        )
        if ok2 and isinstance(data2, dict):
            choices = data2.get("choices") or []
            if choices and isinstance(choices[0], dict):
                msg = choices[0].get("message") or {}
                reply = str(msg.get("content") or "").strip()
                if reply:
                    return True, reply, "local-router"
        detail = str(data2.get("detail") if isinstance(data2, dict) else f"HTTP {code2}")
        return False, "", f"AitherChat & local router unavailable ({detail})"
