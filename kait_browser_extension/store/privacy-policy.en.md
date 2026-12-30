# KAIT Browser Connector: Privacy Policy

Effective date: {{EFFECTIVE_DATE}}
Applies to: the KAIT Browser Connector browser extension for Microsoft Edge and Google Chrome, version 2.0.0 and later
Publisher: {{PUBLISHER_LEGAL_NAME}}
Contact: {{PRIVACY_CONTACT_EMAIL}}

## Summary

- The extension connects your browser to the KAIT app running on the same computer. It does nothing until you approve a pairing once on the extension's own page. After that approval KAIT does not ask again: the browser reconnects to KAIT by itself when KAIT's reconnect helper is installed (otherwise when you press Reconnect in KAIT), until you disconnect it.
- KAIT works in its own tab group ("KAIT") in its own browser window. It cannot see your other tabs or windows, except tabs and windows opened from the KAIT group's tabs and whatever those open in turn, such as a sign-in pop-up (see section 1). A tab of yours is shared only when you put it into the KAIT group (by dragging it there or with the toolbar button).
- The extension sends data only to the KAIT app on your computer (127.0.0.1 / localhost). It has no server of its own, no analytics and no advertising, and it runs no code from the internet.
- The KAIT app may send what it reads in the KAIT group's tabs to the AI model service you set up in KAIT, to carry out the task you asked for. That part is covered by KAIT's privacy policy: {{KAIT_PRIVACY_POLICY_URL}}.

## 1. What the extension accesses

### Before you approve a connection

- Nothing about your tabs. The approval page shows only the pairing code, what KAIT will be able to do, and the Allow and Deny buttons.

### While you are connected

For each tab in the KAIT group, and each tab or window opened from those tabs and whatever those open in turn (such as a sign-in pop-up and a window that pop-up opens), through the browser's debugging interface (chrome.debugger):

- the content of the page: its text, structure, form fields, images and screenshots of that tab, and the page's address and title as they change;
- the tab's network activity (requests and responses) and other debugging events the page produces, when KAIT turns them on;
- the actions KAIT takes in that tab: clicking, typing, scrolling, navigating and running page JavaScript;
- files from your computer placed into a file field of a shared page, only when KAIT's own upload rules allowed that file and you have turned on "Allow access to file URLs" for the extension.

KAIT may open new tabs inside its group, and close the tabs it opened. It may close a tab you put into the group only if you turn on "Let KAIT close tabs I shared with it" in the toolbar popup.

When a connection starts, the extension also tells KAIT its own version, the browser features it can use, your browser's name and version and its user-agent string (which also names your operating system), whether file URL access is on and whether you have stopped KAIT. It sends these, with the pairing's identifiers (never the key), before KAIT has proven it holds the key, so a program that took KAIT's local port could read them; nothing else is sent until KAIT's proof checks out. While connected it also reports whether the reconnect helper answers and how many tabs each KAIT task has. The messages that keep the connection alive never carry page addresses or titles.

### What the extension looks at only on your computer

- The browser tells the extension when any tab opens, changes, moves between groups or closes. The extension uses these events only to keep track of the KAIT group (for example, to notice a tab you drag in or out).
- When you open the toolbar popup, it looks at the address of the tab in front, only to show whether that tab is shared or can be shared.
- When the browser starts, it reads the titles of your open tab groups, only to recognize KAIT's own groups from before the restart (titles of the form "KAIT · …" or "KAIT (…)", which it marks "KAIT (disconnected)").

None of this is sent to KAIT or anywhere else.

### What never reaches KAIT

- Anything about tabs and windows outside the KAIT group, except tabs and windows opened from the KAIT group's tabs and whatever those open in turn (such as a sign-in pop-up, see section 1): the extension never attaches to them and never sends their addresses, titles or content.
- Service workers and shared workers of a website, because they act for tabs outside the KAIT group.
- The extension has no permission for your browsing history, bookmarks, the browser's cookie API, downloads or saved passwords.

### Limits the extension enforces

