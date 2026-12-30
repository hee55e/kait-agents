from kait_os_main.core.corpus.base import CorpusScope
from kait_os_main.core.corpus.manager import corpus_manager
from kait_os_main.core.corpus.scopes.registry.processors import RegistryProcessorHandler
from kait_os_main.core.corpus.scopes.system.logs import SystemLogHandler
from kait_os_main.core.corpus.scopes.user.notebook import UserNotebookHandler


def setup_corpus_handlers(storage_root: str = None):
    """
    Factory function to initialize and register all Corpus Scopes.
    Should be called during application startup (e.g., lifespan or startup event).
    """

    # 1. User Scope (Notebook)
    user_handler = UserNotebookHandler(root_dir=storage_root)
    corpus_manager.register_handler(CorpusScope.USER, user_handler)

    # 2. System Scope (Logs & Immune System)
    system_handler = SystemLogHandler()
    corpus_manager.register_handler(CorpusScope.SYSTEM, system_handler)

    # 3. Registry Scope (Processors)
    # Registry is read-only metadata, doesn't need DB usually,
    # but Handler interface might not enforce strict init params.
    # Our RegistryProcessorHandler uses direct Registry access, no DB needed.
    registry_handler = RegistryProcessorHandler()
    corpus_manager.register_handler(CorpusScope.REGISTRY, registry_handler)

    # Optional: Log initialization
    # print("✅ Corpus Trinity Handlers Registered.")
