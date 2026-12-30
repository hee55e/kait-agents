"""Package the reviewed native patch without modifying an installed Cua package.

This build-time helper neither activates a manifest nor starts the driver.
"""
from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import json
from pathlib import Path
import zipfile

BASE_WHEEL_SHA256 = "aff90e373b371dcdeea38b0f1145de5139bfd05c9ce35d66ad3460aaa11586a2"
VERSION = "0.14.1+kait.3"


def package_driver(base_wheel: Path, binary: Path, output_directory: Path) -> dict[str, str]:
    base = base_wheel.read_bytes()
    if hashlib.sha256(base).hexdigest() != BASE_WHEEL_SHA256:
        raise ValueError("Expected the exact official Windows x86_64 0.14.1 wheel")
    executable = binary.read_bytes()
    if not executable.startswith(b"MZ"):
        raise ValueError("Expected a built Windows PE executable")
    with zipfile.ZipFile(io.BytesIO(base)) as source:
        members = {name: source.read(name) for name in source.namelist() if not name.endswith("/")}
    old_info, new_info = "cua_driver-0.14.1.dist-info/", f"cua_driver-{VERSION}.dist-info/"
    members = {name.replace(old_info, new_info, 1): body for name, body in members.items()}
    members["cua_driver/bin/cua-driver.exe"] = executable
    metadata = new_info + "METADATA"
    members[metadata] = members[metadata].replace(b"\nVersion: 0.14.1\n", f"\nVersion: {VERSION}\n".encode())
    if f"\nVersion: {VERSION}\n".encode() not in members[metadata]:
        raise ValueError("Unexpected official wheel metadata")
    members.pop(new_info + "RECORD")
    record = io.StringIO(newline="")
    writer = csv.writer(record, lineterminator="\n")
    for name, body in sorted(members.items()):
        digest = base64.urlsafe_b64encode(hashlib.sha256(body).digest()).rstrip(b"=").decode()
        writer.writerow((name, "sha256=" + digest, len(body)))
    writer.writerow((new_info + "RECORD", "", ""))
    members[new_info + "RECORD"] = record.getvalue().encode()
    output_directory.mkdir(parents=True, exist_ok=True)
    target = output_directory / f"cua_driver-{VERSION}-py3-none-win_amd64.whl"
    # Fixed ZIP metadata makes the package reproducible for identical input bytes.
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as output:
        for name, body in sorted(members.items()):
            entry = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            output.writestr(entry, body)
    return {
        "wheel_path": "artifacts/" + target.name,
        "wheel_sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
        "binary_sha256": hashlib.sha256(executable).hexdigest(),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-wheel", type=Path, required=True)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--output-directory", type=Path, required=True)
    options = parser.parse_args()
    print(json.dumps(package_driver(options.base_wheel, options.binary, options.output_directory), indent=2))
