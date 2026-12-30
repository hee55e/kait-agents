"""
Application path helpers facade.

SSOT는 `kait_os_main.core.system.path_provider`입니다.
서비스 레이어는 이 모듈을 통해 동일 계약을 재사용합니다.
"""

from __future__ import annotations

from kait_os_main.core.system.path_provider import (
    get_app_data_root,
    get_bundle_root,
    get_package_root,
    get_runtime_data_root,
    get_temp_root,
    get_user_storage_root,
)

__all__ = [
    "get_package_root",
    "get_bundle_root",
    "get_app_data_root",
    "get_runtime_data_root",
    "get_user_storage_root",
    "get_temp_root",
]
