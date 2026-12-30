"""
KAIT SDK Resources

Domain-separated API resource modules for clean architecture.
"""

from kait_os_main.kait_sdk.resources.admin import AdminResource
from kait_os_main.kait_sdk.resources.ai_instances import AIInstanceResource
from kait_os_main.kait_sdk.resources.api_keys import APIKeysResource
from kait_os_main.kait_sdk.resources.auth import AuthResource
from kait_os_main.kait_sdk.resources.base import BaseResource
from kait_os_main.kait_sdk.resources.binding import BindingResource
from kait_os_main.kait_sdk.resources.connectors import ConnectorResource
from kait_os_main.kait_sdk.resources.context_visibility import ContextVisibilityResource
from kait_os_main.kait_sdk.resources.conversation import ConversationResource
from kait_os_main.kait_sdk.resources.corpus import CorpusResource
from kait_os_main.kait_sdk.resources.execution import ExecutionResource
from kait_os_main.kait_sdk.resources.file_browser import FileBrowserResource
from kait_os_main.kait_sdk.resources.filters import FilterResource
from kait_os_main.kait_sdk.resources.graph import GraphResource
from kait_os_main.kait_sdk.resources.graph_generation import GraphGenerationResource
from kait_os_main.kait_sdk.resources.intelligence_taxonomy import IntelligenceTaxonomyResource
from kait_os_main.kait_sdk.resources.mcp_tools import MCPToolsResource
from kait_os_main.kait_sdk.resources.memory import MemoryResource
from kait_os_main.kait_sdk.resources.openai_compat import OpenAICompatResource
from kait_os_main.kait_sdk.resources.pipeline import PipelineResource
from kait_os_main.kait_sdk.resources.processors import ProcessorResource
from kait_os_main.kait_sdk.resources.provider_credentials import ProviderCredentialsResource
from kait_os_main.kait_sdk.resources.provider_oauth import ProviderOAuthResource
from kait_os_main.kait_sdk.resources.provider_schemas import ProviderSchemasResource
from kait_os_main.kait_sdk.resources.tool_system import ToolSystemResource
from kait_os_main.kait_sdk.resources.tools import ToolResource
from kait_os_main.kait_sdk.resources.upload import UploadResource
from kait_os_main.kait_sdk.resources.user_agents import UserAgentsResource
from kait_os_main.kait_sdk.resources.user_env import UserEnvResource
from kait_os_main.kait_sdk.resources.user_executor_config import UserExecutorConfigResource
from kait_os_main.kait_sdk.resources.user_skills import UserSkillsResource
from kait_os_main.kait_sdk.resources.user_storage import UserStorageResource
from kait_os_main.kait_sdk.resources.utcp_tools import UTCPToolsResource
from kait_os_main.kait_sdk.resources.viewport import ViewportResource
from kait_os_main.kait_sdk.resources.voice import VoiceResource
from kait_os_main.kait_sdk.resources.world_sessions import WorldSessionResource

__all__ = [
    "BaseResource",
    "AuthResource",
    "ProcessorResource",
    "AIInstanceResource",
    "ConversationResource",
    "FilterResource",
    "ToolResource",
    "ConnectorResource",
    "CorpusResource",
    "VoiceResource",
    "ExecutionResource",
    "ViewportResource",
    "MemoryResource",
    "BindingResource",
    "GraphGenerationResource",
    "WorldSessionResource",
    "FileBrowserResource",
    "UploadResource",
    "PipelineResource",
    "UserEnvResource",
    "AdminResource",
    "ToolSystemResource",
    "ContextVisibilityResource",
    "MCPToolsResource",
    "UserStorageResource",
    "IntelligenceTaxonomyResource",
    "APIKeysResource",
    "ProviderSchemasResource",
    "ProviderCredentialsResource",
    "ProviderOAuthResource",
    "UTCPToolsResource",
    "UserExecutorConfigResource",
    "UserAgentsResource",
    "UserSkillsResource",
    "OpenAICompatResource",
    "GraphResource",
]
