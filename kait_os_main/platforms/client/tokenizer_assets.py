"""Offline inputs for the two encodings prewarmed by the client token counter."""
from __future__ import annotations

import hashlib
import os
import stat
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

# tiktoken.load keys files by SHA-1 of the source URL. Only the following
# SHA-256 digests (as checked by the encoding constructors) authorize bytes.
BPE_FILES = {
    '9b5ad71b2ce5302211f9c61530b329a4922fc6a4': '223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7',
    'fb374d419588a4632f3f557e76b4b70aebbca790': '446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d',
}
PROVIDER = 'tiktoken_ext.openai_public'
_PROVIDER_SHA256 = '954392738e60d0fb6dca1dad80872efc47c8e2733babecbbf0a23970ed66c2cb'
_NOTICE_SHA256 = '418cb499b436128d653d79941333a5437b7be2ea9213dcc2f04d15d5d2c51d86'
_CACHE_ENV = 'TIKTOKEN_CACHE_DIR'


def _verified(path: Path, digest: str, *, text: bool = False) -> bytes:
    try:
        info = path.lstat()
        if (not path.is_absolute() or path.resolve(strict=True) != path or not stat.S_ISREG(info.st_mode)
                or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or not 0 < info.st_size <= 4 * 1024**2):
            raise ValueError('Invalid or linked tokenizer asset')
        raw = path.read_bytes()
    except (OSError, RuntimeError) as exc:
        raise ValueError('Missing or inaccessible tokenizer asset') from exc
    if text:
        raw = raw.replace(b'\r\n', b'\n')
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError('Unexpected tokenizer asset digest')
    return raw


def _build_inputs() -> dict[str, bytes]:
    # The distribution's dynamic provider is code, not a second vendor copy.
    import importlib.util
    import sys
    from importlib.metadata import distribution

    cache = Path(os.environ.get(_CACHE_ENV, ''))
    if not cache.is_absolute():
        raise ValueError('Set TIKTOKEN_CACHE_DIR to an absolute, prepopulated tokenizer cache')
    files = {key: _verified(cache / key, digest) for key, digest in BPE_FILES.items()}
    dist = distribution('tiktoken')
    provider = Path(dist.locate_file('tiktoken_ext/openai_public.py'))
    spec = importlib.util.find_spec(PROVIDER)
    notices = [Path(dist.locate_file(item)) for item in dist.files or ()
               if item.as_posix().endswith('.dist-info/licenses/LICENSE')]
    if (not spec or not spec.origin or Path(spec.origin) != provider or len(notices) != 1
            or not all(p.is_relative_to(Path(sys.prefix).resolve()) for p in (provider, *notices))):
        raise ValueError('Unverified tokenizer provider or license owner')
    _verified(provider, _PROVIDER_SHA256, text=True)
    files['TIKTOKEN-LICENSE'] = _verified(notices[0], _NOTICE_SHA256, text=True)
    return files


def stage_tokenizer_assets(destination: Path) -> None:
    files = _build_inputs()
    destination.mkdir(parents=True, exist_ok=False)
    for name, raw in files.items():
        with (destination / name).open('xb') as target:
            target.write(raw)


@contextmanager
def tokenizer_cache(root: Path) -> Iterator[None]:
    """Only for single-threaded startup/build; restore even on import failure."""
    previous = os.environ.get(_CACHE_ENV)
    os.environ[_CACHE_ENV] = str(root)
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(_CACHE_ENV, None)
        else:
            os.environ[_CACHE_ENV] = previous


def warm_bundled_tokenizer(root: Path) -> None:
    # Do not let the library's invalid-cache fallback delete a file or fetch it.
    for key, digest in BPE_FILES.items():
        _verified(root / key, digest)
    with tokenizer_cache(root):
        import tiktoken

        for name in ('cl100k_base', 'o200k_base'):
            tiktoken.get_encoding(name)
