"""
Nuitka build helper (profile-driven).

- build_profile 결과를 Nuitka 옵션으로 변환
- 동적 모듈/데이터 누락 최소화
"""
from __future__ import annotations

import argparse
import glob
import json
import shlex
import shutil
import subprocess
import sys
import tempfile
from contextlib import nullcontext
from pathlib import Path

from kait_os_main.platforms.client.build_identity import BUILD_IDENTITY_FILENAME
from kait_os_main.platforms.client.build_preflight import run_preflight_or_raise
from kait_os_main.platforms.client.build_profile import (
    BuildProfileResult,
    build_profile,
    packaging_data,
    write_resolved_profile,
)


def _render_cmd(cmd: list[str]) -> str:
    return " ".join(shlex.quote(part) for part in cmd)


def _config_string_list(config: dict, key: str) -> list[str]:
    values = config.get(key, [])
    if not isinstance(values, list):
        return []
    return [item for item in values if isinstance(item, str) and item]


def _external_bytecode_packages(config: dict) -> list[str]:
    """Retain explicit installed dependencies as bytecode, never local app code."""
    import importlib.util
    import sysconfig

    names = config.get("nuitka_bytecode_packages", [])
    if not isinstance(names, list) or any(not isinstance(name, str) for name in names):
        raise ValueError("nuitka bytecode packages must be an explicit list of dependency names")
    sites = {Path(sysconfig.get_path(key)).resolve() for key in ("purelib", "platlib")}
    selected = []
    for name in sorted(set(names)):
        if not name.isidentifier() or name.startswith("kait_") or name in {"kait", "__main__"}:
            raise ValueError(f"Invalid external bytecode package: {name!r}")
        try:
            spec = importlib.util.find_spec(name)
        except (ImportError, ValueError, AttributeError) as exc:
            raise ValueError(f"Cannot resolve external bytecode package: {name}") from exc
        locations = list(spec.submodule_search_locations or []) if spec else []
        if spec and spec.origin and spec.origin not in {"built-in", "frozen"}:
            locations.append(spec.origin)
        if not locations or any(not any(Path(location).resolve().is_relative_to(site) for site in sites) for location in locations):
            raise ValueError(f"External bytecode package must resolve only inside this build environment's site-packages: {name}")
        selected.append(name)
    return selected


