# KAIT Browser Connector 스토어 제출: 오너 체크리스트

작성: 2026-09-24 (slice S5-store-prep). 갱신: 2026-09-24 (slice P4-store-docs — 확장 2.0.0, "한 번 승인 · AI 전용 탭 그룹 창" 구조). 제출 버튼은 오너가 누른다. 이 폴더는 그에 필요한 준비물이다.

## 0. 한눈에

- **2.0.0이 바꾼 것.** 승인 화면에 탭 목록이 없다. 오너는 처음 한 번 코드를 비교하고 [허용]을 누르고(페어링 신뢰), 그 뒤 AI 작업은 다시 묻지 않는다. AI는 오너 브라우저 안의 KAIT 창, "KAIT" 탭 그룹과, 그 그룹의 탭에서 열린 탭·창과 그것들이 다시 연 것(예: 로그인 팝업)에서만 일하고, 오너 탭을 공유하는 것은 그 탭을 그룹에 넣는 것이다. 구조·보안 모델·자격증명 수명주기의 owner 문서는 `KAIT DOCS/KAIT_BROWSER_ARCHITECTURE.md` §6.10.14다.
- **확장 코드는 제출할 수 있는 형태다.** Manifest V3, 권한 6개(`debugger`, `tabs`, `storage`, `tabGroups`, `nativeMessaging`, `alarms`), 호스트 권한·콘텐츠 스크립트 없음, 원격 코드 없음, 화면 문구는 `_locales`(en, ko). 업로드 zip을 만들고 따로 풀어서 원본과 비교했다(§3).
- **자동 재연결 도우미가 들어왔다(2026-09-24, 슬라이스 H).** 네이티브 메시징 호스트 `com.kait.browser_connector` = Rust 단일 exe `kait-browser-host.exe`(`kait_rust_tools/crates/browser-connector-host`, 약 350KB, 비밀을 읽거나 보내지 않음). 판매 빌드가 싣고(`kait_desktop/package.json` extraResources → `resources/browser_connector_host/`, 릴리스 단계 `browser_connector_host_build`가 cargo로 빌드), 오너가 처음 [연결]할 때 KAIT이 HKCU(Edge·Chromium·Chrome 하이브)에 등록하고 엔진 시작 때 고치며(`kait_os_main/services/browser/connector_host_registration.py`), NSIS 언인스톨이 지운다(업데이트 때는 남김). 일회용 프로필 라이브에서 KAIT 재시작 뒤 클릭·페이지 없이 재연결을 확인했다(`KAIT DOCS/KAIT_BROWSER_ARCHITECTURE.md` §6.10.14). 제출 문서의 "도우미가 있으면" 조건은 도우미가 지워진 경우를 위해 남겼고, 계약 테스트가 조건 없는 약속을 막는다(§7 끝). 남은 것은 exe 코드 서명(§8).
- **오너가 채워야 하는 것:** 공개 주소 4개(확장 개인정보처리방침, KAIT 본체 개인정보처리방침, 지원 연락처, 홈페이지), 이미지(스크린샷 1장 이상 + Chrome 필수인 440x280 홍보 타일), 심사자용 시연 영상, 심사자 안내문의 KAIT 조작 단계.
- **ID 쪽 코드:** 승인 페이지를 설치된 확장의 ID로 여는 일(§5-A)은 끝났다. 남은 것은 스토어 ID가 나온 날의 한 줄 + 테스트 1개(§5-B)다.
- **KAIT 본체 개인정보처리방침이 레포 어디에도 없다.** 확장 방침은 "KAIT이 페이지 내용을 AI 모델 서비스로 보낼 수 있고, 그 부분은 KAIT 방침을 따른다"고 넘기므로, 그 방침이 공개돼 있어야 제출 문서가 완결된다(§8).

## 1. 이 폴더에 있는 것

| 파일 | 용도 |
|---|---|
| `README.md` | 이 체크리스트: 순서, 스토어별 절차, ID 처리, 근거표 |
| `forms.md` | 두 스토어의 개인정보·권한 양식에 붙여 넣을 답(영어)과 데이터 신고 체크 추천, 심사자 안내문 |
| `listing.en.md`, `listing.ko.md` | 목록 문구: 이름·짧은 설명(패키지 고정값), 자세한 설명, 카테고리, 검색어, 링크 칸 |
| `privacy-policy.en.md`, `privacy-policy.ko.md` | 확장 개인정보처리방침. 공개 웹 주소에 그대로 게시한다 |
| `images.md` | 두 스토어의 이미지 크기 요구와 찍을 장면 목록(2.0.0 화면) |
| `package_extension.py` | 업로드 zip 생성·검증 스크립트(표준 라이브러리만) |
| `dist/` | 스크립트 출력 폴더(`.gitignore`의 `dist/` 규칙으로 커밋되지 않는다). 옛 버전 zip(`kait-browser-connector-1.0.0.zip`)이 남아 있을 수 있다 — 올리는 것은 manifest 버전과 같은 이름의 zip이다 |

이 `store/` 폴더는 Desktop 판매 빌드에 실리지 않는다(`kait_desktop/package.json` extraResources 필터의 `!store`, `!store/**`). 확장 폴더를 "압축해제된 확장 프로그램 로드"로 쓸 때도 문제가 없다 — 단, 이 폴더에서 파이썬 모듈을 import해 `__pycache__`가 생기면 브라우저가 `_`로 시작하는 이름 때문에 로드를 거부한다. 스크립트는 항상 직접 실행한다(`kait_os_main/tests/test_browser_connector_store_package_contract.py`가 이 상태를 지킨다).

## 2. 순서

