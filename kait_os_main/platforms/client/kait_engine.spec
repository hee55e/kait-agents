# -*- mode: python ; coding: utf-8 -*-
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

# 프로젝트 루트 / 패키지 루트
# Note: PyInstaller spec 파일에서는 __file__ 대신 SPECPATH 사용
spec_dir = Path(SPECPATH)  # SPECPATH는 PyInstaller가 제공하는 내장 변수
project_root = spec_dir.resolve().parents[2]  # platforms/client -> kait_os_main -> project_root
package_root = project_root / "kait_os_main"

if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

from kait_os_main.platforms.client.build_preflight import run_preflight_or_raise
from kait_os_main.platforms.client.build_profile import build_profile, packaging_data, write_resolved_profile

config_path = spec_dir / "client_profile.json"
profile = build_profile(project_root=project_root, config_path=config_path)

# Strict preflight gate:
# - verify all profile modules are importable
# - verify registry loading covers manifest-defined entries
# Build must stop immediately on mismatch.
preflight_report_path = project_root / "build" / "client_preflight_report.json"
run_preflight_or_raise(
    profile=profile,
    project_root=project_root,
    report_path=preflight_report_path,
)

# Build profile (frozen runtime에서 사용)
private_stage = tempfile.TemporaryDirectory(prefix="kait_client_profile_")
tmp_dir = Path(private_stage.name)
resolved_path = tmp_dir / "client_profile.resolved.json"
write_resolved_profile(profile, resolved_path)

# Base lists
binaries = list(profile.binaries)
datas = packaging_data(profile.datas, tmp_dir, require_studio=True)
hiddenimports = list(profile.hiddenimports)

# Ensure resolved profile is bundled next to bundled_imports.py
# target: kait_os_main/platforms/client/client_profile.resolved.json
# NOTE: dest는 폴더 경로

datas.append((str(resolved_path), "kait_os_main/platforms/client"))

# Optional release identity payload for PyInstaller builds.
# Nuitka receives this through --build-identity-file; PyInstaller reads the same
# source from KAIT_BUILD_IDENTITY_FILE so --build-info remains versioned.
build_identity_file = os.getenv("KAIT_BUILD_IDENTITY_FILE")
if build_identity_file:
    build_identity_path = Path(build_identity_file).resolve()
    if not build_identity_path.is_file():
        raise FileNotFoundError(f"KAIT_BUILD_IDENTITY_FILE not found: {build_identity_path}")
    datas.append((str(build_identity_path), "kait_os_main/platforms/client"))

# collect_all: 데이터/바이너리/숨김 임포트 모두 확보
for pkg in profile.config.get("collect_all_packages", []):
    try:
        data, bin_files, hidden = collect_all(pkg)
        datas += data
        binaries += bin_files
        hiddenimports += hidden
    except Exception as exc:
        print(f"[kait_engine.spec] collect_all failed: {pkg} ({exc})")

# collect_submodules: 숨김 임포트 보강
for pkg in profile.config.get("extra_submodule_packages", []):
    try:
        hiddenimports += collect_submodules(pkg)
    except Exception as exc:
        print(f"[kait_engine.spec] collect_submodules failed: {pkg} ({exc})")

# 추가 hiddenimports
hiddenimports += profile.config.get("extra_hiddenimports", [])

# Dedupe
hiddenimports = sorted({h for h in hiddenimports if isinstance(h, str) and h})
datas = list({(src, dest) for src, dest in datas})


a = Analysis(
    [str(package_root / "platforms" / "client" / "main.py")],
    pathex=[str(project_root), str(package_root)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=profile.config.get("pyinstaller_excludes", []),
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="kait_engine",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

private_stage.cleanup()