def _bytecode_distribution_metadata(packages: list[str], requested: list[str]) -> list[str]:
    """Preserve explicit runtime metadata hidden by admitted bytecode imports."""
    if not isinstance(requested, list) or any(not isinstance(name, str) for name in requested):
        raise ValueError("Distribution metadata must be an explicit list of names")
    if not requested:
        return []
    import importlib.metadata
    import re
    import sysconfig

    sites = {Path(sysconfig.get_path(key)).resolve() for key in ("purelib", "platlib")}
    mapping = importlib.metadata.packages_distributions()
    def normalize(name):
        return re.sub(r"[-_.]+", "-", name).lower()

    available = {normalize(name) for package in packages for name in mapping.get(package, [])}
    admitted = set()
    for name in sorted(set(requested)):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
            raise ValueError(f"Invalid distribution metadata name: {name!r}")
        if normalize(name) not in available:
            raise ValueError(f"Distribution metadata is not owned by an admitted bytecode package: {name}")
        distribution = importlib.metadata.distribution(name)
        location = Path(distribution.locate_file("")).resolve()
        canonical_name = distribution.metadata["Name"]
        if (not any(location.is_relative_to(site) for site in sites)
                or not isinstance(canonical_name, str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", canonical_name)):
            raise ValueError(f"Distribution metadata must resolve in the build environment: {name}")
        admitted.add(canonical_name)
    return sorted(admitted, key=str.lower)


def _preview_values(values: list[str], *, limit: int = 12) -> str:
    if not values:
        return "-"
    shown = values[:limit]
    suffix = "" if len(values) <= limit else f" ... (+{len(values) - limit})"
    return ", ".join(shown) + suffix


def _append_windows_data_dir_options(
    cmd: list[str],
    *,
    project_root: Path,
    package_root: Path,
    datas: list[tuple[str, str]],
    resolved_path: Path,
    embedded_build_identity_path: Path | None,
) -> None:
    """Keep exact profile selection without Windows argv overflow or a data copy.

    Nuitka's user package configuration accepts data patterns from a metadata
    file. Escape glob metacharacters so every pattern selects only its admitted
    file; never replace the profile with a recursive live package directory.
    """
    patterns: set[str] = set()
    external_datas: list[tuple[str, str]] = []
    package_root = package_root.resolve()
    for src, dest in datas:
        source = Path(src)
        if not source.is_absolute():
            source = project_root / source
        if source.is_symlink():
            raise ValueError(f"Symbolic-link data input is not supported: {source}")
        resolved = source.resolve()
        if source.absolute().is_relative_to(package_root) and not resolved.is_relative_to(package_root):
            raise ValueError(f"Package data input resolves outside its package: {source}")
        if resolved.is_relative_to(package_root):
            relative = resolved.relative_to(package_root)
            expected_dest = (Path("kait_os_main") / relative.parent).as_posix()
            if not source.is_file() or Path(dest).as_posix() != expected_dest:
                raise ValueError(f"Unsupported package data mapping: {source} -> {dest}")
            patterns.add(glob.escape(relative.as_posix()))
        else:
            external_datas.append((str(source), dest))

    if patterns:
        data_config = resolved_path.parent / "client-data.nuitka-package.config.yml"
        # JSON is also valid YAML; avoid a serializer dependency in the build helper.
        data_config.write_text(json.dumps([{
            "module-name": "kait_os_main",
            "data-files": [{"patterns": sorted(patterns), "dest_path": "kait_os_main"}],
        }], ensure_ascii=False, indent=2), encoding="utf-8")
        cmd.append(f"--user-package-configuration-file={data_config}")
    _append_explicit_data_file_options(cmd, external_datas)

    cmd.append(
        f"--include-data-file={resolved_path}=kait_os_main/platforms/client/{resolved_path.name}"
    )
    if embedded_build_identity_path is not None:
        cmd.append(
            f"--include-data-file={embedded_build_identity_path}=kait_os_main/platforms/client/{embedded_build_identity_path.name}"
        )


def _append_explicit_data_file_options(cmd: list[str], datas: list[tuple[str, str]]) -> None:
    for src, dest_dir in datas:
        src_path = Path(src)
        if src_path.is_dir():
            cmd.append(f"--include-data-dir={src_path}={dest_dir}")
        else:
            dest_path = Path(dest_dir) / src_path.name
            cmd.append(f"--include-data-file={src_path}={dest_path}")


def build_nuitka_command(
    *,
    config_path: Path | None,
    mode: str,
    output_dir: Path,
    output_name: str,
    onefile: bool,
    standalone: bool,
    execute: bool,
    skip_preflight: bool,
    build_identity_file: Path | None = None,
) -> int:
    project_root = Path(__file__).resolve().parents[3]
    default_config_path = project_root / "kait_os_main" / "platforms" / "client" / "client_profile.json"
    effective_config_path = config_path or (default_config_path if default_config_path.exists() else None)

    profile = build_profile(project_root=project_root, config_path=effective_config_path, mode_override=mode)

    if not skip_preflight:
        preflight_report_path = project_root / "build" / "client_preflight_report.json"
        run_preflight_or_raise(
            profile=profile,
            project_root=project_root,
            report_path=preflight_report_path,
        )

    # Dry-run paths remain inspectable. A real build owns its complete scratch
    # lifetime, including failure during validation or command construction.
    workspace = (tempfile.TemporaryDirectory(prefix="kcp_") if execute
                 else nullcontext(tempfile.mkdtemp(prefix="kait_nuitka_profile_")))
    with workspace as folder:
        return _run_nuitka_profile(profile, project_root, Path(folder), output_dir, output_name,
                                   onefile=onefile, standalone=standalone, execute=execute,
                                   build_identity_file=build_identity_file)


def _run_nuitka_profile(
    profile: BuildProfileResult, project_root: Path, tmp_dir: Path, output_dir: Path, output_name: str,
    *, onefile: bool, standalone: bool, execute: bool, build_identity_file: Path | None,
) -> int:
    package_root = project_root / "kait_os_main"
    resolved_path = tmp_dir / "client_profile.resolved.json"
    write_resolved_profile(profile, resolved_path)

    # A missing data_dirs entry cannot turn off client resource admission.
    require_studio = (profile.config.get("profile_name") == "client_local"
                      or "kait_studio/dist" in profile.config.get("data_dirs", []))
    datas = (packaging_data(profile.datas, tmp_dir, require_studio=require_studio)
             if execute else list(profile.datas))
    embedded_build_identity_path: Path | None = None
    if build_identity_file is not None:
        if not build_identity_file.is_file():
            raise FileNotFoundError(f"Build identity file not found: {build_identity_file}")
        embedded_build_identity_path = tmp_dir / BUILD_IDENTITY_FILENAME
        shutil.copyfile(build_identity_file, embedded_build_identity_path)

    config = profile.config
    bytecode_packages = _external_bytecode_packages(config)
    distribution_metadata = _bytecode_distribution_metadata(
        bytecode_packages, config.get("nuitka_distribution_metadata", [])
    )
    include_modules = sorted({*profile.module_imports, *_config_string_list(config, "extra_hiddenimports")})

    # PyInstaller's collect_submodules/collect_all package lists are intentionally
    # not consumed by Nuitka by default. For large optional provider packages
    # (openai/chromadb/browser_use/etc.), translating those lists to
    # --include-package makes Nuitka walk the entire dependency graph before it
    # even reaches the C compiler stage. Nuitka has its own narrower policy keys;
    # the explicit escape hatch below preserves the old exhaustive behavior for
    # rare release/debug builds that deliberately want it.
    include_packages = set(_config_string_list(config, "nuitka_include_packages"))
    include_package_data = set(_config_string_list(config, "nuitka_include_package_data"))
    nofollow_imports = {"kait_sdk", *_config_string_list(config, "nuitka_nofollow_imports")}

    if bool(config.get("nuitka_follow_profile_package_collections", False)):
        include_packages.update(_config_string_list(config, "extra_submodule_packages"))
        include_packages.update(_config_string_list(config, "collect_all_packages"))
        include_package_data.update(_config_string_list(config, "collect_all_packages"))

    include_packages = sorted(include_packages)
    include_package_data = sorted(include_package_data)
    nofollow_imports = sorted(nofollow_imports)

    cmd = [sys.executable, "-m", "nuitka"]
    if standalone:
        cmd.append("--standalone")
    if onefile:
        cmd.append("--onefile")
        if sys.platform.startswith("win"):
            # Windows demo builds must be non-interactive and reasonably quick.
            # Compression can dominate build time for the current large engine.
            cmd.append("--onefile-no-compression")
    cmd.append("--assume-yes-for-downloads")

    cmd.append(f"--output-filename={output_name}")
    cmd.append(f"--output-dir={output_dir}")
    for target in nofollow_imports:
        cmd.append(f"--nofollow-import-to={target}")
    for package in bytecode_packages:
        cmd.append(f"--noinclude-custom-mode={package}:bytecode")
    if distribution_metadata:
        # One explicit comma-separated argument avoids Windows argv inflation.
        cmd.append("--include-distribution-metadata=" + ",".join(distribution_metadata))

    # Include specific modules/packages (profile-driven)
    if include_modules:
        # Nuitka's include-module parser expands comma-separated namespaces.
        # Keep the exact set while avoiding repeated Windows argv prefixes.
        cmd.append("--include-module=" + ",".join(include_modules))
    for pkg in include_packages:
        cmd.append(f"--include-package={pkg}")
    for pkg in include_package_data:
        cmd.append(f"--include-package-data={pkg}")

    # Data files/dirs
    if sys.platform.startswith("win"):
        _append_windows_data_dir_options(
            cmd,
            project_root=project_root,
            package_root=package_root,
            datas=datas,
            resolved_path=resolved_path,
            embedded_build_identity_path=embedded_build_identity_path,
        )
    else:
        datas.append((str(resolved_path), "kait_os_main/platforms/client"))
        if embedded_build_identity_path is not None:
            datas.append((str(embedded_build_identity_path), "kait_os_main/platforms/client"))
        _append_explicit_data_file_options(cmd, datas)

    entry = package_root / "platforms" / "client" / "main.py"
    cmd.append(str(entry))

    if sys.platform.startswith("win"):
        command_length = len(subprocess.list2cmdline(cmd).encode("utf-16-le")) // 2 + 1
        if command_length > 30000:
            raise RuntimeError(f"Nuitka command line too long for Windows CreateProcess: {command_length} UTF-16 units")
    else:
        command_length = sum(len(part) + 1 for part in cmd)

    print("[Nuitka Build Command]")
    print(_render_cmd(cmd))
    print(f"[Nuitka Build Command Length] {command_length}")
    print("[Nuitka Package Policy]")
    print(f"- include_packages: {_preview_values(include_packages)}")
    print(f"- include_package_data: {_preview_values(include_package_data)}")
    print(f"- nofollow_imports: {_preview_values(nofollow_imports)}")
    print(f"- bytecode_packages: {_preview_values(bytecode_packages)}")
    print(f"- distribution_metadata: {_preview_values(distribution_metadata)}")
    print(
        "- follow_profile_package_collections: "
        f"{bool(config.get('nuitka_follow_profile_package_collections', False))}"
    )

    if not execute:
        return 0

    return subprocess.call(cmd, cwd=str(project_root))


def main() -> None:
    parser = argparse.ArgumentParser(description="KAIT Nuitka Build Helper")
    parser.add_argument("--config", default=None, help="Profile config path (json)")
    parser.add_argument("--mode", default="balanced", choices=["balanced", "full"])  # full: exhaustive
    parser.add_argument("--output-dir", default="dist_nuitka")
    parser.add_argument("--output-name", default="kait_engine")
    parser.add_argument("--build-identity-file", default=None, help="Resolved build identity JSON to embed into the packaged engine.")
    parser.add_argument("--no-onefile", dest="onefile", action="store_false", default=True)
    parser.add_argument("--no-standalone", dest="standalone", action="store_false", default=True)
    parser.add_argument(
        "--skip-preflight",
        action="store_true",
        help="Skip strict preflight checks (not recommended).",
    )
    parser.add_argument("--execute", action="store_true", help="Execute Nuitka build")
    args = parser.parse_args()

    config_path = Path(args.config).resolve() if args.config else None
    output_dir = Path(args.output_dir).resolve()

    code = build_nuitka_command(
        config_path=config_path,
        mode=args.mode,
        output_dir=output_dir,
        output_name=args.output_name,
        onefile=args.onefile,
        standalone=args.standalone,
        execute=args.execute,
        skip_preflight=args.skip_preflight,
        build_identity_file=Path(args.build_identity_file).resolve() if args.build_identity_file else None,
    )
    raise SystemExit(code)


if __name__ == "__main__":
    main()
