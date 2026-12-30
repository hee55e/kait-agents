'use strict';
// Main-process projection sink; never receives bearer tokens, cookies or passwords.
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const { execFileSync } = require('node:child_process');
function scope(root, studio, engine) {
  return crypto.createHash('sha256').update(path.resolve(root).replace(/[\\/]+$/, '').toLowerCase() + '|' + studio + '|' + engine).digest('hex');
}
function clean(value, max) { return typeof value === 'string' && value.length <= max && !/[\x00-\x1f\x7f]/.test(value) ? value.trim() : ''; }
function createPublisher({ root, studioOrigin, engineOrigin, localAppData, pid = process.pid, startedAt = Date.now() - process.uptime() * 1000 }) {
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(studioOrigin) || !/^http:\/\/127\.0\.0\.1:\d+$/.test(engineOrigin)) throw Error('Only explicit loopback endpoints supported');
  const key = scope(root, studioOrigin, engineOrigin);
  const dir = path.join(localAppData, 'KAIT', 'LauncherProfile');
  const file = path.join(dir, key + '.json');
  let prepared = false;
  function safePath() {
    for (let p = dir; ; p = path.dirname(p)) {
      if (fs.existsSync(p) && fs.lstatSync(p).isSymbolicLink()) throw Error('Reparse path');
      if (path.dirname(p) === p) break;
    }
    if (fs.existsSync(file) && fs.lstatSync(file).isSymbolicLink()) throw Error('Reparse projection');
  }
  function prepare() {
    safePath(); fs.mkdirSync(dir, { recursive: true }); safePath();
    // Apply exact current-user/System ACL, not inherited machine-wide access. No identity/credential input in command.
    execFileSync('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command', "$p=$env:KAIT_PROFILE_ACL_DIR;$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User;$a=New-Object Security.AccessControl.DirectorySecurity;$a.SetOwner($sid);$a.SetAccessRuleProtection($true,$false);foreach($s in @($sid,(New-Object Security.Principal.SecurityIdentifier 'S-1-5-18'))){$r=New-Object Security.AccessControl.FileSystemAccessRule($s,'FullControl','ContainerInherit,ObjectInherit','None','Allow');$a.AddAccessRule($r)};[IO.Directory]::SetAccessControl($p,$a)"], { env: { ...process.env, KAIT_PROFILE_ACL_DIR: dir }, timeout: 3000, windowsHide: true, stdio: 'ignore' });
    prepared = true;
  }
  function clear() { try { safePath(); fs.unlinkSync(file); } catch (e) { if (e.code !== 'ENOENT') return false; } return true; }
  function publish(user) {
    if (!user) return clear();
    // Canonical /auth/me fields, no client account registry or arbitrary object serialization.
    const accountId = clean(user.user_id, 128), username = clean(user.username, 128);
    const displayName = clean(user.full_name, 160) || username;
    if (!accountId || !displayName || user.is_active !== true) { clear(); return false; }
    if (!prepared) prepare(); safePath();
    const issuedAt = Date.now();
    const value = { version: 1, scope: key, origin: engineOrigin, source: 'desktop-auth-me', issuedAt, expiresAt: issuedAt + 20000, processStartedAt: startedAt, pid, accountId, username, displayName };
    const tmp = file + '.' + crypto.randomBytes(8).toString('hex') + '.tmp';
    try { fs.writeFileSync(tmp, JSON.stringify(value), { flag: 'wx' }); fs.renameSync(tmp, file); }
    finally { try { fs.unlinkSync(tmp); } catch {} }
    return true;
  }
  return { publish, clear, file };
}
module.exports = { createPublisher, scope };
