"""In-session Multi-Tab Bar, Multi-Session Switcher, and ``/tab`` / ``/sessions`` / ``/copilot`` commands.

Brings native browser-style session tabs and live ``awcopilot`` (OpenCopilot + :8150 Fusion +
:8362 harness fleet) controls directly into the active ``aither`` TUI — no juggling OS terminals:

- Always-visible compact tab strip above the composer (clickable via mouse or driven by hotkeys):
    ``Alt+T`` new tab · ``Alt+W`` close tab · ``Alt+1..9`` jump to tab · ``Alt+←/→`` cycle tabs
    ``Alt+C`` cycle Copilot Fusion preset · ``Ctrl+O`` / ``F8`` open 3-pane multi-session Cockpit
- Slash commands:
    ``/tab`` (alias ``/tabs``): ``new [title]``, ``<n|id|title>``, ``next``, ``prev``, ``close [n]``,
    ``rename <title>``, ``bg <prompt>``, ``bar [on|off]``, ``list``
    ``/sessions``: unified local tabs + recent SQLite sessions + live ``:8362`` fleet & ``awcopilot``
    ``/copilot`` (alias ``/awcopilot``): status, preset, mode, workflow, run, sync
"""

from __future__ import annotations

import os
import shlex
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from aither_cli.awcopilot_bridge import (
    COPILOT_EXEC_MODES,
    COPILOT_PRESET_CYCLE,
    CopilotSnapshot,
    cycle_copilot_preset,
    drain_awsh_inbox,
    fetch_copilot_snapshot,
    get_cached_copilot_snapshot,
    list_awsh_sessions,
    publish_awsh_session,
    run_copilot_fusion,
    send_to_awsh_session,
    set_copilot_exec_mode,
    set_copilot_preset,
    set_copilot_workflow,
    unpublish_awsh_session,
)


@dataclass
class SessionTab:
    """One pinned session tab inside the running ``aither`` TUI window."""

    session_id: str
    title: str = ""
    cwd: str = ""
    model: str = ""
    created_at: float = field(default_factory=time.time)

    def display_title(self, max_len: int = 18) -> str:
        raw = (self.title or "").strip() or (self.session_id[:8] if self.session_id else "session")
        if len(raw) <= max_len:
            return raw
        return raw[: max(1, max_len - 1)] + "…"


