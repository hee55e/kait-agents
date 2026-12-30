# Conversation Voice Domain

`voice/`는 `VoiceService` 퍼블릭 facade를 제공하는 도메인 패키지다.
루트에는 `__init__.py`만 두고, 구현은 내부 도메인 디렉토리로 분리한다.

## 내부 토폴로지

- `core/service.py`: VoiceService facade 클래스
- `contracts/models.py`: 재생 상태 데이터 모델
- `runtime/playback_store.py`: 재생 ACK 상태 저장/조회
- `runtime/turn_detector.py`: turn detection mode abstraction (`stt|vad|provider_realtime|manual`)
- `runtime/speech_handle.py`: utterance 단위 lifecycle handle
- `runtime/transcript_synchronizer.py`: 실제 재생 기준 transcript 동기화
- `execution/text_streaming.py`: 텍스트 스트리밍 규칙 함수
- `execution/text_mixin.py`: 텍스트 스트리밍 어댑터 믹스인
- `execution/speech_text.py`: TTS 발화용 텍스트 정규화 규칙
- `execution/synthesis.py`: TTS 합성/청크 생성 믹스인
- `flows/streaming.py`: end-to-end TTS 스트림 오케스트레이션
- `flows/transcribed_turn.py`: STT 업로드를 일반 conversation text stream으로 변환하는 voice-domain flow
- `flows/realtime.py`: realtime_direct provider-native session 오케스트레이션

## 경계 규칙

- 외부 모듈은 `kait_os_main.services.conversation.voice`만 import한다.
- `voice.core|contracts|runtime|execution|flows` 내부 경로 직접 import는 금지한다.
- 테스트에서 필요한 내부 참조는 계약 테스트 파일에서만 예외로 명시한다.
