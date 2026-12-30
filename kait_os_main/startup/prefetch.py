from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from functools import lru_cache
from typing import Any, Callable

from kait_os_main.core.common.env_flags import is_truthy_env_var
from kait_os_main.startup.boot_profile import mark_boot_checkpoint

_PREFETCH_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="kait-startup-prefetch")


def _prefetch_runtime_plugin_discovery():
    mark_boot_checkpoint("prefetch.runtime_plugin_discovery.start", once=True)
    from kait_os_main.core.plugins.contracts import discover_plugin_roots
    from kait_os_main.core.plugins.runtime_loader import get_runtime_plugin_search_roots

    search_roots = tuple(get_runtime_plugin_search_roots())
    result = {
        "roots": search_roots,
        "discovered_roots": tuple(discover_plugin_roots(search_roots)),
    }
    mark_boot_checkpoint(
        "prefetch.runtime_plugin_discovery.done",
        {"root_count": len(result["roots"]), "discovered_count": len(result["discovered_roots"])},
        once=True,
    )
    return result


def _prefetch_domain_discovery():
    mark_boot_checkpoint("prefetch.domain_discovery.start", once=True)
    from kait_os_main.services.system.domain_loader import DomainLoader

    loader = DomainLoader()
    result = {
        "base_path": loader.base_path,
        "manifests": tuple(loader.discover_domains()),
    }
    mark_boot_checkpoint("prefetch.domain_discovery.done", {"manifest_count": len(result["manifests"])}, once=True)
    return result


def _submit_prefetch(producer: Callable[[], Any]) -> Future[Any]:
    return _PREFETCH_EXECUTOR.submit(producer)


@lru_cache(maxsize=1)
def _runtime_plugin_discovery_future() -> Future[Any]:
    return _submit_prefetch(_prefetch_runtime_plugin_discovery)


@lru_cache(maxsize=1)
def _domain_discovery_future() -> Future[Any]:
    return _submit_prefetch(_prefetch_domain_discovery)


def start_startup_prefetches() -> None:
    mark_boot_checkpoint("prefetch.startup_prefetches.start", once=True)
    # Import validation / packaging preflight must be able to import `kait_os_main.app`
    # without spawning concurrent background discovery work that can perturb module
    # initialization order and produce false-negative circular/deadlock failures.
    if is_truthy_env_var("KAIT_DISABLE_STARTUP_PREFETCH", default="false"):
        mark_boot_checkpoint("prefetch.startup_prefetches.disabled", once=True)
        return

    _runtime_plugin_discovery_future()
    _domain_discovery_future()
    mark_boot_checkpoint("prefetch.startup_prefetches.submitted", once=True)


def consume_runtime_plugin_discovery():
    result = _runtime_plugin_discovery_future().result()
    mark_boot_checkpoint("prefetch.runtime_plugin_discovery.consumed", once=True)
    return result


def consume_domain_discovery():
    result = _domain_discovery_future().result()
    mark_boot_checkpoint("prefetch.domain_discovery.consumed", once=True)
    return result
