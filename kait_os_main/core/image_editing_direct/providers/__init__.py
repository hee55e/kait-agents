"""
Image Editing Providers

각 Provider는 manifest.json 기반 자동 발견으로 등록됩니다.

디렉토리 구조:
    providers/
    ├── openai/
    │   ├── __init__.py
    │   ├── manifest.json
    │   └── provider.py
    ├── stability/
    │   ├── __init__.py
    │   ├── manifest.json
    │   └── provider.py
    └── ...

manifest.json 예시:
    {
        "provider": "stability",
        "display_name": "Stability AI",
        "supported_operations": ["inpaint", "outpaint", "img2img", "upscale"],
        "mask_format": "white_edit",
        "entry_point": "provider.py",
        "class_name": "StabilityProvider",
        "api_key_env": "STABILITY_API_KEY"
    }
"""

# Provider 클래스들은 factory.py에서 동적으로 로드됨
