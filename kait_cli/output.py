from __future__ import annotations

import asyncio
from contextlib import suppress
import getpass
import html
import json
import logging
import os
import sys
from collections.abc import Iterable, Sequence
from typing import Any

from rich.align import Align
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.syntax import Syntax
from rich.table import Table

try:
    from prompt_toolkit import PromptSession
    from prompt_toolkit.application import Application
    from prompt_toolkit.buffer import Buffer
    from prompt_toolkit.completion import Completer, Completion
    from prompt_toolkit.document import Document
    from prompt_toolkit.filters import to_filter
    from prompt_toolkit.formatted_text import HTML
    from prompt_toolkit.history import InMemoryHistory
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import HSplit, Layout, VSplit, Window
    from prompt_toolkit.layout.controls import FormattedTextControl
    from prompt_toolkit.shortcuts import CompleteStyle
    from prompt_toolkit.styles import Style
    from prompt_toolkit.widgets import Frame, TextArea
except Exception:  # pragma: no cover - optional dependency fallback
    PromptSession = None
    Application = None  # type: ignore[assignment]
    Buffer = None  # type: ignore[assignment]
    Completer = object  # type: ignore[assignment]
    Completion = None  # type: ignore[assignment]
    Document = None  # type: ignore[assignment]
    to_filter = None  # type: ignore[assignment]
    HTML = None  # type: ignore[assignment]
    InMemoryHistory = None  # type: ignore[assignment]
    KeyBindings = None  # type: ignore[assignment]
    HSplit = None  # type: ignore[assignment]
    VSplit = None  # type: ignore[assignment]
    Layout = None  # type: ignore[assignment]
    Window = None  # type: ignore[assignment]
    FormattedTextControl = None  # type: ignore[assignment]
    CompleteStyle = None  # type: ignore[assignment]
    Style = None  # type: ignore[assignment]
    Frame = None  # type: ignore[assignment]
    TextArea = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)


