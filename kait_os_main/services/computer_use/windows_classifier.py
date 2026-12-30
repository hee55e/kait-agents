"""Windows app/window classifier for Computer Use: measured facts -> categories.

Who reaches it: the authority only through
:class:`~kait_os_main.services.computer_use.host_platform.WindowsHostPlatform`
(``classify_window/classify_app/classify_executable``, ``controller_privilege``,
``new_measurement_cache``). Two Windows-only modules read single helpers
directly: ``input_release_supervisor`` (parent side, ``controller_privilege``
for its own child process) and ``visible_input_guard``
(``is_terminal_window_class`` for a focused child window). Every fact is
measured here with Win32, never taken from the Cua driver's JSON:

* process image path (``QueryFullProcessImageNameW``) and its file name;
* the PE version resource names ``OriginalFilename`` / ``InternalName`` (a
  renamed copy keeps them);
* provenance: whether the image's directory is writable by this user
  (``CreateFileW(FILE_ADD_FILE)``) and, only then, whether the file carries a
  valid embedded Authenticode signature (``WinVerifyTrust``, no revocation or
  network lookup). The signer's *name* is not read (see the SSOT); a file that
  is only catalog-signed counts as unsigned there, which fails closed;
* the process token's integrity level and ``uiAccess`` flag;
* the packaged application identity (AUMID, ``GetApplicationUserModelId``);
* the window class (``GetClassNameW``), the window's own process id and its
  stored caption (``InternalGetWindowText``, which sends no message; a read
  failure is told apart from an empty caption by the last error); a caption
  carrying KAIT Studio's title marker (``categories.KAIT_CONTROL_TITLE_MARKER``)
  is KAIT's own control UI (``agent_control``) whatever process shows it, and
  a caption that cannot be read is ``unresolved``;
* for an ``ApplicationFrameHost`` frame, the hosted ``CoreWindow``'s process;
* the localized caption of the Windows Run dialog, read from shell32's MUI
  dialog resources (never an English literal).

Categories (``contracts/computer_use/categories.py``) are named from those
facts; the strictest signal wins because a target's tier is the lowest tier
among all of its categories. This module never decides allow or deny. When a
fact cannot be measured the result says so (``unresolved`` category, unknown
elevation, no window class) and the neutral policy refuses.

A :class:`MeasurementCache` lets one discovery pass (a listing, or one launch
with its polling) measure each process instance (pid + creation time) and each
executable file (path, size, modification time) once. Window facts (class,
owner, caption, hosted app) are always read again, and a preflight or a
per-event check never uses a cache.
"""

from __future__ import annotations

import ctypes
import dataclasses
import functools
import ntpath
import os
import struct
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Protocol

from kait_os_main.contracts.computer_use.categories import (
    KAIT_CONTROL_TITLE_MARKER,
    ComputerUseAppCategory,
)
from kait_os_main.contracts.computer_use.models import ComputerUseElevation

from . import session_state as _session_state
from .session_state import AppBinding, MeasuredIdentity, ProcessIdentityError

_C = ComputerUseAppCategory

# Token integrity RIDs (SECURITY_MANDATORY_*_RID).
_RID_LOW = 0x1000
_RID_MEDIUM = 0x2000
_RID_HIGH = 0x3000
_RID_SYSTEM = 0x4000
_RID_PROTECTED = 0x5000


def integrity_name(rid: int | None) -> str | None:
    if rid is None:
        return None
    if rid >= _RID_PROTECTED:
        return "protected"
    if rid >= _RID_SYSTEM:
        return "system"
    if rid >= _RID_HIGH:
        return "high"
    if rid >= _RID_MEDIUM:
        return "medium"
    if rid >= _RID_LOW:
        return "low"
    return "untrusted"


def _stems(*names: str | None) -> frozenset[str]:
    """Casefolded names without ``.mui`` and one executable extension."""
    stems: set[str] = set()
    for name in names:
        if not isinstance(name, str):
            continue
        value = ntpath.basename(name.strip()).casefold()
        if value.endswith(".mui"):
            value = value[:-4]
        for extension in (".exe", ".dll", ".com", ".scr"):
            if value.endswith(extension):
                value = value[: -len(extension)]
                break
        value = value.strip()
        if value:
            stems.add(value)
    return frozenset(stems)


# --- Category tables: casefolded name stems, window classes, AUMID prefixes.
# A name matches the process file name, the PE OriginalFilename or the PE
# InternalName, so a renamed copy is still recognized.
_SECURE_SURFACE_NAMES = frozenset(
    {"consent", "credentialuibroker", "logonui", "lockapp", "winlogon", "lsass"}
)
_SECURE_SURFACE_CLASSES = frozenset({"consentux", "credential dialog xaml host", "credential dialog"})
# Windows Security, its tray/host, and the SmartScreen prompt ("run anyway").
_WINDOWS_SECURITY_NAMES = frozenset(
    {"sechealthui", "securityhealthsystray", "securityhealthhost", "smartscreen"}
)
_WINDOWS_SECURITY_AUMIDS = ("microsoft.sechealthui_",)
_PASSWORD_MANAGER_NAMES = frozenset(
    {
        "1password", "bitwarden", "keepass", "keepassxc", "enpass", "dashlane",
        "nordpass", "proton pass", "roboform", "lastpass", "keeper password manager",
    }
)
# KAIT itself (packaged shell, engine, native host) and the Cua driver. KAIT is
# also recognized by where its image lives (kait_roots).
#
# Only KAIT's own control surfaces belong here: the self-approval loop is the
# accident this category prevents. Third-party AI desktops (Claude, ChatGPT,
# Codex) are ordinary applications - the owner drives them like any other app,
# and the same agents already run in an allowed terminal - so they carry no
# category and take the uncategorized tier.
_AGENT_CONTROL_NAMES = frozenset(
    {
        "kait", "kait core", "kait_engine", "kait_core_engine", "kait-browser-host",
        "cua-driver",
    }
)
_AGENT_CONTROL_CLASSES = frozenset({"cua.agentcursoroverlay"})
_AGENT_CONTROL_AUMIDS = ("kait_", "kait.")
# Terminals, shells, script hosts and interpreters (a REPL runs what is typed).
_TERMINAL_NAMES = frozenset(
    {
        "cmd", "powershell", "pwsh", "powershell_ise", "windowsterminal", "wt", "openconsole",
        "conhost", "mintty", "alacritty", "wezterm", "wezterm-gui", "kitty", "hyper", "tabby",
        "putty", "mobaxterm", "wsl", "wslhost", "bash", "conemu", "conemu64", "cmder", "mshta",
        "wscript", "cscript", "python", "pythonw", "py", "pyw",
    }
)
# Console host windows are terminals whatever process Windows reports for them.
_TERMINAL_CLASSES = frozenset(
    {
        "consolewindowclass", "cascadia_hosting_window_class", "pseudoconsolewindow",
        "mintty", "virtualconsoleclass", "putty",
    }
)


def is_terminal_window_class(window_class: str | None) -> bool:
    """A console host or terminal window class (a terminal whatever its process)."""
    return isinstance(window_class, str) and window_class.casefold() in _TERMINAL_CLASSES
