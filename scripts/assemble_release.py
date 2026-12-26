"""Build release companions using the verified, unchanged 3.0.0 native source set.

Run from the root of a clean checkout after the Windows build. The staging
workflow supplies the input directories. Update the source set and dependency
checks together when moving to another Python or Qt build.
"""

import hashlib
import json
import os
import shutil
import subprocess
import zipfile
from pathlib import Path
from urllib.request import urlretrieve

from PyInstaller.archive.readers import CArchiveReader

if not __debug__:
    raise RuntimeError("Run with verification assertions enabled")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def js(data):
    return json.dumps(data, indent=2).encode() + b"\n"


def pack(path, files):
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for name, data in sorted(files.items()):
            z.writestr(
                name,
                data,
                compress_type=zipfile.ZIP_STORED
                if name.endswith((".xz", ".tar.gz", ".zip"))
                else zipfile.ZIP_DEFLATED,
            )
    with zipfile.ZipFile(path) as z:
        assert z.testzip() is None


D = Path("spot-bin")
out = Path("spot-release")
out.mkdir()
for name, digest in {
    "SpotifyExporter-SourceBundle.zip": "616e28c4a56642fdb6f1058dddb7635109db7c3981811917de022e65c820d77b",
    "SpotifyExporter-ThirdPartyNotices.zip": "868f8559ef6e74335cb0e4b14f47f39d4580a722f7620154cd9f7156e3390c80",
}.items():
    if sha((Path("prior") / name).read_bytes()) != digest:
        raise ValueError(f"Unverified upstream source set: {name}")
constraints = Path("packaging/constraints-windows.txt").read_text().splitlines()
resolved = [
    line
    for line in (D / "build-dependencies.txt").read_text(encoding="utf-8-sig").splitlines()
    if not line.startswith("spotify-playlist-exporter-desktop @ ")
]
if sorted(resolved) != sorted(constraints):
    raise ValueError("Dependency changes require corresponding source updates")
old = zipfile.ZipFile("prior/SpotifyExporter-SourceBundle.zip")
notices = zipfile.ZipFile("prior/SpotifyExporter-ThirdPartyNotices.zip")
inventory = zipfile.ZipFile(D / "SpotifyExporter-ThirdPartyNotices.zip")
manifest = json.loads((D / "transfer-manifest.json").read_text())
commit = manifest["source_sha"]
assert manifest["run_id"] == os.environ["BUILD_RUN"]
assert subprocess.check_output(["git", "rev-parse", "HEAD"]).decode().strip() == commit
exe = D / "SpotifyExporter.exe"
assert sha(exe.read_bytes()) == manifest["sha256"]
binary = CArchiveReader(str(exe))
qt = {n.replace(chr(92), "/"): sha(binary.extract(n)) for n in binary.toc if n.startswith("PyQt6")}
Path("wheels").mkdir(exist_ok=True)
wheels = json.loads(Path("packaging/windows-wheels.json").read_text())
matches = []
checked = set()
for w in wheels:
    path = Path("wheels") / w["filename"]
    if not path.exists():
        urlretrieve(w["url"], path)
    assert sha(path.read_bytes()) == w["sha256"]
    wheel = zipfile.ZipFile(path)
    found = []
    lookup = {n.lower(): n for n in wheel.namelist()}
    for name in qt:
        if name.lower() not in lookup:
            continue
        assert sha(wheel.read(lookup[name.lower()])) == qt[name], name
        checked.add(name)
        found.append(dict(path=name, sha256=qt[name]))
    matches.append(dict(wheel=w["filename"], matched_files=sorted(found, key=lambda r: r["path"])))
print("Wheel comparisons", len(checked), qt.keys() - checked)
assert not qt.keys() - checked
for f in ["native-smoke-report.json", "smoke-report.json"]:
    report = json.loads((D / f).read_text())
    assert (
        report["python"] == "3.14.7"
        and report["status"] == "passed"
        and report["version"] == "3.1.0"
        and report["export_formats"] == 4
    )
assert json.loads(inventory.read("build-provenance.json"))["source_sha"] == commit
web = "https://github.com/Master0fFate/spotify-exporter"
release = dict(
    application="Spotify Exporter",
    version="3.1.0",
    source_sha=commit,
    source_url=web + "/tree/" + commit,
    architecture="Windows x64",
    python=report["python"],
    pyinstaller="6.22.3",
    executable_sha256=manifest["sha256"],
    build_run=web + "/actions/runs/" + manifest["run_id"],
    test_run=web + "/actions/runs/" + os.environ["TEST_RUN"],
    verification=dict(
        tests=82,
        platform_python_matrix="Windows, macOS and Ubuntu on Python 3.10, 3.12 and 3.14",
        executable_smoke=["offscreen", "windows"],
        network="blocked during smoke",
        live_oauth="not tested",
        live_discord="not tested",
        wheel_comparisons=len(checked),
    ),
    combined_application_license="GPL-3.0-only",
    original_application_source_license="MIT",
)
terms = (
    old.read("DISTRIBUTION-TERMS.txt")
    .decode()
    .replace("3.0.0", "3.1.0")
    .replace("its PyQt6, Fluent Widgets\nand Frameless Window components", "its PyQt6 bindings")
)
common = {n: old.read(n) for n in ("GPL-3.0.txt", "LGPL-3.0.txt", "Spotify-Exporter-MIT-LICENSE")}
common.update(
    {
        "release-provenance.json": js(release),
        "constraints-windows.txt": Path("packaging/constraints-windows.txt").read_bytes(),
        "DISTRIBUTION-TERMS.txt": terms.encode(),
    }
)
notice_files = dict(common)
for n in notices.namelist():
    if n.startswith(("AdditionalSourceNotices/", "QtNativeNotices/")) and not n.endswith("/"):
        notice_files[n] = notices.read(n)