class _SlashCommandCompleter(Completer):
    """슬래시 명령 검색용 completer."""

    def __init__(self, commands: Sequence[Any], *, slash_only: bool = False) -> None:
        self._commands = tuple(commands)
        self._slash_only = slash_only

    def get_completions(self, document: Document, complete_event: Any):  # type: ignore[override]
        raw = document.text_before_cursor or ""
        if not raw.strip():
            return

        if self._slash_only and not raw.startswith("/"):
            return

        if raw.startswith("/"):
            yielded_subcommands = False
            for completion in self._iter_subcommand_completions(raw):
                yielded_subcommands = True
                yield completion
            if yielded_subcommands:
                return

        token = raw.split(maxsplit=1)[0]
        if not token:
            return

        query = token[1:] if token.startswith("/") else token
        query = query.strip().lower()

        start_position = -len(token)
        ranked: list[tuple[int, str, Any]] = []
        for command in self._commands:
            name = str(getattr(command, "name", "")).strip()
            if not name:
                continue
            aliases = tuple(str(alias).strip() for alias in getattr(command, "aliases", ()) if str(alias).strip())
            summary = str(getattr(command, "summary", "")).strip()
            usage = str(getattr(command, "usage", "")).strip()
            score = self._score_match(name=name, aliases=aliases, summary=summary, usage=usage, query=query)
            if score is None:
                continue
            ranked.append((score, name, command))

        ranked.sort(key=lambda item: (item[0], item[1]))
        for _, name, command in ranked:
            aliases = tuple(str(alias).strip() for alias in getattr(command, "aliases", ()) if str(alias).strip())
            summary = str(getattr(command, "summary", "")).strip()
            usage = str(getattr(command, "usage", "")).strip()
            aliases_text = ", ".join(f"/{alias}" for alias in aliases) or "-"
            display = f"/{name}  {summary}" if summary else f"/{name}"
            meta = f"{usage} | aliases: {aliases_text}" if usage else f"aliases: {aliases_text}"
            # 완전 일치 시에도 후보가 보이도록 공백을 포함해 확정 텍스트를 만든다.
            completion_text = f"/{name} "

            yield Completion(
                text=completion_text,
                start_position=start_position,
                display=display,
                display_meta=meta,
            )

    def _iter_subcommand_completions(self, raw: str):
        command_token, sep, _ = raw.partition(" ")
        if not sep:
            return
        if not command_token.startswith("/") or len(command_token) == 1:
            return

        command_name = command_token[1:].strip().lower()
        if not command_name:
            return

        command = self._resolve_command(command_name)
        if command is None:
            return

        query = raw.lower()
        for candidate in self._build_usage_candidates(command):
            lowered = candidate.lower()
            if lowered.startswith(query):
                pass
            elif query in lowered:
                pass
            else:
                continue

            yield Completion(
                text=candidate,
                start_position=-len(raw),
                display=candidate.strip(),
                display_meta=str(getattr(command, "summary", "")).strip(),
            )

    def _resolve_command(self, normalized_name: str) -> Any | None:
        for command in self._commands:
            name = str(getattr(command, "name", "")).strip().lower()
            if not name:
                continue
            if name == normalized_name:
                return command
            aliases = tuple(str(alias).strip().lower() for alias in getattr(command, "aliases", ()) if str(alias).strip())
            if normalized_name in aliases:
                return command
        return None

    def _build_usage_candidates(self, command: Any) -> tuple[str, ...]:
        name = str(getattr(command, "name", "")).strip()
        usage = str(getattr(command, "usage", "")).strip()
        if not name or not usage:
            return ()

        prefix = f"/{name}"
        if usage.startswith(prefix):
            tail = usage[len(prefix) :].strip()
        else:
            return ()

        if not tail:
            return ()
        if tail.startswith("[") and tail.endswith("]"):
            tail = tail[1:-1].strip()
        if not tail:
            return ()

        parts = self._split_usage_options(tail)
        candidates: list[str] = []
        for part in parts:
            normalized = part.strip()
            if not normalized:
                continue
            if "<" in normalized and ">" in normalized:
                head = normalized.split("<", maxsplit=1)[0].rstrip()
                if head:
                    candidates.append(f"/{name} {head} ")
                continue
            candidates.append(f"/{name} {normalized}")
        return tuple(dict.fromkeys(candidates))

    @staticmethod
    def _split_usage_options(value: str) -> list[str]:
        parts: list[str] = []
        current: list[str] = []
        depth = 0
        for char in value:
            if char == "<":
                depth += 1
                current.append(char)
                continue
            if char == ">":
                depth = max(0, depth - 1)
                current.append(char)
                continue
            if char == "|" and depth == 0:
                parts.append("".join(current).strip())
                current = []
                continue
            current.append(char)
        if current:
            parts.append("".join(current).strip())
        return parts

    @staticmethod
    def _score_match(
        *,
        name: str,
        aliases: tuple[str, ...],
        summary: str,
        usage: str,
        query: str,
    ) -> int | None:
        if not query:
            return 0

        normalized_name = name.lower()
        normalized_aliases = tuple(alias.lower() for alias in aliases)
        normalized_summary = summary.lower()
        normalized_usage = usage.lower()

        if normalized_name.startswith(query):
            return 0
        if any(alias.startswith(query) for alias in normalized_aliases):
            return 1
        if query in normalized_name:
            return 2
        if any(query in alias for alias in normalized_aliases):
            return 3
        if query in normalized_usage:
            return 4
        if query in normalized_summary:
            return 5
        return None


