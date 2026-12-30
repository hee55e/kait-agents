import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, select

from kait_os_main.core.common.state_emitter import StateEmitter, get_global_channel
from kait_os_main.core.corpus.base import CorpusNode, CorpusScope
from kait_os_main.core.corpus.infrastructure.standard import StandardCorpusHandler
from kait_os_main.core.corpus.manager import corpus_manager
from kait_os_main.crud.corpus import crud_corpus
from kait_os_main.db_models.cognitive_architecture import ProcessorUnit
from kait_os_main.db_models.database import AsyncSessionLocal

from ...base import BaseViewportSession, ViewportSessionStatus
from .dashboard_inventory import build_corpus_dashboard_inventory

logger = logging.getLogger(__name__)


class CorpusViewportSession(BaseViewportSession):
    """
    Corpus Knowledge Graph Viewport.
    Allows visualizing and navigating the KAIT Knowledge Graph.
    Acts as a bridge between the User's mental model and the AI's memory.
    """

    slot_type = "corpus"

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

        # View State
        self._current_query: str = ""
        self._view_mode: str = "graph"  # graph, list, document
        self._selected_node_id: str | None = None
        self._expanded_nodes: list[str] = []  # IDs of expanded nodes in graph

        # Data Cache (for display)
        self._visible_nodes: list[dict] = []
        self._visible_edges: list[dict] = []

        # Cached Full Node (Detail)
        self._current_node_detail: CorpusNode | None = None

        # Corpus Management
        self.processor_id: UUID | None = None
        self._corpora: list[dict] = []
        self._dashboard_inventory: dict[str, Any] = {"lenses": [], "linked_processors_by_lens_id": {}}

    async def start(self) -> None:
        """Initialize session"""
        try:
            # Initial Config
            self._current_query = self.config.get("initial_query", "")
            self._selected_node_id = self.config.get("initial_node_id")

            # Determine View Mode & Processor
            if self.config.get("processor_id"):
                self.processor_id = UUID(self.config["processor_id"])
                self._view_mode = "graph"
            else:
                self.processor_id = None
                self._view_mode = "dashboard"

            self._running = True
            self.status = ViewportSessionStatus.RUNNING

            logger.info(f"[CorpusViewport] Starting session {self.session_id}. Mode: {self._view_mode}")

            # Load Corpora list
            await self._load_corpora()

            # Load Initial Data if in Graph Mode
            if self.processor_id:
                if self._selected_node_id:
                    logger.debug(f"[CorpusViewport] Loading initial node: {self._selected_node_id}")
                    await self._action_select_node({"node_id": self._selected_node_id})
                else:
                    initial_q = self._current_query if self._current_query else ""
                    try:
                        logger.debug(f"[CorpusViewport] Performing initial search: '{initial_q}'")
                        await self._action_search({"query": initial_q, "scope": "user"})
                    except Exception as e:
                        logger.warning(f"[CorpusViewport] Initial search failed: {e}")

            logger.info(f"[CorpusViewport] Session started successfully: {self.session_id}")

        except Exception as e:
            logger.error(f"[CorpusViewport] Fatal error during start: {e}", exc_info=True)
            # Re-raise as ValueError if it's a configuration issue, or RuntimeError otherwise
            raise ValueError(f"Failed to start Corpus session: {str(e)}")

    async def stop(self) -> None:
        self._running = False
        self.status = ViewportSessionStatus.STOPPED
        logger.info(f"Corpus viewport session stopped: {self.session_id}")

    async def stream_updates(self) -> AsyncIterator[dict[str, Any]]:
        """Stream state updates to frontend"""
        import asyncio

        # Initial State
        yield self._build_state_event()

        while self._running:
            await asyncio.sleep(5)
            if self._running:
                yield {"type": "keepalive", "timestamp": datetime.now(UTC).isoformat()}

    async def _load_corpora(self):
        """Fetch user's corpora from DB"""
        if not self.user_id:
            logger.warning("[CorpusViewport] user_id is missing, cannot load corpora.")
            self._dashboard_inventory = {"lenses": [], "linked_processors_by_lens_id": {}}
            return

        try:
            logger.info(f"[CorpusViewport] Loading corpora for user: {self.user_id}")
            async with AsyncSessionLocal() as db:
                result = await db.execute(
                    select(ProcessorUnit)
                    .where(ProcessorUnit.user_id == self.user_id)
                    .where(func.lower(ProcessorUnit.processor_type) == "corpus")
                    .order_by(ProcessorUnit.updated_at.desc())
                )
                units = result.scalars().all()
                logger.info(f"[CorpusViewport] Found {len(units)} corpora.")

                self._corpora = [
                    {
                        "id": str(u.processor_id),
                        "name": u.name,
                        "description": u.description,
                        "updated_at": u.updated_at.isoformat() if u.updated_at else None,
                        "category": u.category,
                    }
                    for u in units
                ]
                self._dashboard_inventory = await build_corpus_dashboard_inventory(
                    db=db,
                    user_id=self.user_id,
                    corpora=self._corpora,
                    current_ai_id=self.bound_ai_id,
                    self_name=self.config.get("self_name") or self.config.get("user_display_name") or "You",
                    self_profile_image_url=self.config.get("self_profile_image_url"),
                )
        except Exception as e:
            logger.error(f"[CorpusViewport] Failed to load corpora: {e}")
            self._dashboard_inventory = {"lenses": [], "linked_processors_by_lens_id": {}}

    def _inject_welcome_node(self):
        logger.info("[CorpusViewport] No nodes found. Injecting Welcome Node.")
        self._visible_nodes = [
            {
                "id": "welcome-node",
                "name": "Empty Corpus",
                "node_type": "concept",
                "scope": "SYSTEM",
                "content": "This corpus is empty. Start by adding a source using the '+' button.",
                "metadata": {"type": "welcome"},
            }
        ]

        # Force update? No, handled by caller or state update cycle
        pass

    def _build_state_event(self) -> dict[str, Any]:
        return {
            "type": "corpus_state",
            "timestamp": datetime.now(UTC).isoformat(),
            "query": self._current_query,
            "view_mode": self._view_mode,
            "selected_node_id": self._selected_node_id,
            "processor_id": str(self.processor_id) if self.processor_id else None,
            "corpora": self._corpora,
            "dashboard_inventory": self._dashboard_inventory,
            "nodes": self._visible_nodes,
            "edges": self._visible_edges,
            "detail": self._node_to_dict(self._current_node_detail) if self._current_node_detail else None,
        }

    def _node_to_dict(self, node: CorpusNode) -> dict:
        if not node:
            return {}
        # Viewport snapshots are published through plain json.dumps() for Redis
        # discovery. JSON mode applies the CorpusNode UUID/datetime serializers
        # before the node enters persistent session state.
        return node.model_dump(mode="json")

    @staticmethod
    def _edge_to_dict(edge: Any) -> dict[str, Any]:
        return {
            "id": str(edge.edge_id),
            "source": str(edge.source_id),
            "target": str(edge.target_id),
            "type": edge.relation_type,
            "provenance": edge.provenance,
            "weight": edge.weight,
            "directed": edge.is_directed,
        }

    @staticmethod
    def _merge_graph_items(existing: list[dict], incoming: list[dict]) -> list[dict]:
        merged = {str(item.get("id")): item for item in existing if item.get("id") is not None}
        for item in incoming:
            item_id = item.get("id")
            if item_id is not None:
                merged[str(item_id)] = item
        return list(merged.values())

    def _imprint_to_node_dict(self, imprint: Any) -> dict[str, Any]:
        node = StandardCorpusHandler(CorpusScope.USER)._to_corpus_node(imprint)
        return self._node_to_dict(node)

    # ==================== Action Handlers ====================

    async def handle_action(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        try:
            if action == "search":
                return await self._action_search(params)
            elif action == "select_node":
                return await self._action_select_node(params)
            elif action == "expand_node":
                return await self._action_expand_node(params)
            elif action == "set_view_mode":
                return await self._action_set_view_mode(params)
            elif action == "list_corpora":
                await self._load_corpora()
                self.update_state(**self._build_state_event())
                return {
                    "success": True,
                    "corpora": self._corpora,
                    "dashboard_inventory": self._dashboard_inventory,
                }
            elif action == "create_corpus":
                return await self._action_create_corpus(params)
            elif action == "update_corpus":
                return await self._action_update_corpus(params)
            elif action == "rename_corpus":
                return await self._action_update_corpus(params, name_only=True)
            elif action == "delete_corpus":
                return await self._action_delete_corpus(params)
            elif action == "select_corpus":
                return await self._action_select_corpus(params)
            else:
                return {"success": False, "error": f"Unknown action: {action}"}
        except Exception as e:
            logger.error(f"Corpus viewport action '{action}' failed: {e}")
            return {"success": False, "error": str(e)}

    async def _action_search(self, params: dict[str, Any]) -> dict[str, Any]:
        query = params.get("query", "")
        scope_str = params.get("scope", "user").upper()  # USER, SYSTEM, REGISTRY

        try:
            scope = getattr(CorpusScope, scope_str, CorpusScope.USER)
        except (AttributeError, TypeError):
            # scope_str이 CorpusScope에 없는 경우 기본값 사용
            scope = CorpusScope.USER

        self._current_query = query

        # Perform search through the manager. USER scope requires the session's
        # concrete user boundary; no fallback/synthetic user id is permitted.
        user_id = getattr(self, "user_id", None)

        nodes = await corpus_manager.search_knowledge(
            scope=scope,
            query=query,
            user_id=user_id,
            processor_id=self.processor_id,  # Filter by current notebook (if any)
        )

        # Update Display Data. Search results are the visible seed set; hydrate only
        # edges induced by those scoped nodes without expanding to unrelated nodes.
        self._visible_nodes = [self._node_to_dict(n) for n in nodes]
        self._visible_edges = []
        if scope == CorpusScope.USER and self.user_id is not None and self.processor_id is not None and nodes:
            seed_ids = [node.id for node in nodes]
            async with AsyncSessionLocal() as db:
                graph = await crud_corpus.get_subgraph_scoped(
                    db,
                    user_id=self.user_id,
                    processor_id=self.processor_id,
                    seed_ids=seed_ids,
                    depth=0,
                )
            self._visible_edges = [self._edge_to_dict(edge) for edge in graph["edges"]]

        # Broadcast Update
        self.update_state(**self._build_state_event())

        return {"success": True, "count": len(nodes)}

    async def _action_select_node(self, params: dict[str, Any]) -> dict[str, Any]:
        node_id_str = params.get("node_id")
        if not node_id_str:
            return {"success": False, "error": "Node ID required"}

        try:
            node_id = UUID(node_id_str)
            if self.user_id is None or self.processor_id is None:
                return {"success": False, "error": "Active user and corpus processor are required"}
            node = await corpus_manager.get_node(
                CorpusScope.USER,
                node_id,
                user_id=self.user_id,
                processor_id=self.processor_id,
            )

            if node:
                self._selected_node_id = str(node_id)
                self._current_node_detail = node
                self.update_state(**self._build_state_event())
                return {"success": True, "node": self._node_to_dict(node)}
            else:
                return {"success": False, "error": "Node not found"}

        except ValueError:
            return {"success": False, "error": "Invalid UUID"}

    async def _action_set_view_mode(self, params: dict[str, Any]) -> dict[str, Any]:
        mode = params.get("mode")
        if mode in ["graph", "list", "document", "dashboard"]:
            self._view_mode = mode
            if mode == "dashboard":
                self.processor_id = None
                self._selected_node_id = None
                self._current_node_detail = None
                self._visible_nodes = []
                self._visible_edges = []
            state = self._build_state_event()
            self.update_state(**state)
            return {"success": True, "mode": mode, "state": state}
        return {"success": False, "error": "Invalid mode"}

    async def _action_expand_node(self, params: dict[str, Any]) -> dict[str, Any]:
        node_id_raw = params.get("node_id")
        if not node_id_raw:
            return {"success": False, "error": "Node ID required"}
        if self.user_id is None or self.processor_id is None:
            return {"success": False, "error": "Active user and corpus processor are required"}

        try:
            node_id = UUID(str(node_id_raw))
            depth = max(1, min(int(params.get("depth", 1)), 3))
        except (TypeError, ValueError):
            return {"success": False, "error": "Invalid node_id or depth"}

        async with AsyncSessionLocal() as db:
            graph = await crud_corpus.get_subgraph_scoped(
                db,
                user_id=self.user_id,
                processor_id=self.processor_id,
                seed_ids=[node_id],
                depth=depth,
            )

        if not graph["nodes"]:
            return {"success": False, "error": "Node not found"}

        incoming_nodes = [self._imprint_to_node_dict(imprint) for imprint in graph["nodes"]]
        incoming_edges = [self._edge_to_dict(edge) for edge in graph["edges"]]
        self._visible_nodes = self._merge_graph_items(self._visible_nodes, incoming_nodes)
        self._visible_edges = self._merge_graph_items(self._visible_edges, incoming_edges)
        node_id_str = str(node_id)
        if node_id_str not in self._expanded_nodes:
            self._expanded_nodes.append(node_id_str)

        state = self._build_state_event()
        self.update_state(**state)
        return {
            "success": True,
            "node_id": node_id_str,
            "depth": depth,
            "added_nodes": len(incoming_nodes),
            "added_edges": len(incoming_edges),
            "state": state,
        }

    async def _action_create_corpus(self, params: dict[str, Any]) -> dict[str, Any]:
        title = params.get("title", "Untitled Corpus")
        if not self.user_id:
            return {"success": False, "error": "User not authenticated"}

        try:
            async with AsyncSessionLocal() as db:
                new_unit = ProcessorUnit(
                    user_id=self.user_id, name=title, processor_type="corpus", category="user.corpus", config={}
                )
                db.add(new_unit)
                await db.commit()
                await db.refresh(new_unit)

                # Reload list
                await self._load_corpora()

                # Auto select
                self.processor_id = new_unit.processor_id
                self._view_mode = "graph"

                # Initial empty search
                await self._action_search({"query": "", "scope": "user"})

                state = self._build_state_event()
                self.update_state(**state)
                return {"success": True, "id": str(new_unit.processor_id), "state": state}

        except Exception as e:
            logger.error(f"[CorpusViewport] Create corpus failed: {e}")
            # Ensure we at least show the new corpus in the list if DB succeeded
            self.update_state(**self._build_state_event())
            return {"success": False, "error": str(e)}

    async def _action_select_corpus(self, params: dict[str, Any]) -> dict[str, Any]:
        pid = params.get("processor_id")
        if not pid:
            return {"success": False, "error": "ID required"}
        try:
            self.processor_id = UUID(pid)
            self._view_mode = "graph"

            # Try search, but don't block view switch if it fails
            try:
                await self._action_search({"query": "", "scope": "user"})
            except Exception as search_err:
                logger.warning(f"[CorpusViewport] Initial search failed during selection: {search_err}")
                self._visible_nodes = []
                self._visible_edges = []

            state = self._build_state_event()
            self.update_state(**state)
            return {"success": True, "state": state}
        except Exception as e:
            logger.error(f"[CorpusViewport] Select corpus failed: {e}")
            return {"success": False, "error": str(e)}

    async def _action_update_corpus(
        self,
        params: dict[str, Any],
        *,
        name_only: bool = False,
    ) -> dict[str, Any]:
        processor_id_raw = params.get("processor_id")
        name = str(params.get("name") or params.get("title") or "").strip()
        description = str(params.get("description") or "").strip()
        if not processor_id_raw:
            return {"success": False, "error": "ID required"}
        if not name:
            return {"success": False, "error": "Corpus name is required"}
        if not self.user_id:
            return {"success": False, "error": "User not authenticated"}

        try:
            processor_id = UUID(str(processor_id_raw))
        except Exception:
            return {"success": False, "error": "Invalid processor_id"}

        try:
            async with AsyncSessionLocal() as db:
                result = await db.execute(
                    select(ProcessorUnit)
                    .where(ProcessorUnit.processor_id == processor_id)
                    .where(ProcessorUnit.user_id == self.user_id)
                    .where(func.lower(ProcessorUnit.processor_type) == "corpus")
                )
                target = result.scalar_one_or_none()
                if target is None:
                    return {"success": False, "error": "Corpus not found"}

                target.name = name
                if not name_only:
                    target.description = description or None
                await db.commit()
                await db.refresh(target)
                resolved_description = target.description

            await self._load_corpora()
            state = self._build_state_event()
            self.update_state(**state)

            channel = get_global_channel()
            if channel:
                try:
                    emitter = StateEmitter(user_id=str(self.user_id), global_channel=channel)
                    await emitter.emit_processor_event(
                        action="updated",
                        processor_id=str(processor_id),
                        data={
                            "name": name,
                            "description": resolved_description,
                            "processor_type": "corpus",
                        },
                    )
                except Exception as emit_error:
                    logger.warning(f"[CorpusViewport] Failed to emit corpus metadata event: {emit_error}")

            return {
                "success": True,
                "id": str(processor_id),
                "name": name,
                "description": resolved_description,
                "state": state,
            }
        except Exception as e:
            logger.error(f"[CorpusViewport] Update corpus failed: {e}", exc_info=True)
            return {"success": False, "error": str(e)}

    async def _action_delete_corpus(self, params: dict[str, Any]) -> dict[str, Any]:
        processor_id_raw = params.get("processor_id")
        if not processor_id_raw:
            return {"success": False, "error": "ID required"}
        if not self.user_id:
            return {"success": False, "error": "User not authenticated"}

        try:
            processor_id = UUID(str(processor_id_raw))
        except Exception:
            return {"success": False, "error": "Invalid processor_id"}

        try:
            async with AsyncSessionLocal() as db:
                result = await db.execute(
                    select(ProcessorUnit)
                    .where(ProcessorUnit.processor_id == processor_id)
                    .where(ProcessorUnit.user_id == self.user_id)
                    .where(func.lower(ProcessorUnit.processor_type) == "corpus")
                )
                target = result.scalar_one_or_none()
                if target is None:
                    return {"success": False, "error": "Corpus not found"}

                await db.delete(target)
                await db.commit()

            if self.processor_id == processor_id:
                self.processor_id = None
                self._view_mode = "dashboard"
                self._selected_node_id = None
                self._current_node_detail = None
                self._visible_nodes = []
                self._visible_edges = []

            await self._load_corpora()
            state = self._build_state_event()
            self.update_state(**state)
            return {"success": True, "state": state}
        except Exception as e:
            logger.error(f"[CorpusViewport] Delete corpus failed: {e}", exc_info=True)
            return {"success": False, "error": str(e)}

    # =========================================================================
    # Binding AI Integration (Optional Interface Domain; Layer outside core stack)
    # The KEY to "View as Corpus" Context
    # =========================================================================

    def get_binding_context(self) -> dict[str, Any]:
        """
        Provides context to Binding AI.
        Crucial! This tells the AI what knowledge the user is looking at.
        """
        context = super().get_binding_context()

        # 1. State Info
        context["state"]["view_mode"] = self._view_mode
        context["state"]["query"] = self._current_query

        # 2. Selected Node (The Focus)
        if self._current_node_detail:
            node = self._current_node_detail
            context["state"]["selected_node"] = {
                "id": str(node.id),
                "name": node.name,
                "type": node.node_type,
                "summary": node.content[:200] + "..." if node.content else "",
                "metadata": node.metadata,
            }

            # If in document mode, we treat the content as the main text
            if self._view_mode == "document" and node.content:
                context["state"]["full_content"] = node.content

            # AI Hint: "User is focusing on this specific knowledge node."
            context["focus_element"] = {
                "element_id": str(node.id),
                "element_type": "corpus_node",
                "current_value": node.content[:1000] if node.content else "",  # Provide decent chunk
                "placeholder": f"Knowledge Node: {node.name}",
                "attributes": {"node_type": node.node_type, "scope": str(node.scope)},
            }

        return context
