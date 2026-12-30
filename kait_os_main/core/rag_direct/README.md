# RAG Direct

`core/rag_direct` owns retrieval and vector-store lifecycle concerns. Keep this
boundary separate from `core/llm_direct`.

## Responsibility Split

- `llm_direct`
  In-call model provider behavior. Native tools like OpenAI `file_search` live
  here because they are invoked as part of an LLM response.
- `rag_direct`
  Retrieval backends and store/document lifecycle. Store creation, document
  upload/import, search, and provider-level retrieval abstractions belong here.

That means:

- OpenAI `file_search` as a Responses built-in tool belongs in
  `llm_direct/providers/openai`.
- OpenAI Retrieval / vector-store CRUD/search APIs do not belong in
  `llm_direct` unless they are being exposed as model-native tool payloads.
- If you need provider-managed retrieval outside an LLM turn, add or extend a
  `rag_direct` provider instead of growing the OpenAI LLM provider.

## File Map

- `base.py`
  RAG contracts and provider interface SSOT.
- `rag.py`
  `DirectRAG` facade. This is the preferred entry point for application code.
- `service.py`
  High-level service and UTCP helper functions for store/document/search flows.
- `providers/`
  Manifest-based RAG provider implementations.
- `registry.py`
  Provider discovery and registry SSOT.

## Structure Rules

- Retrieval store/document lifecycle belongs here even when the same vendor also
  has an LLM provider in `llm_direct`.
- Tool payload translation for an LLM-native retrieval tool belongs in
  `llm_direct`; the underlying retrieval API abstraction belongs here.
- Do not document unsupported providers in docstrings or examples. Prefer
  “registered provider” wording unless the code actually ships that provider.
- If you add a provider, update the provider manifest, provider implementation,
  and at least one contract test that exercises registry discovery or core
  behavior.

## OpenAI Boundary

Current codebase state:

- OpenAI built-in `file_search` tool support exists in `llm_direct`.
- An OpenAI Retrieval/vector-store provider is not currently registered under
  `rag_direct/providers/`.

If you want to add first-class OpenAI Retrieval API support:

1. Add a real `rag_direct/providers/openai/` provider.
2. Keep vector-store CRUD/search there.
3. Reuse `llm_direct` only for model-call-time `file_search` tool wiring.