_TERMINAL_AUMIDS = (
    "microsoft.windowsterminal_", "microsoft.windowsterminalpreview_", "microsoft.powershell_",
    "microsoft.powershellpreview_", "canonicalgrouplimited.", "thedebianproject.",
)
_IDE_NAMES = frozenset(
    {
        "code", "code - insiders", "cursor", "windsurf", "idea64", "idea", "pycharm64", "pycharm",
        "webstorm64", "clion64", "rider64", "goland64", "phpstorm64", "rubymine64", "datagrip64",
        "rustrover64", "devenv", "studio64",
    }
)
_BROWSER_NAMES = frozenset(
    {"msedge", "chrome", "firefox", "brave", "opera", "whale", "vivaldi", "arc", "iexplore"}
)
_SYSTEM_SETTINGS_NAMES = frozenset({"systemsettings"})
_SYSTEM_SETTINGS_AUMIDS = ("windows.immersivecontrolpanel_",)
# Start and search hosts run what is typed into their box (keyboard only).
_COMMAND_SURFACE_NAMES = frozenset(
    {"searchhost", "searchapp", "searchui", "startmenuexperiencehost"}
)
# Explorer shell windows whose address bar / search box run what is typed.
# The same address band inside another app's common file dialog is not
# recognized here: judging a whole Save dialog by the terminal tier would stop
# every file name from being typed. It needs the focused control (slice D).
_EXPLORER_COMMAND_CLASSES = frozenset(
    {"cabinetwclass", "explorewclass", "progman", "workerw", "shell_traywnd", "shell_secondarytraywnd"}
)
_DIALOG_CLASS = "#32770"
_FRAME_HOST = "applicationframehost"
_FRAME_CLASS = "applicationframewindow"
_CORE_WINDOW_CLASS = "Windows.UI.Core.CoreWindow"
# shell32 RT_DIALOG ids of the Run dialog (the plain and the extended layout).
RUN_DIALOG_RESOURCE_IDS = (1003, 1005)


@dataclass(frozen=True)
class ProcessFacts:
    """Measured facts about one process (or one executable file)."""

    pid: int | None = None
    image_path: str | None = None
    original_filename: str | None = None
    internal_name: str | None = None
    aumid: str | None = None
    integrity_rid: int | None = None
    ui_access: bool | None = None
    # None: not measured (a catalog listing without provenance).
    user_writable: bool | None = None
    signed: bool | None = None
    provenance_measured: bool = False

    @property
    def names(self) -> frozenset[str]:
        return _stems(self.image_path, self.original_filename, self.internal_name)

    @property
    def exe(self) -> str | None:
        stems = _stems(self.image_path)
        return next(iter(stems)) if stems else None


class WindowsProbe(Protocol):
    """Every Win32 read the classifier makes; tests substitute a fake."""

    def own_pid(self) -> int: ...
    def process_instance_id(self, pid: int) -> str: ...
    def file_identity(self, path: str) -> tuple[int, ...]: ...
    def process_image_path(self, pid: int) -> str: ...
    def process_token(self, pid: int) -> tuple[int, bool]: ...
    def process_aumid(self, pid: int) -> str | None: ...
    def file_version_names(self, path: str) -> tuple[str | None, str | None]: ...
    def directory_writable(self, directory: str) -> bool: ...
    def embedded_signature_valid(self, path: str) -> bool: ...
    def window_class(self, hwnd: int) -> str: ...
    def window_pid(self, hwnd: int) -> int: ...
    def window_text(self, hwnd: int) -> str: ...
    def hosted_core_windows(self, hwnd: int) -> tuple[int, ...]: ...
    def detached_package_owners(self, hwnd: int) -> tuple[int, ...]: ...
    def window_cloaked(self, hwnd: int) -> int: ...
    def run_dialog_captions(self) -> frozenset[str] | None: ...


@functools.lru_cache(maxsize=1)
def kait_roots() -> tuple[str, ...]:
    """Directories whose executables are KAIT itself (agent control).

    Development: the source tree (repository root, including its dev Electron
    builds and virtual environment). Packaged: the engine directory and the
    installed application directory that holds ``resources/engine``.
    """
    import kait_os_main

    roots: list[Path] = []
    base = Path(kait_os_main.__file__).resolve().parent.parent
    roots.append(base)
    if base.parent.name.casefold() == "resources":
        roots.append(base.parent.parent)
    executable = Path(sys.executable).resolve().parent
    if executable.parent.name.casefold() == "resources":
        roots.extend((executable, executable.parent.parent))
    return tuple(dict.fromkeys(_normalize(str(root)) for root in roots))


def _normalize(path: str) -> str:
    return ntpath.normcase(ntpath.normpath(path.strip().strip('"')))


def _under(path: str | None, roots: Iterable[str]) -> bool:
    if not path:
        return False
    normalized = _normalize(path)
    return any(normalized == root or normalized.startswith(root.rstrip("\\") + "\\") for root in roots)


def _aumid_prefix(aumid: str | None, prefixes: tuple[str, ...]) -> bool:
    return isinstance(aumid, str) and aumid.casefold().startswith(prefixes)


def grant_keys(facts: "ProcessFacts") -> frozenset[str]:
    """The stable identities a grant is keyed by: the normalized image path
    and the packaged application identity (AUMID), whichever were measured."""
    keys: set[str] = set()
    if isinstance(facts.aumid, str) and facts.aumid.strip():
        keys.add("aumid:" + facts.aumid.strip().casefold())
    if isinstance(facts.image_path, str) and facts.image_path.strip():
        keys.add("path:" + _normalize(facts.image_path))
    return frozenset(keys)


@dataclass(frozen=True)
class _FileFacts:
    """Measured facts of one executable file (not of a process)."""

    original_filename: str | None = None
    internal_name: str | None = None
    user_writable: bool | None = None
    signed: bool | None = None
    provenance_measured: bool = False
    # Every read succeeded (only then may a cache keep it).
    complete: bool = False


class MeasurementCache:
    """What one discovery pass measured, so it is measured once per pass.

    Process facts are keyed by the process instance, ``(pid, creation-time
    identity)``, read before measuring and again after: a pid reused while it
    was being measured is never cached. Executable file facts (PE names,
    directory write access, embedded signature) are keyed by the normalized
    path and the file's identity (size, modification time, file index). Only
    complete measurements are kept (a failed read is tried again next time),
    and a quick (non-thorough) entry never answers a thorough request.

    A pass is a listing (``list_apps``, ``list_windows``) or one launch with
    its polling. Preflights and per-event checks never use a cache; window
    facts (class, owner, caption, hosted app) are always read again.
    """

    _MAX_ENTRIES = 4096

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._processes: dict[tuple[int, str], ProcessFacts] = {}
        self._files: dict[tuple[str, tuple[int, ...]], _FileFacts] = {}

    def _get(self, table: dict, key: tuple, *, thorough: bool):
        with self._lock:
            value = table.get(key)
        if value is None or (thorough and not value.provenance_measured):
            return None
        return value

    def _put(self, table: dict, key: tuple, value: object) -> None:
        with self._lock:
            if len(table) >= self._MAX_ENTRIES:
                table.clear()
            table[key] = value


