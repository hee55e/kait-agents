# Image Manager Module

독립적이고 재사용 가능한 이미지 관리 모듈

## 특징

- **독립적**: DB 의존성 없이 파일 시스템만 사용
- **완전한 기능**: 이미지 검색, 다운로드, 저장, AI 콘텐츠 관리
- **다중 소스 지원**: Unsplash, Pixabay, Pexels API 지원
- **재사용 가능**: 다른 프로젝트에 쉽게 이식 가능

## 구조

```
image_manager/
├── __init__.py          # 모듈 초기화
├── router.py            # FastAPI 라우터
├── schemas.py           # Pydantic 모델
├── config.py            # 모듈 설정
└── services/
    ├── search.py        # 이미지 검색 서비스
    ├── storage.py       # 로컬 저장소 관리
    └── ai_content.py    # AI 생성 콘텐츠 관리
```

## 사용법

### 1. 모듈 임포트

```python
from modules.image_manager import router as image_search_router

# FastAPI 앱에 등록
app.include_router(image_search_router, prefix="/api/v1")
```

### 2. 환경 변수 설정

```env
# 이미지 검색 API 키 (선택사항)
UNSPLASH_ACCESS_KEY=your_unsplash_key
PIXABAY_API_KEY=your_pixabay_key
PEXELS_API_KEY=your_pexels_key
```

API 키가 없어도 Mock 데이터로 동작합니다.

### 3. 독립 실행 (마이크로서비스)

```python
# standalone.py
from fastapi import FastAPI
from modules.image_manager import router

app = FastAPI(title="Image Manager Service")
app.include_router(router)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8002)
```

## API 엔드포인트

### 검색
- `POST /image-search/search` - 이미지 검색
- `GET /image-search/sources` - 사용 가능한 소스 목록

### 저장
- `POST /image-search/download` - URL에서 이미지 다운로드
- `POST /image-search/upload` - 로컬 이미지 업로드
- `GET /image-search/assets` - 저장된 이미지 목록
- `GET /image-search/assets/{id}` - 이미지 파일 조회
- `DELETE /image-search/assets/{id}` - 이미지 삭제

### AI 분석
- `POST /image-search/analyze` - 이미지 분석
- `POST /image-search/generate-prompt` - 프롬프트 생성
- `GET /image-search/ai-tools` - AI 도구 목록

### AI 콘텐츠
- `POST /image-search/assets/ai-generated` - AI 생성 콘텐츠 등록
- `GET /image-search/ai-content` - AI 콘텐츠 목록
- `GET /image-search/ai-content/{id}` - AI 콘텐츠 파일
- `DELETE /image-search/ai-content/{id}` - AI 콘텐츠 삭제

## 저장 구조

```
assets/
├── images/              # 다운로드/업로드된 이미지
│   └── metadata.json    # 이미지 메타데이터
└── ai_generated/        # AI 생성 콘텐츠
    └── metadata.json    # AI 콘텐츠 메타데이터
```

## 의존성

```txt
fastapi
httpx           # HTTP 클라이언트
aiofiles        # 비동기 파일 I/O  
Pillow          # 이미지 처리
```

## 확장 가능성

- 새로운 이미지 소스 추가 가능
- 커스텀 분석 기능 추가 가능
- 클라우드 저장소 지원 추가 가능
- 이미지 변환/편집 기능 추가 가능

## 라이선스

이 모듈은 KAIT AI OS의 일부이며, 독립적으로도 사용할 수 있습니다.