| # | 누가 | 할 일 | 막히는 것 |
|---|---|---|---|
| 1 | 코드 | ~~§5-A 승인 페이지를 "설치된 확장의 ID"로 열기~~ — 완료(2026-09-24) | 없음 |
| 2 | 코드 / 오너 | 자동 재연결 도우미 — 만들어 판매 빌드에 실었다(2026-09-24). 남은 것: 릴리스 서명에 `kait-browser-host.exe`를 포함(§8) | 없음 |
| 3 | 오너 | 계정: Edge Partner Center(등록비 없음), Chrome 웹 스토어 개발자(1회 등록비) | 없음 |
| 4 | 오너 | KAIT 본체 개인정보처리방침과 확장 방침(`privacy-policy.*.md`)을 공개 주소에 게시, 지원·홈페이지 주소 준비 | 없음 |
| 5 | 오너 | 스크린샷·홍보 타일·시연 영상(`images.md`) | 실제 페어링이 되는 빌드(개발판 Load unpacked로 된다) |
| 6 | 명령 | 업로드 zip 만들기(§3) | 2(권한 구성이 정해져야 zip이 정해진다) |
| 7 | 오너 | 두 스토어에 zip 업로드(아직 제출하지 않음) → 발급된 확장 ID 기록 | 3, 6 |
| 8 | 코드 | §5-B: ID를 브라우저별 핀 목록에 넣고 테스트 갱신, KAIT 빌드 배포 | 1, 7 |
| 9 | 오너 | 제출: Edge 먼저(공개 등재), Chrome은 비공개(Unlisted)로 병행 | 4, 5, 8 |
| 10 | 오너·코드 | 승인 뒤 할 일(§6) | 9 |

Chrome은 업로드 직후 대시보드에 항목 ID가 보인다(공식 "확장 ID 고정" 절차가 업로드만 하고 게시하지 않은 상태에서 ID를 확인하게 한다). Edge는 업로드 뒤 Extension overview에서 32자 CRX ID가 보이는지 확인한다. **인증 전에는 안 보인다면**, Edge는 인증 통과와 동시에 공개되므로 그 사이 스토어판 Edge 설치자는 연결되지 않는다. 그 경우 8번(ID 한 줄 + 테스트 1개)을 인증 통과 당일 바로 내보낼 준비를 해 둔다.

## 3. 업로드 zip 만들기

레포 루트에서:

```powershell
kait_os_main\venv\Scripts\python.exe -B kait_browser_extension\store\package_extension.py
```

검증만 하고 파일을 쓰지 않으려면 `--check`, 출력 폴더를 바꾸려면 `--out <폴더>`, 기계용 요약은 `--json`.

스크립트가 하는 일:

1. `manifest.json` 검사: MV3, 이름 75자·설명 132자 한도(`__MSG_...__`이면 `_locales`의 모든 언어 문구로), 버전 형식, 128px 아이콘과 각 아이콘의 실제 픽셀 크기, `script-src 'self'` 유지. `forms.md`가 정당화한 권한 6개(`JUSTIFIED_PERMISSIONS`) 밖의 권한이나 호스트 권한·콘텐츠 스크립트 등이 생기면 **실패**한다(문서를 먼저 고치라는 뜻).
2. 파일 모으기: 확장 폴더 전체에서 `package.json`, `test/`, `node_modules/`(Desktop 빌드도 빼는 것), `store/`, 점으로 시작하는 파일을 뺀다. `_`로 시작하는 이름은 `_locales`만 허용.
3. 참조 검사: manifest, HTML(`src`/`href`), CSS(`url()`), JS `import`가 가리키는 파일이 전부 들어 있는지, 인터넷에서 불러오는 것이 없는지.
4. `manifest.json` 사본에서 `"key"`를 **글자 그대로** 지운다(JSON을 다시 쓰지 않는다). 두 스토어 모두 `key`가 든 업로드를 거부하고 각자 ID를 발급한다. 지운 결과를 다시 읽어 원본에서 `key`만 빠졌는지 비교한다.
5. 고정된 순서·시각·속성으로 zip을 쓰고 다시 열어 모든 항목을 원본과 비교한다. 같은 소스면 같은 바이트가 나온다.

manifest 점검 결과 (`kait_browser_extension/manifest.json`, 2026-09-24):

| 필드 | 값 | 판정 |
|---|---|---|
| `manifest_version` | 3 | 통과 |
| `name` | KAIT Browser Connector (22자) | 통과(한도 75자). 두 스토어의 이름으로 그대로 쓰인다 |
| `short_name` | KAIT Connector (14자) | 경고만: Chrome 권장 12자 초과. 스토어 목록에는 안 쓰인다 |
| `default_locale` | `en` (`_locales/en`, `_locales/ko`) | 통과. 확장 화면·짧은 설명이 브라우저 언어를 따른다 |
| `description` | `__MSG_extDescription__` → en 113자, ko 65자 | 통과(Chrome 한도 132자). 두 스토어의 짧은 설명으로 그대로 쓰인다 |
| `version` | 2.0.0 | 통과 |
| `icons` | 16/32/48/128 PNG, 실제 픽셀 크기가 선언과 같음 | 통과 |
| `minimum_chrome_version` | 125 | 통과(Edge도 이 값을 읽는다) |
| `permissions` | `debugger`, `tabs`, `storage`, `tabGroups`, `nativeMessaging`, `alarms` | 여섯 다 `forms.md`에 정당화. `nativeMessaging`의 짝(도우미)은 판매 빌드에 실려 있다 |
| 호스트 권한·콘텐츠 스크립트·`web_accessible_resources`·`externally_connectable` | 없음 | 통과. 승인 페이지(`ui/connect.html`)는 `web_accessible_resources`에 넣지 않았다 — 웹 페이지가 그 페이지를 틀에 넣거나 열 수 없다 |
| `content_security_policy.extension_pages` | `script-src 'self'`, `connect-src ws://127.0.0.1:* ws://localhost:*` | 통과. 이 정책은 팝업·백그라운드 작업자·확장 페이지 전부에 걸린다(Chrome CSP 문서) |
| `key` | 있음(개발용 ID 고정용) | 폴더에는 남기고 업로드 zip에서만 뺀다 |
| `update_url` | 없음 | 통과(업데이트는 스토어가 맡는다) |

2026-09-24 실측 결과 (manifest 2.0.0, P4):

