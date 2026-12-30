# KAIT Studio i18n 운영 규약

## 1. 기본 원칙
- 지원 언어는 `ko`, `en` 2개를 기준으로 시작한다.
- `ko.json`을 기준 키셋(Base)으로 두고, `en.json`은 동일 키셋을 유지한다.
- UI 문자열은 컴포넌트에 하드코딩하지 않고 `t('...')`를 사용한다.
- React 컴포넌트가 아닌 모듈(store/schema/config)은 `translate()` + 현재 locale 조회(`useLocaleStore.getState().locale`)로 해석한다.
- 정적 정의(예: 섹션/카드 메타)는 표시 문자열 대신 `TranslationKey`를 저장하고 렌더 계층에서 해석한다.
- 언어 전환은 표시 문자열과 표시 캐시를 갱신한다. 번역만 바뀌었다는 이유로 파일·패키지를 다시 불러오거나 선택·편집 상태를 초기화하지 않는다. 비동기 UI 오류의 기본 문구는 키로 보관하고 표시 시 해석한다.

## 2. 키 네이밍
- 화면/도메인 기준 네임스페이스를 사용한다.
- 예: `app.header.*`, `userSettings.tabs.*`, `userSettings.appearance.*`
- 공통 버튼/상태 텍스트는 `common.*`에 둔다.
- 임시/로마자 표기(예: `seolmyeong eopseum`, `teukjing`)는 금지한다.

## 3. 보간 규칙
- 변수는 `{{name}}` 형식을 사용한다.
- 로케일 간 보간 키는 반드시 동일해야 한다.
- 예: `switchView: "Switch to {{view}} View"`
- 호출 인자 이름도 리소스의 변수명과 일치해야 한다. 보간 값의 `$`나 `{{...}}`는 사용자 데이터로 보존하고 다시 치환하지 않는다.

## 4. 변경 절차
1. `ko.json`에 키 추가
2. `en.json`에 동일 키 추가
3. 컴포넌트에서 `useTranslation()` + `t()`로 연결
4. `npm run i18n:check` 실행
5. 필요 시 테스트(`vitest`) 실행

## 5. 배포 전 체크
- `npm run i18n:check`를 CI에 포함한다.
- 실패 시 누락 키/보간 불일치를 우선 수정한다.
- `npm run i18n:hardcoded-check`로 런타임 코드의 한글/의심 로마자 하드코딩을 차단한다.