class _FixedChatUIRuntime:
    """고정 레이아웃 기반 채팅 UI 런타임."""

    _INTERRUPT_SENTINEL = "__kait_interrupt__"
    _EOF_SENTINEL = "__kait_eof__"

    def __init__(self, *, style: Any | None = None) -> None:
        if Application is None or TextArea is None or KeyBindings is None:
            raise RuntimeError("prompt_toolkit full-screen API is unavailable.")

        self._style = style
        self._input_queue: asyncio.Queue[str] = asyncio.Queue()
        self._entries: list[str] = []
        self._app_task: asyncio.Task[Any] | None = None
        self._prompt_label = "you[guest]"
        self._toolbar_context = ""
        self._stream_header_index: int | None = None
        self._stream_footer_index: int | None = None
        self._stream_header = ""
        self._stream_text = ""
        self._is_password_input = False

        self._log_area = TextArea(
            text="",
            read_only=True,
            scrollbar=True,
            focusable=False,
            wrap_lines=True,
            style="class:chatlog",
        )
        self._input_area = TextArea(
            text="",
            multiline=False,
            wrap_lines=False,
            prompt="message > ",
            style="class:input",
        )
        self._composer_meta = Window(
            content=FormattedTextControl(self._render_composer_meta),  # type: ignore[arg-type]
            height=1,
            style="class:composer.meta",
        )
        composer_body = HSplit(
            [
                self._composer_meta,
                self._input_area,
            ],
            padding=0,
        )
        self._chat_frame = Frame(self._log_area, title=" Chat ")
        self._input_frame = Frame(composer_body, title=" Composer ")
        composer_accent = Window(
            content=FormattedTextControl(lambda: "┃"),  # type: ignore[arg-type]
            width=1,
            style="class:composer.accent",
        )
        composer_panel = VSplit(
            [
                composer_accent,
                self._input_frame,
            ],
            padding=0,
        )
        status_line = Window(
            content=FormattedTextControl(self._render_status_line),  # type: ignore[arg-type]
            height=1,
            style="class:statusline",
        )
        root = HSplit(
            [
                self._chat_frame,
                composer_panel,
                status_line,
            ],
            padding=0,
        )

        key_bindings = KeyBindings()

        @key_bindings.add("enter")
        def _handle_enter(event: Any) -> None:
            buffer = event.app.current_buffer
            complete_state = getattr(buffer, "complete_state", None)
            current_completion = getattr(complete_state, "current_completion", None)
            if complete_state is not None and current_completion is not None:
                buffer.apply_completion(current_completion)
                return

            text = buffer.text or ""
            self._input_queue.put_nowait(text)
            buffer.document = Document("", cursor_position=0)
            self._invalidate()

        @key_bindings.add("c-c")
        def _handle_interrupt(_: Any) -> None:
            self._input_queue.put_nowait(self._INTERRUPT_SENTINEL)

        @key_bindings.add("c-d")
        def _handle_eof(event: Any) -> None:
            if not (event.app.current_buffer.text or ""):
                self._input_queue.put_nowait(self._EOF_SENTINEL)

        self._input_area.buffer.on_text_changed += self._on_input_text_changed
        self._app = Application(
            layout=Layout(root, focused_element=self._input_area),
            key_bindings=key_bindings,
            mouse_support=False,
            full_screen=True,
            style=self._style,
        )

    def _render_status_line(self) -> str:
        if self._is_password_input:
            return " 보안 입력 모드 · 화면 마스킹 · Enter 전송 "
        current = (self._input_area.buffer.text or "").strip()
        if not current:
            return ' Ask anything... "/"로 명령 검색 · ↑↓ 이동 · Enter 전송 '
        return self._toolbar_context or " / 로 명령 검색 · ↑↓ 이동 · Enter 전송 "

    def _render_composer_meta(self) -> str:
        if self._is_password_input:
            return " secure input"
        return f" {self._prompt_label}"

    def _invalidate(self) -> None:
        with suppress(Exception):
            self._app.invalidate()

    def _sync_log(self) -> None:
        rendered = "\n".join(self._entries)
        self._log_area.buffer.set_document(
            Document(text=rendered, cursor_position=len(rendered)),
            bypass_readonly=True,
        )
        self._invalidate()

    def _on_input_text_changed(self, _: Any) -> None:
        if self._is_password_input:
            return
        buffer = self._input_area.buffer
        raw = buffer.text or ""
        if raw.startswith("/"):
            with suppress(Exception):
                buffer.start_completion(select_first=False)

    async def start(self) -> None:
        if self._app_task is not None:
            return
        self._app_task = asyncio.create_task(
            self._app.run_async(set_exception_handler=False),
        )
        await asyncio.sleep(0)

    async def stop(self) -> None:
        if self._app_task is None:
            return
        with suppress(Exception):
            self._app.exit()
        with suppress(Exception):
            await self._app_task
        self._app_task = None

    async def read_input(self) -> str:
        value = await self._input_queue.get()
        if value == self._INTERRUPT_SENTINEL:
            raise KeyboardInterrupt
        if value == self._EOF_SENTINEL:
            raise EOFError
        return value

    def set_context(
        self,
        *,
        prompt_label: str,
        toolbar_context: str,
        slash_commands: Sequence[Any],
        prefill: str | None = None,
        is_password: bool = False,
    ) -> None:
        self._prompt_label = prompt_label.strip() or "you"
        self._toolbar_context = toolbar_context.strip()
        self._is_password_input = is_password
        self._input_frame.title = " Composer "
        self._input_area.prompt = "secret > " if is_password else "message > "
        with suppress(Exception):
            self._input_area.password = is_password
        if Buffer is not None:
            if is_password:
                self._input_area.buffer.completer = None
                self._input_area.buffer.complete_while_typing = self._to_filter_value(False)
            else:
                self._input_area.buffer.completer = _SlashCommandCompleter(slash_commands, slash_only=True)
                self._input_area.buffer.complete_while_typing = self._to_filter_value(True)
        if prefill is not None:
            self._input_area.buffer.document = Document(prefill, cursor_position=len(prefill))
        self._invalidate()

    @staticmethod
    def _to_filter_value(enabled: bool) -> Any:
        if to_filter is not None:
            return to_filter(enabled)
        return (lambda: enabled)

    def append_line(self, text: str) -> None:
        self._entries.append(f"• {text}")
        self._sync_log()

    def append_block(self, *, title: str, body: str) -> None:
        self._entries.append(f"╭─ {title}")
        for line in str(body).splitlines() or [""]:
            self._entries.append(f"│ {line}")
        self._entries.append("╰─")
        self._entries.append("")
        self._sync_log()

    def append_markdown_list(self, items: Iterable[object], *, title: str | None = None) -> None:
        if title:
            self._entries.append(f"╭─ {title}")
        for item in items:
            self._entries.append(f"│ {item}")
        if title:
            self._entries.append("╰─")
        self._entries.append("")
        self._sync_log()

    def clear_log(self) -> None:
        self._entries.clear()
        self._stream_header_index = None
        self._stream_footer_index = None
        self._stream_header = ""
        self._stream_text = ""
        self._sync_log()

    def stream_append(self, text: str, *, header: str) -> None:
        if self._stream_header_index is None or self._stream_footer_index is None or header != self._stream_header:
            self.stream_end()
            self._stream_header = header
            self._stream_text = ""
            self._entries.append(f"╭─ {header}")
            self._entries.append("│ ")
            self._entries.append("╰─")
            self._stream_header_index = len(self._entries) - 3
            self._stream_footer_index = len(self._entries) - 1

        self._stream_text += text
        header_index = self._stream_header_index
        footer_index = self._stream_footer_index
        if (
            header_index is not None
            and footer_index is not None
            and 0 <= header_index < len(self._entries)
            and header_index < footer_index <= len(self._entries) - 1
        ):
            lines = self._stream_text.replace("\r", "").split("\n")
            if not lines:
                lines = [""]
            body_lines = [f"│ {line}" for line in lines]
            start = header_index + 1
            self._entries[start:footer_index] = body_lines
            self._stream_footer_index = start + len(body_lines)
        self._sync_log()

    def stream_end(self) -> None:
        self._stream_header_index = None
        self._stream_footer_index = None
        self._stream_header = ""
        self._stream_text = ""
        self._sync_log()