- `kait_browser_extension/store/dist/kait-browser-connector-2.0.0.zip` — 25개 파일, 73,922바이트, sha256 `d7c6e9b756f261ea87a38c3348b1bd903e3d244ad08656002328812f0c262552`(2026-09-25 슬라이스 D10 수정 라운드: 바닥선 `src/tab_rules.js`의 `KAIT_GROUP_TABS_ONLY`와 Edge 팝업 계보 `src/agent_group.js`의 늦은 `openerTabId` 재확인 반영. 그 전 판은 슬라이스 H 재시도의 `09c0cd25…`(73,272바이트)였고, 그때는 D10의 확장 변경이 아직 없었다. 확장 파일이 또 바뀌면 다시 만들어 이 줄을 고친다). 다른 출력 폴더로 한 번 더 만들어도 같은 해시.
- 내용: `manifest.json`, `_locales/`(2개), `icons/`(4개), `src/`(12개), `ui/`(6개). 파이썬 `zipfile`로 따로 풀어 원본과 비교: 24개는 바이트까지 같고 `manifest.json`만 다르다(1,394 → 989바이트, `key` 한 줄과 그 앞 쉼표만 빠짐, 나머지 값은 같음).
- 경고 2개(실패 아님): `short_name`(`KAIT Connector`, 14자)이 Chrome 권장 12자를 넘음 / `src/tab_rules.js`에 날 NUL 바이트 2개(정규식 안). 브라우저는 그대로 실행하지만 심사자 코드 뷰어가 이진 파일로 보일 수 있다(§8 선택).

양식 답의 글자 수(`forms.md`의 붙여 넣을 본문, 2026-09-24): Single purpose 516 · `debugger` 995(D10 문구, 2026-09-25) · `tabs` 784 · `tabGroups` 862 · `nativeMessaging` 763(도우미 반영 뒤) · `alarms` 258 · `storage` 641 · Host permissions 258 · Remote code 607 · 심사자 안내문 약 2,200(자리표시자 포함). `debugger`는 1,000자 제한설에 5자 남는다 — 더 늘리면 `(Browser.* and most Target.*)` 괄호부터 뺀다. Chrome 정당화 칸 1,000자 제한설(`forms.md` 오너 메모)이 맞아도 여섯 칸 모두 들어간다.

버전: 1.0.0 → 2.0.0은 slice P1-protocol-relay-extension에서 올렸다(제어 프로토콜 2, 권한 3개 추가, `_locales`). 2.0.0은 아직 어느 스토어에도 올린 적이 없으므로 첫 업로드 버전이다. 두 스토어 모두 다음 업로드는 이전보다 높은 `version`이어야 한다. 확장의 `manifest.json` `version` 한 곳만 올리면 Desktop에 실리는 폴더와 스토어 zip이 같은 버전이 된다(`test_browser_connector_store_package_contract.py`가 "스토어 zip = Desktop이 싣는 파일"을 고정한다). `kait_os_main/tests/test_user_chrome_relay_contract.py`가 manifest 버전 `2.0.0`을 단언하므로 버전을 올릴 때 그 줄도 같이 고친다.

## 4. 스토어별 제출 절차

### 4-1. Microsoft Edge 추가 기능 (먼저, 공개 등재)