def _measure_file(path: str, probe: WindowsProbe, *, thorough: bool) -> _FileFacts:
    complete = True
    try:
        original, internal = probe.file_version_names(path)
    except OSError:
        original = internal = None
        complete = False
    if not thorough:
        return _FileFacts(original, internal, complete=complete)
    try:
        writable: bool | None = probe.directory_writable(ntpath.dirname(path))
    except OSError:
        writable = None  # unknown: treated as writable
        complete = False
    signed: bool | None = None
    if writable is not False:
        try:
            signed = probe.embedded_signature_valid(path)
        except OSError:
            signed = None  # unknown: treated as unsigned
            complete = False
    return _FileFacts(original, internal, writable, signed, True, complete)


def _file_facts(
    path: str,
    probe: WindowsProbe,
    *,
    thorough: bool,
    cache: MeasurementCache | None = None,
) -> _FileFacts:
    key: tuple[str, tuple[int, ...]] | None = None
    if cache is not None:
        try:
            key = (_normalize(path), tuple(int(part) for part in probe.file_identity(path)))
        except (OSError, TypeError, ValueError):
            key = None  # no identity: measured, never cached
        if key is not None:
            cached = cache._get(cache._files, key, thorough=thorough)
            if cached is not None:
                return cached
    facts = _measure_file(path, probe, thorough=thorough)
    if key is not None and facts.complete:
        cache._put(cache._files, key, facts)
    return facts


def _process_instance(pid: int, probe: WindowsProbe) -> str | None:
    try:
        instance = probe.process_instance_id(pid)
    except (ProcessIdentityError, OSError):
        return None
    return instance if isinstance(instance, str) and instance else None


def _measure_process(
    pid: int,
    probe: WindowsProbe,
    *,
    thorough: bool,
    cache: MeasurementCache | None,
) -> tuple[ProcessFacts, bool]:
    complete = True
    try:
        path: str | None = probe.process_image_path(pid)
    except (ProcessIdentityError, OSError):
        path = None
        complete = False
    try:
        rid, ui_access = probe.process_token(pid)
    except OSError:
        rid, ui_access = None, None
        complete = False
    try:
        aumid = probe.process_aumid(pid)
    except OSError:
        aumid = None
        complete = False
    file = _FileFacts()
    if path:
        file = _file_facts(path, probe, thorough=thorough, cache=cache)
        complete = complete and file.complete
    facts = ProcessFacts(
        pid=pid, image_path=path, original_filename=file.original_filename,
        internal_name=file.internal_name, aumid=aumid, integrity_rid=rid, ui_access=ui_access,
        user_writable=file.user_writable, signed=file.signed,
        provenance_measured=file.provenance_measured,
    )
    return facts, complete


def measure_process(
    pid: int,
    probe: WindowsProbe,
    *,
    thorough: bool = True,
    cache: MeasurementCache | None = None,
) -> ProcessFacts:
    instance = _process_instance(pid, probe) if cache is not None else None
    if instance is not None:
        cached = cache._get(cache._processes, (pid, instance), thorough=thorough)
        if cached is not None:
            return cached
    facts, complete = _measure_process(pid, probe, thorough=thorough, cache=cache)
    if instance is not None and complete and _process_instance(pid, probe) == instance:
        cache._put(cache._processes, (pid, instance), facts)
    return facts


def measure_executable(
    path: str,
    probe: WindowsProbe,
    *,
    thorough: bool = True,
    cache: MeasurementCache | None = None,
) -> ProcessFacts:
    file = _file_facts(path, probe, thorough=thorough, cache=cache)
    return ProcessFacts(
        image_path=path, original_filename=file.original_filename, internal_name=file.internal_name,
        user_writable=file.user_writable, signed=file.signed,
        provenance_measured=file.provenance_measured,
    )


def classify_process(
    facts: ProcessFacts,
    *,
    roots: Iterable[str],
    own_pid: int | None,
) -> frozenset[str]:
    """Categories of one process or executable from its measured facts."""
    names = facts.names
    aumid = facts.aumid
    categories: set[str] = set()
    if facts.image_path is None and not aumid:
        categories.add(_C.UNRESOLVED.value)
    if names & _SECURE_SURFACE_NAMES:
        categories.add(_C.SECURE_SURFACE.value)
    if names & _WINDOWS_SECURITY_NAMES or _aumid_prefix(aumid, _WINDOWS_SECURITY_AUMIDS):
        categories.add(_C.WINDOWS_SECURITY.value)
    if names & _PASSWORD_MANAGER_NAMES:
        categories.add(_C.PASSWORD_MANAGER.value)
    if (
        names & _AGENT_CONTROL_NAMES
        or _under(facts.image_path, roots)
        or _aumid_prefix(aumid, _AGENT_CONTROL_AUMIDS)
        or (own_pid is not None and facts.pid == own_pid)
    ):
        categories.add(_C.AGENT_CONTROL.value)
    if names & _TERMINAL_NAMES or _aumid_prefix(aumid, _TERMINAL_AUMIDS):
        categories.add(_C.TERMINAL.value)
    if names & _IDE_NAMES:
        categories.add(_C.IDE.value)
    if names & _BROWSER_NAMES:
        categories.add(_C.BROWSER.value)
    if names & _SYSTEM_SETTINGS_NAMES or _aumid_prefix(aumid, _SYSTEM_SETTINGS_AUMIDS):
        categories.add(_C.SYSTEM_SETTINGS.value)
    if (
        facts.image_path is not None
        and facts.provenance_measured
        and facts.user_writable is not False
        and facts.signed is not True
    ):
        categories.add(_C.UNKNOWN_PROVENANCE.value)
    return frozenset(categories)


def _elevation(tokens: list[tuple[int | None, bool | None]]) -> tuple[ComputerUseElevation, bool]:
    """(elevation, secure input) of one or more processes' tokens.

    High or higher integrity, or ``uiAccess`` (which bypasses UIPI and can
    drive elevated windows), is elevated; system/protected integrity is also
    the OS's own secure input path. A token that could not be read is unknown.
    """
    if not tokens or any(rid is None or ui_access is None for rid, ui_access in tokens):
        return ComputerUseElevation.UNKNOWN, False
    highest = max(rid for rid, _ in tokens if rid is not None)
    ui_access = any(flag for _, flag in tokens)
    secure = highest >= _RID_SYSTEM
    elevated = highest >= _RID_HIGH or ui_access
    return (ComputerUseElevation.ELEVATED if elevated else ComputerUseElevation.NONE), secure


