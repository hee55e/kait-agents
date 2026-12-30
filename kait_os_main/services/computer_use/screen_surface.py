"""Policy-filtered *real display* frames and measured screen-point resolution.

Trusted service seam, not a public authorization API. Construct one instance per
exact CU session/owner generation; close it on session cleanup. Both callbacks
must revalidate that binding and the CURRENT policy, not capture an old grant.
``authorize_desktop()`` requires desktop-read consent, not an app grant.
``authorize_window(binding, 'read'|'input')`` reuses the ordinary app/tier gate;
return None/True on admission, False or raise ComputerUsePolicyError on denial.
No callback means no call; no default consent, auto-grant, input or asset writes.

Only masked PNG leaves this service. Raw Pillow images are closed in finally.
Unknown/background/gap pixels start black; measured opaque window regions are
the only reveal candidates. Native Z order determines visible ownership: denied
foreground masks backing pixels, but a denied desktop behind an allowed opaque
foreground must not black out that foreground. Layered/transparent windows are
never reveal candidates; actual visible bounds and conservative corner clipping
exclude invisible resize borders and rounded-corner backing pixels. This is conservative
redaction of one actual display capture, NOT a window collage. A continuously
pumped WinEvent watch rejects changes, including ABA/occlusion, until frame TTL.
Pixels, application content and titles are never included in masking metadata.
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import math
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Protocol

from kait_os_main.contracts.computer_use.categories import UNRESOLVED_APP_CATEGORY, mandatory_category, ComputerUseAppCategory
from kait_os_main.contracts.computer_use.models import ComputerUseElevation
from kait_os_main.contracts.computer_use import ComputerUsePolicyError
from .session_state import WindowBinding

Rect = tuple[int, int, int, int]
AuthorizeDesktop = Callable[[], object]
AuthorizeWindow = Callable[[WindowBinding, str], object]


class ScreenSurfaceError(RuntimeError):
    """No input was sent; code is safe to expose, unlike native exception text."""
    def __init__(self, code: str, *, diagnostics: dict | None = None):
        self.code = code
        self.diagnostics = {}
        for key,value in (diagnostics or {}).items():
            if key == 'diagnostic_id' and isinstance(value,str) and len(value)==16 and all(c in '0123456789abcdef' for c in value):
                self.diagnostics[key]=value
            elif key in {'authorized_surface_count','excluded_owned_overlay_count'} and type(value) is int and 0<=value<=2048:
                self.diagnostics[key]=value
        super().__init__(code)


@dataclass(frozen=True)
class ScreenMonitor:
    monitor_id: str
    rect: Rect
    dpi_x: int
    dpi_y: int
    rotation: int
    primary: bool = False


@dataclass(frozen=True)
class ScreenWindow:
    binding: WindowBinding
    rect: Rect
    client_origin: tuple[int, int]
    dpi: int
    process_instances: tuple[tuple[str, str], ...]
    display_protected: bool
    translucent: bool
    visible_rect: Rect | None = None
    corner_radius: int = 0
    # Windows proved this layered window renders no pixel (LWA_ALPHA alpha=0).
    # It neither reveals nor occludes: it is absent from the pixel composition.
    paints_nothing: bool = False

    def identity_key(self) -> tuple:
        b = self.binding
        return (b.window_id, b.pid, b.process_instance_id, b.window_instance_id,
                b.identity.decision_key() if b.identity else None, self.process_instances,
                self.rect, self.client_origin, self.dpi, self.display_protected, self.translucent,
                self.visible_rect, self.corner_radius, self.paints_nothing)


@dataclass(frozen=True)
class ScreenSnapshot:
    monitors: tuple[ScreenMonitor, ...]
    windows: tuple[ScreenWindow, ...]  # top to bottom native Z order, not titles

    @property
    def topology_token(self) -> str:
        data = [(m.monitor_id, m.rect, m.dpi_x, m.dpi_y, m.rotation, m.primary) for m in self.monitors]
        return hashlib.sha256(json.dumps(data, separators=(',', ':')).encode()).hexdigest()

    def scene_key(self) -> tuple:
        return self.topology_token, tuple(w.identity_key() for w in self.windows)


class ScreenWatch(Protocol):
    def revision(self) -> int: ...
    def close(self) -> None: ...


class ScreenHost(Protocol):
    def assert_default_input_desktop(self) -> None: ...
    def screen_snapshot(self) -> ScreenSnapshot: ...
    def screen_watch(self) -> ScreenWatch: ...
    def capture_screen_pixels(self, bounds: Rect): ...
    def screen_window_from_point(self, x: int, y: int) -> ScreenWindow: ...


@dataclass(frozen=True)
class CapturedScreen:
    frame_id: str
    png: bytes = field(repr=False)
    metadata: dict[str, object]


@dataclass(frozen=True)
class ResolvedScreenTarget:
    """Measured intent only; NOT dispatch permission. Revalidate in actuator guard."""
    basis_frame_id: str
    window: WindowBinding
    screen_x: int
    screen_y: int
    window_x: int  # physical px relative to GetWindowRect (existing CU window input)
    window_y: int
    client_x: int
    client_y: int
    topology_token: str
    target_key: tuple = field(repr=False)


@dataclass
class _Frame:
    result: CapturedScreen
    snapshot: ScreenSnapshot
    bounds: Rect
    revision: int
    created: float
    mask: object
    excluded_keys: tuple = ()


def _valid_rect(rect: Rect) -> bool:
    return len(rect) == 4 and all(type(n) is int for n in rect) and rect[0] < rect[2] and rect[1] < rect[3]


def _inside(x: int, y: int, rect: Rect) -> bool:
    return rect[0] <= x < rect[2] and rect[1] <= y < rect[3]


def _reason(window: ScreenWindow) -> str | None:
    b, ident = window.binding, window.binding.identity
    if (ident is None or not b.process_instance_id or not ident.app_id or not ident.surface_class
            or not window.process_instances or UNRESOLVED_APP_CATEGORY in ident.categories):
        return 'identity_unverified'
    if mandatory_category(ident.categories) or ident.secure_input or window.display_protected:
        return 'protected_surface'
    if ident.elevation is not ComputerUseElevation.NONE:
        return 'privilege_unverified_or_elevated'
    if window.translucent:
        return 'translucent_surface'
    return None


def _admit(callback: Callable, *args) -> None:
    if callback(*args) is False:
        raise ScreenSurfaceError('screen_policy_denied')


class ScreenSurfaceService:
    """Serialized, one-current-frame service. Native watch expires automatically."""
    def __init__(self, host: ScreenHost, *, scope_key: str, max_age_seconds: float = 10,
                 exclude_window: Callable[[WindowBinding], bool] | None = None):
        if not scope_key or not 0 < max_age_seconds <= 30:
            raise ValueError('Trusted session scope and bounded frame TTL required')
        self.host = host
        self.scope_key = scope_key
        self.max_age_seconds = max_age_seconds
        self._exclude_window = exclude_window
        self._frame: _Frame | None = None
        self._watch: ScreenWatch | None = None
        self._timer: threading.Timer | None = None
        self._lock = threading.RLock()
        self._closed = False

    def __enter__(self): return self
    def __exit__(self, *args): self.close()

    def _clear(self):
        if self._timer:
            self._timer.cancel(); self._timer = None
        if self._frame:
            self._frame.mask.close(); self._frame = None
        if self._watch:
            self._watch.close(); self._watch = None

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._clear()

    def _expire(self, frame_id):
        with self._lock:
            if self._frame and self._frame.result.frame_id == frame_id:
                self._clear()

    def _ordinary(self):
        if self._closed: raise ScreenSurfaceError('screen_service_closed')
        self.host.assert_default_input_desktop()

    def _snapshot(self):
        snap = self.host.screen_snapshot()
        if (not snap.monitors or len(snap.monitors) > 32 or len(snap.windows) > 2048
                or any(not _valid_rect(m.rect) or min(m.dpi_x, m.dpi_y) <= 0 for m in snap.monitors)
                or any(not _valid_rect(w.rect) for w in snap.windows)):
            raise ScreenSurfaceError('screen_geometry_unverified')
        return snap

    def _excluded(self, window: ScreenWindow) -> bool:
        # Exact current-session indicator ownership removes only its benign
        # click-through visual plane; this NEVER grants its backing pixels.
        # The runtime correctly labels its own Python process agent_control,
        # unlike an external probe. That one category must not short-circuit
        # the ownership proof, while all other safety facts remain mandatory.
        if not window.translucent or self._exclude_window is None:
            return False
        reason = _reason(window)
        if reason == 'protected_surface':
            identity = window.binding.identity
            own_category = ComputerUseAppCategory.AGENT_CONTROL.value
            if (identity is None or own_category not in identity.categories
                    or window.display_protected or identity.secure_input
                    or identity.elevation is not ComputerUseElevation.NONE
                    or mandatory_category(identity.categories - {own_category})):
                return False
        elif reason != 'translucent_surface':
            return False
        return self._exclude_window(window.binding) is True

    def _exclusion_keys(self, snapshot):
        return tuple(w.identity_key() for w in snapshot.windows if self._excluded(w))

    def capture_screen(self, *, authorize_desktop: AuthorizeDesktop,
                       authorize_window: AuthorizeWindow, monitor_id: str | None = None) -> CapturedScreen:
        from PIL import Image, ImageDraw
        with self._lock:
            raw = masked = mask = None
            try:
                self._ordinary()
                _admit(authorize_desktop)
                if self._timer: self._timer.cancel(); self._timer = None
                if self._frame: self._frame.mask.close(); self._frame = None
                if self._watch is None: self._watch = self.host.screen_watch()
                revision = self._watch.revision()
                before = self._snapshot()
                excluded_keys = self._exclusion_keys(before)
                monitors = [m for m in before.monitors if monitor_id is None or m.monitor_id == monitor_id]
                if not monitors: raise ScreenSurfaceError('screen_monitor_not_found')
                bounds = (min(m.rect[0] for m in monitors), min(m.rect[1] for m in monitors),
                          max(m.rect[2] for m in monitors), max(m.rect[3] for m in monitors))
                width, height = bounds[2]-bounds[0], bounds[3]-bounds[1]
                if max(width,height) > 32768 or width*height > 64_000_000:
                    raise ScreenSurfaceError('screen_capture_too_large')
                mask = Image.new('L', (width,height), 0)
                draw = ImageDraw.Draw(mask)
                denied = []
                authorized_count = 0
                refusal_counts = {}
                policy_codes = {}
                def paint(rect, value, padding=0, radius=0):
                    left,top = max(bounds[0],rect[0]-padding),max(bounds[1],rect[1]-padding)
                    right,bottom = min(bounds[2],rect[2]+padding),min(bounds[3],rect[3]+padding)
                    if left < right and top < bottom:
                        box = (left-bounds[0],top-bounds[1],right-bounds[0]-1,bottom-bounds[1]-1)
                        if radius:
                            draw.rounded_rectangle(box, radius=radius, fill=value)
                        else:
                            draw.rectangle(box, fill=value)
                # Compose permission in the same bottom-to-top order as pixels.
                # Glass/unknown/protected surfaces remain black, not revealers.
                for w in reversed(before.windows):
                    # A window that provably paints no pixel is not a surface at
                    # all. Painting it black would erase the already-masked
                    # windows beneath it; admitting it would reveal them. Skip.
                    if w.paints_nothing:
                        continue
                    if self._excluded(w):
                        continue
                    reason = _reason(w)
                    if reason is None:
                        try: _admit(authorize_window, w.binding, 'read')
                        except (ComputerUsePolicyError, ScreenSurfaceError) as refused:
                            reason = 'read_policy_denied'
                            # Closed codes only: never log native text, identity or paths.
                            if isinstance(refused,ComputerUsePolicyError):
                                code = refused.error.code.value
                                cause = (refused.error.details or {}).get('cause')
                                if isinstance(cause,str) and cause in {'app_not_granted','app_tier','connector_disabled'}:
                                    code += ':'+cause
                            else:
                                code = (refused.code if isinstance(refused.code,str) and refused.code in {
                                    'screen_session_or_policy_changed','screen_window_identity_unverified',
                                    'screen_policy_denied'} else 'screen_policy_or_scope_denied')
                            policy_codes[code] = policy_codes.get(code,0)+1
                    if reason:
                        denied.append((w.rect,reason))
                        refusal_counts[reason] = refusal_counts.get(reason,0)+1
                        paint(w.rect,0,padding=16)
                    else:
                        authorized_count += 1
                        # Hide non-client backing; reveal only the measured,
                        # visible non-layered opaque shape.
                        paint(w.rect,0)
                        paint(w.visible_rect or w.rect,255,radius=w.corner_radius)
                # A virtual desktop can contain non-monitor holes; never expose them.
                monitor_mask = Image.new('L',(width,height),0)
                try:
                    md = ImageDraw.Draw(monitor_mask)
                    for m in monitors:
                        md.rectangle((m.rect[0]-bounds[0],m.rect[1]-bounds[1],m.rect[2]-bounds[0]-1,m.rect[3]-bounds[1]-1), fill=255)
                    from PIL import ImageChops
                    combined = ImageChops.multiply(mask, monitor_mask)
                    mask.close(); mask = combined
                finally: monitor_mask.close()
                if mask.getbbox() is None:
                    diagnostic = {'diagnostic_id':secrets.token_hex(8),
                                  'authorized_surface_count':authorized_count,
                                  'excluded_owned_overlay_count':len(excluded_keys)}
                    # Detailed aggregates stay on the privileged log surface;
                    # the public refusal does not disclose denied app identities.
                    logging.getLogger(__name__).warning(
                        'Screen empty scope diagnostic=%s refusals=%s policy_codes=%s',
                        diagnostic,refusal_counts,policy_codes)
                    raise ScreenSurfaceError('screen_no_visible_granted_surface',diagnostics=diagnostic)
                visible_pixels = mask.histogram()[255]
                self._ordinary()
                raw = self.host.capture_screen_pixels(bounds)
                if raw.size != (width,height) or raw.mode != 'RGB':
                    raise ScreenSurfaceError('screen_capture_geometry_mismatch')
                after = self._snapshot()
                self._ordinary()
                _admit(authorize_desktop)
                # Revalidate current read permissions as well as all native facts.
                for w in after.windows:
                    if self._excluded(w):
                        continue
                    if _reason(w) is None:
                        try: _admit(authorize_window,w.binding,'read')
                        except (ComputerUsePolicyError,ScreenSurfaceError):
                            if not any(w.rect == rect for rect,_ in denied):
                                raise ScreenSurfaceError('screen_read_policy_changed')
                if (before.scene_key() != after.scene_key() or revision != self._watch.revision()
                        or excluded_keys != self._exclusion_keys(after)):
                    raise ScreenSurfaceError('screen_capture_raced')
                masked = Image.new('RGB',(width,height),(0,0,0))
                masked.paste(raw,(0,0),mask)
                output = io.BytesIO(); masked.save(output,format='PNG')
                # Encoding is inside the race window too.
                self._ordinary()
                if revision != self._watch.revision(): raise ScreenSurfaceError('screen_capture_raced')
                frame_id = 'screen_' + secrets.token_hex(16)
                metadata = {
                    'frame_id':frame_id, 'coordinate_space':'image_pixel',
                    'unit':'physical_screen_px','origin_x':bounds[0],'origin_y':bounds[1],
                    'width':width,'height':height,'scale_x':1.0,'scale_y':1.0,
                    'capture_rect':list(bounds),'topology_token':before.topology_token,
                    'capture_method':'pillow_win32_display', 'scope':'monitor' if monitor_id else 'virtual_desktop',
                    'monitors':[{'monitor_id':m.monitor_id,'rect':list(m.rect),'dpi_x':m.dpi_x,'dpi_y':m.dpi_y,
                                 'rotation':m.rotation,'primary':m.primary} for m in monitors],
                    'masking':{'strategy':'black_default_visible_z_order','background_masked':True,
                        'visible_pixel_count':visible_pixels,
                        'excluded_owned_overlay_count':len(excluded_keys),
                        'masked_surface_count':len(denied), 'padding_px':16,
                        'regions':[{'rect':list(rect),'reason':reason} for rect,reason in denied]},
                    'max_age_seconds':self.max_age_seconds,
                }
                result = CapturedScreen(frame_id,output.getvalue(),metadata)
                self._frame = _Frame(result,before,bounds,revision,time.monotonic(),mask,excluded_keys)
                mask = None  # owned by _Frame; raw is NEVER retained
                self._timer = threading.Timer(self.max_age_seconds,self._expire,args=(frame_id,))
                self._timer.daemon = True; self._timer.start()
                return result
            except BaseException:
                self._clear()
                raise
            finally:
                for image in (raw,masked,mask):
                    if image is not None: image.close()

    def _current(self, frame_id):
        self._ordinary()
        frame = self._frame
        if (frame is None or frame.result.frame_id != frame_id
                or time.monotonic()-frame.created > self.max_age_seconds or self._watch is None
                or frame.revision != self._watch.revision()):
            raise ScreenSurfaceError('screen_frame_stale')
        current = self._snapshot()
        if (current.scene_key() != frame.snapshot.scene_key()
                or self._exclusion_keys(current) != frame.excluded_keys):
            raise ScreenSurfaceError('screen_frame_stale')
        return frame

    def resolve_screen_target(self, frame_id: str, x: int, y: int, *, coordinate_space: str,
                              authorize_desktop: AuthorizeDesktop,
                              authorize_window: AuthorizeWindow) -> ResolvedScreenTarget:
        with self._lock:
            _admit(authorize_desktop)
            frame = self._current(frame_id)
            if any(type(n) not in (int,float) or not math.isfinite(n) or int(n) != n for n in (x,y)):
                raise ScreenSurfaceError('screen_coordinate_invalid')
            x,y = int(x),int(y)
            if coordinate_space == 'image_pixel': sx,sy = x+frame.bounds[0],y+frame.bounds[1]
            elif coordinate_space == 'physical_screen_px': sx,sy = x,y
            else: raise ScreenSurfaceError('screen_coordinate_space_unsupported')
            if (not _inside(sx,sy,frame.bounds) or not any(_inside(sx,sy,m.rect) for m in frame.snapshot.monitors)
                    or frame.mask.getpixel((sx-frame.bounds[0],sy-frame.bounds[1])) != 255):
                raise ScreenSurfaceError('screen_point_masked_or_outside')
            hit = self.host.screen_window_from_point(sx,sy)
            # WindowFromPoint skips disabled/transparent HWNDs. An upper scene
            # rectangle can still occlude the pixels: never click through it.
            expected = next((w for w in frame.snapshot.windows
                             if not self._excluded(w) and _inside(sx,sy,w.rect)),None)
            if expected is None or expected.identity_key() != hit.identity_key() or _reason(hit):
                raise ScreenSurfaceError('screen_point_identity_changed')
            # WindowFromPoint/root is the target, NEVER a nearest/title/selected fallback.
            if not _inside(sx,sy,hit.rect): raise ScreenSurfaceError('screen_point_identity_changed')
            _admit(authorize_window,hit.binding,'read')
            _admit(authorize_window,hit.binding,'input')
            repeat = self.host.screen_window_from_point(sx,sy)
            if repeat.identity_key() != hit.identity_key(): raise ScreenSurfaceError('screen_point_identity_changed')
            self._current(frame_id)
            _admit(authorize_desktop)
            return ResolvedScreenTarget(frame_id,hit.binding,sx,sy,sx-hit.rect[0],sy-hit.rect[1],
                sx-hit.client_origin[0],sy-hit.client_origin[1],frame.snapshot.topology_token,hit.identity_key())

    def validate_target(self, target: ResolvedScreenTarget, *, authorize_desktop: AuthorizeDesktop,
                        authorize_window: AuthorizeWindow) -> ResolvedScreenTarget:
        """Call inside the existing actuator pre-dispatch guard; does not inject input."""
        current = self.resolve_screen_target(target.basis_frame_id,target.screen_x,target.screen_y,
            coordinate_space='physical_screen_px',authorize_desktop=authorize_desktop,authorize_window=authorize_window)
        if current.target_key != target.target_key: raise ScreenSurfaceError('screen_point_identity_changed')
        return current
