# Reviewed Cua 0.14.1 native runtime repairs

Base: `trycua/cua` commit `41ae29b44b49b68c6e01c934fffbbe74d22e26fb`.
Patch SHA256: `7d27cc00e91bf6b86f311a9fcc835702cd9a2fa1b2966100bc3066fd1a01c98f`.
License: unchanged upstream MIT notice in `CUA_LICENSE.md`.

Packaged-app discovery queries only the calling Windows user's main packages,
using an empty SID with FindPackagesByUserSecurityIdWithPackageTypes. The
all-users API requires administrator privileges and can omit every Store app
from the ordinary driver's best-effort catalog. No elevation or all-users
fallback is added. KAIT projects a native UWP Shell AppsFolder token to the
existing typed AUMID only after exact package-family and token validation;
existing category, grant and window checks still apply.

The patch backports the Win32-only window enumerator and uses it in launch
discovery, including the minimized-window sweep. Public accessibility discovery
is unchanged. Main/UWP/related/minimized read-only probes share one monotonic
12-second budget; candidate fan-out cannot reset it. Already-started mutations
remain awaited. This is not a hard deadline for ShellExecute or ShowWindow, nor
proof of minimization or of authority over an application. KAIT's exact process,
window, foreground, observation, grant and cleanup checks remain necessary.

Exact PID/HWND lookup uses Win32 first when that exact target is present,
including minimized windows. Otherwise the existing full Win32/UIA union is
queried and filtered by both identities, preserving UIA-only host coverage.
The internal optional `list_windows.window_id` requires `pid`; ordinary public
window enumeration without it retains its union and stacking semantics.
`get_window_state` shares exact target lookup before unchanged target UIA and
capture work. No application names or fixed desktop coordinates select this
path. Native `kait_target_lookup` tests prove no global UIA for an exact Win32
match, retained metadata, UIA-only fallback and foreign/absent-target refusal.

Win32 launches use the actual desktop Explorer's ShellFolderView automation
object and IShellDispatch2.ShellExecute, with fixed `open` verb and the existing
reviewed target/arguments. The broker must have the canonical Explorer image,
same user/session, measured non-high integrity, no UIAccess/elevation, and be
outside any Job. Absence/refusal has no in-Job fallback. This keeps user apps
outside the automation Job while preserving its KILL_ON_JOB_CLOSE cleanup.
The COM API supplies no PID: the receipt reports dispatch only; KAIT independently
rediscovers host-measured apps/windows and exact grants. No PID-zero descendant
search, invented association or automatic launch replay is permitted. Broker
timeout is outcome_unknown because a blocking COM invocation cannot be cancelled.
`start_minimized` is an advisory show request, never a foreground/minimization
guarantee; the receipt says so explicitly.

Build in a private reconstruction of the exact base source, preserving its
Cargo.lock. Apply `cua-0.14.1-launch-discovery.patch` at the upstream repository
root. The Windows MSVC toolchain must include its matching Spectre libraries;
do not disable the upstream mitigation requirement. Prefer the upstream pinned
Rust toolchain. Any different compiler must be recorded in the build receipt.

From `libs/cua-driver/rust`, set build-process `CUA_DRIVER_SOURCE_SHA` to
`kait-cua-0.14.1+7d27cc00e91bf6b86f311a9fcc835702cd9a2fa1b2966100bc3066fd1a01c98f`
and run:

```text
cargo build --locked --release -p cua-driver --bin cua-driver
cargo test --locked --release -p platform-windows --lib kait_
```

`package_driver.py` accepts the exact official Windows x86_64 wheel, the built
EXE and an output directory. It verifies the original wheel hash, retains the
wrapper/SDK/license, replaces only the daemon, labels the distribution
`0.14.1+kait.3`, and regenerates wheel RECORD hashes. It never activates a
manifest or edits the installed upstream package.

An explicit deployment may place the resulting wheel at the connector manifest's
`artifacts/cua_driver-0.14.1+kait.3-py3-none-win_amd64.whl`. The manifest is the
single selection record: replace only the `--from` argument with that relative
path and add `metadata.runtime_artifact` with kind `kait_patched_wheel`, that
`wheel_path`, the packaging receipt's `wheel_sha256`/`binary_sha256`, the exact
`base_source_commit`, `patch_sha256`, and `compiled_source_id` above. Official
release metadata describes the base, not the modified daemon. The adapter
resolves this fixed path relative to the manifest and checks both hashes before
use. Missing, replaced or mismatched artifacts fail closed without an upstream
fallback. A selected patched build's capture evidence must expose its exact
compiled identity; a pristine or unidentified build is refused.

Source tests and a built wheel are not activation evidence. Existing runtime
processes require an authorized service-generation replacement and a new guarded
session, followed by dedicated-window acceptance. Ordinary operator `client_local`
redeployment and managed AI restart continuity retain their separate contracts;
neither source tests nor startup health alone proves application control.
