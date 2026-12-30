# kait_os_main/tools/handlers/cli_handler.py
"""
CLI (Command Line Interface) 프로토콜 핸들러

로컬 커맨드 라인 도구 실행을 위한 핸들러.
subprocess를 통한 안전한 명령어 실행.

참조:
- UTCP 스펙: docs/UTCP/Provider Types/CLI Provider (WIP).md
- 구현 가이드: docs/UTCP_HANDLER_IMPLEMENTATION_GUIDE.md

보안 주의:
- 명령어 인젝션 방지 (입력 검증)
- 경로 순회 공격 방지 (파일 경로 검증)
- 리소스 제한 (타임아웃, 메모리)
"""

import asyncio
import json
import logging
import os
import shlex
import shutil
from pathlib import Path
from string import Formatter
from typing import Any

from kait_os_main.config.loaders.env_integration import env_resolver
from kait_os_main.tools.handlers.terminal.shell_validation import detect_external_gui_surface_launch

from ..base import BaseHandler, HandlerContext

logger = logging.getLogger(__name__)

# Existing CLI manifests explicitly describe these fields as argument fragments.
# New providers can override this compatibility set with template_argv_fields.
_LEGACY_TEMPLATE_ARGV_FIELDS = frozenset({"extra_args", "audio_args", "codec_args", "options"})


