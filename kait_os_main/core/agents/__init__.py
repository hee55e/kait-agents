"""KAIT agent type registry.

Agent types are anonymous worker definitions used as fork targets for Skills
declaring ``context: fork`` and for the ``subagent`` tool. They are deliberately
NOT AIInstances: an agent type carries no identity, no presence, and no ticket
obligation. A run is a durable worker turn on a child session of the calling
AI; the worker handle can be resumed, inspected, and cancelled by that caller.
See ``core/agents/contracts.py`` for the boundary rules and
``core/agents/worker_contract.py`` for the server-owned run contract.
"""