def _facts_record(facts: ProcessFacts, prefix: str = "") -> list[tuple[str, str]]:
    record = [
        (f"{prefix}image", facts.image_path or ""),
        (f"{prefix}original_filename", facts.original_filename or ""),
        (f"{prefix}internal_name", facts.internal_name or ""),
        (f"{prefix}aumid", facts.aumid or ""),
        (f"{prefix}integrity", integrity_name(facts.integrity_rid) or "unknown"),
        (f"{prefix}ui_access", "unknown" if facts.ui_access is None else str(facts.ui_access).lower()),
    ]
    if facts.provenance_measured:
        record.append(
            (f"{prefix}user_writable", "unknown" if facts.user_writable is None else str(facts.user_writable).lower())
        )
        record.append((f"{prefix}signed", "unknown" if facts.signed is None else str(facts.signed).lower()))
    return record


def classify_window(
    hwnd: int,
    pid: int,
    probe: WindowsProbe,
    *,
    roots: Iterable[str] | None = None,
    cache: MeasurementCache | None = None,
) -> MeasuredIdentity:
    """Measure and classify one top-level window of process ``pid``.

    ``cache`` (one discovery pass) only spares re-measuring the process and
    its executable; the window's class, owner, caption and hosted app are
    read now.
    """
    roots = tuple(kait_roots() if roots is None else roots)
    own = probe.own_pid()
    try:
        window_class: str | None = probe.window_class(hwnd) or None
    except OSError:
        window_class = None
    try:
        window_pid: int | None = probe.window_pid(hwnd)
    except OSError:
        window_pid = None
    try:
        caption: str | None = probe.window_text(hwnd)
    except OSError:
        caption = None
    facts = measure_process(pid, probe, thorough=True, cache=cache)
    categories = set(classify_process(facts, roots=roots, own_pid=own))
    record = [("window_class", window_class or "")] + _facts_record(facts)
    if window_class is None or window_pid != pid:
        # The HWND cannot be read or no longer belongs to the bound process.
        categories.add(_C.UNRESOLVED.value)
    if caption is None:
        # Without the caption KAIT Studio (below) cannot be ruled out.
        categories.add(_C.UNRESOLVED.value)
    elif KAIT_CONTROL_TITLE_MARKER in caption:
        # KAIT Studio in a browser (or anything showing it): KAIT's own
        # control UI, where the AI could approve its own requests.
        categories.add(_C.AGENT_CONTROL.value)
        record.append(("title_marker", "kait"))
    klass = (window_class or "").casefold()
    if klass == _CORE_WINDOW_CLASS.casefold():
        try:
            cloaked = probe.window_cloaked(hwnd)
        except OSError:
            cloaked = None
        record.append(("dwm_cloaked", str(cloaked)))
        if cloaked != 0:
            # A detached UWP content HWND can remain WS_VISIBLE while the
            # shell has hidden it behind its minimized frame. It is not a
            # standalone actionable window, even when UIA SetFocus ACKs.
            categories.add(_C.UNRESOLVED.value)
    if klass in _TERMINAL_CLASSES:
        categories.add(_C.TERMINAL.value)
    if klass in _SECURE_SURFACE_CLASSES:
        categories.add(_C.SECURE_SURFACE.value)
    if klass in _AGENT_CONTROL_CLASSES:
        categories.add(_C.AGENT_CONTROL.value)
    exe = facts.exe
    command_surface = bool(facts.names & _COMMAND_SURFACE_NAMES)
    is_dialog = klass == _DIALOG_CLASS.casefold()
    if exe == "explorer" and is_dialog:
        try:
            captions = probe.run_dialog_captions()
        except OSError:
            captions = None
        dialog_caption = caption.strip() if caption is not None else None
        # The Run dialog runs what is typed into it, and its OK button runs a
        # remembered command. Without the localized caption every Explorer
        # dialog is judged like it (fail closed).
        if captions is None or dialog_caption is None or dialog_caption in captions:
            categories.add(_C.TERMINAL.value)
            record.append(
                ("command_dialog", "run" if captions and dialog_caption in captions else "unverified")
            )
    if exe == "taskmgr" and is_dialog:
        # Task Manager's dialogs include "Run new task".
        categories.add(_C.TERMINAL.value)
        record.append(("command_dialog", "task_manager"))
    if exe == "explorer" and klass in _EXPLORER_COMMAND_CLASSES:
        command_surface = True
    tokens: list[tuple[int | None, bool | None]] = [(facts.integrity_rid, facts.ui_access)]
    app_id = facts.aumid or facts.image_path
    image_path = facts.image_path
    keys = grant_keys(facts)
    hosted: tuple[int, ...] = ()
    if exe == _FRAME_HOST and klass == _FRAME_CLASS:
        try:
            hosted = tuple(probe.hosted_core_windows(hwnd))
            if not hosted:
                hosted = tuple(probe.detached_package_owners(hwnd))
        except OSError:
            hosted = ()
        if len(hosted) != 1:
            # Missing or ambiguous hosted ownership cannot grant the union of
            # unrelated packaged apps through one shared frame.
            categories.add(_C.UNRESOLVED.value)
        # A frame is granted as the app it hosts, never as the frame host
        # (a grant for the frame host would reach every packaged app).
        keys = frozenset()
        for index, hosted_pid in enumerate(hosted):
            hosted_facts = measure_process(hosted_pid, probe, thorough=True, cache=cache)
            categories |= classify_process(hosted_facts, roots=roots, own_pid=own)
            tokens.append((hosted_facts.integrity_rid, hosted_facts.ui_access))
            record.extend(_facts_record(hosted_facts, prefix=f"hosted{index}_"))
            app_id = hosted_facts.aumid or hosted_facts.image_path or app_id
            image_path = hosted_facts.image_path or image_path
            keys = keys | grant_keys(hosted_facts)
        if len(hosted) != 1:
            keys = frozenset()
    elevation, secure = _elevation(tokens)
    return MeasuredIdentity(
        categories=frozenset(categories),
        command_surface=command_surface,
        elevation=elevation,
        secure_input=secure,
        app_id=app_id,
        surface_class=window_class,
        hosted_pids=frozenset(hosted),
        grant_keys=keys,
        image_path=image_path,
        facts=tuple(record),
    )


def _catalog_executable(launch_path: str) -> str | None:
    from .observation_projection import catalog_executable_path

    return catalog_executable_path(launch_path)


def _launch_arguments(launch_identity: object) -> bool:
    """Whether launching this catalog identity runs more than a plain
    executable (arguments, a script or a shortcut): judged like a command."""
    from .observation_projection import catalog_launch_has_arguments

    if not isinstance(launch_identity, dict):
        return False
    launch_path = launch_identity.get("launch_path")
    return isinstance(launch_path, str) and catalog_launch_has_arguments(launch_path)


def classify_executable(
    path: str,
    probe: WindowsProbe,
    *,
    thorough: bool = True,
    roots: Iterable[str] | None = None,
    cache: MeasurementCache | None = None,
) -> MeasuredIdentity:
    """Classify an executable file that is not running (a catalog entry or a
    reviewed launch path). It has no token yet, so its elevation is unknown."""
    roots = tuple(kait_roots() if roots is None else roots)
    facts = measure_executable(path, probe, thorough=thorough, cache=cache)
    return MeasuredIdentity(
        categories=classify_process(facts, roots=roots, own_pid=None),
        app_id=path,
        grant_keys=grant_keys(facts),
        image_path=path,
        facts=tuple(_facts_record(facts)),
    )


