"""Watch source implementations.

Each module here owns one ``kind`` of external observation. The park core owns
the contract (:class:`~kait_os_main.core.execution.park_wait.ParkWatchSource`);
these modules own the specific capability. Registration happens at import, and
``park_wait`` imports every module in ``_BUILTIN_WATCH_SOURCE_MODULES`` on first
use so registration never depends on import order.
"""
