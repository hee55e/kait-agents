/* Evaluated inside the capability context. All objects/functions stay in that realm. */
((emit, token) => {
  'use strict';
  const pending = new Map();
  let sequence = 0;
  const call = (method, args = {}) => new Promise((resolve, reject) => {
    const id = ++sequence;
    const text = JSON.stringify({id, token, method, args});
    pending.set(id, {resolve, reject});
    emit(text);
  });
  const desktop = Object.create(null);
  const methods = ['observe', 'screenshot', 'click', 'doubleClick', 'rightClick', 'scroll', 'drag', 'move', 'mouseDown', 'mouseUp', 'mouseHold', 'keyDown', 'keyUp', 'hold', 'release', 'wait', 'apps', 'windows', 'use', 'activate', 'launch', 'requestAccess', 'setValue', 'zoom', 'screen', 'clickScreen', 'moveRelative', 'cursorPosition', 'sequence'];
  for (const method of methods) desktop[method] = (args = {}) => call(method, args);
  desktop.call = payload => call('call', payload);
  desktop.sequence = steps => call('sequence', {steps});
  desktop.type = (text, options = {}) => call('type', {...options, text});
  desktop.key = (key, options = {}) => call('key', {...options, key});
  desktop.hotkey = (keys, options = {}) => call('hotkey', {...options, keys});
  desktop.keyDown = key => call('keyDown', typeof key === 'string' ? {key} : key);
  desktop.keyUp = key => call('keyUp', typeof key === 'string' ? {key} : key);
  desktop.hold = (key, duration_ms) => call('hold', typeof key === 'string' ? {key, duration_ms} : key);
  desktop.apps = query => call('apps', typeof query === 'string' ? {query} : (query || {}));
  desktop.windows = app => call('windows', app ? {app} : {});
  desktop.use = window => call('use', {window});
  desktop.activate = window => call('activate', window ? {window} : {});
  desktop.requestAccess = (apps, reason) => call('requestAccess', {apps, reason});
  Object.freeze(desktop);
  const console = Object.create(null);
  for (const level of ['log', 'info', 'warn', 'error']) console[level] = (...args) => call('console', {level, text: args.map(v => typeof v === 'string' ? v : JSON.stringify(v)).join(' ').slice(0, 2000)});
  return {desktop, console: Object.freeze(console), deliver: serialized => {
    const reply = JSON.parse(serialized);
    const entry = pending.get(reply.id);
    if (!entry) return;
    pending.delete(reply.id);
    if (reply.ok) entry.resolve(reply.value);
    else entry.reject(new Error(reply.error || 'desktop_action_failed'));
  }};
})
