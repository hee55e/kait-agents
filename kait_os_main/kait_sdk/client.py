"""
KAIT SDK Client (Refactored)

Main API client using resource-based architecture.
"""

import asyncio
import inspect
import logging

import httpx

from kait_os_main.kait_sdk.auth import AuthManager
from kait_os_main.kait_sdk.exceptions import KAITAPIException
from kait_os_main.kait_sdk.models import Token, User, UserCreate
from kait_os_main.kait_sdk.presets import PresetMixin

# Import quick create and presets
from kait_os_main.kait_sdk.quick import QuickCreateMixin

# Import all resource modules
from kait_os_main.kait_sdk.resources import (
    AdminResource,
    AIInstanceResource,
    APIKeysResource,
    AuthResource,
    BindingResource,
    ConnectorResource,
    ContextVisibilityResource,
    ConversationResource,
    CorpusResource,
    ExecutionResource,
    FileBrowserResource,
    FilterResource,
    GraphGenerationResource,
    GraphResource,
    IntelligenceTaxonomyResource,
    MCPToolsResource,
    MemoryResource,
    OpenAICompatResource,
    PipelineResource,
    ProcessorResource,
    ProviderCredentialsResource,
    ProviderOAuthResource,
    ProviderSchemasResource,
    ToolResource,
    ToolSystemResource,
    UploadResource,
    UserAgentsResource,
    UserEnvResource,
    UserExecutorConfigResource,
    UserSkillsResource,
    UserStorageResource,
    UTCPToolsResource,
    ViewportResource,
    VoiceResource,
    WorldSessionResource,
)

logger = logging.getLogger(__name__)


