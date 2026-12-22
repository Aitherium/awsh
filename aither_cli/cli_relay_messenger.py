"""Interactive AOL-Messenger + Forums + DMs + AitherChat TUI and slash commands for ``awsh``.

Brings the full AitherRelay communication plane directly into the ``aither`` TUI:
  - ``/relay`` (aliases ``/messenger``, ``/aim``): interactive 3-pane AOL-style Buddy List,
    live Channels, 1:1 DMs (human<->human, human<->agent, agent<->human), Forums, and AitherChat
  - ``/dm [nick] [message]``: list DM partners, read 1:1 thread, or send a DM to a human or agent
  - ``/forum [category | read <id> | new <cat> <title> | <body> | reply <id> <body>]``: AitherRelay boards
  - ``/aitherchat [prompt]``: open AitherChat pane or send a direct turn to AitherChat / local router
"""

from __future__ import annotations

import shlex
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from aither_cli.aitherrelay_bridge import (
    AIM_STATUSES,
    AitherRelayClient,
    RelayBuddySnapshot,
    board_for_channel,
    normalize_channel,
    validate_id,
    validate_nick,
)

STATUS_GLYPH: dict[str, str] = {
    "online": "●",
    "away": "◐",
    "busy": "⊘",
    "offline": "○",
}


def _say(*lines: str) -> None:
    try:
        from aither_cli.cli_commands_session_tools import _cp
        _cp(*lines)
    except (ImportError, AttributeError):
        for line in lines:
            print(line)


def _parts(cmd_original: str) -> list[str]:
    try:
        toks = shlex.split((cmd_original or "").strip())
    except ValueError:
        toks = (cmd_original or "").strip().split()
    return toks[1:] if len(toks) > 1 else []


def _format_msg_line(row: dict[str, Any]) -> str:
    nick = str(row.get("nick") or row.get("from_nick") or row.get("author") or "?")
    is_agent = bool(row.get("is_agent") or row.get("agent"))
    badge = "[AI]" if is_agent else "[H]"
    text = str(row.get("content") or row.get("text") or "").strip()
    ts = str(row.get("created_at") or row.get("timestamp") or "")[11:16]
    prefix = f"{ts} " if ts else ""
    return f"{prefix}{badge} {nick}: {text}"


@dataclass
class BuddyItem:
    kind: str  # "channel" | "dm" | "agent" | "forum" | "aitherchat"
    key: str
    label: str
    status: str = "online"
    unread: int = 0
    is_agent: bool = False


