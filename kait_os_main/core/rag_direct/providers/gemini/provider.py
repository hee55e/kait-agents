"""
Gemini File Search RAG Provider

Uses Google's managed RAG service via REST API with automatic chunking, embedding, and indexing.
Operates in LLM_TOOL mode - returns tool configuration for LLM integration.

Reference: https://ai.google.dev/api/file-search/file-search-stores
"""

import asyncio
import io
import json
import logging
import re
from datetime import datetime
from typing import Any

import aiohttp

from kait_os_main.utils.logger import summarize_http_error_metadata

from ...base import (
    BaseRAGProvider,
    ChunkingConfig,
    RAGDocument,
    RAGMode,
    RAGResult,
    RAGStore,
)

logger = logging.getLogger(__name__)

BASE_URL = "https://generativelanguage.googleapis.com/v1beta"


class GeminiRAGProvider(BaseRAGProvider):
    """
    Gemini File Search provider using REST API.

    Uses Google's managed RAG infrastructure with:
    - Automatic document processing and chunking
    - Built-in embedding and indexing
    - Native LLM tool integration
    - Metadata filtering support
    """

    def __init__(self, api_key: str, **kwargs):
        super().__init__(api_key, **kwargs)
        self._session: aiohttp.ClientSession | None = None

    @property
    def provider_name(self) -> str:
        return "gemini"

    @property
    def mode(self) -> RAGMode:
        return RAGMode.LLM_TOOL

    @property
    def supports_answer_generation(self) -> bool:
        return True

    @property
    def supports_metadata_filter(self) -> bool:
        return True

    async def _get_session(self) -> aiohttp.ClientSession:
        """Get or create aiohttp session"""
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    async def _request(
        self,
        method: str,
        endpoint: str,
        json_data: dict | None = None,
        params: dict | None = None,
    ) -> dict[str, Any]:
        """Make authenticated API request"""
        session = await self._get_session()
        url = f"{BASE_URL}{endpoint}"

        # Add API key to params
        params = params or {}
        params["key"] = self.api_key

        async with session.request(
            method,
            url,
            json=json_data,
            params=params,
            headers={"Content-Type": "application/json"},
        ) as response:
            if response.status >= 400:
                error_text = await response.text()
                try:
                    error_payload = json.loads(error_text)
                except (TypeError, json.JSONDecodeError):
                    error_payload = None
                error_summary = summarize_http_error_metadata(
                    status_code=response.status,
                    content_type=response.headers.get("content-type"),
                    content_length=len(error_text.encode("utf-8")),
                    payload=error_payload,
                )
                logger.error("[Gemini RAG] API error: %s", error_summary)
                raise RuntimeError(f"Gemini RAG API error: {error_summary}")
            return await response.json()

    # Store Management

    async def create_store(self, name: str, metadata: dict[str, Any] | None = None, **kwargs) -> RAGStore:
        """Create a new Gemini File Search store"""
        data = {"displayName": name}

        result = await self._request("POST", "/fileSearchStores", json_data=data)

        return RAGStore(
            id=result["name"],
            name=result.get("displayName", name),
            provider=self.provider_name,
            status="active",
            metadata=metadata or {},
            created_at=datetime.fromisoformat(result["createTime"].replace("Z", "+00:00"))
            if result.get("createTime")
            else datetime.utcnow(),
        )

    async def get_store(self, store_id: str) -> RAGStore | None:
        """Get store by ID"""
        try:
            # Ensure proper format
            if not store_id.startswith("fileSearchStores/"):
                store_id = f"fileSearchStores/{store_id}"

            result = await self._request("GET", f"/{store_id}")

            return RAGStore(
                id=result["name"],
                name=result.get("displayName", result["name"]),
                provider=self.provider_name,
                status="active",
                document_count=int(result.get("activeDocumentsCount", 0)),
                metadata={
                    "pendingDocumentsCount": result.get("pendingDocumentsCount", "0"),
                    "failedDocumentsCount": result.get("failedDocumentsCount", "0"),
                    "sizeBytes": result.get("sizeBytes", "0"),
                },
                created_at=datetime.fromisoformat(result["createTime"].replace("Z", "+00:00"))
                if result.get("createTime")
                else None,
            )
        except Exception as e:
            logger.warning(f"[Gemini RAG] Failed to get store {store_id}: {e}")
            return None

    async def list_stores(self) -> list[RAGStore]:
        """List all File Search stores"""
        stores = []
        page_token = None

        while True:
            params = {"pageSize": 20}
            if page_token:
                params["pageToken"] = page_token

            result = await self._request("GET", "/fileSearchStores", params=params)

            for store_data in result.get("fileSearchStores", []):
                stores.append(
                    RAGStore(
                        id=store_data["name"],
                        name=store_data.get("displayName", store_data["name"]),
                        provider=self.provider_name,
                        status="active",
                        document_count=int(store_data.get("activeDocumentsCount", 0)),
                    )
                )

            page_token = result.get("nextPageToken")
            if not page_token:
                break

        return stores

    async def delete_store(self, store_id: str, force: bool = False) -> bool:
        """Delete a File Search store"""
        try:
            if not store_id.startswith("fileSearchStores/"):
                store_id = f"fileSearchStores/{store_id}"

            params = {}
            if force:
                params["force"] = "true"

            await self._request("DELETE", f"/{store_id}", params=params)
            return True
        except Exception as e:
            logger.error(f"[Gemini RAG] Failed to delete store: {e}")
            return False

    # Document Management

    async def upload_document(
        self,
        store_id: str,
        content: str | bytes,
        filename: str,
        content_type: str = "text/plain",
        metadata: dict[str, Any] | None = None,
        chunking_config: ChunkingConfig | None = None,
    ) -> RAGDocument:
        """
        Upload and index a document to File Search store.

        Uses resumable upload protocol for reliability.
        """
        if not store_id.startswith("fileSearchStores/"):
            store_id = f"fileSearchStores/{store_id}"

        # Convert string content to bytes
        if isinstance(content, str):
            content_bytes = content.encode("utf-8")
        else:
            content_bytes = content

        session = await self._get_session()

        # Step 1: Initiate resumable upload
        upload_config: dict[str, Any] = {"displayName": filename}

        if chunking_config:
            upload_config["chunkingConfig"] = {
                "whiteSpaceConfig": {
                    "maxTokensPerChunk": chunking_config.max_tokens_per_chunk,
                    "maxOverlapTokens": chunking_config.overlap_tokens,
                }
            }

        if metadata:
            upload_config["customMetadata"] = [
                {"key": k, "stringValue": v}
                if isinstance(v, str)
                else {"key": k, "numericValue": v}
                if isinstance(v, (int, float)) and not isinstance(v, bool)
                else {"key": k, "stringListValue": {"values": v}}
                if isinstance(v, list) and all(isinstance(item, str) for item in v)
                else {"key": k, "stringValue": str(v)}
                for k, v in metadata.items()
            ]

        # Initiate upload
        init_url = f"https://generativelanguage.googleapis.com/upload/v1beta/{store_id}:uploadToFileSearchStore"
        init_params = {"key": self.api_key}

        async with session.post(
            init_url,
            params=init_params,
            headers={
                "X-Goog-Upload-Protocol": "resumable",
                "X-Goog-Upload-Command": "start",
                "X-Goog-Upload-Header-Content-Length": str(len(content_bytes)),
                "X-Goog-Upload-Header-Content-Type": content_type,
                "Content-Type": "application/json",
            },
            json=upload_config,
        ) as response:
            if response.status >= 400:
                error_text = await response.text()
                try:
                    error_payload = json.loads(error_text)
                except (TypeError, json.JSONDecodeError):
                    error_payload = None
                error_summary = summarize_http_error_metadata(
                    status_code=response.status,
                    content_type=response.headers.get("content-type"),
                    content_length=len(error_text.encode("utf-8")),
                    payload=error_payload,
                )
                raise RuntimeError(f"Gemini RAG upload init failed: {error_summary}")

            upload_url = response.headers.get("X-Goog-Upload-URL")
            if not upload_url:
                raise Exception("No upload URL in response headers")

        # Step 2: Upload actual bytes. Pass a file-like stream instead of raw bytes
        # so aiohttp does not materialize a large BytesPayload on the event loop.
        upload_body = io.BytesIO(content_bytes)
        async with session.post(
            upload_url,
            headers={
                "Content-Length": str(len(content_bytes)),
                "X-Goog-Upload-Offset": "0",
                "X-Goog-Upload-Command": "upload, finalize",
            },
            data=upload_body,
        ) as response:
            if response.status >= 400:
                error_text = await response.text()
                try:
                    error_payload = json.loads(error_text)
                except (TypeError, json.JSONDecodeError):
                    error_payload = None
                error_summary = summarize_http_error_metadata(
                    status_code=response.status,
                    content_type=response.headers.get("content-type"),
                    content_length=len(error_text.encode("utf-8")),
                    payload=error_payload,
                )
                raise RuntimeError(f"Gemini RAG upload failed: {error_summary}")

            result = await response.json()

        # Step 3: Only the completed response owns the created document identity.
        operation_response = await self._completed_document_response(result, store_id)
        doc_id = operation_response["documentName"]

        return RAGDocument(
            id=doc_id,
            store_id=store_id,
            filename=filename,
            status="indexed",
            size_bytes=len(content_bytes),
            metadata=metadata or {},
            created_at=datetime.utcnow(),
        )

    async def _completed_document_response(self, operation: dict, store_id: str) -> dict:
        """Resolve upload/import completion without inventing a document resource."""
        if not isinstance(operation, dict) or "error" in operation:
            raise RuntimeError("Gemini RAG operation failed or has invalid shape")
        if operation.get("done") is True:
            response = operation.get("response")
        else:
            name = operation.get("name")
            if not isinstance(name, str) or not name:
                raise RuntimeError("Gemini RAG operation name missing")
            response = await self._wait_for_operation(name)

        if not isinstance(response, dict):
            raise RuntimeError("Gemini RAG completed operation lacks valid documentName")
        if "parent" in response and response["parent"] != store_id:
            raise RuntimeError("Gemini RAG completed operation has foreign parent")
        name = response.get("documentName")
        prefix = f"{store_id}/documents/"
        if (
            not isinstance(name, str)
            or not name.startswith(prefix)
            or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])?", name[len(prefix):])
        ):
            raise RuntimeError("Gemini RAG completed operation lacks valid documentName")
        return response

    async def _wait_for_operation(self, operation_name: str, timeout: int = 300) -> dict:
        """Wait for a long-running operation to complete"""
        start_time = asyncio.get_event_loop().time()

        while True:
            result = await self._request("GET", f"/{operation_name}")

            if result.get("done"):
                if "error" in result:
                    raise Exception(f"Operation failed: {result['error']}")
                return result.get("response", {})

            elapsed = asyncio.get_event_loop().time() - start_time
            if elapsed > timeout:
                raise TimeoutError(f"Operation {operation_name} timed out after {timeout}s")

            await asyncio.sleep(5)

    async def list_documents(self, store_id: str) -> list[RAGDocument]:
        """List documents in a store"""
        # Gemini File Search API uses Documents API
        if not store_id.startswith("fileSearchStores/"):
            store_id = f"fileSearchStores/{store_id}"

        try:
            documents = []
            page_token = None
            while True:
                params = {"pageSize": 20}
                if page_token:
                    params["pageToken"] = page_token
                result = await self._request("GET", f"/{store_id}/documents", params=params)
                for doc_data in result.get("documents", []):
                    documents.append(
                        RAGDocument(
                            id=doc_data["name"],
                            store_id=store_id,
                            filename=doc_data.get("displayName", doc_data["name"]),
                            status=doc_data.get("state", "unknown").lower(),
                            size_bytes=int(doc_data.get("sizeBytes", 0)),
                            chunk_count=int(doc_data.get("chunkCount", 0)),
                        )
                    )
                page_token = result.get("nextPageToken")
                if not page_token:
                    break
            return documents
        except Exception as e:
            logger.warning(f"[Gemini RAG] Failed to list documents: {e}")
            return []

    async def delete_document(self, store_id: str, document_id: str) -> bool:
        """Delete a same-store document; invalid targets raise before session access."""
        # Validate raw identifiers; never trim/decode unsafe input into another target.
        store = re.fullmatch(r"(?:fileSearchStores/)?([a-z0-9-]{1,40})", store_id) if isinstance(store_id, str) else None
        if store is None:
            raise ValueError("Gemini delete_document requires a valid store ID")
        document = re.fullmatch(
            r"(?:fileSearchStores/([a-z0-9-]{1,40})/documents/)?([a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])?)",
            document_id,
        ) if isinstance(document_id, str) else None
        if document is None:
            raise ValueError("Gemini delete_document requires a valid document ID")
        if document.group(1) is not None and document.group(1) != store.group(1):
            raise ValueError("Gemini delete_document document parent must match store_id")
        document_id = f"fileSearchStores/{store.group(1)}/documents/{document.group(2)}"

        try:
            await self._request("DELETE", f"/{document_id}")
            return True
        except Exception as e:
            logger.error(f"[Gemini RAG] Failed to delete document: {e}")
            return False

    async def import_file(
        self,
        store_id: str,
        file_name: str,
        metadata: dict[str, Any] | None = None,
        chunking_config: ChunkingConfig | None = None,
    ) -> RAGDocument:
        """
        Import an existing File (from Files API) into a File Search Store.

        This is useful when you've already uploaded a file via the Files API
        and want to import it into a File Search Store for RAG.

        Args:
            store_id: The File Search Store ID
            file_name: The File name from Files API (e.g., "files/abc-123")
            metadata: Custom metadata key-value pairs
            chunking_config: Optional chunking configuration

        Returns:
            RAGDocument with import status
        """
        if not store_id.startswith("fileSearchStores/"):
            store_id = f"fileSearchStores/{store_id}"

        # Build request body
        request_body: dict[str, Any] = {"fileName": file_name}

        # Add custom metadata if provided
        if metadata:
            request_body["customMetadata"] = [
                {"key": k, "stringValue": str(v)}
                if isinstance(v, str)
                else {"key": k, "numericValue": v}
                if isinstance(v, (int, float))
                else {"key": k, "stringListValue": {"values": v}}
                if isinstance(v, list)
                else {"key": k, "stringValue": str(v)}
                for k, v in metadata.items()
            ]

        # Add chunking config if provided
        if chunking_config:
            request_body["chunkingConfig"] = {
                "whiteSpaceConfig": {
                    "maxTokensPerChunk": chunking_config.max_tokens_per_chunk,
                    "maxOverlapTokens": chunking_config.overlap_tokens,
                }
            }

        # Call importFile endpoint
        result = await self._request("POST", f"/{store_id}:importFile", json_data=request_body)

        # Completion is an import response wrapper, not a Document resource.
        operation_response = await self._completed_document_response(result, store_id)
        doc_name = operation_response["documentName"]
        display_name = operation_response.get("displayName", file_name)

        return RAGDocument(
            id=doc_name,
            store_id=store_id,
            filename=display_name,
            status="indexed",
            size_bytes=int(operation_response.get("sizeBytes", 0)),
            metadata=metadata or {},
            created_at=datetime.utcnow(),
        )

    async def get_document(self, store_id: str, document_id: str) -> RAGDocument | None:
        """
        Get information about a specific document.

        Args:
            store_id: The File Search Store ID
            document_id: The document ID

        Returns:
            RAGDocument or None if not found
        """
        try:
            if not store_id.startswith("fileSearchStores/"):
                store_id = f"fileSearchStores/{store_id}"

            if not document_id.startswith("fileSearchStores/"):
                document_id = f"{store_id}/documents/{document_id}"

            result = await self._request("GET", f"/{document_id}")

            return RAGDocument(
                id=result["name"],
                store_id=store_id,
                filename=result.get("displayName", result["name"]),
                status=result.get("state", "STATE_UNSPECIFIED").replace("STATE_", "").lower(),
                size_bytes=int(result.get("sizeBytes", 0)),
                metadata={
                    "mimeType": result.get("mimeType"),
                    "customMetadata": result.get("customMetadata", []),
                },
                created_at=datetime.fromisoformat(result["createTime"].replace("Z", "+00:00"))
                if result.get("createTime")
                else None,
            )
        except Exception as e:
            logger.warning(f"[Gemini RAG] Failed to get document {document_id}: {e}")
            return None

    # Search Operations

    async def search(
        self, store_ids: str | list[str], query: str, top_k: int = 5, metadata_filter: str | None = None, **kwargs
    ) -> RAGResult:
        """
        Search File Search stores.

        Returns tool configuration for LLM integration.
        The actual search is performed when the LLM uses the tool.
        """
        if isinstance(store_ids, str):
            store_ids = [store_ids]

        # Ensure proper format
        store_ids = [sid if sid.startswith("fileSearchStores/") else f"fileSearchStores/{sid}" for sid in store_ids]

        # Build tool config for LLM
        tool_config = {
            "file_search": {
                "file_search_store_names": store_ids,
            }
        }

        if metadata_filter:
            tool_config["file_search"]["metadata_filter"] = metadata_filter

        return RAGResult(
            mode=RAGMode.LLM_TOOL,
            query=query,
            tool_config=tool_config,
        )

    async def search_with_generation(
        self,
        store_ids: str | list[str],
        query: str,
        model: str = "gemini-2.5-flash",
        top_k: int = 5,
        metadata_filter: str | None = None,
        **kwargs,
    ) -> RAGResult:
        """
        Search and generate answer using Gemini with File Search tool.
        """
        if isinstance(store_ids, str):
            store_ids = [store_ids]

        store_ids = [sid if sid.startswith("fileSearchStores/") else f"fileSearchStores/{sid}" for sid in store_ids]

        # Build file search tool config
        file_search_config: dict[str, Any] = {
            "file_search_store_names": store_ids,
        }
        if metadata_filter:
            file_search_config["metadata_filter"] = metadata_filter

        # Call generateContent with file_search tool
        request_body = {
            "contents": [{"parts": [{"text": query}]}],
            "tools": [{"file_search": file_search_config}],
        }

        try:
            result = await self._request(
                "POST",
                f"/models/{model}:generateContent",
                json_data=request_body,
            )

            # Extract response
            answer = None
            grounding_metadata = None

            if result.get("candidates"):
                candidate = result["candidates"][0]

                # Extract text response
                if candidate.get("content", {}).get("parts"):
                    text_parts = [p.get("text", "") for p in candidate["content"]["parts"] if "text" in p]
                    answer = "".join(text_parts)

                # Extract grounding metadata (citations)
                grounding_metadata = candidate.get("groundingMetadata")

            return RAGResult(
                mode=RAGMode.LLM_TOOL,
                query=query,
                answer=answer,
                tool_config={"file_search": file_search_config},
                grounding_metadata=grounding_metadata,
            )

        except Exception as e:
            logger.error(f"[Gemini RAG] Search with generation failed: {e}")
            # Fall back to basic search
            return await self.search(
                store_ids=store_ids,
                query=query,
                top_k=top_k,
                metadata_filter=metadata_filter,
            )

    def get_tool_spec(self, store_ids: str | list[str]) -> dict[str, Any]:
        """Get Gemini File Search tool specification for LLM"""
        if isinstance(store_ids, str):
            store_ids = [store_ids]

        store_ids = [sid if sid.startswith("fileSearchStores/") else f"fileSearchStores/{sid}" for sid in store_ids]

        return {"file_search": {"file_search_store_names": store_ids}}

    async def close(self):
        """Close the HTTP session"""
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None

    async def __aenter__(self):
        """Async context manager entry - [PERF] 안전한 리소스 관리"""
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Async context manager exit - [PERF] 세션 정리 보장"""
        await self.close()
        return False

    def __del__(self):
        """
        Cleanup on deletion - [PERF] 개선된 정리 로직
        주의: __del__은 비동기 정리에 신뢰할 수 없음. async with 사용 권장.
        """
        if self._session and not self._session.closed:
            try:
                # 새 이벤트 루프 생성 시도 (기존 루프가 없거나 닫힌 경우)
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    loop = None

                if loop and loop.is_running():
                    # 이미 실행 중인 루프가 있으면 동기적으로 커넥터만 닫기
                    # (fire-and-forget 방지)
                    if hasattr(self._session, "_connector") and self._session._connector:
                        self._session._connector._close()
                else:
                    # 루프가 없거나 실행 중이 아니면 새 루프에서 닫기
                    asyncio.run(self._session.close())
            except Exception:
                # Intentionally sink errors during destructor (asyncio/logging may be finalising)
                pass
            finally:
                self._session = None