- Browser pages (for example chrome:// and edge:// pages) and extension pages cannot be selected for sharing even inside the KAIT group, and the extension refuses KAIT's requests to open them in a new tab or to navigate a shared tab to them.
- The Chrome Web Store and Microsoft Edge Add-ons cannot be selected for sharing.
- KAIT's requests never move one of your tabs into its group: sharing is always your own action.
- Tabs in the KAIT group, including a tab you moved there, may be kept drawing as if they were in front while the KAIT window is covered or minimized, so KAIT can still see and click them; your own windows keep their real focus and get none of KAIT's keystrokes.
- A shared tab outside the KAIT group, such as a sign-in pop-up or what that opens in turn, keeps its real focus state: the extension refuses KAIT's request to make such a page believe it is in front.

Whatever KAIT asks, the extension itself also refuses debugging commands that act on the whole browser, close or crash a page, or change your download folder. (Closing a tab you shared is a separate request that works only with the option in this section.)

## 2. Where the data goes

- **Only to the KAIT app on the same computer**, over a connection to 127.0.0.1 or localhost. The extension refuses any other address, and its security policy blocks connections to anywhere else.
- **The pairing:** the first connection needs a one-time request from KAIT, a 6-character pairing code that you compare on the extension's page and in KAIT, and your approval. Both sides then hold a shared key that never crosses the connection. On every later connection KAIT must prove it holds that key before the extension answers, and every message after that is signed, so a program that does not hold the key (a web page, or a program running under another Windows account) cannot take KAIT's place; a program running under your own Windows account can read the key (see section 3).
- **Finding KAIT:** if KAIT's small reconnect helper program (a "native messaging host", com.kait.browser_connector) is installed for your Windows account, the extension asks it only on which local port KAIT is listening. The extension sends it no page data and no keys, and accepts from it only local addresses and version information. KAIT for Windows installs this helper for your Windows account the first time you connect a browser (a registry entry under HKEY_CURRENT_USER for Edge and Chrome, and files under your local app data folder, KAIT\BrowserConnector), repairs it when KAIT starts while a pairing exists, and removes it when you uninstall KAIT; the helper itself reads only the files in which KAIT notes its local address. Without the helper, you reconnect by pressing Reconnect in KAIT's browser settings; you are not asked to approve again.
- KAIT's side of the connection, by default, refuses to read or change your browser's cookie store, refuses to clear your browsing data or create virtual security keys, and removes cookie values from the network activity before passing it on to the rest of KAIT.
- The connection works only when KAIT runs on your own computer. A KAIT server in the cloud cannot connect to your browser.
- **What KAIT does next:** the KAIT app uses what it reads to carry out the task you gave it. Depending on your KAIT settings, this can include sending page text and screenshots to the AI model service you chose in KAIT and keeping them in your KAIT conversation history. Those steps are governed by KAIT's privacy policy: {{KAIT_PRIVACY_POLICY_URL}}.
- Files downloaded in a shared tab go to your browser's usual download folder. KAIT does not receive them.

## 3. What the extension stores

On this device only (never synced):

- the pairing key, as a key the browser marks "cannot be exported" in the extension's IndexedDB storage. Web pages cannot read it. It is not protected from programs running under your own account on this computer, which can read the browser's profile files;
- for each pairing (chrome.storage.local): an identifier, the KAIT installation it belongs to, a masked account hint (for example "ks***"), the browser name, when it was created and last used, and whether a disconnect you made here is still waiting to reach KAIT;
- your settings: whether you stopped KAIT, "Let KAIT close tabs I shared with it", and the size of the KAIT window;
- while the browser runs (chrome.storage.session, cleared when the browser closes): which tab groups are KAIT's and which of their tabs KAIT opened.

The extension stores nothing about the content of your pages. Disconnecting stops the pairing at once on the side where you press it. The other side deletes its copy of the key the next time the two connect; until then that copy cannot start a task. If you disconnected in KAIT and this browser never connects again, KAIT deletes its record after 90 days. Removing the extension deletes all of the above in the browser; KAIT keeps its own record of the pairing until you disconnect the browser in KAIT's browser settings. The browser may keep a deleted key's bytes on disk until it compacts its storage. Google Chrome can save and sync tab groups themselves (the group name "KAIT" and its tabs' addresses) like any other tab group; the extension does not ask it to.

## 4. Your control

- You approve once. "Deny" declines the request and nothing is connected.
- "Stop KAIT" in the toolbar popup, or "Cancel" on the browser's "started debugging this browser" bar, stops KAIT in this browser at once. Only you can allow it again, in the popup.
- Closing the KAIT window or the KAIT tab group ends that task only.
- Drag a tab out of the KAIT group (or press "Remove from KAIT") to take it back.
- "Disconnect this browser" in the popup, or Disconnect in KAIT's browser settings, ends the pairing at once and deletes it (see section 3). KAIT then needs your approval again.
- If the extension hears nothing from KAIT for more than 60 seconds, it ends that connection by itself. If the browser restarts the extension's background worker, the extension releases every tab it was still controlling.

## 5. Sale and advertising

The extension does not sell data, show advertising or send data to anyone other than the KAIT app on your computer. {{PUBLISHER_LEGAL_NAME}} does not sell user data, does not use it for advertising, and does not use it to determine creditworthiness or for lending.

## 6. Changes and contact

When the extension's handling of data changes, this policy and its effective date change with it. Questions: {{PRIVACY_CONTACT_EMAIL}}.
