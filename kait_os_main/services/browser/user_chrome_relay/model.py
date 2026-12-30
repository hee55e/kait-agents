"""In-memory model of the emulated browser target.

Pure state (no I/O): shared tabs, client-visible CDP sessions and the routing
rules that turn one ``chrome.debugger`` attachment per tab into CDP flat
sessions for the client.

Session kinds
    alias session  created by the relay for ``Target.attachToTarget`` or root
                   auto-attach. Several alias sessions may point at one tab;
                   they all share the tab's single chrome.debugger attachment.
    child session  a real Chrome session id reported by
                   ``Target.attachedToTarget`` on a tab (OOPIF, worker). It is
                   routed to the extension unchanged.

Per-session domain state is emulated on top of the shared attachment: events
of a domain go to the alias sessions that enabled that domain, and
``<Domain>.disable`` is only sent to Chrome when no other alias session on the
same tab still has the domain enabled.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from typing import Any

from .protocol import TabDescriptor


@dataclass(slots=True)
class ClientSession:
    session_id: str
    tab_id: int
    enabled_domains: set[str] = field(default_factory=set)
    auto_attach: bool = False


@dataclass(slots=True)
class SharedTab:
    tab_id: int
    target_id: str
    url: str
    title: str
    origin: str
    opener_tab_id: int | None
    window_id: int | None
    attached: bool = False
    # Alias session ids in creation order (index 0 is the primary session).
    sessions: list[str] = field(default_factory=list)
    # Real Chrome child session id -> child target id ("" if unknown).
    child_sessions: dict[str, str] = field(default_factory=dict)
    # Relay should re-attach when the tab becomes debuggable again.
    wants_reattach: bool = False
    # The KAIT tab group the tab is in (None: a pop-up window opened from a group tab).
    group_id: int | None = None


@dataclass(frozen=True, slots=True)
class SharedTabSnapshot:
    tab_id: int
    target_id: str
    url: str
    title: str
    origin: str
    attached: bool
    session_count: int
    group_id: int | None = None


@dataclass(frozen=True, slots=True)
class DetachNotice:
    """Events the relay must emit when sessions disappear."""

    # (recipient alias session id, child session id, child target id)
    child_detaches: tuple[tuple[str, str, str], ...]
    # (alias session id, target id)
    session_detaches: tuple[tuple[str, str], ...]


def matches_target_filter(filter_entries: object, target_type: str) -> bool:
    """CDP TargetFilter semantics: the first matching entry decides."""
    if filter_entries is None:
        return target_type not in ("browser", "tab")
    if not isinstance(filter_entries, list):
        return False
    for entry in filter_entries:
        if not isinstance(entry, dict):
            continue
        entry_type = entry.get("type")
        if entry_type is None or entry_type == target_type:
            return not bool(entry.get("exclude", False))
    return False


def new_alias_session_id() -> str:
    return f"KAIT{secrets.token_hex(14).upper()}"


class TargetModel:
    def __init__(self, browser_target_id: str) -> None:
        self.browser_target_id = browser_target_id
        self._tabs: dict[int, SharedTab] = {}
        self._sessions: dict[str, ClientSession] = {}
        self.discover = False
        self.discover_filter: object = None
        self.auto_attach = False
        self.auto_attach_filter: object = None

    # ------------------------------------------------------------------ tabs
    def tabs(self) -> list[SharedTab]:
        return list(self._tabs.values())

    def tab(self, tab_id: int) -> SharedTab | None:
        return self._tabs.get(tab_id)

    def tab_by_target(self, target_id: object) -> SharedTab | None:
        if not isinstance(target_id, str):
            return None
        for tab in self._tabs.values():
            if tab.target_id == target_id:
                return tab
        return None

    def add_tab(self, descriptor: TabDescriptor) -> SharedTab:
        if descriptor.tab_id in self._tabs:
            raise ValueError(f"tab {descriptor.tab_id} is already shared")
        if self.tab_by_target(descriptor.target_id) is not None:
            raise ValueError("target id is already registered for another tab")
        tab = SharedTab(
            tab_id=descriptor.tab_id,
            target_id=descriptor.target_id,
            url=descriptor.url,
            title=descriptor.title,
            origin=descriptor.origin,
            opener_tab_id=descriptor.opener_tab_id,
            window_id=descriptor.window_id,
            group_id=descriptor.group_id,
        )
        self._tabs[descriptor.tab_id] = tab
        return tab

    def remove_tab(self, tab_id: int) -> tuple[SharedTab, DetachNotice] | None:
        tab = self._tabs.get(tab_id)
        if tab is None:
            return None
        notice = self.drop_tab_sessions(tab)
        del self._tabs[tab_id]
        return tab, notice

    def snapshot(self) -> list[SharedTabSnapshot]:
        return [
            SharedTabSnapshot(
                tab_id=tab.tab_id,
                target_id=tab.target_id,
                url=tab.url,
                title=tab.title,
                origin=tab.origin,
                attached=tab.attached,
                session_count=len(tab.sessions),
                group_id=tab.group_id,
            )
            for tab in self._tabs.values()
        ]

    def target_info(self, tab: SharedTab) -> dict[str, Any]:
        info: dict[str, Any] = {
            "targetId": tab.target_id,
            "type": "page",
            "title": tab.title,
            "url": tab.url,
            "attached": bool(tab.sessions),
            "canAccessOpener": False,
        }
        if tab.opener_tab_id is not None:
            opener = self._tabs.get(tab.opener_tab_id)
            if opener is not None:
                info["openerId"] = opener.target_id
        return info

    def browser_target_info(self) -> dict[str, Any]:
        return {
            "targetId": self.browser_target_id,
            "type": "browser",
            "title": "",
            "url": "",
            "attached": True,
            "canAccessOpener": False,
        }

    # -------------------------------------------------------------- sessions
    def session(self, session_id: str) -> ClientSession | None:
        return self._sessions.get(session_id)

    def create_session(self, tab: SharedTab) -> ClientSession:
        session_id = new_alias_session_id()
        while session_id in self._sessions:
            session_id = new_alias_session_id()
        session = ClientSession(session_id=session_id, tab_id=tab.tab_id)
        self._sessions[session_id] = session
        tab.sessions.append(session_id)
        return session

    def remove_session(self, session_id: str) -> tuple[SharedTab, DetachNotice] | None:
        session = self._sessions.get(session_id)
        if session is None:
            return None
        tab = self._tabs[session.tab_id]
        child_detaches: tuple[tuple[str, str, str], ...] = ()
        if len(tab.sessions) == 1:
            # Last client session on the tab: the relay will detach the
            # debugger, which also ends every child session.
            child_detaches = tuple(
                (session_id, child_id, child_target) for child_id, child_target in tab.child_sessions.items()
            )
            tab.child_sessions.clear()
        tab.sessions.remove(session_id)
        del self._sessions[session_id]
        return tab, DetachNotice(child_detaches=child_detaches, session_detaches=((session_id, tab.target_id),))

    def drop_tab_sessions(self, tab: SharedTab) -> DetachNotice:
        recipient = tab.sessions[0] if tab.sessions else None
        child_detaches: tuple[tuple[str, str, str], ...] = ()
        if recipient is not None:
            child_detaches = tuple(
                (recipient, child_id, child_target) for child_id, child_target in tab.child_sessions.items()
            )
        session_detaches = tuple((session_id, tab.target_id) for session_id in tab.sessions)
        for session_id in tab.sessions:
            self._sessions.pop(session_id, None)
        tab.sessions.clear()
        tab.child_sessions.clear()
        return DetachNotice(child_detaches=child_detaches, session_detaches=session_detaches)

    def reset_client_state(self) -> list[SharedTab]:
        """Forget everything the (disconnected) CDP client created."""
        attached = [tab for tab in self._tabs.values() if tab.attached]
        for tab in self._tabs.values():
            tab.sessions.clear()
            tab.child_sessions.clear()
            tab.wants_reattach = False
        self._sessions.clear()
        self.discover = False
        self.discover_filter = None
        self.auto_attach = False
        self.auto_attach_filter = None
        return attached

    def owner_of_child(self, child_session_id: str) -> SharedTab | None:
        for tab in self._tabs.values():
            if child_session_id in tab.child_sessions:
                return tab
        return None

    # ---------------------------------------------------------------- domains
    @staticmethod
    def domain_toggle(method: str) -> tuple[str, bool] | None:
        domain, _, name = method.partition(".")
        if not domain or name not in ("enable", "disable"):
            return None
        return domain, name == "enable"

    def other_session_has_domain(self, session: ClientSession, domain: str) -> bool:
        tab = self._tabs[session.tab_id]
        for session_id in tab.sessions:
            if session_id == session.session_id:
                continue
            other = self._sessions.get(session_id)
            if other is not None and domain in other.enabled_domains:
                return True
        return False

    def other_session_auto_attaches(self, session: ClientSession) -> bool:
        tab = self._tabs[session.tab_id]
        return any(
            session_id != session.session_id and self._sessions[session_id].auto_attach
            for session_id in tab.sessions
            if session_id in self._sessions
        )

    def event_recipients(self, tab: SharedTab, method: str) -> list[str]:
        if not tab.sessions:
            return []
        sessions = [self._sessions[sid] for sid in tab.sessions if sid in self._sessions]
        domain = method.partition(".")[0]
        if domain == "Target":
            chosen = [s.session_id for s in sessions if s.auto_attach]
        else:
            chosen = [s.session_id for s in sessions if domain in s.enabled_domains]
        # Events of domains that no session explicitly enabled (for example
        # Inspector.targetCrashed or Page.screencastFrame) go to every session.
        return chosen or [s.session_id for s in sessions]