def classify_app(
    app: AppBinding,
    probe: WindowsProbe,
    *,
    thorough: bool = True,
    roots: Iterable[str] | None = None,
    cache: MeasurementCache | None = None,
) -> MeasuredIdentity:
    """Classify one discovered application (running or catalog).

    ``launch_arguments`` follows the app's catalog launch identity. For a
    catalog entry (not running) that launch *is* the app, so a command line
    beyond a plain executable is also the ``terminal`` category: launching it
    runs a command. A running app keeps its process's categories; launching
    its command-bearing entry is judged separately at launch.
    """
    roots = tuple(kait_roots() if roots is None else roots)
    launch_arguments = _launch_arguments(app.launch_identity)
    if app.frame_window_id is not None:
        identity = classify_window(app.frame_window_id, app.pid, probe, roots=roots, cache=cache)
        expected = (app.launch_identity or {}).get("aumid")
        ambiguous_host = (len(identity.hosted_pids) != 1
                          and (identity.hosted_pids or identity.surface_class == "ApplicationFrameWindow"))
        if (ambiguous_host or not isinstance(expected, str)
                or not identity.app_id or identity.app_id.casefold() != expected.casefold()):
            return MeasuredIdentity(categories=frozenset({_C.UNRESOLVED.value}))
        return identity
    if app.pid > 0:
        facts = measure_process(app.pid, probe, thorough=thorough, cache=cache)
        elevation, secure = _elevation([(facts.integrity_rid, facts.ui_access)])
        return MeasuredIdentity(
            categories=classify_process(facts, roots=roots, own_pid=probe.own_pid()),
            elevation=elevation,
            secure_input=secure,
            app_id=facts.aumid or facts.image_path,
            grant_keys=grant_keys(facts),
            image_path=facts.image_path,
            launch_arguments=launch_arguments,
            facts=tuple(_facts_record(facts)),
        )
    identity = app.launch_identity or {}
    aumid = identity.get("aumid") if isinstance(identity, dict) else None
    if isinstance(aumid, str) and aumid.strip():
        facts = ProcessFacts(aumid=aumid.strip())
        return MeasuredIdentity(
            categories=classify_process(facts, roots=roots, own_pid=None),
            app_id=aumid.strip(),
            grant_keys=grant_keys(facts),
            facts=tuple(_facts_record(facts)),
        )
    launch_path = identity.get("launch_path") if isinstance(identity, dict) else None
    executable = _catalog_executable(launch_path) if isinstance(launch_path, str) else None
    if executable is None:
        return MeasuredIdentity(categories=frozenset({_C.UNRESOLVED.value}))
    measured = classify_executable(executable, probe, thorough=thorough, roots=roots, cache=cache)
    if not launch_arguments:
        return measured
    return dataclasses.replace(
        measured,
        categories=measured.categories | {_C.TERMINAL.value},
        launch_arguments=True,
        facts=measured.facts + (("launch_arguments", "true"),),
    )


