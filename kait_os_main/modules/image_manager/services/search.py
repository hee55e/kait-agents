"""
Image Search Service
이미지 검색 관련 서비스
"""

import uuid

import httpx
from fastapi import HTTPException

from ..config import config
from ..search_contracts import (
    IMAGE_SEARCH_SOURCES,
    ImageSearchCredentialsNotConfiguredError,
    InvalidImageSearchSourceError,
)


class SearchService:
    """이미지 검색 서비스"""

    async def search_unsplash_images(self, query: str, count: int = 30, page: int = 1) -> tuple[list[dict], int]:
        """Unsplash API를 통한 이미지 검색"""

        print(f"[Search] Unsplash API Key: {'Configured' if config.has_unsplash_key() else 'Not configured'}")
        print(f"[Search] Query: {query}, Page: {page}, Count: {count}")

        if not config.has_unsplash_key():
            if not config.is_mock_search_enabled():
                raise ImageSearchCredentialsNotConfiguredError(
                    source="unsplash",
                    required_env="UNSPLASH_ACCESS_KEY",
                )
            print("[Warning] Explicit image-search mock mode enabled for Unsplash")
            mock_results = [
                {
                    "id": f"unsplash_{uuid.uuid4().hex[:8]}",
                    "url": f"https://source.unsplash.com/random/800x600?{query}",
                    "thumbnail": f"https://source.unsplash.com/random/300x200?{query}",
                    "title": f"{query.title()} Image {i + 1}",
                    "description": f"Beautiful {query} image from Unsplash",
                    "source": "Unsplash",
                    "width": 800,
                    "height": 600,
                    "file_size": "2.1MB",
                    "license": "Free to use",
                    "photographer": "Unsplash User",
                    "mock": True,
                }
                for i in range(min(count, 30))
            ]
            return mock_results, 150  # Mock total results

        async with httpx.AsyncClient() as client:
            print(f"[API] Calling Unsplash API... Query: {query}, Page: {page}")
            response = await client.get(
                "https://api.unsplash.com/search/photos",
                params={"query": query, "per_page": count, "page": page, "client_id": config.UNSPLASH_ACCESS_KEY},
            )

            print(f"[API] Unsplash response status: {response.status_code}")

            if response.status_code != 200:
                print(f"[Error] Unsplash API error: {response.text}")
                raise HTTPException(status_code=500, detail="Unsplash API error")

            data = response.json()
            total_results = data.get("total", 0)
            print(f"[Success] Unsplash search results: {len(data.get('results', []))} images (total: {total_results})")

            return [
                {
                    "id": photo["id"],
                    "url": photo["urls"]["full"],
                    "thumbnail": photo["urls"]["small"],
                    "title": photo.get("alt_description", "Untitled"),
                    "description": photo.get("description", ""),
                    "source": "Unsplash",
                    "width": photo["width"],
                    "height": photo["height"],
                    "file_size": "Unknown",
                    "license": "Free to use",
                    "photographer": photo["user"]["name"],
                }
                for photo in data["results"]
            ], total_results

    async def search_pixabay_images(self, query: str, count: int = 30, page: int = 1) -> tuple[list[dict], int]:
        """Pixabay API를 통한 이미지 검색"""

        print(f"[Search] Pixabay API Key: {'Configured' if config.has_pixabay_key() else 'Not configured'}")
        print(f"[Search] Query: {query}, Page: {page}, Count: {count}")

        if not config.has_pixabay_key():
            if not config.is_mock_search_enabled():
                raise ImageSearchCredentialsNotConfiguredError(
                    source="pixabay",
                    required_env="PIXABAY_API_KEY",
                )
            print("[Warning] Explicit image-search mock mode enabled for Pixabay")
            mock_results = [
                {
                    "id": f"pixabay_{uuid.uuid4().hex[:8]}",
                    "url": f"https://pixabay.com/get/g{uuid.uuid4().hex[:8]}/",
                    "thumbnail": f"https://pixabay.com/get/g{uuid.uuid4().hex[:8]}/_300x200/",
                    "title": f"{query.title()} Image {i + 1}",
                    "description": f"High quality {query} image from Pixabay",
                    "source": "Pixabay",
                    "width": 1920,
                    "height": 1080,
                    "file_size": "1.8MB",
                    "license": "Free to use",
                    "mock": True,
                }
                for i in range(min(count, 30))
            ]
            return mock_results, 120  # Mock total results

        async with httpx.AsyncClient() as client:
            print(f"[API] Calling Pixabay API... Query: {query}, Page: {page}")
            response = await client.get(
                config.PIXABAY_API_URL,
                params={
                    "key": config.PIXABAY_API_KEY,
                    "q": query,
                    "per_page": count,
                    "page": page,
                    "image_type": "photo",
                },
            )

            print(f"[API] Pixabay response status: {response.status_code}")

            if response.status_code != 200:
                print(f"[Error] Pixabay API error: {response.text}")
                raise HTTPException(status_code=500, detail="Pixabay API error")

            data = response.json()
            total_results = data.get("totalHits", 0)
            print(f"[Success] Pixabay search results: {len(data.get('hits', []))} images (total: {total_results})")

            return [
                {
                    "id": str(hit["id"]),
                    "url": hit["largeImageURL"],
                    "thumbnail": hit["previewURL"],
                    "title": hit.get("tags", "Untitled"),
                    "description": "",
                    "source": "Pixabay",
                    "width": hit["imageWidth"],
                    "height": hit["imageHeight"],
                    "file_size": f"{hit['imageSize'] // 1024}KB",
                    "license": "Free to use",
                }
                for hit in data["hits"]
            ], total_results

    async def search_pexels_images(self, query: str, count: int = 30, page: int = 1) -> tuple[list[dict], int]:
        """Pexels API를 통한 이미지 검색"""

        print(f"[Search] Pexels API Key: {'Configured' if config.has_pexels_key() else 'Not configured'}")
        print(f"[Search] Query: {query}, Page: {page}, Count: {count}")

        if not config.has_pexels_key():
            if not config.is_mock_search_enabled():
                raise ImageSearchCredentialsNotConfiguredError(
                    source="pexels",
                    required_env="PEXELS_API_KEY",
                )
            print("[Warning] Explicit image-search mock mode enabled for Pexels")
            mock_results = [
                {
                    "id": f"pexels_{uuid.uuid4().hex[:8]}",
                    "url": f"https://images.pexels.com/photos/{uuid.uuid4().hex[:8]}/pexels-photo-{uuid.uuid4().hex[:8]}.jpeg",
                    "thumbnail": f"https://images.pexels.com/photos/{uuid.uuid4().hex[:8]}/pexels-photo-{uuid.uuid4().hex[:8]}.jpeg?auto=compress&cs=tinysrgb&w=300",
                    "title": f"{query.title()} Image {i + 1}",
                    "description": f"High quality {query} image from Pexels",
                    "source": "Pexels",
                    "width": 1920,
                    "height": 1080,
                    "file_size": "2.0MB",
                    "license": "Free to use",
                    "photographer": "Pexels User",
                    "mock": True,
                }
                for i in range(min(count, 30))
            ]
            return mock_results, 200  # Mock total results

        async with httpx.AsyncClient() as client:
            print(f"[API] Calling Pexels API... Query: {query}, Page: {page}")
            response = await client.get(
                "https://api.pexels.com/v1/search",
                params={"query": query, "per_page": count, "page": page},
                headers={"Authorization": config.PEXELS_API_KEY},
            )

            print(f"[API] Pexels response status: {response.status_code}")

            if response.status_code != 200:
                print(f"[Error] Pexels API error: {response.text}")
                raise HTTPException(status_code=500, detail="Pexels API error")

            data = response.json()
            total_results = data.get("total_results", 0)
            print(f"[Success] Pexels search results: {len(data.get('photos', []))} images (total: {total_results})")

            return [
                {
                    "id": str(photo["id"]),
                    "url": photo["src"]["original"],
                    "thumbnail": photo["src"]["medium"],
                    "title": photo.get("alt", "Untitled"),
                    "description": "",
                    "source": "Pexels",
                    "width": photo["width"],
                    "height": photo["height"],
                    "file_size": "Unknown",
                    "license": "Free to use",
                    "photographer": photo["photographer"],
                }
                for photo in data["photos"]
            ], total_results

    async def search_images(self, source: str, query: str, count: int = 30, page: int = 1) -> tuple[list[dict], int]:
        """통합 이미지 검색"""
        if source not in IMAGE_SEARCH_SOURCES:
            raise InvalidImageSearchSourceError(source)
        if source == "unsplash":
            return await self.search_unsplash_images(query, count, page)
        elif source == "pixabay":
            return await self.search_pixabay_images(query, count, page)
        return await self.search_pexels_images(query, count, page)
