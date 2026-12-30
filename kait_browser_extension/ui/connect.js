import { currentBrowserBrand, shareFailureHint } from '../src/browser_brand.js';
import { parseConnectFragment } from '../src/connect_params.js';
import { applyI18n, t } from './i18n.js';

// The request (pair: a one-time ticket; resume: only an address) is read from the fragment and
// removed from the address bar right away so it is not left visible or reused from this page.
const fragment = window.location.hash;
window.history.replaceState(null, '', window.location.pathname);

const $ = (id) => document.getElementById(id);
const brand = currentBrowserBrand();
const browserName = brand.family ? brand.shortName : 'browser';
const extensionsPage = brand.family ? brand.extensionsPage : 'chrome://extensions';

applyI18n(document);
document.title = t('connectTitle', [browserName]);
$('page-title').textContent = t('connectTitle', [browserName]);

async function send(message) {
  const response = await chrome.runtime.sendMessage(message);
  if (!response || !response.ok) {
    throw new Error(response && response.error ? response.error : 'The extension did not answer.');
  }
  return response.result;
}

function showError(message) {
  $('request-panel').classList.add('hidden');
  $('error-text').textContent = message;
  $('error-panel').classList.remove('hidden');
}

function showResult(title, text, ok) {
  $('request-panel').classList.add('hidden');
  const heading = $('result-title');
  heading.textContent = title;
  heading.className = ok ? 'status-ok' : 'status-error';
  $('result-text').textContent = text;
  $('result-panel').classList.remove('hidden');
}

async function closeSoon() {
  const tab = await chrome.tabs.getCurrent();
  if (tab && Number.isInteger(tab.id)) {
    setTimeout(() => {
      chrome.tabs.remove(tab.id).catch(() => {
        // The owner already closed the page.
      });
    }, 2500);
  }
}

/** A worker from before protocol 2 does not know "getProtocol": the owner must reload the extension. */
async function workerSpeaksV2() {
  try {
    const protocol = await send({ type: 'getProtocol' });
    return protocol && protocol.protocol === 2 ? protocol : null;
  } catch {
    return null;
  }
}

async function showHints() {
  try {
    const hints = await send({ type: 'connectHints' });
    $('helper-hint').classList.toggle('hidden', Boolean(hints.helper && hints.helper.ok));
    $('pin-hint').classList.toggle('hidden', hints.pinned !== false);
    if (hints.fileAccess === false) {
      $('file-access-hint').textContent = t('connectFileAccessHint', [extensionsPage]);
      $('file-access-hint').classList.remove('hidden');
    }
  } catch {
    // Hints are optional; the request itself still works.
  }
}

async function runResume() {
  $('result-panel').classList.remove('hidden');
  $('result-title').textContent = t('connectResuming');
  try {
    const result = await send({ type: 'resume', fragment });
    if (result.connected.length) {
      showResult(t('connectResumed'), t('connectConnectedDetail'), true);
      await closeSoon();
    } else {
      showResult(t('connectResumeFailed'), result.failed.map((item) => item.error).join(' '), false);
    }
  } catch (error) {
    showResult(t('connectResumeFailed'), error.message, false);
  }
}

async function runPair(params) {
  $('asks').textContent = t('connectAsks', [params.clientName]);
  $('pairing-code').textContent = params.pairingCode;
  $('request-panel').classList.remove('hidden');
  showHints();

  $('approve').addEventListener('click', async () => {
    $('approve').disabled = true;
    $('deny').disabled = true;
    try {
      await send({ type: 'pair', fragment, decision: 'approved' });
      showResult(t('connectConnected'), t('connectConnectedDetail'), true);
      await closeSoon();
    } catch (error) {
      const hint = shareFailureHint(error.message, brand);
      showResult(t('connectFailed'), hint ? `${error.message} ${hint}` : error.message, false);
    }
  });

  $('deny').addEventListener('click', async () => {
    $('approve').disabled = true;
    $('deny').disabled = true;
    try {
      await send({ type: 'pair', fragment, decision: 'denied' });
      showResult(t('connectDeclined'), t('connectDeclinedDetail'), true);
    } catch (error) {
      showResult(t('connectDeclined'), `${t('connectDeclinedDetail')} (${error.message})`, true);
    }
    await closeSoon();
  });
}

async function init() {
  let params;
  try {
    params = parseConnectFragment(fragment);
  } catch (error) {
    showError(error.message);
    return;
  }
  if (!(await workerSpeaksV2())) {
    showError(t('connectReloadNeeded', [extensionsPage]));
    return;
  }
  if (params.mode === 'resume') {
    await runResume();
    return;
  }
  await runPair(params);
}

init().catch((error) => showError(error.message));