def controller_privilege(pid: int | None, probe: WindowsProbe) -> str:
    """``ordinary``, ``elevated`` (high+ integrity or uiAccess) or ``unknown``."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return "unknown"
    try:
        rid, ui_access = probe.process_token(pid)
    except OSError:
        return "unknown"
    if ui_access or rid >= _RID_HIGH:
        return "elevated"
    return "ordinary"


# --- The real Win32 probe -------------------------------------------------

_INVALID_HANDLE = ctypes.c_void_p(-1).value


class Win32Probe:
    """Read-only Win32 measurements. File facts are cached by file identity."""

    _TOKEN_QUERY = 0x0008
    _QUERY_LIMITED = 0x1000

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise OSError("The Windows classifier requires a Windows host")
        from ctypes import wintypes

        self._wt = wintypes
        self._lock = threading.Lock()
        self._file_cache: dict[tuple[object, ...], object] = {}
        self._run_captions: frozenset[str] | None = None
        self._run_captions_loaded = False
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        a = ctypes.WinDLL("advapi32", use_last_error=True)
        u = ctypes.WinDLL("user32", use_last_error=True)
        v = ctypes.WinDLL("version", use_last_error=True)
        w = wintypes
        k.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
        k.OpenProcess.restype = w.HANDLE
        k.CloseHandle.argtypes = [w.HANDLE]
        k.CloseHandle.restype = w.BOOL
        k.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD, w.DWORD, w.HANDLE]
        k.CreateFileW.restype = w.HANDLE
        a.OpenProcessToken.argtypes = [w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE)]
        a.OpenProcessToken.restype = w.BOOL
        a.GetTokenInformation.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD)]
        a.GetTokenInformation.restype = w.BOOL
        a.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
        a.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
        a.GetSidSubAuthority.argtypes = [ctypes.c_void_p, w.DWORD]
        a.GetSidSubAuthority.restype = ctypes.POINTER(w.DWORD)
        u.IsIconic.argtypes, u.IsIconic.restype = [w.HWND], w.BOOL
        u.GetClassNameW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
        u.GetClassNameW.restype = ctypes.c_int
        u.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
        u.GetWindowThreadProcessId.restype = w.DWORD
        u.InternalGetWindowText.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
        u.InternalGetWindowText.restype = ctypes.c_int
        self._enum_proc = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
        u.EnumChildWindows.argtypes = [w.HWND, self._enum_proc, w.LPARAM]
        u.EnumChildWindows.restype = w.BOOL
        v.GetFileVersionInfoSizeW.argtypes = [w.LPCWSTR, ctypes.POINTER(w.DWORD)]
        v.GetFileVersionInfoSizeW.restype = w.DWORD
        v.GetFileVersionInfoW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p]
        v.GetFileVersionInfoW.restype = w.BOOL
        v.VerQueryValueW.argtypes = [ctypes.c_void_p, w.LPCWSTR, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint)]
        v.VerQueryValueW.restype = w.BOOL
        self._k, self._a, self._u, self._v = k, a, u, v
        self._get_aumid = getattr(k, "GetApplicationUserModelId", None)
        if self._get_aumid is not None:
            self._get_aumid.argtypes = [w.HANDLE, ctypes.POINTER(ctypes.c_uint32), w.LPWSTR]
            self._get_aumid.restype = ctypes.c_long

    @staticmethod
    def _error(message: str) -> OSError:
        return OSError(f"{message} (Win32 error {ctypes.get_last_error()})")

    def own_pid(self) -> int:
        return os.getpid()

    def process_instance_id(self, pid: int) -> str:
        # The process creation time (``filetime:...``), as bindings use it.
        return _session_state.resolve_windows_process_instance_id(pid)

    def file_identity(self, path: str) -> tuple[int, ...]:
        stat = os.stat(path)
        return (stat.st_size, stat.st_mtime_ns, stat.st_ino)

    def process_image_path(self, pid: int) -> str:
        return _session_state.resolve_windows_process_image_path(pid)

    def _open_process(self, pid: int) -> int:
        handle = self._k.OpenProcess(self._QUERY_LIMITED, False, pid)
        if not handle:
            raise self._error("Process cannot be opened for query")
        return handle

    def process_token(self, pid: int) -> tuple[int, bool]:
        w = self._wt
        handle = self._open_process(pid)
        try:
            token = w.HANDLE()
            if not self._a.OpenProcessToken(handle, self._TOKEN_QUERY, ctypes.byref(token)):
                raise self._error("Process token cannot be opened")
            try:
                size = w.DWORD(0)
                # TokenIntegrityLevel (25): TOKEN_MANDATORY_LABEL.
                self._a.GetTokenInformation(token, 25, None, 0, ctypes.byref(size))
                if not size.value:
                    raise self._error("Token integrity size unavailable")
                buffer = ctypes.create_string_buffer(size.value)
                if not self._a.GetTokenInformation(token, 25, buffer, size, ctypes.byref(size)):
                    raise self._error("Token integrity unavailable")
                sid = ctypes.c_void_p.from_buffer(buffer).value
                count = self._a.GetSidSubAuthorityCount(sid)
                if not count or count.contents.value < 1:
                    raise self._error("Integrity SID is malformed")
                rid = self._a.GetSidSubAuthority(sid, count.contents.value - 1).contents.value
                # TokenUIAccess (26): DWORD.
                ui_access = w.DWORD(0)
                returned = w.DWORD(0)
                if not self._a.GetTokenInformation(
                    token, 26, ctypes.byref(ui_access), ctypes.sizeof(ui_access), ctypes.byref(returned)
                ):
                    raise self._error("Token uiAccess unavailable")
                return int(rid), bool(ui_access.value)
            finally:
                self._k.CloseHandle(token)
        finally:
            self._k.CloseHandle(handle)

    def process_aumid(self, pid: int) -> str | None:
        if self._get_aumid is None:
            return None
        handle = self._open_process(pid)
        try:
            length = ctypes.c_uint32(0)
            result = self._get_aumid(handle, ctypes.byref(length), None)
            if result == 15703:  # APPMODEL_ERROR_NO_APPLICATION: not packaged
                return None
            if result not in (0, 122) or not length.value:
                raise OSError(f"Application identity unavailable ({result})")
            buffer = ctypes.create_unicode_buffer(length.value)
            result = self._get_aumid(handle, ctypes.byref(length), buffer)
            if result != 0:
                raise OSError(f"Application identity unavailable ({result})")
            return buffer.value.strip() or None
        finally:
            self._k.CloseHandle(handle)

    def _file_key(self, path: str, label: str) -> tuple[object, ...]:
        stat = os.stat(path)
        return (label, _normalize(path), stat.st_size, stat.st_mtime_ns, stat.st_ino)

    def _cached(self, key: tuple[object, ...], compute: Callable[[], object]):
        with self._lock:
            if key in self._file_cache:
                return self._file_cache[key]
        value = compute()
        with self._lock:
            if len(self._file_cache) >= 2048:
                self._file_cache.clear()
            self._file_cache[key] = value
        return value

    def file_version_names(self, path: str) -> tuple[str | None, str | None]:
        return self._cached(self._file_key(path, "version"), lambda: self._version_names(path))  # type: ignore[return-value]

    def _version_names(self, path: str) -> tuple[str | None, str | None]:
        size = self._v.GetFileVersionInfoSizeW(path, None)
        if not size:
            return None, None
        buffer = ctypes.create_string_buffer(size)
        if not self._v.GetFileVersionInfoW(path, 0, size, buffer):
            raise self._error("Version resource unavailable")
        codes: list[str] = []
        pointer = ctypes.c_void_p()
        length = ctypes.c_uint(0)
        separator = chr(92)
        translation = f"{separator}VarFileInfo{separator}Translation"
        if self._v.VerQueryValueW(buffer, translation, ctypes.byref(pointer), ctypes.byref(length)):
            data = ctypes.string_at(pointer.value, length.value) if pointer.value and length.value else b""
            for offset in range(0, len(data) - 3, 4):
                language, codepage = struct.unpack_from("<HH", data, offset)
                codes.append(f"{language:04x}{codepage:04x}")
        codes.extend(("040904b0", "040904e4", "000004b0"))

        def query(name: str) -> str | None:
            for code in dict.fromkeys(codes):
                value = ctypes.c_void_p()
                count = ctypes.c_uint(0)
                block = f"{separator}StringFileInfo{separator}{code}{separator}{name}"
                if (
                    self._v.VerQueryValueW(buffer, block, ctypes.byref(value), ctypes.byref(count))
                    and value.value
                    and count.value
                ):
                    text = ctypes.wstring_at(value.value, count.value).split("\x00", 1)[0].strip()
                    if text:
                        return text[:260]
            return None

        return query("OriginalFilename"), query("InternalName")

    def directory_writable(self, directory: str) -> bool:
        handle = self._k.CreateFileW(
            directory,
            0x0002,  # FILE_ADD_FILE: the right to create a file in the directory
            0x7,  # share read/write/delete
            None,
            3,  # OPEN_EXISTING (nothing is created)
            0x02000000,  # FILE_FLAG_BACKUP_SEMANTICS (directories)
            None,
        )
        if handle in (None, 0, _INVALID_HANDLE):
            error = ctypes.get_last_error()
            if error == 5:  # ERROR_ACCESS_DENIED
                return False
            raise OSError(f"Directory access check failed (Win32 error {error})")
        self._k.CloseHandle(handle)
        return True

    def embedded_signature_valid(self, path: str) -> bool:
        return self._cached(self._file_key(path, "signature"), lambda: _verify_embedded_signature(path))  # type: ignore[return-value]

    def window_class(self, hwnd: int) -> str:
        buffer = ctypes.create_unicode_buffer(512)
        if not self._u.GetClassNameW(hwnd, buffer, len(buffer)):
            raise self._error("Window class unavailable")
        return buffer.value

    def window_pid(self, hwnd: int) -> int:
        pid = self._wt.DWORD()
        if not self._u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) or not pid.value:
            raise self._error("Window process unavailable")
        return int(pid.value)

    def window_text(self, hwnd: int) -> str:
        # Long browser captions still carry a leading Studio title marker.
        # InternalGetWindowText returns 0 for an empty caption and for a
        # failure alike; only the last error tells them apart. A failure is
        # an OSError, so the classifier reports the window as unresolved.
        buffer = ctypes.create_unicode_buffer(1024)
        ctypes.set_last_error(0)
        if not self._u.InternalGetWindowText(hwnd, buffer, len(buffer)) and ctypes.get_last_error():
            raise self._error("Window caption unavailable")
        return buffer.value

    def _children(self, hwnd: int, visit: Callable[[int], bool]) -> None:
        """Walk every descendant window; ``visit`` returns False to stop."""

        def callback(child, _lparam):
            try:
                return bool(visit(child))
            except OSError:
                return True

        self._u.EnumChildWindows(hwnd, self._enum_proc(callback), 0)

    def hosted_core_windows(self, hwnd: int) -> tuple[int, ...]:
        host_pid = self.window_pid(hwnd)
        found: list[int] = []

        def visit(child: int) -> bool:
            if self.window_class(child) == _CORE_WINDOW_CLASS:
                pid = self.window_pid(child)
                if pid != host_pid:
                    found.append(pid)
            return True

        self._children(hwnd, visit)
        return tuple(dict.fromkeys(found))

    def window_cloaked(self, hwnd: int) -> int:
        dwm = ctypes.WinDLL("dwmapi", use_last_error=True)
        read = dwm.DwmGetWindowAttribute
        read.argtypes = [self._wt.HWND, self._wt.DWORD, ctypes.c_void_p, self._wt.DWORD]
        read.restype = ctypes.c_long
        value = self._wt.DWORD()
        if read(hwnd, 14, ctypes.byref(value), ctypes.sizeof(value)) < 0:
            raise self._error("DWM cloak measurement unavailable")
        return value.value

    def window_aumid(self, hwnd: int) -> str | None:
        """Read the shell's per-HWND AppUserModel.ID, never its caption."""
        import uuid
        w = self._wt
        def guid(value):
            return (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(value).bytes_le)
        class PropertyKey(ctypes.Structure):
            _fields_ = [("fmtid", ctypes.c_ubyte * 16), ("pid", w.DWORD)]
        class Variant(ctypes.Structure):
            _fields_ = [("vt", ctypes.c_ushort), ("reserved", ctypes.c_ushort * 3),
                        ("data", ctypes.c_ubyte * 16)]
        def method(pointer, index, result, *arguments):
            table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            return ctypes.WINFUNCTYPE(result, ctypes.c_void_p, *arguments)(table[index])
        ole, shell = ctypes.WinDLL("ole32"), ctypes.WinDLL("shell32")
        ole.CoInitializeEx.argtypes, ole.CoInitializeEx.restype = [ctypes.c_void_p, w.DWORD], ctypes.c_long
        ole.CoUninitialize.argtypes, ole.CoUninitialize.restype = [], None
        ole.PropVariantClear.argtypes, ole.PropVariantClear.restype = [ctypes.c_void_p], ctypes.c_long
        hr = ole.CoInitializeEx(None, 0)
        # RPC_E_CHANGED_MODE means this thread already owns a valid STA.
        if hr < 0 and hr != -2147417850:
            raise self._error("Shell property COM unavailable")
        store, value = ctypes.c_void_p(), Variant()
        try:
            read = shell.SHGetPropertyStoreForWindow
            read.argtypes = [w.HWND, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
            read.restype = ctypes.c_long
            iid = guid("886d8eeb-8cf2-4446-8d02-cdba1dbdcf99")
            if read(hwnd, iid, ctypes.byref(store)) < 0 or not store:
                raise self._error("Shell window property store unavailable")
            key = PropertyKey(guid("9f4c2855-9f79-4b39-a8d0-e1d42de1d5f3"), 5)
            if method(store, 5, ctypes.c_long, ctypes.POINTER(PropertyKey), ctypes.POINTER(Variant))(
                    store, ctypes.byref(key), ctypes.byref(value)) < 0:
                raise self._error("Shell window AppUserModel.ID unavailable")
            if value.vt == 0:
                return None
            if value.vt != 31:
                raise self._error("Shell window AppUserModel.ID type invalid")
            pointer = ctypes.cast(ctypes.byref(value, 8), ctypes.POINTER(ctypes.c_void_p)).contents.value
            return ctypes.wstring_at(pointer) if pointer else None
        finally:
            ole.PropVariantClear(ctypes.byref(value))
            if store:
                method(store, 2, w.ULONG)(store)
            if hr >= 0:
                ole.CoUninitialize()

    def detached_package_owners(self, hwnd: int) -> tuple[int, ...]:
        """A minimized shell frame detaches its CoreWindow from EnumChildWindows.

        Require one non-cloaked frame with the exact shell AUMID and one
        shell-cloaked top-level CoreWindow process with that process AUMID.
        Never associate by frame-host PID, title or process name alone.
        """
        if not self._u.IsIconic(hwnd) or self.window_cloaked(hwnd) != 0:
            return ()
        aumid = self.window_aumid(hwnd)
        if not aumid or "!" not in aumid:
            return ()
        rows = []
        enum = self._u.EnumWindows
        enum.argtypes, enum.restype = [self._enum_proc, self._wt.LPARAM], self._wt.BOOL
        @self._enum_proc
        def collect(window, _):
            rows.append(window)
            return len(rows) < 2000
        if not enum(collect, 0):
            return ()
        frames, owners, contents = [], set(), []
        frame_pid = self.window_pid(hwnd)
        frame_instance = self.process_instance_id(frame_pid)
        try:
            for window in rows:
                klass = self.window_class(window)
                if klass == "ApplicationFrameWindow" and self.window_cloaked(window) == 0:
                    candidate = self.window_aumid(window)
                    if candidate and candidate.casefold() == aumid.casefold():
                        frames.append(window)
                elif klass == _CORE_WINDOW_CLASS and self.window_cloaked(window) == 2:
                    pid = self.window_pid(window)
                    candidate = self.process_aumid(pid)
                    if candidate and candidate.casefold() == aumid.casefold():
                        owners.add(pid)
                        contents.append((window, pid, self.process_instance_id(pid)))
            if frames != [hwnd] or len(owners) != 1:
                return ()
            # Native facts must still agree after the bounded enumeration.
            if (not self._u.IsIconic(hwnd) or self.window_cloaked(hwnd) != 0
                    or self.window_aumid(hwnd) != aumid or self.hosted_core_windows(hwnd)
                    or self.window_pid(hwnd) != frame_pid
                    or self.process_instance_id(frame_pid) != frame_instance):
                return ()
            for window, pid, instance in contents:
                if (self.window_class(window) != _CORE_WINDOW_CLASS
                        or self.window_pid(window) != pid or self.window_cloaked(window) != 2
                        or self.process_instance_id(pid) != instance
                        or (self.process_aumid(pid) or "").casefold() != aumid.casefold()):
                    return ()
            return tuple(owners)
        except OSError:
            return ()

    def run_dialog_captions(self) -> frozenset[str] | None:
        with self._lock:
            if self._run_captions_loaded:
                return self._run_captions
        captions = load_run_dialog_captions()
        with self._lock:
            self._run_captions, self._run_captions_loaded = captions, True
        return captions


def _sz_or_ord(data: bytes, offset: int) -> tuple[str | None, int]:
    first = struct.unpack_from("<H", data, offset)[0]
    if first == 0x0000:
        return None, offset + 2
    if first == 0xFFFF:
        return None, offset + 4
    end = offset
    while struct.unpack_from("<H", data, end)[0] != 0:
        end += 2
    return data[offset:end].decode("utf-16-le"), end + 2


def dialog_template_caption(data: bytes) -> str | None:
    """The caption of a DLGTEMPLATE or DLGTEMPLATEEX resource."""
    if len(data) < 18:
        return None
    version, signature = struct.unpack_from("<HH", data, 0)
    offset = 26 if (version, signature) == (1, 0xFFFF) else 18
    if len(data) < offset + 6:
        return None
    try:
        _menu, offset = _sz_or_ord(data, offset)
        _klass, offset = _sz_or_ord(data, offset)
        caption, _ = _sz_or_ord(data, offset)
    except (struct.error, UnicodeDecodeError):
        return None
    caption = (caption or "").strip()
    return caption or None


def load_run_dialog_captions(
    loader: Callable[[int], bytes | None] | None = None,
) -> frozenset[str] | None:
    """Localized Run dialog captions from shell32's MUI dialog resources.

    ``loader(resource_id) -> bytes | None`` reads one RT_DIALOG template; the
    default reads shell32.dll as an image resource (the MUI loader picks the
    user's display language). None when no caption can be read, and the
    classifier then treats every Explorer dialog as the Run dialog.
    """
    read = loader or _read_shell32_dialog
    captions: set[str] = set()
    for resource_id in RUN_DIALOG_RESOURCE_IDS:
        try:
            data = read(resource_id)
        except OSError:
            data = None
        caption = dialog_template_caption(data) if data else None
        if caption:
            captions.add(caption)
    return frozenset(captions) or None


def _read_shell32_dialog(resource_id: int) -> bytes | None:
    if sys.platform != "win32":
        return None
    from ctypes import wintypes as w

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.LoadLibraryExW.argtypes = [w.LPCWSTR, w.HANDLE, w.DWORD]
    k.LoadLibraryExW.restype = w.HMODULE
    k.FreeLibrary.argtypes = [w.HMODULE]
    k.FindResourceExW.argtypes = [w.HMODULE, w.LPCWSTR, w.LPCWSTR, w.WORD]
    k.FindResourceExW.restype = w.HRSRC
    k.LoadResource.argtypes = [w.HMODULE, w.HRSRC]
    k.LoadResource.restype = w.HGLOBAL
    k.LockResource.argtypes = [w.HGLOBAL]
    k.LockResource.restype = ctypes.c_void_p
    k.SizeofResource.argtypes = [w.HMODULE, w.HRSRC]
    k.SizeofResource.restype = w.DWORD
    # LOAD_LIBRARY_AS_DATAFILE | LOAD_LIBRARY_AS_IMAGE_RESOURCE: no code runs.
    module = k.LoadLibraryExW("shell32.dll", None, 0x2 | 0x20)
    if not module:
        raise OSError(f"shell32 resources unavailable (Win32 error {ctypes.get_last_error()})")
    try:
        resource = k.FindResourceExW(
            module,
            ctypes.cast(ctypes.c_void_p(5), w.LPCWSTR),  # RT_DIALOG
            ctypes.cast(ctypes.c_void_p(resource_id), w.LPCWSTR),
            0,
        )
        if not resource:
            return None
        size = k.SizeofResource(module, resource)
        loaded = k.LoadResource(module, resource)
        pointer = k.LockResource(loaded) if loaded else None
        if not pointer or not size:
            return None
        return ctypes.string_at(pointer, size)
    finally:
        k.FreeLibrary(module)


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _WintrustFileInfo(ctypes.Structure):
    _fields_ = [
        ("cbStruct", ctypes.c_uint32),
        ("pcwszFilePath", ctypes.c_wchar_p),
        ("hFile", ctypes.c_void_p),
        ("pgKnownSubject", ctypes.c_void_p),
    ]


class _WintrustData(ctypes.Structure):
    _fields_ = [
        ("cbStruct", ctypes.c_uint32),
        ("pPolicyCallbackData", ctypes.c_void_p),
        ("pSIPClientData", ctypes.c_void_p),
        ("dwUIChoice", ctypes.c_uint32),
        ("fdwRevocationChecks", ctypes.c_uint32),
        ("dwUnionChoice", ctypes.c_uint32),
        ("pFile", ctypes.POINTER(_WintrustFileInfo)),
        ("dwStateAction", ctypes.c_uint32),
        ("hWVTStateData", ctypes.c_void_p),
        ("pwszURLReference", ctypes.c_wchar_p),
        ("dwProvFlags", ctypes.c_uint32),
        ("dwUIContext", ctypes.c_uint32),
        ("pSignatureSettings", ctypes.c_void_p),
    ]


# WINTRUST_ACTION_GENERIC_VERIFY_V2 {00AAC56B-CD44-11d0-8CC2-00C04FC295EE}
_GENERIC_VERIFY_V2 = _GUID(
    0x00AAC56B, 0xCD44, 0x11D0, (ctypes.c_ubyte * 8)(0x8C, 0xC2, 0x00, 0xC0, 0x4F, 0xC2, 0x95, 0xEE)
)


def _verify_embedded_signature(path: str) -> bool:
    """True only for a valid embedded Authenticode signature (no network)."""
    if sys.platform != "win32":
        raise OSError("Signature verification requires Windows")
    wintrust = ctypes.WinDLL("wintrust", use_last_error=True)
    wintrust.WinVerifyTrust.argtypes = [ctypes.c_void_p, ctypes.POINTER(_GUID), ctypes.c_void_p]
    wintrust.WinVerifyTrust.restype = ctypes.c_long
    file_info = _WintrustFileInfo(ctypes.sizeof(_WintrustFileInfo), path, None, None)
    data = _WintrustData()
    data.cbStruct = ctypes.sizeof(_WintrustData)
    data.dwUIChoice = 2  # WTD_UI_NONE
    data.fdwRevocationChecks = 0  # WTD_REVOKE_NONE
    data.dwUnionChoice = 1  # WTD_CHOICE_FILE
    data.pFile = ctypes.pointer(file_info)
    data.dwStateAction = 1  # WTD_STATEACTION_VERIFY
    data.dwProvFlags = 0x10 | 0x1000  # no revocation check, cache-only URL retrieval
    no_window = ctypes.c_void_p(_INVALID_HANDLE)
    result = wintrust.WinVerifyTrust(no_window, ctypes.byref(_GENERIC_VERIFY_V2), ctypes.byref(data))
    data.dwStateAction = 2  # WTD_STATEACTION_CLOSE
    wintrust.WinVerifyTrust(no_window, ctypes.byref(_GENERIC_VERIFY_V2), ctypes.byref(data))
    return result == 0


_DEFAULT_PROBE: Win32Probe | None = None
_DEFAULT_PROBE_LOCK = threading.Lock()


def default_probe() -> WindowsProbe:
    """The process-wide real probe (tests replace this function)."""
    global _DEFAULT_PROBE
    with _DEFAULT_PROBE_LOCK:
        if _DEFAULT_PROBE is None:
            _DEFAULT_PROBE = Win32Probe()
        return _DEFAULT_PROBE


__all__ = [
    "MeasurementCache",
    "ProcessFacts",
    "RUN_DIALOG_RESOURCE_IDS",
    "Win32Probe",
    "WindowsProbe",
    "classify_app",
    "classify_executable",
    "classify_process",
    "classify_window",
    "controller_privilege",
    "default_probe",
    "dialog_template_caption",
    "integrity_name",
    "is_terminal_window_class",
    "kait_roots",
    "load_run_dialog_captions",
    "measure_executable",
    "measure_process",
]