class KAITClient(QuickCreateMixin, PresetMixin):
    """
    KAIT API Client (Refactored with Resource Pattern + One-Click Features).

    The main client now acts as an orchestrator, delegating operations
    to domain-specific resource modules, with enhanced one-click creation methods.

    Attributes:
        auth: Authentication operations (profile update, logout)
        processors: ProcessorUnit operations
        ai_instances: AIInstance operations
        conversation: Chat/streaming operations
        filters: Context filter operations
        tools: User tools (UTCP) operations
        connectors: OAuth/MCP connector operations
        corpus: Neural imprints operations
        voice: Voice/audio operations
        user_env: Environment variables operations
        world_sessions: World session operations
        file_browser: File browser operations
        upload: File upload operations
        pipeline: Pipeline control operations
        execution: Async execution operations
        viewport: Viewport session operations
        memory: Memory system search/stat operations
        binding: Binding AI fill/action operations
        graph_generation: Graph generation/validation operations
        admin: Admin operations (requires admin privileges)
        tool_system: Tool system management operations
        context_visibility: Context visibility and token metrics
        mcp_tools: MCP tools management
        user_storage: User file storage for tools
        api_keys: API key management for authentication
        provider_schemas: Provider configuration schemas for dynamic UI (includes native tools)
        provider_credentials: Masked provider credential and OAuth account projection
        provider_oauth: Provider OAuth flow operations
        utcp_tools: Universal Tool Call Protocol (UTCP) tools browsing
        user_executor_config: User-specific execution configuration
        user_agents: Processor-scoped subagent discovery and approval operations
        openai_compat: OpenAI-compatible API endpoints (/v1/*)
        graph: Graph metadata operations (edge types, node schemas)

    One-Click Methods (from QuickCreateMixin):
        quick_create_llm_processor(): Create LLM processor with automatic manifest handling
        quick_create_tool_processor(): Create tool processor
        quick_create_api_processor(): Create API processor
        quick_create_ai(): Create processor and AI in one call
        quick_create_ai_with_processor(): Create AI from existing processor

    Preset Methods (from PresetMixin):
        quick_ai_from_preset(): Create AI from a ranked GPT-5.6 preset (Sol, Terra, or Luna)
        list_presets(): List all available presets
        get_preset_info(): Get preset configuration

    Examples:
        >>> # One-click AI creation
        >>> async with KAITClient(
        ...     base_url="http://localhost:8000",
        ...     email="user@example.com",
        ...     password="password"
        ... ) as client:
        ...     # From preset (딸깍!)
        ...     ai = await client.quick_ai_from_preset("gpt-5.6-sol", "My Assistant")
        ...
        ...     # Quick LLM creation
        ...     ai = await client.quick_create_ai(
        ...         "My AI", "llm",
        ...         provider="anthropic",
        ...         model="claude-3-opus-20240229"
        ...     )
        ...
        ...     # Traditional resource-based API still available
        ...     processor = await client.processors.create(...)
        ...     ai = await client.ai_instances.create(...)
        ...
        ...     # Chat
        ...     async for event in client.conversation.stream(ai.ai_instance_id, "Hello"):
        ...         print(event.event, event.data)
    """

    def __init__(
        self,
        base_url: str = "http://localhost:8000",
        email: str | None = None,
        password: str | None = None,
        token: str | None = None,
        api_key: str | None = None,
        timeout: float | None = None,
        max_retries: int = 3,
    ):
        """
        Initialize KAIT client.

        Args:
            base_url: KAIT API base URL
            email: Auto-login email (optional)
            password: Auto-login password (optional)
            token: Existing JWT token (optional, core API)
            api_key: API key (optional, OpenAI-compatible /v1 endpoints)
            timeout: Request timeout in seconds (None = unlimited)
            max_retries: Maximum retry attempts
        """
        if token and api_key:
            raise ValueError("Provide either 'token' or 'api_key', not both.")

        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._max_retries = max_retries

        # HTTP client
        timeout_config = httpx.Timeout(timeout) if timeout else None
        self._http_client = httpx.AsyncClient(
            base_url=self._base_url,
            timeout=timeout_config,
        )

        # Auth manager
        self._auth = AuthManager()

        if token:
            self._auth.set_token(token)
        elif api_key:
            self._auth.set_api_key(api_key)

        # Auto-login credentials
        self._auto_login_email = email
        self._auto_login_password = password

        # Initialize resource modules
        self._init_resources()

    def _init_resources(self):
        """Initialize all resource modules."""
        # Auth resource
        self.auth = AuthResource(self._http_client, self._auth, self._base_url, self._max_retries)

        # Core resources
        self.processors = ProcessorResource(self._http_client, self._auth, self._base_url, self._max_retries)
        self.ai_instances = AIInstanceResource(self._http_client, self._auth, self._base_url, self._max_retries)
        self.conversation = ConversationResource(self._http_client, self._auth, self._base_url, self._max_retries)
        self.filters = FilterResource(self._http_client, self._auth, self._base_url, self._max_retries)
        self.tools = ToolResource(self._http_client, self._auth, self._base_url, self._max_retries)
        self.connectors = ConnectorResource(self._http_client, self._auth, self._base_url, self._max_retries)
        self.corpus = CorpusResource(self._http_client, self._auth, self._base_url, self._max_retries)
        self.voice = VoiceResource(self._http_client, self._auth, self._base_url, self._max_retries)
        self.user_env = UserEnvResource(self._http_client, self._auth, self._base_url, self._max_retries)

        # New resources
        self.world_sessions = WorldSessionResource(self._http_client, self._auth, self._base_url, self._max_retries)
        self.file_browser = FileBrowserResource(self._http_client, self._auth, self._base_url, self._max_retries)
        self.upload = UploadResource(self._http_client, self._auth, self._base_url, self._max_retries)
        self.pipeline = PipelineResource(self._http_client, self._auth, self._base_url, self._max_retries)
        self.execution = ExecutionResource(self._http_client, self._auth, self._base_url, self._max_retries)
        self.viewport = ViewportResource(self._http_client, self._auth, self._base_url, self._max_retries)
        self.memory = MemoryResource(self._http_client, self._auth, self._base_url, self._max_retries)
        self.binding = BindingResource(self._http_client, self._auth, self._base_url, self._max_retries)
        self.graph_generation = GraphGenerationResource(
            self._http_client, self._auth, self._base_url, self._max_retries
        )
        self.admin = AdminResource(self._http_client, self._auth, self._base_url, self._max_retries)
        self.tool_system = ToolSystemResource(self._http_client, self._auth, self._base_url, self._max_retries)
        self.context_visibility = ContextVisibilityResource(
            self._http_client, self._auth, self._base_url, self._max_retries
        )
        self.mcp_tools = MCPToolsResource(self._http_client, self._auth, self._base_url, self._max_retries)
        self.user_storage = UserStorageResource(self._http_client, self._auth, self._base_url, self._max_retries)
        self.intelligence_taxonomy = IntelligenceTaxonomyResource(
            self._http_client, self._auth, self._base_url, self._max_retries
        )
        self.api_keys = APIKeysResource(self._http_client, self._auth, self._base_url, self._max_retries)
        self.provider_schemas = ProviderSchemasResource(
            self._http_client, self._auth, self._base_url, self._max_retries
        )
        self.provider_credentials = ProviderCredentialsResource(
            self._http_client, self._auth, self._base_url, self._max_retries
        )
        self.provider_oauth = ProviderOAuthResource(self._http_client, self._auth, self._base_url, self._max_retries)
        self.utcp_tools = UTCPToolsResource(self._http_client, self._auth, self._base_url, self._max_retries)
        self.user_executor_config = UserExecutorConfigResource(
            self._http_client, self._auth, self._base_url, self._max_retries
        )
        self.user_agents = UserAgentsResource(self._http_client, self._auth, self._base_url, self._max_retries)
        self.user_skills = UserSkillsResource(self._http_client, self._auth, self._base_url, self._max_retries)
        self.openai_compat = OpenAICompatResource(self._http_client, self._auth, self._base_url, self._max_retries)
        self.graph = GraphResource(self._http_client, self._auth, self._base_url, self._max_retries)

    async def __aenter__(self):
        """Async context manager entry."""
        if self._auto_login_email and self._auto_login_password:
            await self.login(self._auto_login_email, self._auto_login_password)
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Async context manager exit."""
        await self.close()

    async def close(self):
        """Close HTTP client."""
        await self._http_client.aclose()

    # ===== Authentication (kept in main client) =====

    async def register(
        self,
        email: str,
        password: str,
        full_name: str | None = None,
        **kwargs,
    ) -> User:
        """
        Register new user.

        Args:
            email: Email address
            password: Password
            full_name: Full name (optional)
            **kwargs: Additional user data

        Returns:
            Created User

        Example:
            >>> user = await client.register(
            ...     email="user@example.com",
            ...     password="secret123",
            ...     full_name="John Doe"
            ... )
        """
        user_data = UserCreate(
            email=email,
            password=password,
            full_name=full_name,
            **kwargs,
        )

        response = await self._http_client.post(
            "/api/v1/auth/register",
            json=user_data.model_dump(),
        )

        if response.status_code >= 400:
            raise KAITAPIException.from_response(response)

        return User(**response.json())

    async def login(self, email: str, password: str) -> str:
        """
        Login and obtain JWT token.

        Args:
            email: Email address
            password: Password

        Returns:
            JWT access token

        Example:
            >>> token = await client.login("user@example.com", "password")
        """
        form_data = {
            "username": email,  # OAuth2 spec uses 'username'
            "password": password,
        }

        response = await self._http_client.post(
            "/api/v1/auth/login",
            data=form_data,
        )

        if response.status_code >= 400:
            raise KAITAPIException.from_response(response)

        token_data = Token(**response.json())
        self._auth.set_token(token_data.access_token)

        logger.info(f"Successfully logged in as {email}")
        return token_data.access_token

    async def get_current_user(self) -> User:
        """
        Get current authenticated user.

        Returns:
            User object

        Example:
            >>> user = await client.get_current_user()
            >>> print(user.email)
        """
        headers = await self._auth.get_headers()

        response = await self._http_client.get(
            "/api/v1/auth/me",
            headers=headers,
        )

        if response.status_code >= 400:
            raise KAITAPIException.from_response(response)

        return User(**response.json())

    # ===== Backward Compatibility Methods =====
    # These delegate to resource modules for backward compatibility

    async def create_processor(self, *args, **kwargs):
        """Deprecated: Use client.processors.create() instead."""
        return await self.processors.create(*args, **kwargs)

    async def list_processors(self, *args, **kwargs):
        """Deprecated: Use client.processors.list() instead."""
        return await self.processors.list(*args, **kwargs)

    async def get_processor(self, *args, **kwargs):
        """Deprecated: Use client.processors.get() instead."""
        return await self.processors.get(*args, **kwargs)

    async def update_processor(self, *args, **kwargs):
        """Deprecated: Use client.processors.update() instead."""
        return await self.processors.update(*args, **kwargs)

    async def delete_processor(self, *args, **kwargs):
        """Deprecated: Use client.processors.delete() instead."""
        return await self.processors.delete(*args, **kwargs)

    async def create_ai_instance(self, *args, **kwargs):
        """Deprecated: Use client.ai_instances.create() instead."""
        return await self.ai_instances.create(*args, **kwargs)

    async def list_ai_instances(self, *args, **kwargs):
        """Deprecated: Use client.ai_instances.list() instead."""
        return await self.ai_instances.list(*args, **kwargs)

    async def get_ai_instance(self, *args, **kwargs):
        """Deprecated: Use client.ai_instances.get() instead."""
        return await self.ai_instances.get(*args, **kwargs)

    async def update_ai_instance(self, *args, **kwargs):
        """Deprecated: Use client.ai_instances.update() instead."""
        return await self.ai_instances.update(*args, **kwargs)

    async def delete_ai_instance(self, *args, **kwargs):
        """Deprecated: Use client.ai_instances.delete() instead."""
        return await self.ai_instances.delete(*args, **kwargs)

    async def chat(self, *args, **kwargs):
        """Deprecated: Use client.conversation.chat() instead."""
        return await self.conversation.chat(*args, **kwargs)

    async def chat_stream(self, *args, **kwargs):
        """Deprecated: Use client.conversation.stream() instead."""
        async for event in self.conversation.stream(*args, **kwargs):
            yield event

    async def get_conversation_history(self, *args, **kwargs):
        """Deprecated: Use client.conversation.get_history() instead."""
        return await self.conversation.get_history(*args, **kwargs)

    async def save_interrupted_message(self, *args, **kwargs):
        """Deprecated: Use client.conversation.save_interrupted() instead."""
        return await self.conversation.save_interrupted(*args, **kwargs)

    async def list_context_filters(self, *args, **kwargs):
        """Deprecated: Use client.filters.list() instead."""
        return await self.filters.list(*args, **kwargs)

    async def create_context_filter(self, *args, **kwargs):
        """Deprecated: Use client.filters.create() instead."""
        return await self.filters.create(*args, **kwargs)

    async def list_env_vars(self, *args, **kwargs):
        """Deprecated: Use client.user_env.list() instead."""
        return await self.user_env.list(*args, **kwargs)

    async def create_env_var(self, *args, **kwargs):
        """Deprecated: Use client.user_env.create() instead."""
        return await self.user_env.create(*args, **kwargs)


# ===== Synchronous Client Wrapper =====


class SyncKAITClient:
    """
    Synchronous KAIT client wrapper.

    Wraps the async client for use in synchronous code.

    Example:
        >>> client = SyncKAITClient(base_url="http://localhost:8000")
        >>> client.login("user@example.com", "password")
        >>> user = client.get_current_user()
    """

    def __init__(self, *args, **kwargs):
        """Initialize sync client (same args as KAITClient)."""
        self._async_client = KAITClient(*args, **kwargs)
        self._loop: asyncio.AbstractEventLoop | None = None

    def _run_async(self, coro):
        """Run async coroutine synchronously."""
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        # Already inside an active loop (e.g., notebook/async app):
        # run on an isolated temporary loop to preserve sync API contract.
        if running_loop is not None:
            temp_loop = asyncio.new_event_loop()
            try:
                return temp_loop.run_until_complete(coro)
            finally:
                temp_loop.close()

        if self._loop is None or self._loop.is_closed():
            self._loop = asyncio.new_event_loop()

        return self._loop.run_until_complete(coro)

    def _iter_async_generator(self, async_gen):
        """Convert async generator to sync iterator."""
        try:
            while True:
                try:
                    yield self._run_async(async_gen.__anext__())
                except StopAsyncIteration:
                    break
        finally:
            try:
                self._run_async(async_gen.aclose())
            except Exception:
                pass

    def _wrap_callable(self, fn):
        """Wrap async callables to sync callables."""

        def wrapper(*args, **kwargs):
            result = fn(*args, **kwargs)
            if inspect.isawaitable(result):
                return self._run_async(result)
            if inspect.isasyncgen(result):
                return self._iter_async_generator(result)
            return result

        return wrapper

    def close(self):
        """Close HTTP client."""
        self._run_async(self._async_client.close())
        if self._loop and not self._loop.is_closed():
            self._loop.close()
            self._loop = None

    def __getattr__(self, name):
        """Delegate attributes/methods/resources from async client."""
        attr = getattr(self._async_client, name)

        # Async/sync methods on client
        if callable(attr):
            return self._wrap_callable(attr)

        # Resource objects (processors, ai_instances, conversation, ...)
        if hasattr(attr, "__class__") and attr.__class__.__name__.endswith("Resource"):
            return _SyncResourceProxy(attr, self._wrap_callable)

        return attr


class _SyncResourceProxy:
    """Generic sync wrapper for async resource objects."""

    def __init__(self, async_resource, wrap_callable):
        self._async_resource = async_resource
        self._wrap_callable = wrap_callable

    def __getattr__(self, name):
        attr = getattr(self._async_resource, name)
        if callable(attr):
            return self._wrap_callable(attr)
        return attr