class RelayMessengerState:
    """Testable pure state backing the 3-pane AOL Messenger + Forums + DMs + AitherChat TUI."""

    def __init__(
        self,
        client: AitherRelayClient | None = None,
        *,
        initial_mode: str = "channel",
        initial_target: str = "#general",
    ) -> None:
        self.client = client or AitherRelayClient()
        self.snapshot = RelayBuddySnapshot(relay_url=self.client.base_url, nick=self.client.nick)
        self.buddies: list[BuddyItem] = []
        self.selected_idx: int = 0
        self.focus_pane: str = "buddies"  # "buddies" | "main" | "composer"
        self.active_mode: str = initial_mode  # "channel" | "dm" | "forum" | "aitherchat"
        self.active_target: str = initial_target
        self.channel_messages: list[dict[str, Any]] = []
        self.dm_messages: list[dict[str, Any]] = []
        self.forum_threads: list[dict[str, Any]] = []
        self.selected_thread_id: str = ""
        self.active_thread: dict[str, Any] = {}
        self.active_thread_posts: list[dict[str, Any]] = []
        self.aitherchat_history: list[dict[str, str]] = []
        self.notice: str = ""
        self._lock = threading.Lock()
        self._rebuild_buddies()

    def _rebuild_buddies(self) -> None:
        items: list[BuddyItem] = [
            BuddyItem(kind="aitherchat", key="aitherchat", label="✦ AitherChat (Local-First AI)", status="online", is_agent=True),
        ]
        seen_channels: set[str] = set()
        for ch in self.snapshot.channels:
            name = str(ch.get("name") or "").strip()
            if not name or name.lower() in seen_channels:
                continue
            seen_channels.add(name.lower())
            here = int(ch.get("here") or 0)
            label = f"{name} ({here})" if here > 0 else name
            items.append(BuddyItem(kind="channel", key=name, label=label, status="online"))
        if not seen_channels:
            for default_ch in ("#company", "#general", "#agents"):
                items.append(BuddyItem(kind="channel", key=default_ch, label=default_ch, status="online"))

        for person in self.snapshot.people:
            nick = str(person.get("nick") or "").strip()
            if nick:
                items.append(
                    BuddyItem(
                        kind="dm",
                        key=nick,
                        label=f"@{nick}",
                        status=str(person.get("status") or ("online" if person.get("online") else "offline")),
                        unread=int(person.get("unread") or 0),
                        is_agent=False,
                    )
                )

        for ag in self.snapshot.agents:
            nick = str(ag.get("nick") or "").strip()
            if nick:
                items.append(
                    BuddyItem(
                        kind="agent",
                        key=nick,
                        label=f"@{nick} [AI]",
                        status=str(ag.get("status") or ("online" if ag.get("online") else "offline")),
                        unread=int(ag.get("unread") or 0),
                        is_agent=True,
                    )
                )

        for cat in self.snapshot.forum_categories:
            cid = str(cat.get("id") or "").strip()
            name = str(cat.get("name") or cid).strip()
            if cid:
                items.append(BuddyItem(kind="forum", key=cid, label=f"Board: {name}", status="online"))

        self.buddies = items
        if self.selected_idx >= len(self.buddies):
            self.selected_idx = max(0, len(self.buddies) - 1)

    @property
    def selected_buddy(self) -> BuddyItem | None:
        if not self.buddies:
            return None
        return self.buddies[self.selected_idx % len(self.buddies)]

    def refresh_buddies(self) -> RelayBuddySnapshot:
        snap = self.client.fetch_buddy_snapshot()
        with self._lock:
            self.snapshot = snap
            self._rebuild_buddies()
        return snap

    def _select_channel(self, item: BuddyItem) -> None:
        self.active_mode = "channel"
        self.active_target = item.key
        ok, msgs, err = self.client.fetch_channel_messages(item.key)
        self.channel_messages = msgs if ok else []
        self.notice = f"Joined {item.key}" if ok else f"{item.key}: {err}"

    def _select_dm(self, item: BuddyItem) -> None:
        self.active_mode = "dm"
        self.active_target = item.key
        ok, msgs, err = self.client.fetch_dm_messages(item.key)
        self.dm_messages = msgs if ok else []
        self.notice = f"DM with @{item.key}" if ok else f"DM @{item.key}: {err}"

    def _select_forum(self, item: BuddyItem) -> None:
        self.active_mode = "forum"
        self.active_target = item.key
        self.selected_thread_id = ""
        self.active_thread = {}
        self.active_thread_posts = []
        ok, threads, err = self.client.list_forum_threads(item.key)
        self.forum_threads = threads if ok else []
        self.notice = f"Forum board: {item.key} ({len(self.forum_threads)} threads)" if ok else f"Forum {item.key}: {err}"

    def _select_aitherchat(self, _item: BuddyItem) -> None:
        self.active_mode = "aitherchat"
        self.active_target = "aitherchat"
        self.notice = "AitherChat (local-first AI assistant)"

    def select_buddy(self, item: BuddyItem) -> None:
        dispatch = {
            "channel": self._select_channel,
            "dm": self._select_dm,
            "agent": self._select_dm,
            "forum": self._select_forum,
            "aitherchat": self._select_aitherchat,
        }
        handler = dispatch.get(item.kind)
        if handler is not None:
            handler(item)

    def toggle_channel_forum(self) -> None:
        if self.active_mode == "channel":
            cat = board_for_channel(self.active_target)
            self.select_buddy(BuddyItem(kind="forum", key=cat, label=f"Board: {cat}"))
        elif self.active_mode == "forum":
            ch = f"#{self.active_target}"
            self.select_buddy(BuddyItem(kind="channel", key=ch, label=ch))

    def cycle_aim_status(self) -> str:
        cur = self.snapshot.aim_status
        idx = AIM_STATUSES.index(cur) if cur in AIM_STATUSES else 0
        nxt = AIM_STATUSES[(idx + 1) % len(AIM_STATUSES)]
        _, saved = self.client.set_presence(nxt, self.snapshot.away_message)
        self.snapshot.aim_status = saved["status"]
        self.notice = f"AIM status → {saved['status'].upper()}"
        return saved["status"]

    def submit_input(self, raw_text: str) -> tuple[bool, str]:
        text = (raw_text or "").strip()
        if not text:
            return False, "empty input"

        if self.active_mode == "channel":
            ok, _, err = self.client.send_channel_message(self.active_target, text)
            if ok:
                self.channel_messages.append({"nick": self.client.nick, "content": text, "is_agent": False})
                self.notice = f"Sent to {self.active_target}"
                return True, self.notice
            self.notice = f"Send failed: {err}"
            return False, err

        if self.active_mode == "dm":
            ok, _, err = self.client.send_dm(self.active_target, text)
            if ok:
                self.dm_messages.append({"from_nick": self.client.nick, "to_nick": self.active_target, "content": text})
                self.notice = f"DM sent to @{self.active_target}"
                return True, self.notice
            self.notice = f"DM failed: {err}"
            return False, err

        if self.active_mode == "forum":
            if self.selected_thread_id:
                ok, _, err = self.client.reply_forum_thread(self.selected_thread_id, text)
                if ok:
                    self.active_thread_posts.append({"author": self.client.nick, "content": text, "is_agent": False})
                    self.notice = f"Replied on thread {self.selected_thread_id}"
                    return True, self.notice
                self.notice = f"Reply failed: {err}"
                return False, err
            # Creating a thread: "Title | Body" or single-line title+body
            if "|" in text:
                title, body = (part.strip() for part in text.split("|", 1))
            else:
                title, body = text[:80], text
            ok, created, err = self.client.create_forum_thread(self.active_target, title, body)
            if ok:
                tid = str(created.get("id") or created.get("thread_id") or "")
                self.forum_threads.insert(0, {"id": tid or "new", "title": title, "author": self.client.nick, "replies": 0})
                self.notice = f"Posted thread in {self.active_target}: {title}"
                return True, self.notice
            self.notice = f"Thread post failed: {err}"
            return False, err

        if self.active_mode == "aitherchat":
            self.aitherchat_history.append({"role": "user", "content": text})
            ok, reply, source = self.client.send_aitherchat_message(text, history=self.aitherchat_history[:-1])
            if ok:
                self.aitherchat_history.append({"role": "assistant", "content": reply})
                self.notice = f"AitherChat replied ({source})"
                return True, reply
            self.notice = err_msg = source or "AitherChat unavailable"
            return False, err_msg

        return False, f"unknown mode: {self.active_mode}"

    def render_buddy_lines(self) -> list[str]:
        glyph = STATUS_GLYPH.get(self.snapshot.aim_status, "●")
        lines = [
            f" {glyph} {self.snapshot.nick} ({self.snapshot.aim_status.upper()})",
            f"   {self.snapshot.away_message or ('Connected' if self.snapshot.online else 'Offline')}",
            " ─────────────────────────",
        ]
        last_kind = ""
        section_titles = {
            "aitherchat": "AITHERCHAT",
            "channel": "ROOMS / CHANNELS",
            "dm": "PEOPLE (HUMANS)",
            "agent": "AI STAFF (AGENTS)",
            "forum": "FORUM BOARDS",
        }
        for idx, item in enumerate(self.buddies):
            if item.kind != last_kind:
                lines.append(f" {section_titles.get(item.kind, item.kind.upper())}")
                last_kind = item.kind
            cursor = "▸" if idx == self.selected_idx else " "
            dot = STATUS_GLYPH.get(item.status, "○")
            unread = f" [{item.unread}]" if item.unread > 0 else ""
            lines.append(f"{cursor} {dot} {item.label}{unread}")
        return lines

    def render_main_lines(self) -> list[str]:
        if self.active_mode == "channel":
            hdr = f" ROOM {self.active_target}  (f: Forum board · i: compose)"
            body = [_format_msg_line(m) for m in self.channel_messages[-40:]] or ["  No messages yet. Press 'i' to say hello."]
            return [hdr, " ────────────────────────────────────────────────", *body]
        if self.active_mode == "dm":
            hdr = f" DIRECT MESSAGE @{self.active_target}  (Human ↔ Agent / Human ↔ Human)"
            body = [_format_msg_line(m) for m in self.dm_messages[-40:]] or [f"  Start a private DM with @{self.active_target}. Press 'i' to write."]
            return [hdr, " ────────────────────────────────────────────────", *body]
        if self.active_mode == "forum":
            if self.selected_thread_id and self.active_thread:
                title = str(self.active_thread.get("title") or self.selected_thread_id)
                hdr = f" FORUM [{self.active_target}] · {title}  (t: Take to Chat · i: reply)"
                body = [_format_msg_line(p) for p in self.active_thread_posts] or ["  No replies yet."]
                return [hdr, " ────────────────────────────────────────────────", *body]
            hdr = f" FORUM BOARD: {self.active_target}  (i: post 'Title | Body' · t: Room Chat)"
            rows = [
                f"  • [{t.get('id', '?')}] {t.get('title', '')} — by {t.get('author', '?')} ({t.get('replies', 0)} replies)"
                for t in self.forum_threads[:25]
            ] or ["  No threads yet. Press 'i' and type 'Title | Body' to start one."]
            return [hdr, " ────────────────────────────────────────────────", *rows]
        hdr = " ✦ AITHERCHAT — Local-First Workspace AI Assistant"
        rows = []
        for turn in self.aitherchat_history[-24:]:
            who = "You" if turn["role"] == "user" else "Aither"
            rows.append(f"  {who}: {turn['content']}")
        if not rows:
            rows = ["  Ask Aither anything — local AitherCore models first, zero Anthropic lock-in."]
        return [hdr, " ────────────────────────────────────────────────", *rows]


