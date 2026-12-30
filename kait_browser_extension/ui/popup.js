import { applyBrand, currentBrowserBrand } from '../src/browser_brand.js';
import { applyI18n, t } from './i18n.js';

const $ = (id) => document.getElementById(id);
const brand = currentBrowserBrand();
const extensionsPage = brand.family ? brand.extensionsPage : 'chrome://extensions';

applyI18n(document);
applyBrand(document, brand);

async function send(message) {
  const response = await chrome.runtime.sendMessage(message);
  if (!response || !response.ok) {
    throw new Error(response && response.error ? response.error : 'The extension did not answer.');
  }
  return response.result;
}

function showError(error) {
  const node = $('popup-error');
  node.textContent = error ? error.message : '';
  node.classList.toggle('hidden', !error);
}

function originLabel(origin) {
  if (origin === 'agent') return t('originAgent');
  if (origin === 'opener') return t('originOpener');
  return t('originUser');
}

function show(id, visible) {
  $(id).classList.toggle('hidden', !visible);
}

function statusLine(status) {
  if (status.reloadRequired) return t('statusReload');
  if (status.paused) return t('statusPaused');
  if (!status.trusts.length) return t('statusNotPaired');
  return status.trusts.some((trust) => trust.connected) ? t('statusConnected') : t('statusWaiting');
}

function pairingState(trust) {
  if (trust.status === 'pending_revoke') return t('pairingRevokePending');
  if (trust.stale) return t('pairingStale');
  if (!trust.connected) return t('pairingWaiting');
  if (trust.connectorEnabled === false) return t('pairingDisabled');
  return t('pairingConnected');
}

function renderPairings(status) {
  const list = $('pairings');
  list.replaceChildren();
  for (const trust of status.trusts) {
    const item = document.createElement('li');
    const row = document.createElement('div');
    row.className = 'tab-row';
    const text = document.createElement('div');
    const title = document.createElement('div');
    title.className = 'tab-title';
    title.textContent = [trust.clientName, trust.accountHint].filter(Boolean).join(' · ');
    const detail = document.createElement('div');
    detail.className = 'tab-host';
    detail.textContent = pairingState(trust);
    text.append(title, detail);
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'small';
    if (trust.stale) {
      button.textContent = t('popupForget');
      button.addEventListener('click', () => send({ type: 'forgetTrust', trustId: trust.trustId }).then(render, showError));
    } else {
      button.textContent = t('popupDisconnect');
      button.disabled = trust.status === 'pending_revoke';
      button.addEventListener('click', () => {
        if (window.confirm(t('popupDisconnectConfirm'))) {
          send({ type: 'revokeTrust', trustId: trust.trustId }).then(render, showError);
        }
      });
    }
    row.append(document.createElement('span'), text, button);
    item.append(row);
    list.append(item);
  }
  $('allow-close-shared').checked = Boolean(status.policy.allowCloseSharedTabs);
}

function renderWorkspaces(status) {
  const list = $('workspaces');
  list.replaceChildren();
  for (const ws of status.workspaces.workspaces) {
    const item = document.createElement('li');
    const count = String(ws.tabs.filter((tab) => !tab.popup).length);
    const text =
      ws.state === 'windowless' ? t('workspaceWindowless') : ws.inUse ? t('workspaceActive', [count]) : t('workspaceResting', [count]);
    item.textContent = `${ws.label || 'KAIT'} — ${text}`;
    list.append(item);
  }
  const restored = $('restored');
  restored.replaceChildren();
  for (const group of status.workspaces.disconnected) {
    const item = document.createElement('li');
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'small';
    button.textContent = t('popupAdoptGroup');
    button.addEventListener('click', () => send({ type: 'adoptGroup', groupId: group.groupId }).then(render, showError));
    item.append(button);
    restored.append(item);
  }
  show('workspaces-panel', status.workspaces.workspaces.length > 0);
  show('restored-panel', status.workspaces.disconnected.length > 0);
}

function renderCurrentTab(status) {
  const current = status.currentTab;
  const hasWorkspace = status.workspaces.workspaces.some((ws) => ws.groupId !== null);
  show('tab-panel', Boolean(current) && status.trusts.length > 0);
  if (!current) return;
  show('send-tab', false);
  show('remove-tab', false);
  show('send-tab-note', false);
  if (current.shared) {
    $('tab-state').textContent = t('popupTabShared', [originLabel(current.origin)]);
    show('remove-tab', true);
    $('remove-tab').onclick = () => send({ type: 'removeTab', tabId: current.tabId }).then(render, showError);
  } else if (!current.shareable) {
    $('tab-state').textContent = t('popupTabProtected');
  } else if (!hasWorkspace) {
    $('tab-state').textContent = `${t('popupTabNotShared')} ${t('popupNoWorkspace')}`;
  } else {
    $('tab-state').textContent = t('popupTabNotShared');
    show('send-tab', !status.paused);
    show('send-tab-note', !status.paused);
    $('send-tab').onclick = () => send({ type: 'sendTab', tabId: current.tabId }).then(render, showError);
  }
}

async function render() {
  const [active] = await chrome.tabs.query({ active: true, currentWindow: true });
  const status = await send({ type: 'getStatus', tabId: active ? active.id : null });
  $('status-line').textContent = statusLine(status);
  $('reload-banner').textContent = t('popupReload', [extensionsPage]);
  show('reload-banner', status.reloadRequired);
  show('paused-panel', status.paused);
  show('not-paired-panel', !status.trusts.length && !status.reloadRequired);
  show('stop-row', !status.paused && status.trusts.length > 0);
  show('pairings-panel', status.trusts.length > 0);
  renderPairings(status);
  renderWorkspaces(status);
  renderCurrentTab(status);
  $('helper-line').textContent = helperLine(status);
  showError(null);
}

/** Automatic reconnect, said with why it is off (the helper's state as this browser sees it). */
function helperLine(status) {
  if (!status.trusts.length) return '';
  const host = status.host || {};
  if (host.ok === true) return t('popupHelperOk');
  if (host.ok !== false) return t('popupHelperChecking');
  return ['not_installed', 'unsupported', 'forbidden'].includes(host.reason) ? t('popupHelperMissing') : t('popupHelperNotAnswering');
}

$('stop').addEventListener('click', () => send({ type: 'stop' }).then(render, showError));
$('allow-again').addEventListener('click', () => send({ type: 'allowAgain' }).then(render, showError));
$('allow-close-shared').addEventListener('change', () =>
  send({ type: 'setPolicy', policy: { allowCloseSharedTabs: $('allow-close-shared').checked } }).catch(showError),
);

chrome.runtime.onMessage.addListener((message, sender) => {
  if (sender.id === chrome.runtime.id && message && message.type === 'statusChanged') {
    render().catch(showError);
  }
});

render().catch(showError);