계정: Microsoft 계정(MSA) → [Partner Center](https://partner.microsoft.com/dashboard/microsoftedge/public/login)의 Microsoft Edge 프로그램 등록. **등록비 없음.** 계정 유형(개인/회사)과 국가는 등록 후 바꿀 수 없다. 회사 계정은 권한 확인에 며칠~몇 주 걸리고 회사 승인자 연락처가 필요하다. 게시자 표시 이름은 50자 이내.

1. Create new extension → `dist/kait-browser-connector-<버전>.zip` 업로드 → 검증 통과 확인.
2. Extension overview에서 CRX ID(32자, a~p)가 보이면 기록(§5-B).
3. Availability → Visibility: **Public**(오너 결정). Markets: 기본값(전체) 또는 판매할 나라만.
   - Hidden은 검색·목록에서 빠지고 링크로만 설치된다. 문서에 명시된 전환 방향은 Public → Hidden이다.
4. Properties → Category: Productivity / Website / Support contact detail / Mature content 끔 (`listing.*.md` 링크 표).
5. Privacy → `forms.md`의 Single purpose, 권한 6칸, Remote code(No), Data usage 체크와 인증, Privacy policy URL.
6. Store listings → 기본 언어(영어) 행 Edit: Description(`listing.en.md`, 250자 이상), Extension logo(필수), 스크린샷·타일(선택), 검색어. **Add a language → 한국어** 행도 같은 방식으로(`listing.ko.md`). 이름은 패키지 값이라 두 언어 모두 "KAIT Browser Connector"이고, 짧은 설명은 `_locales`의 언어별 문구가 쓰인다.
7. Publish → Notes for certification에 `forms.md`의 심사자 안내문(자리 채운 것) → Publish.
8. 인증은 **최대 영업일 7일**. 통과하면 자동으로 게시되고 상태가 "In the Store"가 된다.

### 4-2. Chrome 웹 스토어 (비공개 Unlisted, 병행)

계정: Google 계정 → [개발자 등록](https://developer.chrome.com/docs/webstore/register), 개발자 약관 동의, **1회 등록비**(알려진 금액 US$5 — 공식 등록 문서에는 금액이 적혀 있지 않으므로 결제 화면에서 확인). 대시보드가 요구하는 계정 정보를 채운다.

1. Add new item → zip 업로드. **Package/대시보드의 항목 ID를 기록**(§5-B).
2. Store listing: 자세한 설명, 카테고리(Productivity → Workflow & Planning), 스토어 아이콘 128x128, 스크린샷 1장 이상, 작은 홍보 타일 440x280(필수), 홈페이지·지원 URL.
   - 1.0.0은 `_locales`가 없어 목록 언어가 하나뿐이었다. 2.0.0은 `default_locale` en과 `_locales/ko`가 있으므로 영어·한국어 목록을 따로 채울 수 있어야 한다(§9 목록 필드·현지화 문서). 업로드 뒤 대시보드에 한국어 칸이 실제로 보이는지 확인하고, 안 보이면 비공개 링크를 받을 고객 언어(추천 한국어, `listing.ko.md`) 하나로 간다.
3. Privacy: `forms.md` 그대로.
4. Distribution → Visibility: **Unlisted**("스토어에 목록을 만들지 않지만 URL을 아는 사람은 누구나 설치"). Private는 지정한 테스터만 설치 가능 — 판매용이 아니다. 지역: 전체 또는 판매 국가.
5. Test instructions: `forms.md`의 심사자 안내문.
6. Submit for review. "심사 후 자동 게시" 체크를 **끄는 것을 권한다** — 통과 후 30일 안에 원하는 때 수동 게시할 수 있어, ID가 들어간 KAIT 빌드가 먼저 나간 뒤 게시할 수 있다.
7. 심사: 대부분 며칠, 길면 몇 주. `debugger`처럼 강한 권한은 더 오래 볼 수 있다. 3주 넘게 대기면 개발자 지원에 문의.

### 4-3. 심사자가 기능을 확인하는 길 (두 스토어 공통, 제출 전 필수)

- 이 확장은 KAIT 없이 혼자서는 "Not connected to KAIT yet"만 보인다.
- KAIT은 확장 ID를 핀으로 고정한다. 첫 페어링은 그 브라우저의 핀 목록에 있는 ID만 받아들이고(허브 관문의 Origin 검사 `kait_os_main/services/browser/user_chrome_relay/hub_gate.py:64-65`, 티켓의 브라우저별 핀), 그 뒤 제어 채널과 세션 relay는 그 페어링의 확장 ID **하나**로만 열린다(`kait_os_main/services/browser/user_chrome_relay/hub.py:730`). 심사자가 zip을 압축 해제로 설치하면 `key`가 없으므로 ID가 달라지고, KAIT이 여는 승인 페이지가 그 브라우저에 없으며 연결도 거절된다.
- 그래서 준비할 것은 둘이다: ① `images.md`의 시연 영상(필수), ② §5-B(스토어 ID 핀)까지 들어간 KAIT 테스트 빌드 다운로드 주소와 테스트 계정(가능하면). §5-A는 이미 들어가 있다. 둘 다 `forms.md` 심사자 안내문의 자리에 넣는다. 안내문 3번(KAIT에서 무엇을 누르는지)은 **오너가 판매 빌드에서 직접 따라 해 보고** 채운다.

## 5. 확장 ID — 스토어마다 새로 나온다

- 두 스토어 모두 `key`가 든 업로드를 거부하므로(§9 출처) 업로드 zip에서는 `key`를 뺀다. 그러면 **Edge 스토어 ID ≠ Chrome 스토어 ID ≠ 개발용 ID** `ibpkalbndkegienjafocbcplhopfcipe`가 된다.
- 개발용 ID를 스토어에서도 유지하려면 그 ID를 만든 개인 키가 있어야 하는데, 레포에서 찾지 못했다. Microsoft Q&A에도 `key.pem` 방식으로 Chrome·Edge ID를 맞추려다 실패한 사례가 보고돼 있다. **ID가 셋이라는 전제로 간다.**
- 개발용 ID는 계속 받아들인다(`kait_os_main/services/browser/user_chrome.py:117`, `:192-205`) — Desktop에 실린 폴더를 압축 해제로 설치한 사용자는 스토어 등재 뒤에도 그대로 연결된다.
- 페어링 신뢰는 확장 ID에 묶인다(키 유도 입력과 `browser_connector_trusts.extension_id`). 같은 브라우저에서 개발판을 쓰다가 스토어판으로 바꾸면 ID가 바뀌므로 **한 번 다시 연결(승인)해야 한다**. 옛 페어링은 Studio에서 [연결 해제]한다.

### 5-A. 승인 페이지를 "설치된 확장의 ID"로 열기 — 완료 (2026-09-24 통합)

- `choose_connect_page(target)`(`kait_os_main/services/browser/user_chrome.py:269-312`)가 연결할 브라우저의 프로필을 **읽기 전용으로** 조사해(`find_extension_installs`, `read_last_used_profile` — `user_chrome_relay/extension_probe.py`) 승인 페이지의 ID와 프로필을 고른다. ① 운영자 env(`KAIT_BROWSER_CONNECTOR_<CHROME|EDGE>_EXTENSION_ID`)가 있으면 그것 ② 없으면 그 브라우저의 핀(`browser_connector_extension_ids`) 안에서 **설치돼 있고 꺼져 있지 않은 ID**를, 그것이 보이는 프로필에서(켜짐이 확인된 프로필 → 브라우저가 마지막으로 쓴 프로필 → 프로필 순서) ③ 아무것도 안 보이면 개발용 ID, 프로필은 브라우저가 고른다. 고른 프로필은 `--profile-directory`로 넘긴다. 프로필을 읽지 못하면(`OSError`) ③으로 돌아간다. 고른 ID는 항상 그 브라우저의 핀 안에 있다.
- 2.0.0에서도 같다: 첫 페어링의 승인 페이지(`connect.html#v=2&mode=pair…`)와 Studio [다시 연결]의 재연결 페이지(`mode=resume`, 그 페어링의 확장 ID·프로필)가 이 선택을 쓴다.
- 검증: `kait_os_main/tests/test_browser_connector_surface_integration_contract.py`(스토어판이 설치된 프로필에서 스토어 ID로 열림, 다른 브라우저 스토어 ID 무시, 꺼진 설치 제외, 마지막 사용 프로필, 운영자 ID 우선, 읽기 전용, 실제 `open_connect_page` 경로의 `--profile-directory`).

### 5-B. ID가 나온 날 (코드, 한 줄 + 테스트 1개)

`kait_os_main/services/browser/user_chrome.py:128-131`:

```python
PUBLISHED_BROWSER_CONNECTOR_EXTENSION_IDS: Mapping[str, frozenset[str]] = {
    BROWSER_FAMILY_CHROME: frozenset({"<Chrome 웹 스토어 항목 ID>"}),
    BROWSER_FAMILY_EDGE: frozenset({"<Edge 추가 기능 CRX ID>"}),
}
```

- **각 ID는 자기 브라우저 행에만** 넣는다. 첫 페어링은 그 브라우저의 핀만 받고, 신뢰가 생긴 뒤에는 그 신뢰의 ID 하나만 쓴다. 둘 다 넣으면 페어링에 대답할 수 있는 확장이 늘어 핀이 약해진다. 표시·도우미 `allowed_origins`용 합집합은 `all_browser_connector_extension_ids()`가 따로 만든다.
- 효과: Studio 상태 배지의 "설치됨" 조사도 같은 브라우저별 ID로 돈다(`kait_os_main/services/browser/runtime_availability.py`) — 스토어판 설치가 자동으로 "설치됨"으로 보이고, 승인 페이지도 §5-A가 그 ID로 연다.
- env로도 넣을 수 있다: `KAIT_BROWSER_CONNECTOR_CHROME_EXTENSION_IDS` / `KAIT_BROWSER_CONNECTOR_EDGE_EXTENSION_IDS`(쉼표 구분). 옛 이름 `KAIT_BROWSER_CONNECTOR_EXTENSION_IDS`는 **Chrome만** 뜻한다. 판매 빌드에는 코드의 표가 맞다(고객 PC에 env를 설정할 수 없다).
- **같이 고쳐야 하는 테스트 — 2026-09-24 P4 실측.** 가짜 스토어 ID를 두 행에 넣은 채(레포를 고치지 않고 scratchpad pytest 플러그인으로 `PUBLISHED_BROWSER_CONNECTOR_EXTENSION_IDS`만 바꿔서) 커넥터 관련 테스트 11개 파일(254개)을 돌렸다. 실패는 정확히 1개:
  - `kait_os_main/tests/test_user_chrome_edge_family_contract.py::test_the_shipped_folder_has_the_same_id_in_every_browser_by_default` — Chrome·Edge 핀이 {개발용 ID}뿐이라고 단언한다. 기대값을 {개발용 ID, **그 브라우저의** 스토어 ID}로 바꾸고, 다른 브라우저의 스토어 ID는 없어야 한다는 단언은 남긴다.
  - S5 때 목록에 있던 나머지 두 테스트는 P1·P2에서 다시 쓰이면서 가짜 ID를 넣어도 통과한다(그 이름의 연결 계약 테스트는 사라졌고, Edge 페어링 테스트는 스스로 핀을 정한다).
- 알려진 한계(선택): Edge에 **Chrome 웹 스토어판**을 설치한 사용자(Edge의 "다른 스토어의 확장 허용")는 Edge 핀에 Chrome 스토어 ID가 없으므로 연결이 거절된다. 권장: Edge 사용자에게는 Edge 추가 기능 링크만 안내한다. Chrome 스토어 ID를 Edge 행에도 넣으면 해결되지만 핀이 넓어진다 — 설계 결정(브라우저별 핀)을 바꾸는 일이라 오너 결정 사항이다.

## 6. 승인 뒤

- Studio 문구: 등재 전 최대치는 "설치 방법 보기"였다. 등재 후에는 "설치하기" = **스토어 상세 페이지를 여는 버튼**까지가 정직한 최대치다(추가 버튼과 권한 동의는 사람이 누른다). 상세 페이지 주소: Edge `https://microsoftedge.microsoft.com/addons/detail/<CRX ID>`, Chrome `https://chromewebstore.google.com/detail/<항목 ID>`. 지금 코드에는 이 주소를 둘 자리가 없다 — Studio 패널이 쓰려면 스토어 ID 표 옆에 주소(또는 ID로 주소를 조립하는 함수)가 필요하다(선택).
- Chrome 비공개 목록은 링크를 아는 사람만 설치한다. 링크는 KAIT 안내 화면·구매 안내 메일로만 준다.
- 업데이트: `manifest.json` 버전 올림 → zip 다시 만들기 → 두 스토어에 업로드. 스토어판은 브라우저가 자동 업데이트하고(`runtime.onUpdateAvailable` — 진행 중인 세션이 없을 때, 있으면 끝난 뒤 적용, `src/background.js:399-410`), Desktop에 실린 압축 해제판은 앱 업데이트와 함께 바뀐다. 압축 해제판은 브라우저가 옛 서비스 워커를 계속 돌릴 수 있어서 확장이 스스로 "새로고침 필요"(배지 `!`)를 알린다(`src/capabilities.js`).
- 확장이 새 권한·새 데이터 경로를 얻으면 `forms.md`, 두 방침, 목록 문구를 먼저 고친다. 스크립트와 계약 테스트가 그 전에는 패키지를 만들지 않는다.

## 7. 근거표 — 제출 문구의 모든 사실 → 코드

경로는 레포 루트 기준. 확장 파일은 `kait_browser_extension/` 아래. 줄 번호는 2026-09-24 P4 시점.

| 문구에 쓴 사실 | 근거 (file:line) |
|---|---|
| 승인 화면에는 코드, 할 수 있게 되는 일, [Allow]/[Deny]만 있고 탭 목록이 없다; 승인은 한 번 | `ui/connect.html:26-53`; `ui/connect.js:93-123`; 신뢰 저장 `src/connector.js:487-556`(키 확인 뒤에만 저장) |
| 6자리 코드를 양쪽에 보여 주고 사람이 비교한다 | `kait_os_main/services/browser/user_chrome_relay/hub_handshake.py:54`, `:120`(코드 생성); `src/connect_params.js:7`; `ui/connect.html:30` |
| 일회용 요청(티켓)과 확장 ID 핀 | `hub_handshake.py:123`(`PairingTickets`), `:227`(상수시간 비교); `kait_os_main/services/browser/user_chrome_relay/hub_gate.py:64-65`(Origin 핀); `src/connect_params.js:5` |
| 공유 키는 연결 위로 오가지 않는다; 다음 연결부터 KAIT이 먼저 증명하고, 그 뒤 모든 메시지에 서명 | `src/connector_crypto.js:108`(`deriveTrustKey`, ECDH+HKDF); `src/connector.js:450-484`(서버 증명 먼저, 틀리면 답하지 않음); `kait_os_main/services/browser/user_chrome_relay/connector_crypto.py`(같은 계산, 공유 벡터 `test/fixtures/connector_v2_vectors.json`) |
| 페어링 키는 내보낼 수 없는 키로 IndexedDB에 | `src/trust_store.js:55-101`; `src/connector_crypto.js:105-108`, `:153-154`(`extractable=false`) |
| KAIT 쪽 키는 사용자별 암호화로 DB에 | `kait_os_main/services/browser/connector_trust.py`(모듈 설명, `SecretEncryption.encrypt_secrets`); `kait_os_main/db_models/browser_connector_trust.py` |
| AI는 KAIT 그룹의 탭과, 그 탭들에서 열린 탭·창과 그것들이 다시 연 것(예: 로그인 팝업)에만 명령할 수 있다 | `src/relay_session.js:450-456`(`_requireTab`), `:458-468`(`_cdp`); 그룹 소속 = 공유 `src/agent_group.js:523-541`, `:564-593` |
| KAIT의 새 탭은 항상 그룹 안에, 창이 없으면 새 KAIT 창 | `src/relay_session.js:534-546`; `src/agent_group.js:419-444`, `:272-293`(`focused:false` 새 창 + 그룹) |
| 오너 탭을 그룹으로 옮기는 KAIT 요청은 없다(공유는 오너의 행동) | `src/relay_session.js:431-448`(요청 종류 6개: cdp/attach/detach/create_tab/close_tab/activate_tab); 오너 버튼만 옮김 `src/agent_group.js:471-486` |
| KAIT은 자기가 연 탭을 닫고, 오너가 넣은 탭은 옵션을 켰을 때만 | `src/relay_session.js:548-557`; 옵션 저장 `src/trust_store.js:183-190` |
| 탭 전환은 창의 포커스·상태를 바꾸지 않는다 | `src/relay_session.js:559-565` |
| 브라우저·확장·웹스토어·Edge 추가 기능 페이지는 공유할 탭으로 **고를 수 없다**(그룹에 들어와도 등록 안 됨, 팝업 버튼 거부) | `src/tab_rules.js:23-27`, `:46-61`; `src/relay_session.js:601-603`; `src/agent_group.js:475-477`, `:535-538` |
| KAIT이 무엇을 보내든 브라우저 전체 명령, 대부분의 `Target.*`, 디버거로 페이지 닫기·강제 종료, 다운로드 위치 변경, KAIT 그룹 밖 공유 탭(그룹 탭이 연 팝업 창과 그 팝업이 다시 여는 창)의 포커스 가장, 브라우저·확장 페이지로 이동·새 탭 열기를 거부. 포커스 가장은 KAIT 그룹의 탭(KAIT이 연 탭과 오너가 넣은 탭)에만 허용(오너 결정 D10) | `src/tab_rules.js:30`, `:35`, `:64-83`, `:100-119`; `src/relay_session.js:536-539` |
| 서비스 워커·공유 워커는 노출하지 않는다 | `src/relay_session.js:38`, `:666-674` |
| 그룹 밖 탭은 KAIT에 가지 않는다(그룹 탭에서 열린 탭·창과 그것들이 다시 연 것은 계보로 공유되므로 제외, 예: 로그인 팝업과 그 팝업이 여는 창); 브라우저의 탭 이벤트는 그룹 추적에만 | `src/agent_group.js:564-648`(팝업 계보 공유 `:587-590`, `openerTabId`를 늦게 채우는 팝업 창만 다시 읽기 `:595-624` — Edge 153 실측, 2026-09-25 D10); `src/relay_session.js:708-722`(공유된 탭만 주소·제목 전달); `src/background.js:365-374`. 목록·방침·양식·확장 승인 화면·Studio 안내가 이 예외를 해당 문장 안에 적는지는(보이지 않는다는 부정문과 그룹·창으로 한정하는 문장 둘 다) `kait_os_main/tests/test_browser_connector_store_package_contract.py`(`test_group_only_reach_is_stated_with_the_popup_window_exception_contract`)가 지킨다 |
| 팝업은 앞에 있는 탭의 주소만 본다(공유 여부 표시) | `ui/popup.js:139-140`; `src/background.js:226-243` |
| 브라우저 시작 때 탭 그룹 제목을 읽어 KAIT 그룹을 알아보고 "(끊김)"으로 표시, 자동 채택 없음 | `src/agent_group.js:31`, `:189-228`; 채택은 팝업 버튼 `:500-520` |
| 연결 때 확장 버전·능력·브라우저(UA·제품명·브랜드)·파일 URL 액세스·중지 여부를 알린다; 연결 중 도우미 응답 여부와 작업별 탭 수 | `src/connector.js:456-465`, `:700-708`, `:1219-1236`; `src/relay_session.js:295-315` |
| 제어 메시지에는 페이지 주소·제목이 없다 | `src/connector_protocol.js:15`(프로토콜 설명); `src/connector.js:1219-1236` |
| 같은 컴퓨터(127.0.0.1/localhost)의 KAIT으로만 연결 | `src/connect_params.js:16-34`; `src/connector_protocol.js:81-105`; `manifest.json:30-32`(CSP `connect-src`); 허브는 루프백에만 `kait_os_main/services/browser/user_chrome_relay/hub.py:169` |
| 도우미에게는 `watch`/`ping`만 보내고 루프백 주소·버전만 받는다 | `src/connector.js:135-284`(`NativeHost`, `:196`, `:231-252`) |
| 도우미가 없으면 KAIT에서 [다시 연결](승인 없음) | `src/connector.js:904-927`(`resume`); `kait_os_main/routers/viewport/browser_connector.py`(`POST /trusts/{trust_id}/resume`); 팝업 줄 `ui/popup.js:151`, `:156-162`(자동 재연결 켜짐/확인 중/도우미 없음/응답 없음) |
| 페어링이 있을 때 1분마다 KAIT을 다시 찾는다 | `src/background.js:321-323`, `:384-395` |
| 저장하는 것: 페어링 설명·중지 여부·옵션·KAIT 창 크기(local), KAIT 그룹과 탭 출처(session), 키(IndexedDB); 동기화 안 함 | `src/trust_store.js:16-21`; `src/background.js:48-50`; `src/agent_group.js:28`, `:137-152`, `:253`, `:268` |
| 자체 서버·분석·광고 없음, 인터넷 코드 실행 없음 | `manifest.json:9`, `:30-32`; 소스 전체의 네트워크 API·eval 금지 — `kait_os_main/tests/test_browser_connector_store_package_contract.py`가 고정 |
| 방문 기록·북마크·쿠키 API·다운로드·비밀번호 권한 없음 | `manifest.json:9` |
| KAIT 쪽은 기본값으로 쿠키 저장소 읽기·쓰기, 인터넷 사용 기록 삭제, 가상 보안 키를 거부하고 네트워크 이벤트의 쿠키 값을 지운다 | `kait_os_main/services/browser/user_chrome_relay/policy.py:53`, `:60-81`, `:160-167`, `:230`, `:324` |
| 파일 업로드는 KAIT의 업로드 규칙이 허용한 파일만, 파일 URL 액세스가 켜져 있을 때 | `src/background.js:114-122`; `ui/connect.js:68-71`; KAIT 쪽 사전 거부 `kait_os_main/services/browser/runtime_adapters/browser_use_upload_common.py:36` |
| KAIT이 내 컴퓨터에서 실행될 때만 연결된다 | `kait_os_main/services/browser/user_chrome.py:216-220`, `:672-675` |
| KAIT의 AI가 읽은 내용을 모델로 보낼 수 있다 | `kait_os_main/utcp/categories/ai_os_runtime/browser/browser.json:4`(브라우저 도구가 "model-viewable visual evidence"를 돌려준다) |
| 공유 탭에서 받은 파일은 브라우저 다운로드 폴더로 가고 KAIT은 받지 못한다 | `kait_os_main/core/viewport/slots/browser_use/session.py:365-372`; `kait_os_main/services/browser/asset_capture.py:685`; `src/tab_rules.js:30` |
| [중지]·디버깅 막대 [취소] = 전부 멈춤, 푸는 것은 팝업 [다시 허용]뿐 | `src/connector.js:930-957`; `src/background.js:355-364`; `src/relay_session.js:698-702`; `ui/popup.js:164-165` |
| KAIT 창·그룹을 닫으면 그 작업만 끝난다 | `src/agent_group.js:705-730`; `src/connector.js:1192-1202` |
| 연결 해제: 누른 쪽에서 바로 효력, 다른 쪽은 다음 연결에 지움, KAIT 묘비 90일 | `src/connector.js:969-1004`, `:1052-1060`; `kait_os_main/services/browser/user_chrome_relay/trust_store.py:41` |
| 60초 넘게 KAIT 응답이 없으면 스스로 끝낸다 | `src/connector_protocol.js:24-25`; `src/connector.js:568-577`; `src/protocol.js:16-17`; `src/relay_session.js:364-373` |
| 백그라운드 작업자가 다시 시작되면 잡고 있던 탭을 놓는다 | `src/background.js:301-312` |
| 작업 중에만 debugger를 붙이고 멈추면 뗀다 | `src/relay_session.js:470-507`, `:185-189`, `:240-251` |
| 작업 중 KAIT 탭이 잠들지 않게 하고 끝나면 오너 설정으로 되돌린다 | `src/agent_group.js:399-415` |
| Edge·Chrome 125 이상 | `manifest.json:8` |
| 확장 화면은 브라우저 언어(영어/한국어) | `_locales/en/messages.json`, `_locales/ko/messages.json`; `ui/i18n.js` |
| Edge IE 모드 탭은 쓸 수 없다 | `src/browser_brand.js:108` |
| 스토어 zip = Desktop이 싣는 파일, `key`만 뺀 manifest | `kait_desktop/package.json`(extraResources filter); `kait_os_main/tests/test_browser_connector_store_package_contract.py` |

**문구에 쓰지 않은 것(코드가 보장하지 않음):**

- 웹스토어 두 곳은 **이동 거부 대상이 아니다**. `navigationFloorRefusal`(`src/tab_rules.js:64-83`)은 스킴과 `about:`만 보고, `WEB_STORE_PREFIXES`는 `isShareableUrl`에서만 쓰인다. 공유 중인 탭이 웹스토어 주소로 바뀌어도 공유를 다시 판정하지 않는다(`src/agent_group.js:640-647`는 공유되지 않은 탭을 공유로 올리기만 한다). 그래서 모든 제출 문구는 웹스토어에 대해 "공유할 탭으로 고를 수 없다"까지만 말한다. 계약 테스트(`test_the_store_page_promises_match_what_the_extension_enforces_contract`)가 이 관계를 고정한다.
- **자동 재연결은 도우미와 함께만 쓴다.** 도우미가 있으면 KAIT 재시작 뒤 클릭·페이지 없이 다시 붙고, 없으면(지워졌거나 등록 실패) KAIT·브라우저 재시작 뒤 [다시 연결]이 필요하다(라이브 실측 둘 다 — `KAIT DOCS/KAIT_BROWSER_ARCHITECTURE.md` §6.10.14 검증; 도우미가 없을 때 Studio 행은 `waiting_extension`/`host_unregistered`, 자동 재연결 `helper_not_registered`). 계약 테스트(`test_the_store_documents_promise_automatic_reconnect_only_with_the_helper_contract`)가 조건 없는 "스스로 다시 연결" 문장을 막고, "KAIT와 함께 설치"류 문장은 판매 빌드가 도우미를 싣고 KAIT이 등록·언인스톨 정리를 할 때만 허용한다 — 확장 화면 문구(`_locales`)까지 본다.

코드가 아니라 **회사의 약속**인 문장(오너가 확인하고 책임지는 것): 판매·광고·신용평가에 쓰지 않는다는 문장(`privacy-policy.*.md` §5 둘째 문장), `forms.md`의 인증 체크박스 3개.

## 8. 남은 것 (분류)

선행 — 없으면 제출·판매가 성립하지 않는다:
- **도우미 exe 코드 서명.** 자동 재연결 도우미(`kait-browser-host.exe`)는 만들어 판매 빌드에 실었고(2026-09-24, 위 요약), 오너 결정 (a)대로 `nativeMessaging`을 유지한다. 남은 것은 서명이다: 릴리스의 `--sign` 경로는 electron-builder가 앱 안의 실행 파일을 서명하는 설정(`signAndEditExecutable`)에 기대므로, 실제 서명 빌드에서 `resources/browser_connector_host/kait-browser-host.exe`에 서명이 붙었는지 `signtool verify`로 한 번 확인해야 한다. 서명이 없으면 백신이 오탐할 수 있고, 그 경우 브라우저가 도우미를 못 띄워 Studio에 "자동 재연결: 안 됨 · 이 브라우저에서 도우미가 응답하지 않음"이 보인다(정직하게 드러남).
- KAIT 본체 개인정보처리방침 게시. 레포에 없다. 확장 방침이 페이지 내용의 AI 모델 서비스 전송을 그 방침에 넘기므로 필요하다. 한국 개인정보보호법상 처리위탁·국외이전(해외 AI 모델 서비스) 고지가 그 방침에 들어가야 하는지는 오너가 법무 확인.
- 심사자 확인 경로: 시연 영상(필수) + 가능하면 §5-B 반영 KAIT 테스트 빌드와 테스트 계정.
- §5-B: ID가 나온 날 한 줄 + 테스트 1개.

선택 — 방향이 갈린다(추천 포함):
- 데이터 신고 폭: 추천은 `forms.md` 표대로 넓게(코드상 반드시 4개 + 페이지 내용 따라 5개). 좁히려면 "권장" 줄만 뺀다.
- Chrome 목록 언어: 2.0.0은 두 언어가 가능해야 한다(§4-2). 대시보드에서 확인.
- 스토어 아이콘 여백: Chrome 권장(96x96 + 16px 투명 여백)에 맞춘 128px 아이콘과 Edge 권장 300x300 로고를 디자이너가 만들면 목록에서 덜 커 보인다. 지금 것도 규격 최소치는 충족.
- `short_name` 14자 → 12자 이하(예: `KAIT`): 권장 사항이라 제출과 무관.
- `src/tab_rules.js:68`의 날 NUL 바이트 2개를 `\x00` 이스케이프로 바꾸기: 정규식 의미는 같다. 확장 소스 변경이라 이번 범위에서 손대지 않았다.
- 웹스토어 페이지 보호를 "고를 수 없음"에서 "이동도 거부 + 공유 뒤 재검사"로 넓히기(확장 동작 변경): `navigationFloorRefusal`에 `WEB_STORE_PREFIXES` 검사를 넣으면 `Page.navigate`와 새 탭 열기가 함께 막히고, 그룹 탭이 공유 불가 주소로 바뀔 때 공유를 내리면 공유 뒤 이동까지 막힌다. **추천: 첫 제출 전에 넣기** — 나중에 넣으면 버전을 올려 두 스토어 심사를 다시 받아야 한다. 넣은 뒤에는 위 계약 테스트가 알려 주는 대로 문구를 넓힐 수 있다.

관측 — 지금 손댈 일은 아니다:
- `debugger` + 전체 사이트 접근 경고를 가진 확장이 두 스토어에 이미 등재된 선례가 있다(이 PC Edge에 스토어로 설치된 ChatGPT 확장: `debugger`·`nativeMessaging`·`tabGroups`·`alarms`·`tabs`·`storage` 포함). 그래도 심사가 길어질 수 있다. 2.0.0은 권한 경고가 둘 늘었다("View and manage your tab groups", "Communicate with cooperating native applications").
- 오너가 직접 만든 탭 그룹 이름이 우연히 "KAIT (…)" 꼴(예: "KAIT (업무)")이면 브라우저 재시작 뒤 확장이 그 그룹을 "KAIT (끊김)"으로 바꾼다(`src/agent_group.js:31`, `:217-225`). 제목 꼴만 보고 판정하기 때문이다. 자동 채택은 하지 않는다.
- Google Chrome은 다른 탭 그룹처럼 KAIT 그룹도 저장·동기화할 수 있다(확장이 요청하지 않음). 방침 §3에 고지했다. Edge 동작은 수동 확인 항목.
- `dist/`에 1.0.0 zip이 남아 있다(무시 대상 폴더라 커밋되지 않는다). 올릴 때 이름의 버전을 확인한다.
- S5 때 적었던 "`test_logs_never_contain_tokens_or_page_data`가 다른 파일 뒤에 돌면 실패" 관측은 2026-09-24 P4에서 두 순서(`connection`→`relay`, `edge_family`→`relay`)로 다시 돌려 재현되지 않았다(각각 54·75개 통과). 목록에서 뺐다.

## 9. 출처 (2026-09-24 확인)

- Edge 게시 절차·필드·크기·인증 기간: https://learn.microsoft.com/en-us/microsoft-edge/extensions/publish/publish-extension
- Edge 개발자 등록(등록비 없음, 계정 유형): https://learn.microsoft.com/en-us/microsoft-edge/extensions/publish/create-dev-account
- Edge 업로드에서 `key` 거부, `key.pem`으로 ID 맞추기 실패 사례: https://learn.microsoft.com/en-us/answers/questions/1411624/how-can-i-ensure-that-the-extension-id-remains-the
- Chrome 첫 업로드에서 `key` 거부: https://groups.google.com/a/chromium.org/g/chromium-extensions/c/x_NBS6_-NKs
- Chrome `key`와 ID 고정 절차: https://developer.chrome.com/docs/extensions/reference/manifest/key
- Chrome 등록비: https://developer.chrome.com/docs/webstore/register
- Chrome 게시 절차·지연 게시(30일): https://developer.chrome.com/docs/webstore/publish
- Chrome 공개 범위(Public/Unlisted/Private): https://developer.chrome.com/docs/webstore/cws-dashboard-distribution
- Chrome 목록 필드·현지화: https://developer.chrome.com/docs/webstore/cws-dashboard-listing
- Chrome 이미지 크기: https://developer.chrome.com/docs/webstore/images
- Chrome 개인정보 탭: https://developer.chrome.com/docs/webstore/cws-dashboard-privacy
- Chrome 사용자 데이터 FAQ(로컬 처리도 신고 대상): https://developer.chrome.com/docs/webstore/program-policies/user-data-faq
- Chrome MV3 원격 코드 요건(Debugger API 예외): https://developer.chrome.com/docs/webstore/program-policies/mv3-requirements
- Chrome 심사 기간: https://developer.chrome.com/docs/webstore/review-process
- Chrome 권한 경고 문구: https://developer.chrome.com/docs/extensions/reference/permissions-list
- Chrome `extension_pages` CSP 적용 범위(백그라운드 작업자 포함): https://developer.chrome.com/docs/extensions/reference/manifest/content-security-policy
- 2.0.0 설계 때 확인한 것(설계 문서 §0, 2026-09-24): MV3 서비스 워커 수명(connectNative·WebSocket·debugger 세션이 워커를 살려 둠, alarms 최소 30초) https://developer.chrome.com/docs/extensions/develop/concepts/service-workers/lifecycle · 네이티브 메시징 https://developer.chrome.com/docs/extensions/develop/concepts/native-messaging · Edge의 확장 API 지원표(`tabGroups`·`debugger`·`alarms`) https://learn.microsoft.com/en-us/microsoft-edge/extensions/developer-guide/api-support
