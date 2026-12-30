# Store form answers: KAIT Browser Connector 2.0.0

> 이 파일은 두 스토어의 개인정보·권한 양식에 **그대로 붙여 넣을 답**이다. 심사자가 읽으므로 붙여 넣을 본문은 영어다.
> 각 답 아래 `> 오너 메모`는 오너가 무엇을 제출하는지 이해하기 위한 설명이고 붙여 넣지 않는다.
> 모든 사실의 코드 근거(file:line)는 [README.md §7 근거표](README.md#7-근거표--제출-문구의-모든-사실--코드)에 있다.
> `{{...}}`는 오너가 채울 자리다. 채우지 않은 채 제출하지 않는다.

어디에 넣는가:

| 답 | Microsoft Edge (Partner Center) | Chrome Web Store (개발자 대시보드) |
|---|---|---|
| Single purpose | Privacy → Single Purpose Description | Privacy → Single purpose description |
| Permission justification | Privacy → Permission justification (권한마다 한 칸) | Privacy → Permission justification (권한마다 한 칸) |
| Remote code | Privacy → Are you using remote code? | Privacy → Are you using remote code? |
| Data usage | Privacy → Data usage (체크박스 + 인증) | Privacy → Data usage (체크박스 + 인증) |
| Privacy policy URL | Privacy → Privacy Policy URL | Privacy → Privacy policy URL |
| Reviewer notes | Publish → Notes for certification | Test instructions 탭 |

---

## Single purpose

```text
Lets the KAIT app running on the same computer read and operate browser tabs inside its own "KAIT" tab group (and the tabs and windows those tabs open, and whatever those open in turn, such as a sign-in pop-up), after the user approves a pairing once on the extension's own page. KAIT cannot see tabs outside that group, other than tabs and windows opened from its tabs and whatever those open in turn, such as sign-in pop-ups; the user shares a tab by putting it into the group. The extension has no other function.
```

> 오너 메모: "한 가지 목적"을 좁게 쓴다. 확장은 KAIT 앱의 브라우저 쪽 반쪽이고, 그 밖의 기능(광고, 검색 변경, 새 탭 교체 등)은 없다. 2.0.0부터 승인은 한 번이고(페어링 신뢰), AI는 자기 창의 "KAIT" 탭 그룹과, 그 그룹의 탭에서 열린 탭·창과 그것들이 다시 연 것(예: 로그인 팝업, 그 팝업이 여는 2단계 인증 창)에서만 일한다. 다른 창의 탭은 그룹에 넣을 수 없어서 계보로 공유되고, 계보는 팝업을 거쳐서도 이어진다(`src/agent_group.js` `handleTabCreated`는 공유된 모든 탭 가운데서 opener를 찾는다) — 그래서 양식 답마다(목적, `debugger`, `tabs`, `tabGroups`, Host permissions, 심사자 안내 5번) 같은 문장 안에 "그것들이 다시 연 것"까지 밝힌다.

---

## Permission justification

### `debugger`

```text
KAIT works in the tabs of its own "KAIT" tab group by sending Chrome DevTools Protocol commands through chrome.debugger: read, click, type, scroll, navigate and capture. The extension attaches the debugger only to tabs in the KAIT group (tabs KAIT opened or the user put there) and to what those open in turn, such as a sign-in pop-up, and only while the KAIT app on this computer runs a task; it detaches when the task ends, when the user stops KAIT, removes a tab from the group, disconnects, or presses Cancel on the debugging bar. Whatever the app sends, the extension itself refuses browser-level commands (Browser.* and most Target.*), closing or crashing the page, changing the download directory, faking focus outside the KAIT group, and navigating or opening tabs to browser or extension pages. Browser pages, extension pages, the Chrome Web Store and Microsoft Edge Add-ons cannot be selected for sharing. While attached, the browser shows its own "started debugging this browser" bar.
```

> 오너 메모: 설치 때 사용자에게 뜨는 경고는 "Access the page debugger backend" + "Read and change all your data on all websites"다(Chrome 권한 목록 기준). 호스트 권한을 따로 요청하지 않아도 debugger 권한 자체가 이 경고를 띄운다. 그래서 목록 설명(listing)에서도 이 두 줄이 왜 뜨는지 먼저 말한다.
>
> 오너 메모: 웹스토어(Chrome 웹 스토어, Edge 추가 기능) 페이지는 **공유할 탭으로 고를 수 없다**는 것까지만 코드가 보장한다. 이미 공유 중인 탭을 KAIT이 그 주소로 이동시키는 것은 확장이 막지 않는다(`src/tab_rules.js`의 이동 검사는 스킴만 본다). 그래서 이동 거부 목록에는 브라우저·확장 페이지만 적었다. 웹스토어 이동까지 막으려면 확장 동작을 바꿔야 한다([README §8](README.md#8-남은-것-분류)).
>
> 오너 메모: Chrome 대시보드의 정당화 칸은 1,000자 제한이라는 제3자 제출 기록이 있다(https://github.com/SRjoeee/ReadarXiv/pull/245, 호스트 권한 칸 기준). 공식 문서로는 확인하지 못했으므로, 붙여 넣을 때 잘리면 `(Browser.* and most Target.*)` 괄호부터 뺀다(뜻은 "browser-level commands"에 남는다). 각 답의 글자 수는 [README §3](README.md#3-업로드-zip-만들기) 표에 있다.
>
> 오너 메모: "faking focus outside the KAIT group"은 `src/tab_rules.js`의 `KAIT_GROUP_TABS_ONLY`다. `Emulation.setFocusEmulationEnabled`는 KAIT 그룹의 탭(KAIT이 연 탭과 오너가 넣은 탭)에만 허용되고, 그룹 밖의 공유 탭(그룹 탭이 연 팝업 창과 그 팝업이 다시 여는 창)에는 거부된다(오너 결정 D10, 2026-09-24). 개인정보 처리방침 1절 '확장 프로그램이 스스로 지키는 한계'도 같은 규칙을 적는다. 이 문장과 방침, `src/tab_rules.js`는 `kait_os_main/tests/test_browser_connector_store_package_contract.py`(`test_the_store_documents_state_the_focus_rule_the_extension_floor_enforces_contract`)와 `kait_os_main/tests/test_user_chrome_focus_emulation_contract.py`가 함께 묶는다. 이 규칙을 바꾸면 방침 문구가 바뀌므로 오너가 확인한다.

### `tabs`

```text
Used to open new tabs inside the KAIT window for the KAIT app, to close the tabs KAIT opened (and a tab the user shared, only if the user turned on that option in the popup), to switch between the KAIT group's tabs, to keep the KAIT group's tabs from being put to sleep while a task runs (the user's setting is restored afterwards), to move a tab into the KAIT window when the user presses "Send this tab to the KAIT window" in the toolbar popup, to show in that popup whether the tab in front is shared, and to tell the KAIT app the address and title of the KAIT group's tabs as they change. The KAIT app never receives information about tabs outside the KAIT group, other than tabs and windows opened from the group's tabs and whatever those open in turn (such as a sign-in pop-up).
```

> 오너 메모: 설치 경고는 "Read your browsing history"다. 실제로 확장이 읽는 것은 **열려 있는 탭의 제목·주소**이고 방문 기록(history) API 권한은 없다. 2.0.0부터 승인 화면에는 탭 목록이 없다. 브라우저는 모든 탭의 열림·바뀜·닫힘 이벤트를 서비스 워커에 보내지만, 확장은 그것을 그룹 소속 추적에만 쓰고, 그룹 탭에서 열린 탭·창과 그것들이 다시 연 것(계보로 공유, 예: 로그인 팝업)을 제외하면 그룹 밖 탭의 주소·제목을 KAIT에 보내지 않는다(`src/agent_group.js` `handleTabCreated`/`handleTabUpdated`, `src/relay_session.js` `handleTabUpdated`는 공유된 탭만).

### `tabGroups`

```text
The KAIT app works only in a tab group of its own and in the tabs and windows opened from the group's tabs and whatever those open in turn, such as a sign-in pop-up (a tab in another window cannot join the group, so it is shared through the tab that opened it). The extension creates that group (in a new, unfocused window), keeps its title and color as a visible indicator ("KAIT · <task>" in blue while it works, grey while it rests), and uses group membership as the user's sharing choice: a tab the user drags into the group is shared, a tab dragged out is no longer shared. When the browser starts, the extension reads the titles of the open tab groups only to recognize its own groups from before the restart (titles of the form it writes, "KAIT · …" or "KAIT (…)"); it marks those "KAIT (disconnected)" and reuses one only when the user asks in the popup.
```

> 오너 메모: 설치 경고는 "View and manage your tab groups"다(스토어에 등재된 ChatGPT 확장의 같은 권한 경고 실측). 시작할 때 그룹 제목을 읽는 코드는 `src/agent_group.js` `restore()`(`KAIT_GROUP_TITLE`)다. 오너가 직접 만든 그룹 이름이 우연히 "KAIT (…)" 꼴이면 브라우저 재시작 뒤 "KAIT (끊김)"으로 바뀐다 — 알려진 한계로 README §8 관측에 적었다.

### `nativeMessaging`

```text
KAIT for Windows installs a small helper program for the current user (native messaging host "com.kait.browser_connector") the first time the user connects a browser. The extension connects to it only to learn on which 127.0.0.1 port the KAIT app is listening, so an approved browser reconnects by itself after KAIT or the browser restarts while the helper is installed. The extension sends the helper only "watch" and "ping" requests and accepts from it only loopback addresses and version information; no page content and no keys pass through it. The connection to KAIT itself is then authenticated with the pairing key the user approved. Without the helper (for example after it was removed), the user reconnects from KAIT's browser settings (no new approval).
```

> 오너 메모: 설치 경고는 "Communicate with cooperating native applications"다. 도우미는 2026-09-24에 만들어 판매 빌드에 실었다: Rust 단일 exe `kait-browser-host.exe`(`kait_rust_tools/crates/browser-connector-host`), Desktop 패키지 extraResources `browser_connector_host/`, 첫 연결 때 HKCU 등록과 엔진 시작 때 자가 수리(`kait_os_main/services/browser/connector_host_registration.py`), NSIS 언인스톨 정리(`kait_desktop/scripts/windows-file-associations.ts`). 확장 쪽 사실(보내는 것은 `watch`/`ping`뿐, 받는 것은 루프백 주소와 버전뿐 — `src/connector.js` `NativeHost`)만 단정하고, "설치돼 있는 동안" 조건은 도우미가 지워진 경우를 위해 남겼다. 남은 일: exe 코드 서명(서명이 없으면 백신 오탐 가능 — README §8).

### `alarms`

```text
While the browser holds at least one approved pairing, a once-a-minute alarm lets the extension look for the KAIT app again (through the helper above) after its background worker was suspended, so an approved browser reconnects without asking the user again.
```

### `storage`

```text
chrome.storage.local keeps, on this device only: the description of each approved pairing (an identifier, which KAIT installation it belongs to, a masked account hint, the browser name, when it was created and last used, and whether a disconnect is still waiting to reach KAIT), whether the user stopped KAIT, the "let KAIT close tabs I shared" option and the size of the KAIT window. chrome.storage.session keeps, while the browser runs, which tab groups are KAIT's and which of their tabs KAIT opened. The pairing key itself is a non-exportable key in the extension's IndexedDB. Nothing about page content is stored, and nothing is synced.
```

---

## Host permissions

```text
None. The manifest requests no host permissions and no content scripts; the extension acts only through chrome.debugger on the tabs of its KAIT tab group and on the tabs and windows opened from them and whatever those open in turn (such as a sign-in pop-up).
```

> 오너 메모: Chrome 대시보드는 호스트 권한이 없으면 이 칸을 묻지 않는다. 물으면 위 문장을 쓴다.

---

## Remote code

선택: **No, I am not using remote code.**

Justification (칸이 있으면):

```text
Manifest V3. Every script is an ES module inside the package; the extension-page Content Security Policy is script-src 'self'; the extension never uses eval, new Function or remote imports. Its only network connection is a WebSocket to the KAIT app on 127.0.0.1 / localhost. Commands KAIT sends over it are Chrome DevTools Protocol commands executed through the Debugger API on the tabs of the KAIT tab group (the Chrome Web Store's Manifest V3 requirements list the Debugger API as an allowed way to execute such logic); they are checked against the extension's own rules before they reach chrome.debugger.
```

> 오너 메모: Remote code 답의 "only network connection"은 확장 서비스 워커·페이지의 네트워크 연결을 말한다. 네이티브 메시징 도우미(`nativeMessaging` 절)는 네트워크가 아니라 브라우저가 띄우는 로컬 프로세스와의 표준 입출력이고, 거기서 받는 것은 주소와 버전뿐이다(코드를 받지 않는다).
>
> 오너 메모: KAIT은 KAIT 그룹의 탭 안에서 페이지 JavaScript를 실행할 수 있다(CDP `Runtime.evaluate`). 이것은 확장 코드가 아니라 **Debugger API로 웹 페이지 안에서** 실행된다. Chrome 웹스토어 MV3 요건은 원격 로직 실행이 허용되는 API로 Debugger API와 User Scripts API 둘을 명시한다. 그래서 답은 "No"이고, 숨기지 않기 위해 위 문장에 그 사실을 적었다.

---

## Data usage

두 스토어 모두 "로컬에서만 처리해도 신고 대상"이다(Chrome 웹스토어 User Data FAQ: 사용자 기기에서만 처리·저장되고 외부 서버로 가지 않아도 공개해야 한다). 아래 "공유 탭"은 2.0.0에서 KAIT 그룹의 탭 전부(KAIT이 연 탭, 오너가 넣은 탭)와 그 탭들에서 열린 탭·창, 그리고 그것들이 다시 연 것(예: 로그인 팝업)을 뜻한다. 확장은 공유 탭의 페이지 내용을 **같은 컴퓨터의 KAIT 앱으로 보내고**, KAIT 앱은 오너가 요청한 일을 하기 위해 그 내용을 **KAIT에 설정된 AI 모델 서비스로 보낼 수 있다**. 그래서 신고는 넓게 한다.

| 범주 (대시보드 표기) | 체크 | 근거 |
|---|---|---|
| Website content | ☑ 반드시 | 공유 탭의 페이지를 읽는 것이 기능의 본체다. |
| Web history | ☑ 반드시 | 공유 탭의 주소·제목이 바뀔 때마다 KAIT으로 간다. |
| User activity | ☑ 반드시 | 공유 탭의 네트워크 이벤트(요청·응답)가 debugger 이벤트로 KAIT에 전달될 수 있다(스토어 예시의 "network monitoring"). |
| Authentication information | ☑ 반드시(보수적) | 공유 탭의 네트워크 이벤트에 Cookie/Set-Cookie 헤더가 실린 채로 확장 → 같은 컴퓨터의 KAIT relay까지는 간다. relay가 기본값으로 쿠키 값을 지우고 쿠키 저장소 읽기·쓰기를 거절한 뒤에야 AI 쪽으로 넘기지만, 확장이 그 헤더를 **다루기는** 한다. 오너가 시킨 로그인 입력도 이 탭에서 일어난다. |
| Personally identifiable information | ☑ 권장 | 확장이 골라 읽지는 않는다. 그러나 공유한 탭이 메일·계정 페이지면 그 내용이 곧 이 범주다. |
| Personal communications | ☑ 권장 | 같은 이유(공유한 탭이 메일·메신저일 때). |
| Financial and payment information | ☑ 권장 | 같은 이유(공유한 탭이 은행·결제 페이지일 때). |
| Health information | ☑ 권장 | 같은 이유(공유한 탭이 병원·건강 서비스일 때). |
| Location | ☑ 권장 | 확장에는 위치 권한도 위치 API 호출도 없다. 공유한 페이지에 주소·지역이 보이면 그 내용으로만 들어온다. |

> 오너 메모 — 왜 "권장"까지 체크하나: 확장은 페이지 내용을 범주별로 거르지 않는다. 좁게 신고하면 "실제 동작과 신고가 다르다"는 사유로 반려·삭제될 수 있고(두 스토어 모두 불일치를 정책 위반으로 본다), 넓게 신고해서 생기는 불이익은 목록에 표시되는 문구뿐이다. 좁게 가고 싶다면 이 표의 "권장" 줄만 빼는 것이 오너의 선택이고, 그 경우에도 "반드시" 네 줄은 빼면 안 된다.

인증(certify) 체크박스 — 세 개 모두 체크:

- I do not sell or transfer user data to third parties, outside of the approved use cases.
- I do not use or transfer user data for purposes that are unrelated to my item's single purpose.
- I do not use or transfer user data to determine creditworthiness or for lending purposes.

> 오너 메모: 이 셋은 **코드가 아니라 회사의 약속**이다. 확장 자체는 같은 컴퓨터의 KAIT 말고는 아무 데도 보내지 않는다(코드 근거 있음). 하지만 KAIT 앱이 페이지 내용을 AI 모델 서비스로 보내는 것은 "사용자가 시킨 일을 하기 위한 전송"이어야 하고, 그 모델 서비스 약관(학습 미사용 등)과 KAIT 본체 개인정보처리방침이 이 약속과 맞는지 **오너가 확인하고** 체크한다.

Privacy policy URL: `{{EXTENSION_PRIVACY_POLICY_URL}}` — [privacy-policy.en.md](privacy-policy.en.md) / [privacy-policy.ko.md](privacy-policy.ko.md)를 공개 웹 주소에 게시한 것.

---

## Reviewer notes (Edge: Notes for certification / Chrome: Test instructions)

```text
This extension is the browser half of the KAIT desktop app; on its own it only shows "Not connected".

Why an unpacked copy cannot pair: KAIT opens the approval page at this store item's extension id and accepts a connection only from that id (the id is pinned so that another installed extension cannot answer the one-time pairing request). A copy loaded unpacked from the uploaded package gets a different id, so the approval page KAIT opens does not exist in that browser, and a connection attempt from that copy is refused. Please test with the store-installed item, or see the demo video.

End-to-end test:
1. Install KAIT for Windows from {{KAIT_DOWNLOAD_URL}} and sign in with {{TEST_ACCOUNT_EMAIL}} / {{TEST_ACCOUNT_PASSWORD}}.
2. Install this item in Microsoft Edge or Google Chrome (version 125 or later) on the same computer.
3. {{STEPS_IN_KAIT_TO_START_A_TASK_THAT_USES_THE_OWNER_BROWSER}}
4. KAIT opens this extension's approval page in the browser and shows a 6-character pairing code. Check that the page shows the same code and press "Allow". This is asked only once.
5. KAIT opens its own window with a tab group named "KAIT · ..." and works only there and in the tabs and windows opened from its tabs and whatever those open in turn (such as a sign-in pop-up); the browser shows "KAIT Browser Connector started debugging this browser". Drag any other tab into the KAIT group to share it; drag it out to unshare it. "Stop KAIT" in the toolbar popup, or Cancel on the browser's bar, stops KAIT until you allow it again in the popup. Closing the KAIT window ends only that task. "Disconnect this browser" ends the pairing at once; KAIT deletes its copy when the two next connect.
6. Start another task in KAIT: it runs without a new approval. After KAIT or the browser restarts, the connection comes back without a new approval (automatically through KAIT's reconnect helper, which KAIT for Windows installs at the first connection; otherwise with Reconnect in KAIT's browser settings).

Without KAIT: the toolbar popup says "Not connected to KAIT yet"; opening ui/connect.html directly shows "This page was opened without a connection request."

Demo video (full flow): {{DEMO_VIDEO_URL}}
Support: {{SUPPORT_EMAIL}}
```

> 오너 메모: 3번은 오너가 **실제 판매 빌드에서 직접 따라 해 보고** 채운다(설계 문서 추정으로 채우지 않는다). 코드상 경로는 Studio 커넥터 → 브라우저 → 설정 탭의 "내 브라우저" 줄 [연결](`kait_studio/src/components/connectors/BrowserConnectorPanel.tsx`, `POST /api/v1/viewport/browser/connector/pair`)이고, AI가 `browser.open(runtime='user_chrome')`을 처음 부를 때도 같은 승인 화면이 한 번 열린다. 6번의 "자동" 부분은 도우미를 실은 Windows 판매 빌드에서 참이다(2026-09-24: 첫 연결 때 등록, 일회용 프로필 라이브에서 KAIT 재시작 뒤 클릭·페이지 없이 재연결 확인 — `KAIT DOCS/KAIT_BROWSER_ARCHITECTURE.md` §6.10.14). 도우미가 지워졌으면 괄호의 뒷부분([다시 연결])이 적용된다. 심사자가 스토어판을 설치해도 KAIT이 그 ID를 모르면 페어링이 안 된다 — README §5의 작업(연결 페이지 ID 고르기 — 2026-09-24 들어감 — 와 스토어 ID 핀 §5-B)이 둘 다 들어간 KAIT 빌드를 `{{KAIT_DOWNLOAD_URL}}`로 줘야 한다. 그게 준비되지 않았으면 시연 영상이 유일한 확인 수단이므로 영상은 필수로 준비한다.
