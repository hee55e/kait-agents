#!/usr/bin/env python3
"""Build the upload zip for the Microsoft Edge Add-ons and Chrome Web Store listings.

Run from anywhere (Python 3.10+, standard library only, no install step)::

    python kait_browser_extension/store/package_extension.py            # writes store/dist/<name>.zip
    python kait_browser_extension/store/package_extension.py --check    # validate only, write nothing
    python kait_browser_extension/store/package_extension.py --out DIR  # choose the output folder

One zip serves both stores. In order, this script:

1. checks ``manifest.json`` against what the stores accept and against what our submission
   answers say (``store/forms.md`` justifies exactly :data:`JUSTIFIED_PERMISSIONS`; a new
   permission, host access or content script has to be justified and disclosed there first);
2. requires an exact match to the Desktop extension file list in the private
   checkout's ``kait_desktop/package.json``. Dev-only files, this store folder
   and dotfiles do not participate. An unexplained extra file blocks packaging;
3. checks that every file the manifest, the HTML pages, the stylesheets and the ES module
   imports reference is in that set, and that nothing is loaded from the network;
4. copies ``manifest.json`` without its ``"key"`` member -- both stores refuse an upload
   that carries one and each assigns its own extension id. The member is removed as text,
   never by re-dumping JSON, and the result is parsed and compared with the source;
5. writes a deterministic zip (sorted entries, fixed timestamps and attributes), then
   re-opens it and compares every entry with the source.

Do not import this file as a module from inside the extension folder: Python would leave a
``__pycache__`` folder here, and Chrome and Edge refuse to "Load unpacked" a folder that
contains a name starting with ``_``. The Desktop build excludes ``store/`` entirely.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import struct
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlsplit

EXTENSION_DIR = Path(__file__).resolve().parents[1]
STORE_DIRNAME = "store"
DEFAULT_OUT_DIR = EXTENSION_DIR / STORE_DIRNAME / "dist"
PACKAGE_BASENAME = "kait-browser-connector"

# Top-level entries the browser never reads. The first three are the ones the Desktop build
# leaves out too; the store folder holds this script and the listing documents.
DEV_ONLY_TOP_LEVEL = frozenset({"package.json", "package-lock.json", "test", "node_modules", STORE_DIRNAME})
JUNK_FILE_NAMES = frozenset({"thumbs.db", "desktop.ini"})
# Chrome reserves names starting with "_" ("Filenames starting with "_" are reserved for use by
# the system"); only the i18n folder may use one.
ALLOWED_RESERVED_NAMES = frozenset({"_locales"})

# store/forms.md answers the stores' "justify this permission" questions for exactly these.
JUSTIFIED_PERMISSIONS = ("debugger", "tabs", "storage", "tabGroups", "nativeMessaging", "alarms")
# Manifest members our store answers and privacy policy do not describe. Adding one changes
# what reviewers and users are told, so the documents change first, then this list.
UNDISCLOSED_MANIFEST_KEYS = (
    "host_permissions",
    "optional_permissions",
    "optional_host_permissions",
    "content_scripts",
    "externally_connectable",
    "web_accessible_resources",
    "oauth2",
    "declarative_net_request",
    "chrome_url_overrides",
    "update_url",
)
# Chrome manifest limits; the Web Store shows "description" as the summary (132 characters).
MAX_NAME_CHARS = 75
MAX_DESCRIPTION_CHARS = 132
RECOMMENDED_SHORT_NAME_CHARS = 12
REQUIRED_ICON_SIZES = ("128",)
TEXT_SUFFIXES = frozenset({".js", ".mjs", ".html", ".htm", ".css", ".json"})

# Entries get fixed metadata so the same source always produces the same bytes.
FIXED_ZIP_TIME = (2026, 1, 1, 0, 0, 0)
ZIP_CREATE_SYSTEM_UNIX = 3
ZIP_FILE_MODE = 0o100644

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_MESSAGE_REFERENCE = re.compile(r"^__MSG_([A-Za-z0-9_@]+)__$")
_VERSION_PART = re.compile(r"^(0|[1-9]\d{0,4})$")
_KEY_STRING = r'"key"\s*:\s*"(?:[^"\\]|\\.)*"'
_KEY_LAST_MEMBER = re.compile(r",\s*" + _KEY_STRING + r"(?=\s*\})")
_KEY_LEADING_MEMBER = re.compile(_KEY_STRING + r"\s*,\s*")
_HTML_REFERENCE = re.compile(r"<(?:script|img|link|iframe|source)\b[^>]*?\b(?:src|href)\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)
_CSS_REFERENCE = re.compile(r"url\(\s*[\"']?([^\"')]+)[\"']?\s*\)|@import\s+[\"']([^\"']+)[\"']", re.IGNORECASE)
_JS_STATIC_IMPORT = re.compile(r"\b(?:import|export)\s*(?:[\w*{}\s,$]+?\s*from\s*)?[\"']([^\"']+)[\"']")
_JS_DYNAMIC_IMPORT = re.compile(r"\bimport\s*\(\s*[\"']([^\"']+)[\"']\s*\)")
_JS_WORKER_SCRIPT = re.compile(r"\bimportScripts\s*\(")


class PackagingError(RuntimeError):
    """The extension folder cannot be turned into a store upload as it is."""


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def error(self, message: str) -> None:
        self.errors.append(message)

    def warn(self, message: str) -> None:
        self.warnings.append(message)


# --------------------------------------------------------------------------- manifest


def _png_size(data: bytes) -> tuple[int, int] | None:
    if len(data) < 24 or not data.startswith(_PNG_SIGNATURE) or data[12:16] != b"IHDR":
        return None
    width, height = struct.unpack(">II", data[16:24])
    return width, height


def _valid_version(value: object) -> bool:
    if not isinstance(value, str) or not value:
        return False
    parts = value.split(".")
    return 1 <= len(parts) <= 4 and all(_VERSION_PART.match(part) and int(part) <= 65535 for part in parts)


def _script_src_is_self_only(csp: str) -> bool:
    for directive in csp.split(";"):
        tokens = directive.split()
        if tokens and tokens[0].lower() == "script-src":
            return tokens[1:] == ["'self'"]
    return False


def check_manifest(manifest: dict, source: Path, report: Report) -> None:
    if manifest.get("manifest_version") != 3:
        report.error("manifest_version must be 3 (both stores accept only Manifest V3 for new items)")

    name = manifest.get("name")
    if not isinstance(name, str) or not name.strip():
        report.error("manifest name is missing")
    elif len(name) > MAX_NAME_CHARS:
        report.error(f"manifest name is {len(name)} characters; the limit is {MAX_NAME_CHARS}")

    short_name = manifest.get("short_name")
    if isinstance(short_name, str) and len(short_name) > RECOMMENDED_SHORT_NAME_CHARS:
        report.warn(
            f"short_name '{short_name}' is {len(short_name)} characters; Chrome recommends at most "
            f"{RECOMMENDED_SHORT_NAME_CHARS} (a recommendation, not a store rule)"
        )

    description = manifest.get("description")
    if not isinstance(description, str) or not description.strip():
        report.error("manifest description is missing (both stores show it as the short description)")
    else:
        for locale, text in _resolved_texts(manifest, source, description, report):
            if len(text) > MAX_DESCRIPTION_CHARS:
                report.error(
                    f"manifest description ({locale}) is {len(text)} characters; the Chrome Web Store limit is {MAX_DESCRIPTION_CHARS}"
                )

    if not _valid_version(manifest.get("version")):
        report.error("manifest version must be one to four dot-separated integers 0-65535 without leading zeros")

    if not isinstance(manifest.get("minimum_chrome_version"), str):
        report.warn("minimum_chrome_version is not set; older browsers would install an extension that cannot run")

    permissions = manifest.get("permissions", [])
    if not isinstance(permissions, list) or not all(isinstance(item, str) for item in permissions):
        report.error("manifest permissions must be a list of strings")
        permissions = []
    unjustified = sorted(set(permissions) - set(JUSTIFIED_PERMISSIONS))
    if unjustified:
        report.error(
            f"permissions {unjustified} have no store justification; add them to store/forms.md, the privacy "
            "policies and JUSTIFIED_PERMISSIONS first"
        )
    for member in UNDISCLOSED_MANIFEST_KEYS:
        if member in manifest:
            report.error(f"manifest has '{member}', which the store answers and privacy policy do not describe yet")

    csp = manifest.get("content_security_policy")
    extension_pages = csp.get("extension_pages") if isinstance(csp, dict) else None
    if not isinstance(extension_pages, str) or not _script_src_is_self_only(extension_pages):
        report.error("content_security_policy.extension_pages must keep script-src 'self' (no remote or eval'd code)")

    icons = manifest.get("icons")
    if not isinstance(icons, dict):
        report.error("manifest icons are missing")
        icons = {}
    for size in REQUIRED_ICON_SIZES:
        if size not in icons:
            report.error(f"a {size}x{size} icon is required (the Chrome Web Store icon and the Edge logo minimum)")
    for size, relative in sorted(icons.items()):
        path = source / str(relative)
        if not path.is_file():
            continue  # reported by the reference check
        dimensions = _png_size(path.read_bytes())
        if dimensions is None:
            report.error(f"icon {relative} is not a PNG file")
        elif str(size).isdigit() and dimensions != (int(size), int(size)):
            report.error(f"icon {relative} is {dimensions[0]}x{dimensions[1]}, declared as {size}x{size}")


def _resolved_texts(manifest: dict, source: Path, value: str, report: Report) -> list[tuple[str, str]]:
    """The text a manifest string shows: itself, or its message in every _locales language."""
    match = _MESSAGE_REFERENCE.match(value)
    if match is None:
        return [("literal", value)]
    default_locale = manifest.get("default_locale")
    locales_dir = source / "_locales"
    if not isinstance(default_locale, str) or not (locales_dir / default_locale / "messages.json").is_file():
        report.error(f"'{value}' needs default_locale and _locales/<default_locale>/messages.json")
        return []
    texts: list[tuple[str, str]] = []
    for messages_path in sorted(locales_dir.glob("*/messages.json")):
        try:
            messages = json.loads(messages_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            report.error(f"{messages_path.relative_to(source).as_posix()} is not valid UTF-8 JSON")
            continue
        entry = messages.get(match.group(1)) if isinstance(messages, dict) else None
        text = entry.get("message") if isinstance(entry, dict) else None
        if isinstance(text, str):
            texts.append((messages_path.parent.name, text))
        elif messages_path.parent.name == default_locale:
            report.error(f"_locales/{default_locale}/messages.json has no message '{match.group(1)}'")
    return texts


def manifest_without_key(text: str) -> tuple[str, bool]:
    """Remove the top-level ``"key"`` member as text; returns (text, removed)."""
    source = json.loads(text)
    if not isinstance(source, dict) or "key" not in source:
        return text, False
    matches = list(_KEY_LAST_MEMBER.finditer(text)) or list(_KEY_LEADING_MEMBER.finditer(text))
    if len(matches) != 1:
        raise PackagingError('could not remove "key" from manifest.json as text (expected exactly one member)')
    match = matches[0]
    stripped = text[: match.start()] + text[match.end() :]
    expected = {name: value for name, value in source.items() if name != "key"}
    if json.loads(stripped) != expected:
        raise PackagingError('removing "key" from manifest.json changed something else; fix the manifest layout')
    return stripped, True


# --------------------------------------------------------------------------- files


def _desktop_members() -> set[str]:
    package = EXTENSION_DIR.parent / "kait_desktop" / "package.json"
    config = json.loads(package.read_text(encoding="utf-8"))
    matches = [item.get("filter") for item in config["build"]["extraResources"]
               if item.get("to") == "kait_browser_extension" and item.get("from") == "../kait_browser_extension"]
    if len(matches) != 1 or not isinstance(matches[0], list) or not matches[0]:
        raise PackagingError("Missing or ambiguous Desktop extension inventory")
    paths = matches[0]
    if (any(not isinstance(path, str) or not re.fullmatch(r"[\w-]+(?:/[\w-]+)*\.(?:js|json|html|css|png)", path)
            for path in paths) or len({path.casefold() for path in paths}) != len(paths)):
        raise PackagingError("Invalid Desktop extension inventory")
    return set(paths)


def collect_files(source: Path, report: Report) -> list[str]:
    """Relative posix paths of every file that goes into the package, sorted."""
    collected: list[str] = []
    for root, directories, files in os.walk(source):
        root_path = Path(root)
        relative_root = root_path.relative_to(source)
        at_top = relative_root == Path(".")
        kept_directories = []
        for directory in sorted(directories):
            if directory.startswith(".") or (at_top and directory in DEV_ONLY_TOP_LEVEL):
                continue
            candidate = root_path / directory
            if candidate.is_symlink() or getattr(candidate, "is_junction", lambda: False)():
                report.error("Linked directory is not a packaged resource")
                continue
            kept_directories.append(directory)
        directories[:] = kept_directories
        for name in sorted(files):
            if name.startswith(".") or name.lower() in JUNK_FILE_NAMES or (at_top and name in DEV_ONLY_TOP_LEVEL):
                continue
            relative = (relative_root / name).as_posix() if not at_top else name
            if (root_path / name).is_symlink():
                report.error("Linked file is not a packaged resource")
                continue
            collected.append(relative)
    for relative in collected:
        for segment in relative.split("/"):
            if segment.startswith("_") and segment not in ALLOWED_RESERVED_NAMES:
                report.error(f"{relative}: names starting with '_' are reserved by the browser and the upload would be refused")
    if "manifest.json" not in collected:
        report.error("manifest.json is missing from the extension folder root")
    expected = _desktop_members()
    if expected != set(collected):
        report.error("Extension files differ from the Desktop inventory; review missing or additional files")
    return sorted(expected.intersection(collected))


def _local_reference(owner: str, raw: str, report: Report) -> str | None:
    value = raw.strip()
    if not value or value.startswith("#") or value.startswith("data:"):
        return None
    parts = urlsplit(value)
    if parts.scheme or value.startswith("//"):
        report.error(f"{owner} loads '{value}' from outside the package; the stores forbid remote code and assets")
        return None
    path = unquote(parts.path)
    if not path:
        return None
    base = "" if path.startswith("/") else str(Path(owner).parent.as_posix())
    joined = os.path.normpath(os.path.join(base, path.lstrip("/"))).replace("\\", "/")
    if joined.startswith("../") or joined == "..":
        report.error(f"{owner} references '{value}', which is outside the extension folder")
        return None
    return joined


def _manifest_references(manifest: dict) -> set[str]:
    references: set[str] = set()
    background = manifest.get("background")
    if isinstance(background, dict) and isinstance(background.get("service_worker"), str):
        references.add(background["service_worker"])
    action = manifest.get("action")
    if isinstance(action, dict):
        if isinstance(action.get("default_popup"), str):
            references.add(action["default_popup"])
        icon = action.get("default_icon")
        if isinstance(icon, str):
            references.add(icon)
        elif isinstance(icon, dict):
            references.update(str(value) for value in icon.values())
    icons = manifest.get("icons")
    if isinstance(icons, dict):
        references.update(str(value) for value in icons.values())
    for member in ("options_page", "devtools_page"):
        if isinstance(manifest.get(member), str):
            references.add(manifest[member])
    options_ui = manifest.get("options_ui")
    if isinstance(options_ui, dict) and isinstance(options_ui.get("page"), str):
        references.add(options_ui["page"])
    side_panel = manifest.get("side_panel")
    if isinstance(side_panel, dict) and isinstance(side_panel.get("default_path"), str):
        references.add(side_panel["default_path"])
    return {os.path.normpath(item).replace("\\", "/") for item in references}


def check_references(source: Path, files: list[str], manifest: dict, report: Report) -> None:
    packaged = set(files)
    referenced: dict[str, str] = {}
    for item in _manifest_references(manifest):
        referenced.setdefault(item, "manifest.json")
    for relative in files:
        suffix = Path(relative).suffix.lower()
        if suffix not in TEXT_SUFFIXES:
            continue
        raw = (source / relative).read_bytes()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            report.error(f"{relative} is not UTF-8; the browser refuses to load it")
            continue
        control = sum(1 for byte in raw if byte < 0x20 and byte not in (0x09, 0x0A, 0x0D))
        if control:
            report.warn(
                f"{relative} contains {control} raw control byte(s) (for example NUL); the browser runs it, but "
                "reviewers' code viewers may show the file as binary -- prefer escapes such as \\x00"
            )
        candidates: list[str] = []
        if suffix in (".html", ".htm"):
            candidates = [match.group(1) for match in _HTML_REFERENCE.finditer(text)]
        elif suffix == ".css":
            candidates = [match.group(1) or match.group(2) for match in _CSS_REFERENCE.finditer(text)]
        elif suffix in (".js", ".mjs"):
            candidates = [match.group(1) for match in _JS_STATIC_IMPORT.finditer(text)]
            candidates += [match.group(1) for match in _JS_DYNAMIC_IMPORT.finditer(text)]
            for specifier in candidates:
                if not specifier.startswith((".", "/")) and not urlsplit(specifier).scheme:
                    report.error(f"{relative} imports the bare module '{specifier}', which an extension cannot resolve")
            candidates = [item for item in candidates if item.startswith((".", "/")) or urlsplit(item).scheme]
            if _JS_WORKER_SCRIPT.search(text):
                report.warn(f"{relative} calls importScripts(); make sure every script it loads is packaged")
        for candidate in candidates:
            local = _local_reference(relative, candidate, report)
            if local is not None:
                referenced.setdefault(local, relative)
    for item, owner in sorted(referenced.items()):
        if item not in packaged:
            if (source / item).exists():
                report.error(f"{owner} needs {item}, but the package leaves it out")
            else:
                report.error(f"{owner} needs {item}, which does not exist")


# --------------------------------------------------------------------------- zip


def _zip_entry(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, date_time=FIXED_ZIP_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = ZIP_CREATE_SYSTEM_UNIX
    info.external_attr = ZIP_FILE_MODE << 16
    return info


def build_zip_bytes(source: Path, files: list[str], manifest_text: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for relative in files:
            data = manifest_text.encode("utf-8") if relative == "manifest.json" else (source / relative).read_bytes()
            archive.writestr(_zip_entry(relative), data)
    return buffer.getvalue()


def verify_zip(data: bytes, source: Path, files: list[str], expected_manifest: dict) -> None:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        broken = archive.testzip()
        if broken is not None:
            raise PackagingError(f"the zip entry {broken} failed its CRC check")
        names = archive.namelist()
        if names != files:
            raise PackagingError("the zip does not contain exactly the collected files")
        packaged_manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        if "key" in packaged_manifest:
            raise PackagingError('the packaged manifest still carries "key"; both stores would refuse it')
        if packaged_manifest != expected_manifest:
            raise PackagingError("the packaged manifest differs from the source manifest beyond the removed key")
        for relative in files:
            if relative != "manifest.json" and archive.read(relative) != (source / relative).read_bytes():
                raise PackagingError(f"the zip entry {relative} differs from the source file")


def _output_inside_package(source: Path, out_dir: Path) -> bool:
    try:
        relative = out_dir.resolve().relative_to(source.resolve())
    except ValueError:
        return False
    parts = relative.parts
    if not parts:
        return True
    return parts[0] not in DEV_ONLY_TOP_LEVEL and not parts[0].startswith(".")


def package(source: Path, out_dir: Path | None) -> dict:
    """Validate ``source`` and, unless ``out_dir`` is None, write the zip. Returns a summary."""
    report = Report()
    manifest_path = source / "manifest.json"
    if not manifest_path.is_file():
        raise PackagingError(f"{manifest_path} does not exist")
    manifest_text = manifest_path.read_bytes().decode("utf-8")
    manifest = json.loads(manifest_text)
    if not isinstance(manifest, dict):
        raise PackagingError("manifest.json must be a JSON object")

    check_manifest(manifest, source, report)
    files = collect_files(source, report)
    check_references(source, files, manifest, report)
    packaged_manifest_text, key_removed = manifest_without_key(manifest_text)
    expected_manifest = {name: value for name, value in manifest.items() if name != "key"}
    if out_dir is not None and _output_inside_package(source, out_dir):
        report.error(f"the output folder {out_dir} is inside the packaged files; the next build would ship the zip")

    summary: dict = {
        "name": manifest.get("name"),
        "version": manifest.get("version"),
        "source": str(source),
        # Sizes as packaged: manifest.json without "key", every other file byte for byte.
        "files": [
            {
                "path": relative,
                "bytes": len(packaged_manifest_text.encode("utf-8"))
                if relative == "manifest.json"
                else (source / relative).stat().st_size,
            }
            for relative in files
        ],
        "removed_manifest_members": ["key"] if key_removed else [],
        "permissions": list(manifest.get("permissions", [])),
        "warnings": report.warnings,
        "errors": report.errors,
        "zip": None,
        "zip_bytes": None,
        "sha256": None,
    }
    if report.errors:
        return summary

    data = build_zip_bytes(source, files, packaged_manifest_text)
    verify_zip(data, source, files, expected_manifest)
    summary["zip_bytes"] = len(data)
    summary["sha256"] = hashlib.sha256(data).hexdigest()
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        target = out_dir / f"{PACKAGE_BASENAME}-{manifest.get('version')}.zip"
        target.write_bytes(data)
        if target.read_bytes() != data:
            raise PackagingError(f"{target} was not written completely")
        summary["zip"] = str(target)
    return summary


def _print_human(summary: dict) -> None:
    print(f"{summary['name']} {summary['version']}  ({len(summary['files'])} files from {summary['source']})")
    for item in summary["files"]:
        print(f"  {item['bytes']:>8}  {item['path']}")
    if summary["removed_manifest_members"]:
        print('  manifest.json in the zip: "key" removed (each store assigns its own extension id)')
    for message in summary["warnings"]:
        print(f"warning: {message}")
    for message in summary["errors"]:
        print(f"error: {message}", file=sys.stderr)
    if summary["errors"]:
        return
    print(f"zip: {summary['zip'] or '(not written: --check)'}")
    print(f"     {summary['zip_bytes']} bytes, sha256 {summary['sha256']}")
    if summary["zip"]:
        print("Upload this same zip to Microsoft Partner Center (Edge Add-ons) and the Chrome Web Store dashboard.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the KAIT Browser Connector store upload zip.")
    parser.add_argument("--source", type=Path, default=EXTENSION_DIR, help="extension folder (default: the one this script is in)")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR, help="output folder (default: store/dist)")
    parser.add_argument("--check", action="store_true", help="validate and build in memory only; write nothing")
    parser.add_argument("--json", action="store_true", help="print the summary as JSON")
    args = parser.parse_args(argv)

    try:
        summary = package(args.source.resolve(), None if args.check else args.out)
    except (PackagingError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    else:
        _print_human(summary)
    return 1 if summary["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