notice_files["QtNativeNotices/README.txt"] = notice_files["QtNativeNotices/README.txt"].replace(
    b"All 117 Qt native/plugin/\ntranslation files in the final executable match their official package bytes.",
    b"See wheel-to-executable-match.json for the verified hashes of the packaged Qt files.",
)
notice_files["README.txt"] = (
    notices.read("README.txt").replace(b"3.0.0", b"3.1.0")
    + b"\nThe additional notices include optional historical dependencies. Fluent Widgets, Frameless Window and Pythonwin are no longer used. See InstalledDistributionNotices for this build.\n"
)
for n in inventory.namelist():
    if not n.endswith("/"):
        notice_files["InstalledDistributionNotices/" + n] = inventory.read(n)
pack(out / "SpotifyExporter-ThirdPartyNotices.zip", notice_files)
pack(
    out / "SpotifyExporter-Windows-x64.zip",
    {
        "SpotifyExporter.exe": exe.read_bytes(),
        "DISTRIBUTION-TERMS.txt": terms.encode(),
        "README.txt": b"Extract the archive and run SpotifyExporter.exe on Windows x64. Read ThirdPartyNotices and DISTRIBUTION-TERMS.txt. Download the matching SpotifyExporter-SourceBundle.zip from the same GitHub release for sources, modifications and build instructions.\n",
        **{"ThirdPartyNotices/" + n: data for n, data in notice_files.items()},
    },
)
shutil.copyfile(exe, out / exe.name)
source = dict(common)
for n in old.namelist():
    if n in (
        "verify_sources.py",
        "python-native-source-manifest.json",
        "python-3.14.7-amd64.exe.spdx.json",
        "qt-source-provenance.json",
    ) or (
        n.startswith("QtBuildProvenance/")
        and not n.endswith(
            ("README.txt", "binary-comparison.json", "shipped-file-package-closure.json")
        )
    ):
        source[n] = old.read(n)
for n in (
    "build-dependencies.txt",
    "native-smoke-report.json",
    "smoke-report.json",
    "transfer-manifest.json",
):
    source[n] = (D / n).read_bytes()
for n in (
    "build-provenance.json",
    "bundled-file-inventory.txt",
    "installed-distribution-inventory.json",
):
    source[n] = inventory.read(n)
source["wheel-to-executable-match.json"] = js(matches)
source["exact-wheel-provenance.json"] = js(wheels)
source["README.txt"] = (
    b"Spotify Exporter 3.1.0 for Windows x64. See BUILD-AND-MODIFY.md and DISTRIBUTION-TERMS.txt. Run python verify_sources.py to verify every archive. The application source is sources/spotify-exporter-3.1.0.tar.gz. QtBuildProvenance describes the pinned upstream SDK. The file wheel-to-executable-match.json records the actual packaged PyQt6 and Qt files verified against their published wheels.\n"
)
build = (
    old.read("BUILD-AND-MODIFY.md")
    .decode()
    .replace("3.0.0", "3.1.0")
    .replace(
        "components, and editable Fluent/Frameless resource inputs.",
        "components, and editable user interface code.",
    )
    .replace(
        "and file-hash comparisons tying the distributed\n   Qt DLLs/plugins/translations to those official builds.",
        "and package metadata. See wheel-to-executable-match.json for the exact bytes in this build.",
    )
)
build = (
    build[: build.index("## Fluent and Frameless")]
    + build[build.index("## Upstream build references") :]
)
source["BUILD-AND-MODIFY.md"] = build.encode()
for rec in json.loads(old.read("source-archive-manifest.json")):
    n = rec["path"]
    if any(
        x in n.lower()
        for x in ("fluent", "frameless", "spotify-exporter-", "darkdetect", "pywin32-b")
    ):
        continue
    data = old.read(n)
    assert len(data) == rec["bytes"] and sha(data) == rec["sha256"]
    source[n] = data
source["sources/spotify-exporter-3.1.0.tar.gz"] = subprocess.check_output(
    ["git", "archive", "--format=tar.gz", "--prefix=spotify-exporter-3.1.0/", commit]
)
source["source-archive-manifest.json"] = js(
    [
        dict(path=n, bytes=len(data), sha256=sha(data))
        for n, data in source.items()
        if n.startswith("sources/")
    ]
)
pack(out / "SpotifyExporter-SourceBundle.zip", source)
files = sorted(out.glob("SpotifyExporter*"))
release["assets"] = [
    dict(name=p.name, size=p.stat().st_size, sha256=sha(p.read_bytes())) for p in files
]
(out / "release-manifest.json").write_bytes(js(release))
(out / "SHA256SUMS.txt").write_text(
    "".join(f"{sha(p.read_bytes())}  {p.name}\n" for p in files + [out / "release-manifest.json"])
)
print(release["assets"])