class TabSessionManager:
    """Manages multiple in-window session tabs synchronized with SQLite, Cockpit, and ``awcopilot``."""

    def __init__(self, cli: Any) -> None:
        self.cli = cli
        self.tabs: list[SessionTab] = []
        self.bar_visible: bool = True
        self._last_publish_ts: float = 0.0
        self._published_sids: set[str] = set()
        self.sync_current_tab()

    # ── Tab roster synchronization ─────────────────────────────────────────

    def _current_title(self, sid: str, *, default_index: int | None = None) -> str:
        # 1. Explicit status-bar title if available
        if hasattr(self.cli, "_get_status_bar_session_title"):
            try:
                t = str(self.cli._get_status_bar_session_title() or "").strip()
                if t:
                    return t
            except Exception:
                pass
        # 2. Session DB title
        db = getattr(self.cli, "_session_db", None)
        if db is not None and sid:
            try:
                meta = db.get_session(sid) or {}
                t = str(meta.get("title") or "").strip()
                if t:
                    return t
            except Exception:
                pass
        # 3. First user message snippet
        hist = getattr(self.cli, "conversation_history", None) or []
        for msg in hist:
            if isinstance(msg, dict) and msg.get("role") == "user":
                content = str(msg.get("content") or "").strip().splitlines()
                if content:
                    return content[0][:32]
        idx = default_index if default_index is not None else (len(self.tabs) + 1)
        return f"Tab {max(1, idx)}"

    def sync_current_tab(self) -> SessionTab | None:
        """Ensure the CLI's current ``session_id`` is registered and up to date in ``self.tabs``."""
        sid = str(getattr(self.cli, "session_id", "") or "").strip()
        if not sid:
            return None
        existing_idx = next((i for i, tab in enumerate(self.tabs) if tab.session_id == sid), None)
        existing = self.tabs[existing_idx] if existing_idx is not None else None
        title = self._current_title(
            sid,
            default_index=(existing_idx + 1) if existing_idx is not None else (len(self.tabs) + 1),
        )
        model = str(getattr(self.cli, "model", "") or "")
        cwd = os.getenv("TERMINAL_CWD") or os.getcwd()

        if existing is None:
            existing = SessionTab(session_id=sid, title=title, cwd=cwd, model=model)
            self.tabs.append(existing)
        else:
            if title and (
                not existing.title
                or (existing.title.startswith("Tab ") and not title.startswith("Tab "))
                or existing.title == sid[:8]
                or (title != existing.title and not title.startswith("Tab "))
            ):
                existing.title = title
            if model:
                existing.model = model
            if cwd:
                existing.cwd = cwd

        # Keep Cockpit's pinned_ids in lockstep with open tabs.
        pinned = list(getattr(self.cli, "_cockpit_pinned_ids", []) or [])
        for tab in self.tabs:
            if tab.session_id and tab.session_id not in pinned:
                pinned.append(tab.session_id)
        self.cli._cockpit_pinned_ids = pinned
        return existing

    def register_pinned(self, session_ids: list[str]) -> int:
        """Add multiple session IDs (e.g. from ``/resume 2,3,4`` or Cockpit) as live tabs."""
        added = 0
        db = getattr(self.cli, "_session_db", None)
        known = {t.session_id for t in self.tabs}
        for sid in session_ids:
            sid = str(sid or "").strip()
            if not sid or sid in known:
                continue
            title = ""
            cwd = ""
            if db is not None:
                try:
                    meta = db.get_session(sid) or {}
                    title = str(meta.get("title") or "").strip()
                    cwd = str(meta.get("cwd") or "").strip()
                except Exception:
                    pass
            self.tabs.append(SessionTab(session_id=sid, title=title or sid[:10], cwd=cwd))
            known.add(sid)
            added += 1
        self.sync_current_tab()
        return added

    def active_index(self) -> int:
        sid = str(getattr(self.cli, "session_id", "") or "").strip()
        for idx, tab in enumerate(self.tabs):
            if tab.session_id == sid:
                return idx
        return 0

    # ── Tab mutations ──────────────────────────────────────────────────────

    def _guard_busy(self, action: str) -> str | None:
        if getattr(self.cli, "_agent_running", False):
            return (
                f"Active turn is running — cannot {action} mid-stream. "
                "Use `/tab bg <prompt>` to launch a parallel background session, "
                "`Ctrl+O` for Cockpit, or `Ctrl+C` to pause first."
            )
        return None

    def new_tab(self, title: str | None = None) -> tuple[bool, str]:
        """Open a fresh session tab while keeping the current session pinned in the tab strip."""
        self.sync_current_tab()
        if err := self._guard_busy("switch to a new tab"):
            return False, err

        prev_sid = str(getattr(self.cli, "session_id", "") or "").strip()
        # Flush current session before rotating so nothing is lost.
        db = getattr(self.cli, "_session_db", None)
        if db is not None and prev_sid:
            agent = getattr(self.cli, "agent", None)
            if agent is not None and hasattr(agent, "_flush_messages_to_session_db"):
                try:
                    agent._flush_messages_to_session_db(
                        self.cli.conversation_history,
                        conversation_history=self.cli.conversation_history,
                    )
                except Exception:
                    pass
            # Ensure even an empty session row survives switching back later.
            try:
                if not db.get_session(prev_sid):
                    db.create_session(
                        session_id=prev_sid,
                        source=os.environ.get("AITHER_SESSION_SOURCE", "cli"),
                        model=getattr(self.cli, "model", None),
                    )
            except Exception:
                pass

        if not hasattr(self.cli, "new_session"):
            return False, "Session creation unavailable in this CLI mode"

        self.cli.new_session(silent=True, title=(title or "").strip() or None)
        new_sid = str(getattr(self.cli, "session_id", "") or "").strip()
        # Re-open previous tab in DB if it was marked ended, keep it in self.tabs.
        tab_title = (title or "").strip() or f"Tab {len(self.tabs) + 1}"
        if new_sid:
            tab = SessionTab(
                session_id=new_sid,
                title=tab_title,
                cwd=os.getenv("TERMINAL_CWD") or os.getcwd(),
                model=str(getattr(self.cli, "model", "") or ""),
            )
            if not any(t.session_id == new_sid for t in self.tabs):
                self.tabs.append(tab)
            else:
                for t in self.tabs:
                    if t.session_id == new_sid and title:
                        t.title = tab_title
            if db is not None and title:
                try:
                    db.set_session_title(new_sid, tab_title)
                except Exception:
                    pass
        self.sync_current_tab()
        self.publish_heartbeat(force=True)
        idx = self.active_index() + 1
        return True, f"Opened tab [{idx}] {tab_title} ({new_sid[:12]})"

    def switch_tab(self, target: int | str) -> tuple[bool, str]:
        """Switch the active terminal view to another tab by 1-based index, session ID, or title."""
        self.sync_current_tab()
        if err := self._guard_busy("switch tabs"):
            return False, err
        if not self.tabs:
            return False, "No tabs open"

        chosen: SessionTab | None = None
        if isinstance(target, int):
            if 1 <= target <= len(self.tabs):
                chosen = self.tabs[target - 1]
            else:
                return False, f"Tab {target} out of range (1..{len(self.tabs)})"
        else:
            raw = str(target).strip()
            if raw.isdigit():
                num = int(raw)
                if 1 <= num <= len(self.tabs):
                    chosen = self.tabs[num - 1]
                else:
                    return False, f"Tab {num} out of range (1..{len(self.tabs)})"
            else:
                low = raw.lower()
                for tab in self.tabs:
                    if tab.session_id == raw or tab.session_id.startswith(raw) or tab.title.lower() == low:
                        chosen = tab
                        break
                if chosen is None:
                    for tab in self.tabs:
                        if low in tab.title.lower():
                            chosen = tab
                            break

        if chosen is None:
            return False, f"No open tab matching '{target}'"

        cur_sid = str(getattr(self.cli, "session_id", "") or "").strip()
        if chosen.session_id == cur_sid:
            idx = self.active_index() + 1
            return True, f"Already on tab [{idx}] {chosen.display_title(28)}"

        if hasattr(self.cli, "_handle_resume_command"):
            self.cli._handle_resume_command(f"/resume {chosen.session_id}")
        else:
            self.cli.session_id = chosen.session_id

        self.sync_current_tab()
        self.publish_heartbeat(force=True)
        idx = self.active_index() + 1
        return True, f"Switched to tab [{idx}] {chosen.display_title(28)}"

    def cycle_tab(self, delta: int) -> tuple[bool, str]:
        self.sync_current_tab()
        if len(self.tabs) < 2:
            return False, "Only 1 tab open — press Alt+T or run /tab new to open another tab"
        nxt = (self.active_index() + delta) % len(self.tabs)
        return self.switch_tab(nxt + 1)

    def close_tab(self, target: int | str | None = None) -> tuple[bool, str]:
        self.sync_current_tab()
        if len(self.tabs) <= 1:
            return False, "Cannot close the last tab (use /exit to quit)"
        if target is None:
            idx = self.active_index()
        elif isinstance(target, int) or str(target).strip().isdigit():
            num = int(target)
            if not (1 <= num <= len(self.tabs)):
                return False, f"Tab {num} out of range (1..{len(self.tabs)})"
            idx = num - 1
        else:
            raw = str(target).strip().lower()
            idx = next(
                (i for i, t in enumerate(self.tabs) if t.session_id.lower().startswith(raw) or raw in t.title.lower()),
                -1,
            )
            if idx < 0:
                return False, f"No open tab matching '{target}'"

        closing = self.tabs[idx]
        cur_sid = str(getattr(self.cli, "session_id", "") or "").strip()
        if closing.session_id == cur_sid:
            if err := self._guard_busy("close the active tab"):
                return False, err
            neighbor_idx = idx - 1 if idx > 0 else idx + 1
            neighbor = self.tabs[neighbor_idx]
            ok, msg = self.switch_tab(neighbor.session_id)
            if not ok:
                return False, msg

        self.tabs = [t for t in self.tabs if t.session_id != closing.session_id]
        pinned = list(getattr(self.cli, "_cockpit_pinned_ids", []) or [])
        if closing.session_id in pinned:
            pinned.remove(closing.session_id)
            self.cli._cockpit_pinned_ids = pinned
        self.publish_heartbeat(force=True)
        return True, f"Closed tab '{closing.display_title(24)}' (saved in history — reopen anytime with /resume)"

    def rename_active_tab(self, title: str) -> tuple[bool, str]:
        clean = (title or "").strip()
        if not clean:
            return False, "Usage: /tab rename <title>"
        cur = self.sync_current_tab()
        if cur is None:
            return False, "No active session"
        cur.title = clean
        db = getattr(self.cli, "_session_db", None)
        if db is not None:
            try:
                db.set_session_title(cur.session_id, clean)
            except Exception:
                pass
        self.publish_heartbeat(force=True)
        return True, f"Renamed active tab -> {clean}"

    # ── Heartbeat & awcopilot inbox integration ────────────────────────────

    def publish_heartbeat(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if not force and (now - self._last_publish_ts) < 4.5:
            return
        self._last_publish_ts = now
        cur = self.sync_current_tab()
        if cur is None:
            return
        snap = get_cached_copilot_snapshot(trigger_refresh=False)
        status = "busy" if getattr(self.cli, "_agent_running", False) else "idle"
        tab_rows = [
            {
                "index": i + 1,
                "id": t.session_id,
                "title": t.display_title(32),
                "active": t.session_id == cur.session_id,
            }
            for i, t in enumerate(self.tabs)
        ]
        # Clean up any previously published session_id if this process rotated sessions.
        for old_sid in list(self._published_sids):
            if old_sid != cur.session_id:
                unpublish_awsh_session(old_sid)
                self._published_sids.discard(old_sid)
        publish_awsh_session(
            session_id=cur.session_id,
            title=cur.title,
            cwd=cur.cwd,
            model=str(getattr(self.cli, "model", "") or cur.model),
            status=status,
            tabs=tab_rows,
            copilot_preset=snap.preset,
            copilot_mode=snap.exec_mode,
            workflow_id=snap.workflow_id,
        )
        self._published_sids.add(cur.session_id)

    def poll_inbox(self) -> int:
        """Drain incoming messages from ``awcopilot`` / ``:8362`` into the CLI's ``_pending_input``."""
        sid = str(getattr(self.cli, "session_id", "") or "").strip()
        if not sid:
            return 0
        msgs = drain_awsh_inbox(sid)
        if not msgs:
            return 0
        q = getattr(self.cli, "_pending_input", None)
        delivered = 0
        for item in msgs:
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            sender = str(item.get("sender") or "awcopilot")
            if q is not None:
                q.put(text)
                delivered += 1
                try:
                    from aither_cli.awdesk_bridge import get_trace_ring

                    get_trace_ring().record("session", f"inbox:{sender}", text[:120], session_id=sid)
                except Exception:
                    pass
        if delivered and hasattr(self.cli, "_invalidate"):
            try:
                self.cli._invalidate(min_interval=0.0)
            except Exception:
                pass
        return delivered

    def cleanup(self) -> None:
        for sid in list(self._published_sids):
            unpublish_awsh_session(sid)
        self._published_sids.clear()


def get_tab_manager(cli: Any) -> TabSessionManager:
    mgr = getattr(cli, "_tab_manager", None)
    if not isinstance(mgr, TabSessionManager):
        mgr = TabSessionManager(cli)
        cli._tab_manager = mgr
    return mgr


# ── Interactive Tab Bar renderer (prompt_toolkit formatted text + mouse) ────

def _dispatch_tab_action(cli: Any, fn) -> None:
    """Run a tab/copilot click or hotkey action cleanly without blocking the UI loop."""
    def _run() -> None:
        try:
            ok, msg = fn()
            if msg:
                print(f"  {'◈' if ok else '⚠'} {msg}", flush=True)
        except Exception as exc:
            print(f"  ⚠ {exc}", flush=True)
        if hasattr(cli, "_invalidate"):
            try:
                cli._invalidate(min_interval=0.0)
            except Exception:
                pass

    # Use a short helper thread if we are inside an active prompt_toolkit event handler.
    threading.Thread(target=_run, name="aither-tab-action", daemon=True).start()


def _mouse_click_handler(callback):
    def _handler(mouse_event) -> None:
        try:
            from prompt_toolkit.mouse_events import MouseEventType

            if mouse_event.event_type == MouseEventType.MOUSE_UP:
                callback()
        except Exception:
            pass

    return _handler


def _frag_width(cli: Any, text: str) -> int:
    if hasattr(cli, "_status_bar_display_width"):
        try:
            return int(cli._status_bar_display_width(text))
        except Exception:
            pass
    return len(text)


def tab_bar_fragments(cli: Any) -> list[tuple]:
    """Render the live 1-line multi-tab + ``awcopilot`` bar above the composer."""
    mgr = get_tab_manager(cli)
    mgr.sync_current_tab()
    width = max(40, cli._get_tui_terminal_width() if hasattr(cli, "_get_tui_terminal_width") else 100)
    cur_sid = str(getattr(cli, "session_id", "") or "").strip()
    busy = bool(getattr(cli, "_agent_running", False))

    def _invalidate() -> None:
        if hasattr(cli, "_invalidate"):
            try:
                cli._invalidate(min_interval=0.25)
            except Exception:
                pass

    snap: CopilotSnapshot = get_cached_copilot_snapshot(max_age_s=6.0, trigger_refresh=True, on_updated=_invalidate)

    left: list[tuple] = [("class:tab-bar-dim", " ◈ ")]
    used_left = _frag_width(cli, " ◈ ")

    # Reserve room for [+] button and right-side COPILOT + cockpit pills.
    right: list[tuple] = []
    used_right = 0

    def _cycle_preset_click() -> None:
        def _do():
            ok, _, msg = cycle_copilot_preset(snap.preset)
            mgr.publish_heartbeat(force=True)
            return ok, msg

        _dispatch_tab_action(cli, _do)

    def _open_cockpit_click() -> None:
        from aither_cli.cli_cockpit import open_cockpit

        open_cockpit(cli)

    # Copilot pill (always synced with :8150 + ~/.aither/copilot_runtime.json)
    cp_dot = "●" if snap.router_online else "○"
    saved_part = f" · ${snap.saved_vs_copilot_usd:.0f} saved" if snap.saved_vs_copilot_usd > 0 else ""
    kv_part = f" · {snap.kv_badge}" if snap.kv_badge else ""
    cp_wide = f" ⚡ {snap.preset_label}·{snap.mode_label}·{snap.workflow_id}{saved_part}{kv_part} {cp_dot} "
    cp_full = f" ⚡ {snap.preset_label}·{snap.mode_label}·{snap.workflow_id}{saved_part} {cp_dot} "
    cp_short = f" ⚡ {snap.preset_label} {cp_dot} "

    fleet_total = max(snap.harness_sessions, snap.awsh_live_sessions)
    fleet_badge = f" ({fleet_total})" if fleet_total > 0 else ""
    cockpit_text = f" Ctrl+O cockpit{fleet_badge} "

    if width >= 152 and kv_part:
        right.append(("class:tab-copilot", cp_wide, _mouse_click_handler(_cycle_preset_click)))
        right.append(("class:tab-bar-dim", "│"))
        right.append(("class:tab-fleet", cockpit_text, _mouse_click_handler(_open_cockpit_click)))
        used_right = _frag_width(cli, cp_wide + "│" + cockpit_text)
    elif width >= 112:
        right.append(("class:tab-copilot", cp_full, _mouse_click_handler(_cycle_preset_click)))
        right.append(("class:tab-bar-dim", "│"))
        right.append(("class:tab-fleet", cockpit_text, _mouse_click_handler(_open_cockpit_click)))
        used_right = _frag_width(cli, cp_full + "│" + cockpit_text)
    elif width >= 78:
        right.append(("class:tab-copilot", cp_short, _mouse_click_handler(_cycle_preset_click)))
        right.append(("class:tab-bar-dim", "│"))
        right.append(("class:tab-fleet", cockpit_text, _mouse_click_handler(_open_cockpit_click)))
        used_right = _frag_width(cli, cp_short + "│" + cockpit_text)
    else:
        right.append(("class:tab-copilot", cp_short, _mouse_click_handler(_cycle_preset_click)))
        used_right = _frag_width(cli, cp_short)

    plus_text = " [+] "
    plus_w = _frag_width(cli, plus_text)
    tabs_budget = max(16, width - used_left - used_right - plus_w - 2)

    # Fit as many tabs as possible, always prioritizing the active tab.
    active_i = mgr.active_index()
    max_title = 16 if len(mgr.tabs) <= 3 else (12 if len(mgr.tabs) <= 5 else 9)

    def _tab_chip(idx: int, tab: SessionTab) -> tuple[str, str]:
        is_active = tab.session_id == cur_sid
        glyph = "▶" if (is_active and busy) else ("●" if is_active else "○")
        label = f" {idx + 1}:{tab.display_title(max_title)} {glyph} "
        style = "class:tab-busy" if (is_active and busy) else ("class:tab-active" if is_active else "class:tab-inactive")
        return style, label

    rendered_tabs: list[tuple[int, str, str, int]] = []
    acc_w = 0
    for idx, tab in enumerate(mgr.tabs):
        st, txt = _tab_chip(idx, tab)
        w = _frag_width(cli, txt) + (1 if rendered_tabs else 0)
        if acc_w + w <= tabs_budget or idx == active_i:
            rendered_tabs.append((idx, st, txt, w))
            acc_w += w
        else:
            break

    # If active tab wasn't reached yet due to narrow width, replace the last shown with active.
    if mgr.tabs and not any(r[0] == active_i for r in rendered_tabs):
        st, txt = _tab_chip(active_i, mgr.tabs[active_i])
        rendered_tabs = [(active_i, st, txt, _frag_width(cli, txt))]

    for pos, (idx, st, txt, _) in enumerate(rendered_tabs):
        if pos > 0:
            left.append(("class:tab-bar-dim", " "))
            used_left += 1
        target_num = idx + 1
        left.append((st, txt, _mouse_click_handler(lambda n=target_num: _dispatch_tab_action(cli, lambda: mgr.switch_tab(n)))))
        used_left += _frag_width(cli, txt)

    if len(rendered_tabs) < len(mgr.tabs):
        more = f" +{len(mgr.tabs) - len(rendered_tabs)}"
        if used_left + _frag_width(cli, more) + plus_w + used_right < width:
            left.append(("class:tab-bar-dim", more))
            used_left += _frag_width(cli, more)

    left.append(("class:tab-new", plus_text, _mouse_click_handler(lambda: _dispatch_tab_action(cli, lambda: mgr.new_tab()))))
    used_left += plus_w

    pad_len = max(1, width - used_left - used_right)
    return left + [("class:tab-bar", " " * pad_len)] + right


# ── Slash command handlers: /tab, /sessions, /copilot ──────────────────────

def handle_tab_command(cli: Any, cmd_original: str) -> None:
    """Handle ``/tab`` / ``/tabs`` — create, switch, rename, close, or toggle the multi-tab bar."""
    mgr = get_tab_manager(cli)
    mgr.sync_current_tab()
    try:
        parts = shlex.split(cmd_original.strip())
    except ValueError:
        parts = cmd_original.strip().split()
    args = parts[1:]

    if not args or args[0].lower() in {"list", "ls"}:
        cur_sid = str(getattr(cli, "session_id", "") or "")
        print(f"  ◈ Open Tabs ({len(mgr.tabs)}) — Alt+1..9 jump · Alt+←/→ cycle · Alt+T new · Alt+W close · Ctrl+O cockpit")
        for i, tab in enumerate(mgr.tabs, 1):
            mark = "●" if tab.session_id == cur_sid else "○"
            active_tag = " [active]" if tab.session_id == cur_sid else ""
            print(f"    [{i}] {mark} {tab.display_title(36)}{active_tag}  ({tab.session_id[:14]})")
        return

    sub = args[0].lower()
    if sub in {"new", "open", "add", "+"}:
        title = " ".join(args[1:]).strip() or None
        ok, msg = mgr.new_tab(title=title)
        print(f"  {'◈' if ok else '⚠'} {msg}")
        return
    if sub in {"next", "n"}:
        ok, msg = mgr.cycle_tab(1)
        print(f"  {'◈' if ok else '⚠'} {msg}")
        return
    if sub in {"prev", "previous", "p"}:
        ok, msg = mgr.cycle_tab(-1)
        print(f"  {'◈' if ok else '⚠'} {msg}")
        return
    if sub in {"close", "rm", "del"}:
        target = args[1] if len(args) > 1 else None
        ok, msg = mgr.close_tab(target)
        print(f"  {'◈' if ok else '⚠'} {msg}")
        return
    if sub in {"rename", "title"}:
        ok, msg = mgr.rename_active_tab(" ".join(args[1:]))
        print(f"  {'◈' if ok else '⚠'} {msg}")
        return
    if sub == "bar":
        toggle = args[1].lower() if len(args) > 1 else ("off" if mgr.bar_visible else "on")
        mgr.bar_visible = toggle in {"on", "1", "true", "show"}
        print(f"  ◈ Tab bar {'shown' if mgr.bar_visible else 'hidden'}")
        return
    if sub in {"bg", "spawn", "parallel"}:
        prompt = " ".join(args[1:]).strip()
        from aither_cli.awdesk_bridge import send_to_harness_session, spawn_harness_session

        ok, sid, msg = spawn_harness_session("awdk", title=prompt[:36] or "Parallel session")
        if ok and prompt and sid:
            send_to_harness_session(sid, prompt)
            print(f"  ◈ Spawned parallel background session {sid[:12]} and sent prompt (view/steer in Ctrl+O cockpit or awcopilot)")
        else:
            print(f"  {'◈' if ok else '⚠'} {msg}")
        return
    if sub == "help":
        print("  Usage: /tab [list | new [title] | <1..9|id|title> | next | prev | close [n] | rename <title> | bg <prompt> | bar on|off]")
        return

    # Direct switch: `/tab 2` or `/tab <id|title>`
    ok, msg = mgr.switch_tab(" ".join(args))
    print(f"  {'◈' if ok else '⚠'} {msg}")


def handle_sessions_command(cli: Any, cmd_original: str) -> None:
    """Handle ``/sessions`` — unified view & control of local tabs, recent DB sessions, and live :8362/awcopilot fleet."""
    mgr = get_tab_manager(cli)
    mgr.sync_current_tab()
    try:
        parts = shlex.split(cmd_original.strip())
    except ValueError:
        parts = cmd_original.strip().split()
    args = parts[1:]

    if args and args[0].lower() in {"cockpit", "open", "mux", "ui"}:
        from aither_cli.cli_cockpit import open_cockpit

        open_cockpit(cli)
        return

    if args and args[0].lower() == "steer" and len(args) >= 3:
        target_id = args[1]
        msg_text = " ".join(args[2:])
        # Try live awsh inbox first, then :8362 harness daemon.
        live_awsh = list_awsh_sessions()
        match_awsh = next((s for s in live_awsh if str(s.get("id", "")).startswith(target_id)), None)
        if match_awsh:
            ok, msg = send_to_awsh_session(str(match_awsh["id"]), msg_text, sender="awsh")
            print(f"  {'◈' if ok else '⚠'} {msg}")
            return
        from aither_cli.awdesk_bridge import send_to_harness_session

        ok, msg = send_to_harness_session(target_id, msg_text)
        print(f"  {'◈' if ok else '⚠'} {msg}")
        return

    if args and args[0].lower() == "spawn":
        harness = args[1] if len(args) > 1 else "awdk"
        title = " ".join(args[2:]).strip() or f"{harness} session"
        from aither_cli.awdesk_bridge import spawn_harness_session

        ok, _sid, msg = spawn_harness_session(harness, title=title)
        print(f"  {'◈' if ok else '⚠'} {msg}")
        return

    cur_sid = str(getattr(cli, "session_id", "") or "")
    print(f"  ◈ Multi-Session Manager — Open Tabs ({len(mgr.tabs)})")
    for i, tab in enumerate(mgr.tabs, 1):
        mark = "●" if tab.session_id == cur_sid else "○"
        print(f"    [{i}] {mark} {tab.display_title(34)}  ({tab.session_id[:14]})")

    live_awsh = list_awsh_sessions()
    other_awsh = [s for s in live_awsh if str(s.get("id", "")) != cur_sid]
    if other_awsh:
        print(f"\n  ◈ Other Live aither Terminals ({len(other_awsh)})")
        for s in other_awsh[:8]:
            print(
                f"    • {str(s.get('id', ''))[:12]}  [{s.get('status', 'idle')}]  "
                f"{str(s.get('title') or '')[:32]}  (pid={s.get('pid')}, tabs={s.get('tabsCount', 1)})"
            )

    try:
        from aither_cli.awdesk_bridge import fetch_unified_sessions

        fleet = fetch_unified_sessions(limit=20, include_remote=False)
    except Exception:
        fleet = []
    if fleet:
        print(f"\n  ◈ Live AitherOS Harness & awcopilot Sessions (:8362 · {len(fleet)})")
        for s in fleet[:10]:
            print(
                f"    • {str(s.get('id', ''))[:12]}  [{s.get('harness', 'awdk')}/{s.get('status', '?')}]  "
                f"{str(s.get('title') or s.get('name') or '')[:36]}"
            )
    else:
        print("\n  ◈ Live AitherOS Harness (:8362): no external sessions active")

    print("\n  Tips: /tab new [title] · /tab <n> · /sessions steer <id> <msg> · /sessions spawn [harness] · Ctrl+O cockpit")


def handle_copilot_command(cli: Any, cmd_original: str) -> None:
    """Handle ``/copilot`` (alias ``/awcopilot``) — live OpenCopilot + :8150 Fusion + awcopilot sidepanel bridge."""
    mgr = get_tab_manager(cli)
    try:
        parts = shlex.split(cmd_original.strip())
    except ValueError:
        parts = cmd_original.strip().split()
    args = parts[1:]
    sub = args[0].lower() if args else "status"

    if sub in {"status", "info", "sync"}:
        snap = fetch_copilot_snapshot(timeout=1.2, include_harness=True)
        if sub == "sync":
            mgr.publish_heartbeat(force=True)
        router_state = f"● online ({snap.router_url})" if snap.router_online else "○ offline (start Aither Router :8150)"
        harness_state = (
            f"● online ({snap.harness_sessions} harness + {snap.awsh_live_sessions} aither TUI)"
            if snap.harness_online
            else f"○ offline ({snap.awsh_live_sessions} aither TUI published)"
        )
        print("  ◈ awcopilot / OpenCopilot Integration")
        print(f"    Router (:8150):  {router_state}")
        print(f"    Harness (:8362): {harness_state}")
        print(f"    Preset:          {snap.preset_label} [{snap.preset}]  (Alt+C to cycle)")
        print(f"    Exec Mode:       {snap.mode_label} [{snap.exec_mode}]")
        print(f"    Workflow:        {snap.workflow_name} [{snap.workflow_id}]")
        if snap.router_online:
            tiers = [
                f"T0-fast={snap.tier0_fast_model or '-'}",
                f"T0-arch={snap.tier0_architect_model or '-'}",
                f"T1-build={snap.tier1_builder_model or '-'}",
                f"T2-close={snap.tier2_closer_model or '-'}",
            ]
            print(f"    Tiers:           {' · '.join(tiers)}")
            print(
                f"    Usage:           {snap.runs} runs · ${snap.spend_usd:.2f} spent · "
                f"${snap.saved_vs_copilot_usd:.2f} saved vs Copilot · "
                f"{snap.local_share_pct:.0f}% local · Ignis {snap.ignis_pass_rate:.0f}%"
            )
            if snap.kv_badge:
                print(
                    f"    KV Cache:        {snap.kv_badge}"
                    f" · {snap.kv_shared_pages} shared pages · {snap.kv_pool_gib:.2f} GiB pool"
                )
        print("    Commands:        /copilot preset <name> · /copilot mode <chat|agent_do|code_fix> · /copilot workflow [list|use <id>] · /copilot run <task>")
        return

    if sub in {"preset", "p"}:
        if len(args) < 2:
            ok, _nxt, msg = cycle_copilot_preset()
            mgr.publish_heartbeat(force=True)
            print(f"  {'◈' if ok else '⚠'} {msg}")
            return
        ok, msg = set_copilot_preset(args[1])
        mgr.publish_heartbeat(force=True)
        print(f"  {'◈' if ok else '⚠'} {msg}")
        return

    if sub in {"mode", "m"}:
        if len(args) < 2:
            print(f"  Usage: /copilot mode <{'|'.join(COPILOT_EXEC_MODES)}>")
            return
        ok, msg = set_copilot_exec_mode(args[1])
        mgr.publish_heartbeat(force=True)
        print(f"  {'◈' if ok else '⚠'} {msg}")
        return

    if sub in {"workflow", "workflows", "wf"}:
        action = args[1].lower() if len(args) > 1 else "list"
        if action in {"list", "ls"}:
            try:
                from aither_cli.copilot_runtime import CopilotWorkflowRuntime

                payload = CopilotWorkflowRuntime().list_workflows_payload()
                print(f"  ◈ OpenCopilot Workflows (active: {payload.get('active_workflow_id')})")
                for wf in payload.get("workflows") or []:
                    mark = "●" if wf.get("active") else "○"
                    lock = "unlocked" if wf.get("entitled") else f"locked ({wf.get('tier')})"
                    print(f"    {mark} {wf.get('id'):<16} {wf.get('name'):<18} [{lock}]  {wf.get('tagline', '')}")
            except Exception as exc:
                print(f"  ⚠ Failed loading workflows: {exc}")
            return
        if action == "use" and len(args) > 2:
            ok, msg = set_copilot_workflow(args[2])
            mgr.publish_heartbeat(force=True)
            print(f"  {'◈' if ok else '⚠'} {msg}")
            return
        # Allow shorthand `/copilot workflow deep-research`
        ok, msg = set_copilot_workflow(action)
        mgr.publish_heartbeat(force=True)
        print(f"  {'◈' if ok else '⚠'} {msg}")
        return

    if sub in {"run", "do", "fix"}:
        task = " ".join(args[1:]).strip()
        if not task:
            print("  Usage: /copilot run <task prompt>  (or /copilot do <task>, /copilot fix <task>)")
            return
        mode = "code_fix" if sub == "fix" else "agent_do"
        print(f"  ◈ Running AitherOS Fusion ({mode}) via :8150...")
        ok, res = run_copilot_fusion(task, mode=mode)
        if not ok:
            print(f"  ⚠ {res.get('error', 'Fusion run failed')}")
            return
        ignis = "PASS" if res.get("ignis_passed") else "FAIL"
        saved = float(res.get("saved_vs_copilot_usd") or 0.0)
        cost = float(res.get("cost_usd") or 0.0)
        print(f"  ◈ Fusion complete · preset={res.get('preset')} · ignis={ignis} · cost=${cost:.4f} · saved=${saved:.2f}")
        reply = str(res.get("final_reply") or res.get("spec") or "").strip()
        if reply:
            print(reply)
        return

    print("  Usage: /copilot [status | preset <name> | mode <chat|agent_do|code_fix> | workflow [list|use <id>] | run <task> | sync]")
