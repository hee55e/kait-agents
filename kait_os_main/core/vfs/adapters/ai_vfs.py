# kait_os_main/core/vfs/adapters/ai_vfs.py
"""
AI Instance를 가상 파일 시스템으로 매핑하는 어댑터
DB -> VFS 변환 로직의 핵심
"""

import json
import logging
from uuid import UUID

import yaml
from kait_os_main.core.vfs.interfaces.base import FileNode, FileType, IVirtualFileSystem
from kait_os_main.crud.ai.crud_cognitive_architecture import (
    get_ai_instance,
    get_processors_by_ai_instance,
    update_ai_instance,
    update_processor_unit,
)
from kait_os_main.db_models.cognitive_architecture import AIInstance, ProcessorUnit
from kait_os_main.schemas.cognitive_architecture import AIInstanceUpdate, ProcessorUnitUpdate
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)
_REMOVED_PERSISTED_PROCESSOR_TYPES = {"script"}


class AIVirtualFileSystem(IVirtualFileSystem):
    """
    AI Instance Virtual File System Adapter
    
    Structure:
    / (Root)
    ├── manifest.json
    ├── pipeline.yaml
    └── processors/
         ├── [ID].llm
         └── [Name].llm
    """
    
    def __init__(self, db: AsyncSession, ai_id: UUID, user_id: UUID):
        self.db = db
        self.ai_id = ai_id
        self.user_id = user_id
        self._ai_cache: AIInstance | None = None
        self._processors_map: dict[str, ProcessorUnit] = {}

    def _strip_none(self, value):
        """None 값을 제거한 정리된 뷰 데이터 생성 (VFS 출력용)"""
        if isinstance(value, dict):
            return {k: self._strip_none(v) for k, v in value.items() if v is not None}
        if isinstance(value, list):
            return [self._strip_none(v) for v in value if v is not None]
        return value

    async def _load_context(self):
        """DB에서 AI 및 프로세서 정보 로드 (캐싱)"""
        # 항상 최신 상태를 보장하기 위해 캐시 무효화가 필요할 수 있으나,
        # 현재는 요청 단위 생명주기라 가정하고 초기화 시 로드
        if not self._ai_cache:
            self._ai_cache = await get_ai_instance(self.db, self.ai_id, self.user_id)
            if not self._ai_cache:
                raise FileNotFoundError(f"AI Instance {self.ai_id} not found")
            
            # 프로세서 로드
            processors = await get_processors_by_ai_instance(self.db, self.ai_id)
            self._processors_map = {
                p.name: p
                for p in processors
                if str(getattr(p, "processor_type", "") or "").strip().lower() not in _REMOVED_PERSISTED_PROCESSOR_TYPES
            }

    async def stat(self, path: str) -> FileNode | None:
        await self._load_context()
        path = path.strip("/")
        
        if path == "":
            return FileNode(name="", path="/", type=FileType.DIRECTORY)
        
        if path == "manifest.json":
            return FileNode(name="manifest.json", path="/manifest.json", type=FileType.FILE)
        
        if path == "pipeline.yaml":
            return FileNode(name="pipeline.yaml", path="/pipeline.yaml", type=FileType.FILE)
            
        if path == "processors":
            return FileNode(name="processors", path="/processors", type=FileType.DIRECTORY)

        if path == "nodes":
            return FileNode(name="nodes", path="/nodes", type=FileType.DIRECTORY)
            
        if path.startswith("processors/"):
            proc_path = path.split("/")
            if len(proc_path) == 2:
                filename = proc_path[1]
                # 확장자 제거 로직 강화
                for ext in ["llm", "tool", "json", "flow"]:
                     if filename.endswith(f".{ext}"):
                         proc_name = filename[:-(len(ext)+1)]
                         if proc_name in self._processors_map:
                             proc = self._processors_map[proc_name]
                             return FileNode(
                                name=filename, 
                                path=f"/processors/{filename}", 
                                type=FileType.FILE,
                                modified_at=proc.updated_at,
                                size=len(str(proc.config)) # 대략적 크기
                            )

        if path.startswith("nodes/"):
            parts = path.split("/")
            if len(parts) == 2:
                filename = parts[1]
                if filename.endswith(".yaml"):
                    pipeline = self._ai_cache.cognitive_pipeline or {}
                    nodes = pipeline.get("nodes", {})
                    
                    # 라벨로 노드 찾기 (중복 시 첫 번째 - VFS 한계)
                    target_node = None
                    for nid, node in nodes.items():
                        if self._get_node_filename(nid, node) == filename:
                            target_node = node
                            break
                    
                    if target_node:
                        return FileNode(
                            name=filename,
                            path=f"/nodes/{filename}",
                            type=FileType.FILE,
                            size=len(str(target_node))
                        )

        return None

    def _get_extension(self, proc_type: str) -> str:
        """프로세서 타입별 확장자 매핑"""
        mapping = {
            "llm": "llm",
            "utcp": "tool",
            "chain": "flow"
        }
        return mapping.get(proc_type, "json")

    def _get_node_filename(self, node_id: str, node_data: dict) -> str:
        """노드 ID와 데이터로 파일명 생성 (라벨 우선, 없으면 ID)"""
        label = node_data.get("label")
        if label:
            # 파일명 안전하게 변환 (공백 -> _, 특수문자 제거 등은 생략/간소화)
            safe_label = label.replace(" ", "_").replace("/", "_")
            return f"{safe_label}.yaml"
        return f"{node_id}.yaml"

    async def list_dir(self, path: str) -> list[FileNode]:
        await self._load_context()
        path = path.strip("/")
        nodes = []
        
        if path == "":
            # Root Directory
            nodes.append(FileNode("manifest.json", "/manifest.json", FileType.FILE))
            nodes.append(FileNode("pipeline.yaml", "/pipeline.yaml", FileType.FILE))
            nodes.append(FileNode("processors", "/processors", FileType.DIRECTORY))
            nodes.append(FileNode("nodes", "/nodes", FileType.DIRECTORY))
            
        elif path == "processors":
            # Processors Directory
            for name, proc in self._processors_map.items():
                ext = self._get_extension(proc.processor_type)
                filename = f"{name}.{ext}"
                nodes.append(FileNode(
                    name=filename,
                    path=f"/processors/{filename}",
                    type=FileType.FILE,
                    modified_at=proc.updated_at
                ))

        elif path == "nodes":
            # Nodes Directory (Graph Nodes only)
            pipeline = self._ai_cache.cognitive_pipeline or {}
            graph_nodes = pipeline.get("nodes", {})
            for nid, node_data in graph_nodes.items():
                # Processor 연결 노드가 아닌 순수 그래프 노드만 보여줄 수도 있고 다 보여줄 수도 있음.
                # 우선 다 보여주는 전략
                filename = self._get_node_filename(nid, node_data)
                nodes.append(FileNode(
                    name=filename,
                    path=f"/nodes/{filename}",
                    type=FileType.FILE
                ))
                
        return nodes

    async def read_file(self, path: str) -> str:
        await self._load_context()
        path = path.strip("/")
        
        if path == "manifest.json":
            data = {
                "id": str(self._ai_cache.ai_instance_id),
                "name": self._ai_cache.name,
                "description": self._ai_cache.description,
                "category": self._ai_cache.category,
                "tags": self._ai_cache.tags
            }
            return json.dumps(data, indent=2, ensure_ascii=False)
            
        if path == "pipeline.yaml":
            # cognitive_pipeline은 DB에 JSON Type으로 저장됨
            pipeline = self._ai_cache.cognitive_pipeline or {}
            view_pipeline = self._strip_none(pipeline)
            return yaml.dump(view_pipeline, sort_keys=False, allow_unicode=True)
            
        if path.startswith("processors/"):
            filename = path.split("/")[1]
            proc_name = filename.rsplit(".", 1)[0]
            
            if proc_name in self._processors_map:
                proc = self._processors_map[proc_name]

                # 그 외: Config 전체를 YAML로 변환
                return yaml.dump(proc.config, sort_keys=False, allow_unicode=True)

        if path.startswith("nodes/"):
            filename = path.split("/")[1]
            pipeline = self._ai_cache.cognitive_pipeline or {}
            nodes = pipeline.get("nodes", {})
            
            for nid, node in nodes.items():
                if self._get_node_filename(nid, node) == filename:
                    # 노드 데이터 전체 반환
                    # ID도 포함해서 보여주면 좋음 (저장 시 식별용)
                    view_data = self._strip_none(node.copy())
                    view_data["_id"] = nid # 메타 데이터로 ID 주입
                    return yaml.dump(view_data, sort_keys=False, allow_unicode=True)

        raise FileNotFoundError(f"File not found: {path}")

    async def write_file(self, path: str, content: str) -> bool:
        """
        파일 쓰기 -> DB Update (CRUD Wrapper 사용)
        """
        await self._load_context()
        path = path.strip("/")
        
        # 1. Manifest Update
        if path == "manifest.json":
            try:
                data = json.loads(content)
                update_data = AIInstanceUpdate(
                    name=data.get("name"),
                    description=data.get("description"),
                    tags=data.get("tags")
                )
                await update_ai_instance(self.db, self.ai_id, update_data)
                return True
            except json.JSONDecodeError:
                raise ValueError("Invalid JSON format for manifest.json")
            
        # 2. Pipeline Update
        if path == "pipeline.yaml":
            try:
                # YAML -> Dict
                pipeline_data = yaml.safe_load(content)
                update_data = AIInstanceUpdate(
                    cognitive_pipeline=pipeline_data
                )
                await update_ai_instance(self.db, self.ai_id, update_data)
                return True
            except yaml.YAMLError:
                raise ValueError("Invalid YAML format for pipeline.yaml")

        # 3. Processor Config Update
        if path.startswith("processors/"):
            filename = path.split("/")[1]
            proc_name = filename.rsplit(".", 1)[0]
            
            if proc_name in self._processors_map:
                proc = self._processors_map[proc_name]

                # 일반 Config 처리: YAML -> Dict
                try:
                    new_config = yaml.safe_load(content)
                    if not isinstance(new_config, dict):
                        raise ValueError("Config must be a dictionary")

                    # 기존 config와 병합이 필요한 경우 여기서 처리하거나,
                    # ProcessorUnitUpdate에서 핸들링. 여기서는 덮어쓰기 의도로 전달.
                    update_data = ProcessorUnitUpdate(config=new_config)
                    await update_processor_unit(self.db, proc.processor_id, update_data, merge_jsonb=False)
                    return True
                except yaml.YAMLError:
                    raise ValueError(f"Invalid YAML format for {filename}")

        # 4. Node Individual Update
        if path.startswith("nodes/"):
            try:
                node_data = yaml.safe_load(content)
                if not isinstance(node_data, dict):
                    raise ValueError("Node data must be a dictionary")
                
                # _id 필드에서 대상 노드 ID 확인
                target_nid = node_data.pop("_id", None)
                
                # 원본 파이프라인 가져오기
                pipeline = self._ai_cache.cognitive_pipeline or {}
                # 깊은 복사를 하지 않으면 캐시만 수정되고 DB 저장이 안되거나 꼬일 수 있음
                # 하지만 여기서는 전체를 덮어쓰므로 얕은 복사본도 무방하나 안전하게 처리
                import copy
                pipeline = copy.deepcopy(pipeline)
                nodes_map = pipeline.get("nodes", {})
                
                # ID가 없는 경우 (파일명으로 역추적 시도)
                if not target_nid:
                    filename = path.split("/")[1]
                    for nid, n_data in nodes_map.items():
                        if self._get_node_filename(nid, n_data) == filename:
                            target_nid = nid
                            break
                
                if not target_nid or target_nid not in nodes_map:
                    # 새 노드 생성? 아니면 에러? - 현재는 수정만 지원
                    # 파일명으로 못 찾으면 에러
                    raise FileNotFoundError(f"Node not found for update: {target_nid}")
                
                # 업데이트 수행
                nodes_map[target_nid] = node_data
                pipeline["nodes"] = nodes_map # dict는 참조형이라 필요 없지만 명시적
                
                # DB 저장
                update_data = AIInstanceUpdate(
                    cognitive_pipeline=pipeline
                )
                await update_ai_instance(self.db, self.ai_id, update_data)
                return True
                
            except yaml.YAMLError:
                raise ValueError(f"Invalid YAML format for node file")

        raise FileNotFoundError(f"File not found or not writable: {path}")

    async def create_dir(self, path: str) -> bool:
        # 현재는 디렉토리 생성 미지원 (구조 고정)
        return False

    async def delete(self, path: str) -> bool:
        # 현재는 삭제 미지원 (안전성 위해서)
        # 추후 processors/xxx.llm 삭제 시 프로세서 삭제 로직 구현 가능
        return False

    async def move(self, src_path: str, dest_path: str) -> bool:
        # 현재는 이동/이름변경 미지원
        return False