class CLIOutput:
    """CLI 렌더링 전용 출력 어댑터."""

    SYM_AI = "AI"
    SYM_TOOL = "TOOL"
    SYM_WARN = "WARN"
    SYM_ERR = "ERR"

    def __init__(self, *, no_color: bool = False) -> None:
        self.console = Console(color_system=None if no_color else "auto")
        self._stream_open = False
        self._stream_header = ""
        self._fixed_runtime: _FixedChatUIRuntime | None = None
        self._fixed_runtime_reason: str | None = None
        self._chat_prompt_session: Any | None = None
        self._slash_prompt_session: Any | None = None
        self._chat_prompt_style: Any | None = None
        self._slash_prompt_style: Any | None = None
        self._fixed_runtime_style: Any | None = None

        stdin_tty = bool(sys.stdin.isatty())
        stdout_tty = bool(sys.stdout.isatty())
        toolkit_ready = Application is not None and TextArea is not None and KeyBindings is not None and Style is not None
        allow_fixed_runtime = stdin_tty and stdout_tty and toolkit_ready
        if not stdin_tty or not stdout_tty:
            self._fixed_runtime_reason = f"TTY unavailable(stdin={stdin_tty}, stdout={stdout_tty})"
        elif not toolkit_ready:
            self._fixed_runtime_reason = "prompt_toolkit fullscreen API unavailable"

        if PromptSession is not None and Style is not None and InMemoryHistory is not None:
            try:
                self._chat_prompt_session = self._build_prompt_session()
                self._slash_prompt_session = self._build_prompt_session()
                self._chat_prompt_style = Style.from_dict(
                    {
                        "frame": "#6b7280",
                        "ctx": "bold #e5e7eb",
                        "prompt": "bold #a7f3d0",
                        "bottom-toolbar": "#9ca3af",
                        "completion-menu": "bg:#0f172a #e5e7eb",
                        "completion-menu.completion.current": "bg:#334155 #f8fafc",
                        "completion-menu.meta.completion": "bg:#0f172a #94a3b8",
                        "completion-menu.meta.completion.current": "bg:#334155 #cbd5e1",
                    }
                )
                self._slash_prompt_style = Style.from_dict(
                    {
                        "title": "bold #e2e8f0",
                        "prompt": "bold #cbd5e1",
                        "bottom-toolbar": "#94a3b8",
                        "completion-menu": "bg:#0f172a #e5e7eb",
                        "completion-menu.completion.current": "bg:#334155 #f8fafc",
                        "completion-menu.meta.completion": "bg:#0f172a #94a3b8",
                        "completion-menu.meta.completion.current": "bg:#334155 #cbd5e1",
                    }
                )
            except Exception:
                logger.warning("prompt_toolkit session initialization failed; fallback to basic input.", exc_info=True)
                self._chat_prompt_session = None
                self._slash_prompt_session = None
                self._chat_prompt_style = None
                self._slash_prompt_style = None

        if allow_fixed_runtime and Style is not None:
            try:
                self._fixed_runtime_style = Style.from_dict(
                    {
                        "frame.border": "#4b5563",
                        "frame.label": "bold #d1d5db",
                        "chatlog": "#e5e7eb",
                        "composer.meta": "#9ca3af",
                        "composer.accent": "#0ea5a4",
                        "input": "#f8fafc",
                        "statusline": "#9ca3af",
                        "completion-menu": "bg:#0f172a #e5e7eb",
                        "completion-menu.completion.current": "bg:#334155 #f8fafc",
                        "completion-menu.meta.completion": "bg:#0f172a #94a3b8",
                        "completion-menu.meta.completion.current": "bg:#334155 #cbd5e1",
                    }
                )
                self._fixed_runtime = _FixedChatUIRuntime(style=self._fixed_runtime_style)
            except Exception:
                logger.warning("fixed chat runtime initialization failed; fallback to prompt session.", exc_info=True)
                self._fixed_runtime = None
                self._fixed_runtime_style = None
                self._fixed_runtime_reason = "fixed runtime init failed"

    def _has_fixed_runtime(self) -> bool:
        return self._fixed_runtime is not None

    def input_mode(self) -> str:
        if self._fixed_runtime is not None:
            return "fixed-tui"
        if self._chat_prompt_session is not None:
            return "prompt-session"
        return "basic-input"

    def input_mode_reason(self) -> str | None:
        if self._fixed_runtime is not None:
            return None
        return self._fixed_runtime_reason

    async def aclose(self) -> None:
        if self._fixed_runtime is None:
            return
        await self._fixed_runtime.stop()

    def clear_view(self) -> None:
        if self._fixed_runtime is not None:
            self._fixed_runtime.clear_log()
            return
        self.console.clear()

    def _runtime_append_line(self, text: str) -> bool:
        if self._fixed_runtime is None:
            return False
        self._fixed_runtime.append_line(text)
        return True

    def _runtime_append_block(self, *, title: str, body: str) -> bool:
        if self._fixed_runtime is None:
            return False
        self._fixed_runtime.append_block(title=title, body=body)
        return True

    def banner(self, title: str, subtitle: str | None = None) -> None:
        if self._runtime_append_block(title="KAIT CLI", body=title if not subtitle else f"{title}\n\n{subtitle}"):
            return
        body = title if not subtitle else f"{title}\n\n{subtitle}"
        self.console.print(Panel.fit(body, border_style="bright_blue", title="KAIT CLI"))

    def info(self, text: str) -> None:
        if self._runtime_append_line(f"[INFO] {text}"):
            return
        self.console.print(f"[cyan]{text}[/cyan]")

    def success(self, text: str) -> None:
        if self._runtime_append_line(f"[OK] {text}"):
            return
        self.console.print(f"[green]{text}[/green]")

    def warning(self, text: str) -> None:
        if self._runtime_append_line(f"[WARN] {text}"):
            return
        self.console.print(f"[yellow]{text}[/yellow]")

    def error(self, text: str) -> None:
        if self._runtime_append_line(f"[ERROR] {text}"):
            return
        self.console.print(f"[bold red]{text}[/bold red]")

    def user_bubble(self, text: str) -> None:
        if self._runtime_append_block(title="YOU", body=text):
            return
        bubble = Panel.fit(
            Markdown(text),
            title="YOU",
            border_style="bright_cyan",
            padding=(0, 1),
        )
        self.console.print(Align.right(bubble))

    def command_palette(self, commands: Iterable[Any]) -> None:
        if self._fixed_runtime is not None:
            rows: list[str] = []
            for index, command in enumerate(commands, start=1):
                aliases = ", ".join(f"/{alias}" for alias in getattr(command, "aliases", ())) or "-"
                usage = str(getattr(command, "usage", ""))
                summary = str(getattr(command, "summary", ""))
                rows.append(f"{index}. {usage} - {summary} (aliases: {aliases})")
            self._fixed_runtime.append_markdown_list(rows, title="Slash Commands")
            return

        table = Table(show_header=True, header_style="bold cyan", box=None, expand=True)
        table.add_column("No", justify="right", width=4)
        table.add_column("Command", style="bold")
        table.add_column("Summary")
        table.add_column("Aliases", style="dim")

        for index, command in enumerate(commands, start=1):
            aliases = ", ".join(f"/{alias}" for alias in getattr(command, "aliases", ()))
            table.add_row(
                str(index),
                str(getattr(command, "usage", "")),
                str(getattr(command, "summary", "")),
                aliases or "-",
            )

        self.console.print(Panel(table, title="Slash Commands", border_style="bright_blue"))

    def _build_prompt_session(self) -> Any:
        assert PromptSession is not None  # guarded by caller
        assert InMemoryHistory is not None  # guarded by caller
        try:
            return PromptSession(
                history=InMemoryHistory(),
                erase_when_done=True,
            )
        except TypeError:
            # 구버전 prompt_toolkit 호환: erase_when_done 미지원
            return PromptSession(history=InMemoryHistory())

    async def prompt_chat_input(
        self,
        *,
        prompt_label: str,
        toolbar_context: str | None = None,
        slash_commands: Sequence[Any] | None = None,
    ) -> str:
        """채팅 입력 모달."""
        if self._fixed_runtime is not None:
            toolbar = toolbar_context or "/ 명령검색 · ↑↓ 이동 · Tab 자동완성 · Enter 전송"
            self._fixed_runtime.set_context(
                prompt_label=prompt_label.strip() or "you",
                toolbar_context=toolbar,
                slash_commands=slash_commands or (),
            )
            await self._fixed_runtime.start()
            return await self._fixed_runtime.read_input()

        if self._chat_prompt_session is None or HTML is None:
            return await asyncio.to_thread(input, f"{prompt_label}> ")

        toolbar = toolbar_context or "/ 명령검색 · ↑↓ 이동 · Tab 자동완성 · Enter 전송"
        escaped_label = html.escape(prompt_label.strip() or "you")
        message = HTML(
            f"<frame>╭─</frame> <ctx>{escaped_label}</ctx>\n"
            "<frame>╰─</frame> <prompt>message ></prompt> "
        )
        completer = (
            _SlashCommandCompleter(slash_commands or (), slash_only=True)
            if slash_commands and CompleteStyle is not None
            else None
        )
        text_change_handler = None
        buffer = self._chat_prompt_session.default_buffer if completer else None
        if buffer is not None:

            def _handle_text_changed(_buff: Any) -> None:
                raw = buffer.text or ""
                if raw.startswith("/"):
                    buffer.start_completion(select_first=False)

            text_change_handler = _handle_text_changed
            buffer.on_text_changed += text_change_handler

        prompt_kwargs: dict[str, Any] = {}
        if completer is not None and CompleteStyle is not None:
            prompt_kwargs.update(
                {
                    "completer": completer,
                    "complete_while_typing": True,
                    "complete_style": CompleteStyle.COLUMN,
                    "reserve_space_for_menu": 10,
                }
            )
        try:
            return str(
                await self._chat_prompt_session.prompt_async(
                    message,
                    style=self._chat_prompt_style,
                    bottom_toolbar=toolbar,
                    multiline=False,
                    mouse_support=False,
                    **prompt_kwargs,
                )
            )
        finally:
            if buffer is not None and text_change_handler is not None:
                with suppress(Exception):
                    buffer.on_text_changed -= text_change_handler

    async def prompt_secret_input(
        self,
        *,
        prompt_label: str,
        toolbar_context: str | None = None,
    ) -> str:
        """비밀값(토큰/패스워드) 입력 모달."""
        if self._fixed_runtime is not None:
            toolbar = toolbar_context or "민감 정보 입력(화면 마스킹) · Enter 전송"
            self._fixed_runtime.set_context(
                prompt_label=prompt_label.strip() or "secret",
                toolbar_context=toolbar,
                slash_commands=(),
                is_password=True,
            )
            await self._fixed_runtime.start()
            return await self._fixed_runtime.read_input()

        if self._chat_prompt_session is None or HTML is None:
            return await asyncio.to_thread(self._fallback_secret_input, prompt_label)

        toolbar = toolbar_context or "민감 정보 입력(화면 마스킹) · Enter 전송"
        escaped_label = html.escape(prompt_label.strip() or "secret")
        message = HTML(
            f"<frame>╭─</frame> <ctx>{escaped_label}</ctx>\n"
            "<frame>╰─</frame> <prompt>secret ></prompt> "
        )

        return str(
            await self._chat_prompt_session.prompt_async(
                message,
                style=self._chat_prompt_style,
                bottom_toolbar=toolbar,
                multiline=False,
                mouse_support=False,
                is_password=True,
            )
        )

    @staticmethod
    def _fallback_secret_input(label: str) -> str:
        try:
            return getpass.getpass(f"{label}> ").strip()
        except Exception:
            return input(f"{label}> ").strip()

    async def prompt_slash_palette(self, commands: Sequence[Any], *, initial_query: str = "/") -> str:
        """슬래시 검색 팔레트. 화살표(Up/Down)로 항목 이동 가능."""
        if self._fixed_runtime is not None:
            seed = initial_query.strip() if isinstance(initial_query, str) else "/"
            if not seed:
                seed = "/"
            if not seed.startswith("/"):
                seed = f"/{seed}"
            self._fixed_runtime.set_context(
                prompt_label="slash-search",
                toolbar_context="↑↓ 이동 · Enter 실행 · Tab 자동완성",
                slash_commands=commands,
                prefill=seed,
            )
            await self._fixed_runtime.start()
            return await self._fixed_runtime.read_input()

        if self._slash_prompt_session is None or HTML is None or CompleteStyle is None:
            self.command_palette(commands)
            seed = initial_query if initial_query else "/"
            return await asyncio.to_thread(input, f"slash[{seed}]> 검색/명령> ")

        completer = _SlashCommandCompleter(commands, slash_only=False)
        message = HTML("<title>Slash Search</title>\n<prompt>/</prompt> ")
        bottom_toolbar = "↑↓ 이동 · Enter 실행 · Tab 자동완성"
        seed = initial_query.strip() if isinstance(initial_query, str) else "/"
        if not seed:
            seed = "/"
        if not seed.startswith("/"):
            seed = f"/{seed}"

        def _pre_run() -> None:
            buffer = self._slash_prompt_session.default_buffer
            buffer.start_completion(select_first=False)

        return str(
            await self._slash_prompt_session.prompt_async(
                message,
                default=seed,
                completer=completer,
                complete_while_typing=True,
                complete_style=CompleteStyle.COLUMN,
                reserve_space_for_menu=12,
                style=self._slash_prompt_style,
                bottom_toolbar=bottom_toolbar,
                mouse_support=False,
                pre_run=_pre_run,
            )
        )

    def markdown_block(self, text: str, **kwargs: Any) -> None:
        title = kwargs.get("title")
        symbol = kwargs.get("symbol", self.SYM_AI)
        if self._runtime_append_block(
            title=f"{symbol} {title}" if title else str(symbol),
            body=text,
        ):
            return
        panel = Panel(
            Markdown(text),
            title=f"{symbol} {title}" if title else str(symbol),
            border_style="blue",
        )
        self.console.print(panel)

    def diff_block(self, text: str, **kwargs: Any) -> None:
        title = kwargs.get("title", "Diff")
        symbol = kwargs.get("symbol", self.SYM_AI)
        if self._runtime_append_block(title=f"{symbol} {title}", body=text):
            return
        syntax = Syntax(text, "diff", line_numbers=False, word_wrap=False)
        self.console.print(Panel(syntax, title=f"{symbol} {title}", border_style="magenta"))

    def data_block(self, value: object, **kwargs: Any) -> None:
        title = kwargs.get("title", "Data")
        symbol = kwargs.get("symbol", self.SYM_TOOL)
        try:
            rendered = json.dumps(value, ensure_ascii=False, indent=2, default=str)
        except TypeError:
            rendered = str(value)
        if self._runtime_append_block(title=f"{symbol} {title}", body=rendered):
            return
        self.console.print(Panel(rendered, title=f"{symbol} {title}", border_style="cyan"))

    def segment_card(self, **kwargs: Any) -> None:
        title = kwargs.get("title", "Segment")
        body = kwargs.get("body", "")
        symbol = kwargs.get("symbol", self.SYM_TOOL)
        if self._runtime_append_block(title=f"{symbol} {title}", body=str(body)):
            return
        self.console.print(Panel(str(body), title=f"{symbol} {title}", border_style="green"))

    def md_list(self, items: Iterable[object], **kwargs: Any) -> None:
        title = kwargs.get("title")
        if self._fixed_runtime is not None:
            self._fixed_runtime.append_markdown_list(items, title=title)
            return
        rows = [f"- {item}" for item in items]
        if title:
            rows.insert(0, f"### {title}")
        self.console.print(Markdown("\n".join(rows)))

    def stream_append(self, text: str, *, title: str | None = None, symbol: str | None = None) -> None:
        if not text:
            return
        header_symbol = symbol or self.SYM_AI
        header = f"{header_symbol} {title}" if title else str(header_symbol)
        if self._fixed_runtime is not None:
            self._fixed_runtime.stream_append(text, header=header)
            self._stream_open = True
            self._stream_header = header
            return
        if not self._stream_open:
            self.console.print(f"[blue]{header}[/blue] ", end="")
            self._stream_open = True
            self._stream_header = header
        elif header != self._stream_header:
            self.stream_end()
            self.console.print(f"[blue]{header}[/blue] ", end="")
            self._stream_open = True
            self._stream_header = header
        self.console.print(text, end="", markup=False, highlight=False, soft_wrap=True)

    def stream_end(self) -> None:
        if not self._stream_open:
            return
        if self._fixed_runtime is not None:
            self._fixed_runtime.stream_end()
            self._stream_open = False
            self._stream_header = ""
            return
        self.console.print("")
        self._stream_open = False
        self._stream_header = ""