class CLIHandler(BaseHandler):
    """
    CLI 프로토콜 처리 전용 핸들러

    특징:
    - 로컬 명령어 실행 (subprocess)
    - 파라미터 스타일 지원 (named, positional, json, json_stdin)
    - 출력 포맷 파싱 (json, text, csv, xml)
    - 보안 검증 (입력 검증, 경로 검증)

    보안:
    - 명령어 화이트리스트 권장
    - 입력 검증 필수
    - 타임아웃 설정
    """

    # HandlerRegistry 등록 정보
    PROVIDER_TYPES = {"cli"}
    CATEGORY = "simple"

    def __init__(self, timeout_seconds: int = 120):
        """
        Args:
            timeout_seconds: 명령어 실행 타임아웃 (기본 120초)
        """
        self.timeout_seconds = timeout_seconds

    async def execute(
        self,
        provider: dict[str, Any],
        args: dict[str, Any],
        manual: dict[str, Any] | None = None,
        context: HandlerContext | None = None,
    ) -> str | dict[str, Any]:
        """
        CLI 명령어 실행

        Args:
            provider: UTCP tool_provider 정의
            args: 도구 인자 (명령어 파라미터)
            manual: 전체 UTCP 매뉴얼 (선택적)

        Returns:
            명령어 실행 결과
        """
        command_name = provider.get("command_name")
        if not command_name:
            return "[CLI] Missing command_name in provider"

        # 파라미터 스타일 (named, positional, json, json_stdin)
        param_style = provider.get("param_style", "named")

        # 출력 포맷 (json, text, csv, xml)
        output_format = provider.get("output_format", "text")

        # 작업 디렉토리
        working_dir = provider.get("working_dir")

        # 환경변수
        env_vars = await self._prepare_env_vars(provider.get("env_vars", {}))

        # 보안 검증
        if not self._validate_command(command_name):
            return f"[CLI] Security: Command '{command_name}' not allowed"

        resolved_command = self._resolve_command_path(command_name, env_vars)
        if not resolved_command:
            return (
                f"[CLI] Command '{command_name}' not found. "
                "Checked effective PATH plus local cargo bin candidates."
            )

        # 템플릿/플래그 매핑 (template, flags 스타일용)
        command_template = provider.get("command_template")
        flag_mapping = provider.get("flag_mapping")

        # A template's defaults belong to this handler, not global schema mutation.
        try:
            command_args = dict(args)
            if param_style == "template" and manual:
                schema = manual.get("inputs", {})
                required = set(schema.get("required", []))
                for key, definition in schema.get("properties", {}).items():
                    if key not in required and "default" in definition:
                        command_args.setdefault(key, definition["default"])
            cmd_args = self._build_command(
                resolved_command, command_args, param_style,
                command_template=command_template, flag_mapping=flag_mapping,
                template_argv_fields=provider.get("template_argv_fields"),
            )
        except (AttributeError, KeyError, IndexError, TypeError, ValueError) as exc:
            return {
                "success": False,
                "error": {"code": "cli_invalid_arguments", "message": f"Invalid command arguments: {exc}"},
            }

        # stdin 데이터 (json_stdin 스타일용)
        stdin_data = None
        if param_style == "json_stdin":
            stdin_data = json.dumps(args)

        logger.info(f"[CLI] Executing: {' '.join(cmd_args)}")
        if working_dir:
            logger.info(f"[CLI] Working directory: {working_dir}")

        try:
            # 명령어 실행
            stdout, stderr, returncode = await self._run_command(
                cmd_args=cmd_args, working_dir=working_dir, env_vars=env_vars, stdin_data=stdin_data
            )

            # 에러 처리
            if returncode != 0:
                logger.error(f"[CLI] Command failed with exit code {returncode}")
                logger.error(f"[CLI] stderr: {stderr}")
                return f"[CLI] Command failed (exit code {returncode}):\n{stderr}"

            # 출력 파싱
            result = self._parse_output(stdout, output_format)

            # Optional stderr is absent, not null, when the process is quiet.
            response = {"stdout": result, "exit_code": returncode}
            if stderr:
                response["stderr"] = stderr
            return json.dumps(response, ensure_ascii=False, indent=2)

        except TimeoutError:
            logger.error(f"[CLI] Command timeout after {self.timeout_seconds}s")
            return f"[CLI] Command timeout after {self.timeout_seconds} seconds"
        except Exception as e:
            logger.error(f"[CLI] Execution failed: {e}", exc_info=True)
            return f"[CLI] Execution error: {str(e)}"

    def _resolve_command_path(self, command_name: str, env_vars: dict[str, str]) -> str | None:
        """Resolve executable from effective PATH and cargo-bin fallbacks."""
        effective_path = self._build_effective_path(env_vars)
        resolved = shutil.which(command_name, path=effective_path)
        if resolved:
            env_vars["PATH"] = effective_path
            return resolved

        for cargo_bin in self._candidate_cargo_bin_dirs():
            candidate = cargo_bin / command_name
            if os.name == "nt" and candidate.suffix.lower() != ".exe":
                candidate = candidate.with_suffix(".exe")
            if candidate.exists() and candidate.is_file():
                env_vars["PATH"] = effective_path
                logger.info(f"[CLI] Resolved '{command_name}' via cargo bin fallback: {candidate}")
                return str(candidate)

        logger.warning(f"[CLI] Command not found after PATH/cargo-bin resolution: {command_name}")
        return None

    def _build_effective_path(self, env_vars: dict[str, str]) -> str:
        path_entries: list[str] = []
        seen: set[str] = set()

        def add_path_entry(value: str | None) -> None:
            if not value:
                return
            normalized = value.strip()
            if not normalized:
                return
            key = normalized.lower() if os.name == "nt" else normalized
            if key in seen:
                return
            seen.add(key)
            path_entries.append(normalized)

        for source in [env_vars.get("PATH"), os.environ.get("PATH")]:
            if not source:
                continue
            for entry in source.split(os.pathsep):
                add_path_entry(entry)

        for cargo_bin in self._candidate_cargo_bin_dirs():
            add_path_entry(str(cargo_bin))

        return os.pathsep.join(path_entries)

    def _candidate_cargo_bin_dirs(self) -> list[Path]:
        candidates: list[Path] = []
        home = Path.home()
        candidates.append(home / ".cargo" / "bin")
        if os.environ.get("CARGO_HOME"):
            candidates.append(Path(os.environ["CARGO_HOME"]) / "bin")
        return candidates

    async def _run_command(
        self, cmd_args: list[str], working_dir: str | None, env_vars: dict[str, str], stdin_data: str | None
    ) -> tuple:
        """
        subprocess를 통한 명령어 실행

        Args:
            cmd_args: 명령어 및 인자 리스트
            working_dir: 작업 디렉토리
            env_vars: 환경변수
            stdin_data: stdin으로 전달할 데이터

        Returns:
            (stdout, stderr, returncode) 튜플
        """
        # 환경변수 준비 (기존 환경변수 + 추가 환경변수)
        env = os.environ.copy()
        env.update(env_vars)

        # subprocess 실행
        proc = await asyncio.create_subprocess_exec(
            *cmd_args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            stdin=asyncio.subprocess.PIPE if stdin_data else None,
            cwd=working_dir,
            env=env,
        )

        # Cancellation of communicate() alone does not terminate its process.
        try:
            if stdin_data:
                stdout, stderr = await asyncio.wait_for(
                    proc.communicate(input=stdin_data.encode()), timeout=self.timeout_seconds
                )
            else:
                stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=self.timeout_seconds)
        except (TimeoutError, asyncio.CancelledError):
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass  # The owned process exited between observation and kill.
            try:
                await asyncio.wait_for(proc.wait(), timeout=5)
            except TimeoutError:
                logger.warning("[CLI] Owned process reap exceeded cleanup deadline")
            raise

        stdout_text = stdout.decode("utf-8", errors="replace") if stdout else ""
        stderr_text = stderr.decode("utf-8", errors="replace") if stderr else ""

        return stdout_text, stderr_text, proc.returncode

    def _build_command(
        self,
        command_name: str,
        args: dict[str, Any],
        param_style: str,
        command_template: str | None = None,
        flag_mapping: dict[str, str] | None = None,
        template_argv_fields: list[str] | None = None,
    ) -> list[str]:
        """
        파라미터 스타일에 따라 명령어 구성

        Args:
            command_name: 명령어 이름
            args: 도구 인자
            param_style: named, positional, json, json_stdin, template, flags
            command_template: template 스타일용 명령어 템플릿
            flag_mapping: flags 스타일용 인자→플래그 매핑
            template_argv_fields: standalone fields allowed to expand into argv;
                omitted preserves the four existing legacy fragment fields.

        Returns:
            명령어 인자 리스트
        """
        cmd = [command_name]

        if param_style == "named":
            # -k value (단일 문자) 또는 --key value (긴 키) 스타일
            for key, value in args.items():
                if value is None or value == "":
                    continue
                if len(key) == 1:
                    cmd.append(f"-{key}")  # 단일 문자: -c
                else:
                    cmd.append(f"--{key}")  # 긴 키: --verbose
                cmd.append(str(value))

        elif param_style == "positional":
            # 위치 인자 스타일 (args 순서대로)
            for value in args.values():
                if value is not None and value != "":
                    cmd.append(str(value))

        elif param_style == "json":
            # JSON 문자열을 단일 인자로 전달
            cmd.append(json.dumps(args))

        elif param_style == "json_stdin":
            # stdin으로 전달 (명령어 인자 없음)
            pass

        elif param_style == "template":
            cmd.extend(self._build_template_args(command_template, args, template_argv_fields))

        elif param_style == "flags":
            # 플래그 매핑 기반 (FFmpeg 스타일: -i, -c:v, -b:v 등)
            # flag_mapping: {"input": "-i", "video_codec": "-c:v", "output": ""}
            if flag_mapping:
                for key, value in args.items():
                    if value is None or value == "":
                        continue
                    flag = flag_mapping.get(key, "")
                    if flag:
                        cmd.append(flag)
                    cmd.append(str(value))
            else:
                # 기본 동작: key를 그대로 플래그로 사용
                for key, value in args.items():
                    if value is None or value == "":
                        continue
                    if key.startswith("-"):
                        cmd.append(key)
                    else:
                        cmd.append(f"-{key}")
                    cmd.append(str(value))

        else:
            logger.warning(f"[CLI] Unknown param_style: {param_style}, using named")
            for key, value in args.items():
                if value is None or value == "":
                    continue
                cmd.append(f"--{key}")
                cmd.append(str(value))

        if any("\x00" in value for value in cmd):
            raise ValueError("command arguments must not contain NUL")
        return cmd

    @staticmethod
    def _build_template_args(
        template: str | None, args: dict[str, Any], argv_fields: list[str] | None,
    ) -> list[str]:
        if not isinstance(template, str) or not template.strip():
            raise ValueError("template style requires command_template")
        if argv_fields is not None and (
            not isinstance(argv_fields, list)
            or any(not isinstance(field, str) or not field for field in argv_fields)
        ):
            raise ValueError("template_argv_fields must be a list of field names")
        variadic = _LEGACY_TEMPLATE_ARGV_FIELDS if argv_fields is None else frozenset(argv_fields)
        formatter = Formatter()
        result: list[str] = []
        # Only provider-authored syntax controls boundaries. Never split a
        # formatted scalar: its spaces, quotes and Windows slashes are data.
        for token in shlex.split(template):
            fields = [field for _, field, _, _ in formatter.parse(token) if field is not None]
            fragment_fields = variadic.intersection(fields)
            standalone_fragment = len(fields) == 1 and token == "{" + fields[0] + "}"
            if fragment_fields and not standalone_fragment and argv_fields is not None:
                raise ValueError("argv fragment fields must occupy a whole template argument")
            if fragment_fields and standalone_fragment:
                field = fields[0]
                value = args[field]
                if value is None or value == "":
                    continue
                if isinstance(value, list) and all(isinstance(item, str) for item in value):
                    result.extend(value)
                elif isinstance(value, str):
                    # Fragments intentionally contain argv syntax, unlike paths
                    # and other scalars. Lists preserve exact argv without parsing.
                    result.extend(shlex.split(value))
                else:
                    raise ValueError(f"argv fragment {field!r} must be a string or string list")
            else:
                for field in fields:
                    value, _ = formatter.get_field(field, (), args)
                    if value is None:
                        raise ValueError(f"template field {field!r} must not be null")
                result.append(token.format(**args))
        return result

    def _parse_output(self, stdout: str, output_format: str) -> Any:
        """
        명령어 출력 파싱

        Args:
            stdout: 명령어 표준 출력
            output_format: json, text, csv, xml

        Returns:
            파싱된 결과
        """
        if output_format == "json":
            try:
                return json.loads(stdout)
            except json.JSONDecodeError as e:
                logger.warning(f"[CLI] Failed to parse JSON output: {e}")
                return stdout

        elif output_format == "csv":
            # 간단한 CSV 파싱 (첫 줄은 헤더)
            lines = stdout.strip().split("\n")
            if len(lines) < 2:
                return stdout

            header = lines[0].split(",")
            rows = []
            for line in lines[1:]:
                values = line.split(",")
                if len(values) == len(header):
                    rows.append(dict(zip(header, values)))

            return rows

        elif output_format == "xml":
            # XML 파싱 (간단한 구현, 완전한 XML 파서는 lxml 사용)
            try:
                import xml.etree.ElementTree as ET

                root = ET.fromstring(stdout)
                return self._xml_to_dict(root)
            except Exception as e:
                logger.warning(f"[CLI] Failed to parse XML output: {e}")
                return stdout

        else:  # text
            return stdout

    def _xml_to_dict(self, element) -> dict[str, Any]:
        """
        XML 요소를 딕셔너리로 변환 (간단한 구현)

        Args:
            element: xml.etree.ElementTree.Element

        Returns:
            딕셔너리
        """
        result = {}

        # 속성
        if element.attrib:
            result.update(element.attrib)

        # 자식 요소
        for child in element:
            child_data = self._xml_to_dict(child)
            if child.tag in result:
                # 중복 태그는 리스트로
                if not isinstance(result[child.tag], list):
                    result[child.tag] = [result[child.tag]]
                result[child.tag].append(child_data)
            else:
                result[child.tag] = child_data

        # 텍스트
        if element.text and element.text.strip():
            if result:
                result["_text"] = element.text.strip()
            else:
                return element.text.strip()

        return result if result else None

    def _validate_command(self, command_name: str) -> bool:
        """
        명령어 보안 검증

        현재: 기본적인 검증 (경로 순회, 특수문자)
        권장: 화이트리스트 기반 검증

        Args:
            command_name: 명령어 이름

        Returns:
            검증 통과 여부
        """
        # 경로 순회 방지
        gui_surface_finding = detect_external_gui_surface_launch(str(command_name or ""))
        if gui_surface_finding is not None:
            logger.warning("[CLI] Security: Browser/GUI command is not allowed through CLI: %s", command_name)
            return False

        if ".." in command_name or "/" in command_name or "\\" in command_name:
            logger.warning(f"[CLI] Security: Path traversal detected in command: {command_name}")
            return False

        # 위험한 문자 검증
        dangerous_chars = [";", "|", "&", "$", "`", "(", ")", "<", ">"]
        if any(char in command_name for char in dangerous_chars):
            logger.warning(f"[CLI] Security: Dangerous characters in command: {command_name}")
            return False

        # 화이트리스트 검증 (선택적, 설정 파일에서 로드)
        # whitelist = ["ffmpeg", "convert", "git", "python"]
        # if command_name not in whitelist:
        #     return False

        return True

    async def _prepare_env_vars(self, raw_env_vars: dict[str, str]) -> dict[str, str]:
        """
        환경변수 준비 (env_resolver 사용)

        Args:
            raw_env_vars: provider.env_vars

        Returns:
            준비된 환경변수
        """
        env_vars = {}

        for key, value in raw_env_vars.items():
            if isinstance(value, str) and value.startswith("$"):
                # 환경변수 참조
                var_name = value[1:]
                resolved_value = await env_resolver.get(key=var_name)
                if resolved_value:
                    env_vars[key] = str(resolved_value)
                else:
                    logger.warning(f"[CLI] Environment variable not found: {var_name}")
            else:
                env_vars[key] = str(value)

        return env_vars