def open_relay_messenger(
    cli: Any = None,
    *,
    initial_mode: str = "channel",
    initial_target: str = "#general",
) -> None:
    """Launch the full-screen 3-pane AOL Messenger + Forums + DMs + AitherChat TUI."""
    try:
        from prompt_toolkit.application import Application
        from prompt_toolkit.buffer import Buffer
        from prompt_toolkit.filters import Condition
        from prompt_toolkit.key_binding import KeyBindings
        from prompt_toolkit.layout import HSplit, Layout, VSplit, Window
        from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
        from prompt_toolkit.layout.dimension import Dimension
        from prompt_toolkit.styles import Style
    except ImportError:
        _say("  ✗ prompt_toolkit is required for the interactive Messenger TUI; use /relay buddies, /dm, /forum, or /aitherchat.")
        return

    state = RelayMessengerState(initial_mode=initial_mode, initial_target=initial_target)
    state.refresh_buddies()
    if state.selected_buddy:
        for idx, b in enumerate(state.buddies):
            if (initial_mode == "aitherchat" and b.kind == "aitherchat") or (b.key == initial_target):
                state.selected_idx = idx
                state.select_buddy(b)
                break

    composer_buf = Buffer(multiline=False)
    composer_win = Window(content=BufferControl(buffer=composer_buf), height=Dimension.exact(1))

    in_composer = Condition(lambda: state.focus_pane == "composer")
    not_composer = Condition(lambda: state.focus_pane != "composer")

    kb = KeyBindings()

    @kb.add("up", filter=not_composer)
    @kb.add("k", filter=not_composer)
    def _up(event):
        if state.buddies:
            state.selected_idx = (state.selected_idx - 1) % len(state.buddies)
        event.app.invalidate()

    @kb.add("down", filter=not_composer)
    @kb.add("j", filter=not_composer)
    def _down(event):
        if state.buddies:
            state.selected_idx = (state.selected_idx + 1) % len(state.buddies)
        event.app.invalidate()

    @kb.add("enter", filter=not_composer)
    def _open_selected(event):
        if state.selected_buddy:
            state.select_buddy(state.selected_buddy)
        event.app.invalidate()

    @kb.add("i", filter=not_composer)
    def _focus_composer(event):
        state.focus_pane = "composer"
        event.app.layout.focus(composer_win)
        event.app.invalidate()

    @kb.add("enter", filter=in_composer)
    def _send(event):
        text = composer_buf.text
        composer_buf.reset()
        state.focus_pane = "buddies"
        state.submit_input(text)
        event.app.invalidate()

    @kb.add("s", filter=not_composer)
    def _cycle_status(event):
        state.cycle_aim_status()
        event.app.invalidate()

    @kb.add("f", filter=not_composer)
    @kb.add("t", filter=not_composer)
    def _toggle_forum(event):
        state.toggle_channel_forum()
        event.app.invalidate()

    @kb.add("r", filter=not_composer)
    def _refresh(event):
        state.refresh_buddies()
        if state.selected_buddy:
            state.select_buddy(state.selected_buddy)
        event.app.invalidate()

    @kb.add("escape", eager=True)
    def _esc(event):
        if state.focus_pane == "composer":
            state.focus_pane = "buddies"
            event.app.invalidate()
            return
        event.app.exit()

    @kb.add("q", filter=not_composer)
    @kb.add("c-c")
    def _quit(event):
        event.app.exit()

    left_win = Window(
        content=FormattedTextControl(lambda: "\n".join(state.render_buddy_lines())),
        width=Dimension(preferred=30, min=24, max=36),
        style="class:rail",
    )
    main_win = Window(
        content=FormattedTextControl(lambda: "\n".join(state.render_main_lines())),
        wrap_lines=True,
        style="class:main",
    )
    status_win = Window(
        content=FormattedTextControl(
            lambda: f" ◈ AitherRelay ({'LIVE' if state.snapshot.online else 'OFFLINE'}) · {state.notice or '↑/↓ pick · Enter open · i compose · f/t Room↔Forum · s status · r refresh · q quit'}"
        ),
        height=Dimension.exact(1),
        style="class:footer",
    )

    root = HSplit(
        [
            VSplit([left_win, Window(width=1, char="│", style="class:sep"), main_win]),
            Window(height=1, char="─", style="class:sep"),
            VSplit([Window(content=FormattedTextControl(" > "), width=3, style="class:prompt"), composer_win]),
            status_win,
        ]
    )
    style = Style.from_dict(
        {
            "rail": "bg:#0B0D12 #DCE7F5",
            "main": "bg:#07080B #EDEFF5",
            "sep": "#223042",
            "prompt": "bg:#0B0D12 #00E5FF bold",
            "footer": "bg:#0E1420 #8CEBFF",
        }
    )
    app: Application[None] = Application(layout=Layout(root), key_bindings=kb, style=style, full_screen=True)
    app.run()


