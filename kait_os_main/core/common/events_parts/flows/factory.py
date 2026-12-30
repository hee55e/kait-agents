from __future__ import annotations

from kait_os_main.core.common.events_parts.flows.factory_graph import EventFactoryGraphMixin
from kait_os_main.core.common.events_parts.flows.factory_lifecycle import EventFactoryLifecycleMixin
from kait_os_main.core.common.events_parts.flows.factory_tooling import EventFactoryToolingMixin


class ExecutionEventFactory(
    EventFactoryLifecycleMixin,
    EventFactoryToolingMixin,
    EventFactoryGraphMixin,
):
    """Composed execution event factory."""


event = ExecutionEventFactory()


__all__ = ["ExecutionEventFactory", "event"]
