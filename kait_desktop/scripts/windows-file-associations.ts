import fs = require('node:fs')
import path = require('node:path')
import { spawnSync } from 'node:child_process'

// Explorer candidates only: never write extension defaults or Windows UserChoice.
// https://learn.microsoft.com/windows/win32/shell/how-to-include-an-application-on-the-open-with-dialog-box
export interface AssociationPlan {
  progId: string
  command: string
  icon: string
  extensions: string[]
}

export function validateExtensions(value: unknown): string[] {
  if (!Array.isArray(value) || value.length === 0 || value.some(ext => typeof ext !== 'string' || !/^[a-z0-9]+$/.test(ext))) {
    throw new Error('Expected nonempty, lowercase, dotless file extensions')
  }
  return [...new Set(value as string[])]
}

function quoteArgument(value: string): string {
  if (!value || /["\r\n\0]/.test(value)) throw new Error('Invalid Windows command argument')
  // Paths used here are an executable or an app directory without a trailing slash.
  return `"${value.replace(/[\\/]+$/, '')}"`
}

export function createAssociationPlan(exe: string, appDirectory: string | null, icon: string, extensions: unknown): AssociationPlan {
  if (!path.win32.isAbsolute(exe) || (appDirectory && !path.win32.isAbsolute(appDirectory)) || !path.win32.isAbsolute(icon)) {
    throw new Error('Registration requires absolute Windows paths')
  }
  const args = appDirectory ? `${quoteArgument(exe)} ${quoteArgument(appDirectory)} --dev` : quoteArgument(exe)
  return {
    progId: appDirectory ? 'KAITStudio.LocalFile.Dev' : 'KAITStudio.LocalFile',
    command: `${args} --open-file "%1"`,
    icon: `${quoteArgument(icon)},0`,
    extensions: validateExtensions(extensions),
  }
}

export const REGISTRATION_SCRIPT = String.raw`
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$p = [Console]::In.ReadToEnd() | ConvertFrom-Json
$root = [Microsoft.Win32.Registry]::CurrentUser
$base = 'Software\Classes\' + $p.progId
$old = $root.OpenSubKey($base)
$previous = @()
if ($null -ne $old) {
  try {
    if ($old.GetValue('KAITRegistrationOwner', '') -ne 'kait_desktop/windows-file-associations/v1') { throw 'Registration key is not owned by this registrar' }
    if ($old.GetValue('KAITOwnerCommand', '') -ne $p.command) { throw 'Registration belongs to a different installation; unregister that installation first' }
    $previous = @($old.GetValue('KAITExtensions', '').Split(';') | Where-Object { $_ -match '^[a-z0-9]+$' })
  } finally { $old.Close() }
}
foreach ($ext in $previous) {
  if ($p.remove -or $p.extensions -notcontains $ext) {
    $k = $root.OpenSubKey(('Software\Classes\.' + $ext + '\OpenWithProgids'), $true)
    if ($null -ne $k) { try { $k.DeleteValue($p.progId, $false) } finally { $k.Close() } }
  }
}
if ($p.remove) {
  if ($null -ne $old) { $root.DeleteSubKeyTree($base, $false) }
} else {
  function Set-String($key, $name, $value) {
    $k = $root.CreateSubKey($key)
    try { $k.SetValue($name, [string]$value, [Microsoft.Win32.RegistryValueKind]::String) } finally { $k.Close() }
  }
  Set-String $base '' 'KAIT Studio file'
  Set-String $base 'KAITRegistrationOwner' 'kait_desktop/windows-file-associations/v1'
  Set-String $base 'KAITOwnerCommand' $p.command
  Set-String $base 'KAITExtensions' ($p.extensions -join ';')
  $k = $root.CreateSubKey($base)
  try { $k.SetValue('AllowSilentDefaultTakeOver', [byte[]]@(), [Microsoft.Win32.RegistryValueKind]::None) } finally { $k.Close() }
  Set-String ($base + '\Application') 'ApplicationName' 'KAIT Studio'
  Set-String ($base + '\Application') 'ApplicationDescription' 'View and edit supported local files in KAIT Studio'
  Set-String ($base + '\Application') 'ApplicationIcon' $p.icon
  Set-String ($base + '\DefaultIcon') '' $p.icon
  Set-String ($base + '\shell\open') 'FriendlyAppName' 'KAIT Studio'
  Set-String ($base + '\shell\open\command') '' $p.command
  foreach ($ext in $p.extensions) { Set-String ('Software\Classes\.' + $ext + '\OpenWithProgids') $p.progId '' }
}
Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices; public static class KaitAssociationNotify { [DllImport("shell32.dll")] public static extern void SHChangeNotify(uint e, uint f, IntPtr a, IntPtr b); }'
[KaitAssociationNotify]::SHChangeNotify(0x08000000, 0, [IntPtr]::Zero, [IntPtr]::Zero)
@{progId=$p.progId; registered=(-not $p.remove); extensions=$p.extensions; command=$p.command} | ConvertTo-Json -Compress
`

// The browser connector's reconnect helper (native messaging host). The engine registers it per
// user at the owner's first browser pairing and repairs it at start
// (kait_os_main/services/browser/connector_host_registration.py): a content-addressed copy under
// %LOCALAPPDATA%\KAIT\BrowserConnector\host, a manifest beside it, and one HKCU key per hive Edge
// and Chrome read. A real uninstall removes all of it; an update (the old uninstaller runs with
// --updated) keeps it, and the new engine re-points it at start.
//
// The installer offers "only for me" / "all users" (nsis.oneClick false, perMachine false). For an
// all-users install electron-builder runs customUnInstall with SetShellVarContext all, where
// $LOCALAPPDATA is C:\ProgramData: the helper block switches to the current user around itself
// (as electron-builder does for app data) and back. HKCU is the account running the uninstaller;
// if another administrator account elevates it, that account's profile is the one cleaned.
export const BROWSER_CONNECTOR_HOST_NAME = 'com.kait.browser_connector'
export const BROWSER_CONNECTOR_HOST_HIVES = ['Software\\Microsoft\\Edge', 'Software\\Chromium', 'Software\\Google\\Chrome'] as const

export function renderBrowserConnectorHelperUninstall(): string[] {
  const root = '$LOCALAPPDATA\\KAIT\\BrowserConnector'
  const manifest = `${root}\\${BROWSER_CONNECTOR_HOST_NAME}.json`
  return [
    '  ; KAIT Browser Connector reconnect helper: only on a real uninstall, only keys naming our manifest.',
    '  ${ifNot} ${isUpdated}',
    '    ; The helper lives in the user profile even for an all-users install ($LOCALAPPDATA of "all" is ProgramData).',
    '    ${if} $installMode == "all"',
    '      SetShellVarContext current',
    '    ${endIf}',
    ...BROWSER_CONNECTOR_HOST_HIVES.flatMap(hive => {
      const key = `${hive}\\NativeMessagingHosts\\${BROWSER_CONNECTOR_HOST_NAME}`
      return [
        `    ReadRegStr $0 HKCU "${key}" ""`,
        `    \${If} $0 == "${manifest}"`,
        `      DeleteRegKey HKCU "${key}"`,
        '    ${EndIf}',
      ]
    }),
    `    Delete "${manifest}"`,
    `    RMDir /r "${root}\\host"`,
    `    RMDir /r "${root}\\endpoints"`,
    `    RMDir "${root}"`,
    '    RMDir "$LOCALAPPDATA\\KAIT"',
    '    ${if} $installMode == "all"',
    '      SetShellVarContext all',
    '    ${endIf}',
    '  ${endIf}',
  ]
}

// A generated include keeps installer and runtime on one extension manifest.
// Unlike electron-builder's standard fileAssociations macro this never claims defaults.
export function renderNsisInclude(extensions: unknown, iconSource: string): string {
  const exts = validateExtensions(extensions)
  if (/["\r\n\0$]/.test(iconSource)) throw new Error('Invalid NSIS icon source')
  const base = 'Software\\Classes\\KAITStudio.LocalFile'
  const command = '$\\"$INSTDIR\\${APP_EXECUTABLE_FILENAME}$\\" --open-file $\\"%1$\\"'
  const icon = '$\\"$INSTDIR\\kait-studio.ico$\\",0'
  return [
    '; Generated from assets/file-associations.json. Open With only; no defaults.',
    '!macro customInstall',
    // The installed launcher is the user entrypoint; Open With still targets Desktop directly.
    '  ${If} ${FileExists} "$INSTDIR\\resources\\launcher\\kait-launcher.release"',
    '    ${If} ${FileExists} "$newStartMenuLink"',
    '      CreateShortCut "$newStartMenuLink" "$INSTDIR\\resources\\launcher\\KAIT.Launcher.exe"',
    '      WinShell::SetLnkAUMI "$newStartMenuLink" "${APP_ID}"',
    '    ${EndIf}',
    '    ${If} ${FileExists} "$newDesktopLink"',
    '      CreateShortCut "$newDesktopLink" "$INSTDIR\\resources\\launcher\\KAIT.Launcher.exe"',
    '      WinShell::SetLnkAUMI "$newDesktopLink" "${APP_ID}"',
    '    ${EndIf}',
    '  ${EndIf}',
    `  File /oname=kait-studio.ico "${iconSource}"`,
    `  WriteRegStr HKCU "${base}" "" "KAIT Studio file"`,
    `  WriteRegStr HKCU "${base}" "KAITRegistrationOwner" "kait_desktop/windows-file-associations/v1"`,
    `  WriteRegStr HKCU "${base}" "KAITOwnerCommand" "${command}"`,
    `  WriteRegStr HKCU "${base}" "KAITExtensions" "${exts.join(';')}"`,
    // Native REG_NONE for opt-out of automatic default selection, not a UserChoice edit.
    `  System::Call 'advapi32::RegCreateKeyW(p 0x80000001, w "${base}", *p .r1)i.r0'`,
    '  ${If} $0 == 0',
    '    System::Call \'advapi32::RegSetValueExW(p r1, w "AllowSilentDefaultTakeOver", i 0, i 0, p 0, i 0)i.r0\'',
    '    System::Call \'advapi32::RegCloseKey(p r1)\'',
    '  ${EndIf}',
    `  WriteRegStr HKCU "${base}\\Application" "ApplicationName" "KAIT Studio"`,
    `  WriteRegStr HKCU "${base}\\Application" "ApplicationDescription" "View and edit supported local files in KAIT Studio"`,
    `  WriteRegStr HKCU "${base}\\Application" "ApplicationIcon" "${icon}"`,
    `  WriteRegStr HKCU "${base}\\DefaultIcon" "" "${icon}"`,
    `  WriteRegStr HKCU "${base}\\shell\\open" "FriendlyAppName" "KAIT Studio"`,
    `  WriteRegStr HKCU "${base}\\shell\\open\\command" "" "${command}"`,
    ...exts.map(ext => `  WriteRegStr HKCU "Software\\Classes\\.${ext}\\OpenWithProgids" "KAITStudio.LocalFile" ""`),
    '  System::Call \'shell32::SHChangeNotify(i 0x08000000, i 0, p 0, p 0)\'',
    '!macroend',
    '!macro customUnInstall',
    `  ReadRegStr $0 HKCU "${base}" "KAITOwnerCommand"`,
    `  \${If} $0 == "${command}"`,
    ...exts.map(ext => `    DeleteRegValue HKCU "Software\\Classes\\.${ext}\\OpenWithProgids" "KAITStudio.LocalFile"`),
    `    DeleteRegKey HKCU "${base}"`,
    '  ${EndIf}',
    '  Delete "$INSTDIR\\kait-studio.ico"',
    '  System::Call \'shell32::SHChangeNotify(i 0x08000000, i 0, p 0, p 0)\'',
    ...renderBrowserConnectorHelperUninstall(),
    '!macroend',
    '',
  ].join('\n')
}

function readExtensions(root: string): string[] {
  const manifest = JSON.parse(fs.readFileSync(path.join(root, 'assets', 'file-associations.json'), 'utf8')) as { extensions?: unknown }
  return validateExtensions(manifest.extensions)
}

// electron-builder afterPack hook; direct API builds also run this (not only npm scripts).
export default function afterPack(context: { electronPlatformName: string; packager: { projectDir: string } }): void {
  if (context.electronPlatformName !== 'win32') return
  const root = context.packager.projectDir
  const icon = path.join(root, 'assets', 'icon.ico')
  if (!fs.statSync(icon).isFile()) throw new Error('Run npm run generate-icons before packaging')
  fs.writeFileSync(path.join(root, 'dist-app', 'installer-open-with.nsh'), renderNsisInclude(readExtensions(root), icon), 'utf8')
}

function main(): void {
  if (process.platform !== 'win32') throw new Error('Windows registration is only available on Windows')
  const action = process.argv[2]
  if (!['register-dev', 'unregister-dev', 'preview-dev'].includes(action || '')) {
    throw new Error('Usage: windows-file-associations.js register-dev|unregister-dev|preview-dev')
  }
  const root = path.resolve(__dirname, '..', '..')
  const exe = path.join(root, 'node_modules', 'electron', 'dist', 'electron.exe')
  const icon = path.join(root, 'assets', 'icon.ico')
  for (const file of action === 'unregister-dev' ? [] : [exe, icon, path.join(root, 'dist-app', 'desktop', 'fileOpenIngress.js')]) {
    if (!fs.statSync(file).isFile()) throw new Error(`Missing registration prerequisite: ${file}`)
  }
  const plan = createAssociationPlan(exe, root, icon, readExtensions(root))
  if (action === 'preview-dev') { console.log(JSON.stringify(plan, null, 2)); return }
  const result = spawnSync('powershell.exe', ['-NoLogo', '-NoProfile', '-NonInteractive', '-EncodedCommand', Buffer.from(REGISTRATION_SCRIPT, 'utf16le').toString('base64')], {
    input: JSON.stringify({ ...plan, remove: action === 'unregister-dev' }), encoding: 'utf8', windowsHide: true, timeout: 30000,
  })
  if (result.status !== 0) throw new Error(result.stderr || result.error?.message || 'Registration failed')
  console.log(result.stdout.trim())
}

if (require.main === module) main()