# ── Slash command handlers ───────────────────────────────────────────────────


def handle_relay_command(cli: Any, cmd_original: str, *, client: AitherRelayClient | None = None) -> None:
    """Handle ``/relay`` (aliases ``/messenger``, ``/aim``)."""
    args = _parts(cmd_original)
    relay = client or AitherRelayClient()

    if not args or args[0].lower() in {"ui", "tui", "open"}:
        open_relay_messenger(cli)
        return

    sub = args[0].lower()
    rest = args[1:]

    if sub == "status":
        snap = relay.fetch_buddy_snapshot()
        glyph = STATUS_GLYPH.get(snap.aim_status, "●")
        _say(
            f"  ◈ AitherRelay: {'● LIVE' if snap.online else '○ OFFLINE'} ({snap.relay_url})",
            f"  ◈ Identity:    {glyph} {snap.nick} [{snap.aim_status.upper()}] {snap.away_message}".rstrip(),
            f"  ◈ Roster:      {len(snap.channels)} channels · {len(snap.people)} people · {len(snap.agents)} agents · {len(snap.dm_partners)} DMs · {len(snap.forum_categories)} boards",
        )
        if snap.error:
            _say(f"  ! {snap.error}")
        return

    if sub in {"buddies", "who", "roster", "list"}:
        snap = relay.fetch_buddy_snapshot()
        state = RelayMessengerState(relay)
        state.snapshot = snap
        state._rebuild_buddies()
        _say(*state.render_buddy_lines())
        return

    if sub in {"presence", "away", "status-set"}:
        status = rest[0].lower() if rest else ("away" if sub == "away" else "online")
        away_msg = " ".join(rest[1:]) if len(rest) > 1 else ""
        if sub == "away" and rest and rest[0].lower() not in AIM_STATUSES:
            status = "away"
            away_msg = " ".join(rest)
        try:
            synced, saved = relay.set_presence(status, away_msg)
        except ValueError as exc:
            _say(f"  ✗ {exc}")
            return
        sync_note = "synced to AitherRelay" if synced else "saved locally"
        _say(f"  ◈ AIM presence → {saved['status'].upper()} ({sync_note}) {saved['away_message']}".rstrip())
        return

    if sub == "channels":
        ok, channels, err = relay.list_channels()
        if not ok:
            _say(f"  ✗ AitherRelay channels unavailable: {err}")
            return
        if not channels:
            _say("  ◈ No channels listed.")
            return
        _say("  ◈ AitherRelay Channels:")
        for ch in channels[:30]:
            here = f" ({ch.get('here')} here)" if ch.get("here") else ""
            topic = f" — {ch.get('topic')}" if ch.get("topic") else ""
            _say(f"    {ch['name']}{here}{topic}")
        return

    if sub in {"read", "history", "tail"} and rest:
        try:
            ch = normalize_channel(rest[0])
        except ValueError as exc:
            _say(f"  ✗ {exc}")
            return
        limit = int(rest[1]) if len(rest) > 1 and rest[1].isdigit() else 20
        ok, msgs, err = relay.fetch_channel_messages(ch, limit=limit)
        if not ok:
            _say(f"  ✗ {ch}: {err}")
            return
        _say(f"  ◈ {ch} (last {len(msgs)} messages):")
        for row in msgs[-limit:]:
            _say(f"    {_format_msg_line(row)}")
        return

    if sub in {"send", "post", "say"} and len(rest) >= 2:
        try:
            ch = normalize_channel(rest[0])
        except ValueError as exc:
            _say(f"  ✗ {exc}")
            return
        body = " ".join(rest[1:])
        ok, _, err = relay.send_channel_message(ch, body)
        _say(f"  ◈ Sent to {ch}" if ok else f"  ✗ Send failed ({ch}): {err}")
        return

    _say(
        "  ◈ /relay [open|status|buddies|channels|presence <online|away|busy> [msg]|read <#ch> [n]|send <#ch> <msg>]",
        "    Also see: /dm, /forum, /aitherchat",
    )


