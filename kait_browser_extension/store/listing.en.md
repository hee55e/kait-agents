# Store listing (English): KAIT Browser Connector

> 영어 목록 문구. Edge는 기본 언어 목록에, Chrome 웹 스토어는 목록 언어를 영어로 고를 때 쓴다.
> 모든 문장은 README.md §7 근거표의 코드로 확인했다. 문구를 바꿀 때는 그 표의 근거도 같이 확인한다.
> `{{...}}`는 오너가 채울 자리다.

## Fixed by the package (not editable in the store forms)

| Field | Value | Source |
|---|---|---|
| Name | KAIT Browser Connector | `manifest.json` `name` |
| Short description / summary | Lets KAIT work in its own tab group in your browser, signed in as you. Approve once; stop or disconnect any time. | `_locales/en/messages.json` `extDescription` (113 characters; Chrome Web Store limit 132; `manifest.json` `description` is `__MSG_extDescription__`) |
| Icon | `icons/icon128.png` (128x128) | `manifest.json` `icons` |

## Category

- Microsoft Edge Add-ons: **Productivity**
- Chrome Web Store: **Productivity → Workflow & Planning** (alternative: Productivity → Tools)

## Detailed description

Edge requires 250 to 10,000 characters per language. Paste as plain text.

```text
KAIT Browser Connector lets the KAIT app on your computer work in your browser, in a tab group of its own, using the accounts you are already signed in to. It is the browser half of KAIT: without the KAIT app running on the same computer, it does nothing.

How it works
1. In KAIT, press Connect in the browser settings (or start a task that uses your own browser). KAIT opens this extension's approval page in Microsoft Edge or Google Chrome and shows a 6-character pairing code.
2. Check that the approval page shows the same code and choose "Allow" (or "Deny"). You approve only once; KAIT does not ask again in this browser. KAIT for Windows installs its small reconnect helper when you first connect. With the helper, the browser reconnects to KAIT by itself whenever KAIT runs; without it, press Reconnect in KAIT's browser settings after KAIT or the browser restarts (no new approval).
3. For each task KAIT opens its own window with a tab group named "KAIT", and reads, clicks, types and navigates there. Your other tabs and windows stay invisible to it, except tabs and windows opened from the group's tabs and whatever those open in turn, such as a sign-in pop-up. To let KAIT use one of your tabs, drag it into the KAIT group, or use "Send this tab to the KAIT window" in the toolbar popup; drag it out to take it back.
4. While KAIT works, your browser shows its "started debugging this browser" bar. Press Cancel on it, or "Stop KAIT" in the toolbar popup, to stop KAIT at once; only you can allow it again.

You stay in control
- Nothing is connected until you approve it, and KAIT sees only the tabs in its own group and the tabs and windows opened from them and whatever those open in turn (such as a sign-in pop-up).
- KAIT may close the tabs it opened. It closes a tab you put into its group only if you turn that option on.
- Browser pages, extension pages, the Chrome Web Store and Edge Add-ons cannot be selected for sharing, and the extension refuses to send a shared tab to browser or extension pages. Whatever KAIT sends, the extension also refuses browser-level commands, closing or crashing a page through the debugger, and changing where your downloads go.
- Closing the KAIT window or its tab group ends that task only.
- "Disconnect this browser" in the popup, or Disconnect in KAIT, ends the pairing at once; the other side deletes its copy when the two next connect.
- The extension talks only to KAIT on this computer (127.0.0.1). It has no server of its own, runs no code from the internet and shows no ads.

Why the browser asks for these permissions
- "Access the page debugger backend" and "Read and change all your data on all websites" come from the debugger permission, which is how KAIT reads and operates a tab. The extension uses it only on the tabs in the KAIT group and on the tabs and windows opened from them and whatever those open in turn (such as a sign-in pop-up).
- "Read your browsing history" comes from the tabs permission, which the extension needs to open and switch tabs inside the KAIT group and to report their addresses and titles to KAIT. KAIT learns nothing about tabs outside its group, except tabs and windows opened from the group's tabs and whatever those open in turn (such as a sign-in pop-up).
- "View and manage your tab groups" comes from the tab groups permission: KAIT's own group, its title and color are how you see where KAIT works, and putting a tab into the group is how you share it.
- "Communicate with cooperating native applications" comes from the native messaging permission: KAIT's small reconnect helper, which KAIT for Windows installs for your account, tells the extension where KAIT is listening on this computer, so the browser reconnects by itself while the helper is installed. It passes no page content and no keys.

Requirements
- The KAIT app, running on the same computer. A KAIT server in the cloud cannot connect to your browser.
- Microsoft Edge or Google Chrome, version 125 or later.
- The extension's own pages are in English or Korean, following the browser's language.

Good to know
- Shared tabs are used with your real sign-ins. KAIT's AI may send what it reads in those tabs to the AI model service you set up in KAIT, to carry out your task. See the privacy policy.
- Files downloaded in a shared tab go to your browser's usual Downloads folder; KAIT does not receive them.
- To let KAIT upload files from your computer into a shared page, turn on "Allow access to file URLs" for this extension on the browser's extensions page.
- In Microsoft Edge, tabs in Internet Explorer mode cannot be used; open the page in a normal tab.
```

## Search terms (Edge only: up to 7 terms, 30 characters each, 21 words in total)

```text
KAIT
AI browser agent
browser automation
AI assistant
tab sharing
web automation
desktop AI
```

## Links

| Field | Edge | Chrome Web Store | Value |
|---|---|---|---|
| Website / Homepage URL | Properties → Website | Store listing → Homepage URL | `{{KAIT_HOMEPAGE_URL}}` |
| Support | Properties → Support contact detail | Store listing → Support URL | `{{SUPPORT_URL_OR_EMAIL}}` |
| Privacy policy | Privacy → Privacy Policy URL | Privacy → Privacy policy URL | `{{EXTENSION_PRIVACY_POLICY_URL}}` |
| Mature content | Properties → off | Store listing → off | the extension has no mature content |

Images and video: see [images.md](images.md).
