from dataclasses import dataclass, field


@dataclass
class TraversalState:
    """
    Encapsulates the runtime state of a graph traversal loop.
    Replaces loose variables in GraphExecutor.execute_graph().
    """

    # Node tracking
    visit_count: dict[str, int] = field(default_factory=dict)
    executed_nodes: set[str] = field(default_factory=set)

    # Await/Parallel tracking
    await_ready_queue: list[str] = field(default_factory=list)
    suspended_await_nodes: set[str] = field(default_factory=set)

    # Current execution pointer
    current_node_id: str | None = None
    last_executed_node_id: str | None = None

    # Parallel detection flag (transient)
    parallel_detected: bool = False

    def mark_visited(self, node_id: str) -> int:
        """Increment visit count and return new count."""
        count = self.visit_count.get(node_id, 0) + 1
        self.visit_count[node_id] = count
        return count

    def get_visit_count(self, node_id: str) -> int:
        return self.visit_count.get(node_id, 0)

    def clear_visit_count(self, node_id: str):
        self.visit_count.pop(node_id, None)

    def mark_executed(self, node_id: str):
        self.executed_nodes.add(node_id)

    def is_executed(self, node_id: str) -> bool:
        return node_id in self.executed_nodes

    def remove_executed(self, node_id: str):
        if node_id in self.executed_nodes:
            self.executed_nodes.remove(node_id)

    def add_ready_nodes(self, node_ids: list[str]):
        """Add newly ready nodes to the queue and clear from suspended."""
        self.await_ready_queue.extend(node_ids)
        self.suspended_await_nodes.difference_update(node_ids)

    def suspend_node(self, node_id: str):
        """Mark node as suspended and remove from executed set if present."""
        self.suspended_await_nodes.add(node_id)
        self.remove_executed(node_id)