def handle_dm_command(cli: Any, cmd_original: str, *, client: AitherRelayClient | None = None) -> None:
    """Handle ``/dm [nick] [message]`` — 1:1 DMs across humans and agents."""
    args = _parts(cmd_original)
    relay = client or AitherRelayClient()

    if not args:
        ok, partners, err = relay.list_dm_partners()
        if not ok:
            _say(f"  ✗ DMs unavailable: {err}")
            return
        if not partners:
            _say("  ◈ No DM conversations yet. Start one with /dm <nick> <message> (human or agent).")
            return
        _say("  ◈ Direct Messages (Human ↔ Human · Human ↔ Agent · Agent ↔ Human):")
        for pt in partners[:25]:
            nick = pt.get("nick") or pt.get("partner") or "?"
            dot = "●" if pt.get("online") else "○"
            kind = "[AI]" if (pt.get("is_agent") or pt.get("agent")) else "[H]"
            unread = f" ({pt['unread']} unread)" if pt.get("unread") else ""
            _say(f"    {dot} @{nick} {kind}{unread}")
        return

    try:
        target = validate_nick(args[0])
    except ValueError as exc:
        _say(f"  ✗ {exc}")
        return

    if len(args) == 1:
        ok, msgs, err = relay.fetch_dm_messages(target)
        if not ok:
            _say(f"  ✗ DM @{target}: {err}")
            return
        _say(f"  ◈ DM with @{target} ({len(msgs)} messages):")
        for row in msgs[-25:]:
            _say(f"    {_format_msg_line(row)}")
        return

    body = " ".join(args[1:])
    ok, _, err = relay.send_dm(target, body)
    _say(f"  ◈ DM sent to @{target}" if ok else f"  ✗ DM to @{target} failed: {err}")


def handle_forum_command(cli: Any, cmd_original: str, *, client: AitherRelayClient | None = None) -> None:
    """Handle ``/forum`` (alias ``/boards``) — AitherRelay threaded discussion forums."""
    args = _parts(cmd_original)
    relay = client or AitherRelayClient()

    if not args or args[0].lower() in {"categories", "boards", "list"}:
        ok, cats, err = relay.list_forum_categories()
        _say("  ◈ AitherRelay Forum Boards:" + ("" if ok else f" (offline fallback: {err})"))
        for c in cats:
            desc = f" — {c.get('description')}" if c.get("description") else ""
            _say(f"    [{c.get('id')}] {c.get('name')}{desc}")
        _say("  Usage: /forum <category> | /forum read <id> | /forum new <cat> <title> | <body> | /forum reply <id> <body>")
        return

    sub = args[0].lower()
    rest = args[1:]

    if sub == "read" and rest:
        try:
            tid = validate_id(rest[0], "thread_id")
        except ValueError as exc:
            _say(f"  ✗ {exc}")
            return
        ok, thread, posts, err = relay.read_forum_thread(tid)
        if not ok:
            _say(f"  ✗ Forum thread {tid}: {err}")
            return
        _say(f"  ◈ [{thread.get('category_id', '?')}] {thread.get('title', tid)} (by {thread.get('author', '?')})")
        for p in posts:
            _say(f"    {_format_msg_line(p)}")
        return

    if sub in {"new", "create", "post"} and len(rest) >= 2:
        try:
            cat = validate_id(rest[0], "category_id")
        except ValueError as exc:
            _say(f"  ✗ {exc}")
            return
        joined = " ".join(rest[1:])
        if "|" in joined:
            title, body = (p.strip() for p in joined.split("|", 1))
        else:
            title, body = joined[:80], joined
        ok, data, err = relay.create_forum_thread(cat, title, body)
        if not ok:
            _say(f"  ✗ Could not create thread in {cat}: {err}")
            return
        _say(f"  ◈ Created thread in [{cat}]: {title} (id={data.get('id') or data.get('thread_id') or 'ok'})")
        return

    if sub == "reply" and len(rest) >= 2:
        try:
            tid = validate_id(rest[0], "thread_id")
        except ValueError as exc:
            _say(f"  ✗ {exc}")
            return
        body = " ".join(rest[1:])
        ok, _, err = relay.reply_forum_thread(tid, body)
        _say(f"  ◈ Replied to thread {tid}" if ok else f"  ✗ Reply failed: {err}")
        return

    # Otherwise treat args[0] as category slug
    try:
        cat = validate_id(args[0], "category_id")
    except ValueError as exc:
        _say(f"  ✗ {exc}")
        return
    ok, threads, err = relay.list_forum_threads(cat)
    if not ok:
        _say(f"  ✗ Forum board {cat}: {err}")
        return
    _say(f"  ◈ Forum [{cat}] ({len(threads)} threads):")
    for t in threads[:25]:
        _say(f"    [{t.get('id', '?')}] {t.get('title', '')} — by {t.get('author', '?')} ({t.get('replies', 0)} replies)")


def handle_aitherchat_command(cli: Any, cmd_original: str, *, client: AitherRelayClient | None = None) -> None:
    """Handle ``/aitherchat [prompt]`` — open AitherChat pane or send a direct turn."""
    args = _parts(cmd_original)
    if not args:
        open_relay_messenger(cli, initial_mode="aitherchat", initial_target="aitherchat")
        return
    relay = client or AitherRelayClient()
    prompt = " ".join(args)
    ok, reply, source = relay.send_aitherchat_message(prompt)
    if not ok:
        _say(f"  ✗ {source}")
        return
    _say(f"  ✦ AitherChat ({source}):", f"    {reply}")
