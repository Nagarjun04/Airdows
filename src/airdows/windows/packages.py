"""Stage official Airdows installers and verify them before interactive setup."""

import hashlib
import json
import os
import re
import sysconfig
import tempfile
from pathlib import Path

from .. import __version__
from ..config import AirdowsConfig, default_config_dir
from ..updates import REPOSITORY
from .powershell import run_script

_API = "https://api.github.com/repos/Nagarjun04/Airdows/releases"
# Match the running build, including when x64 is emulated on Windows on Arm.
_SETUP = "AirdowsSetup-arm64.exe" if sysconfig.get_platform() == "win-arm64" else "AirdowsSetup.exe"
pending = None
legacy_approved = False


# Use Windows' TLS policy, like the release checker. Follow only HTTPS links
# to GitHub's download hosts. HttpClient buffers at most the declared cap.
_DOWNLOAD = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Net.Http
$handler = [System.Net.Http.HttpClientHandler]::new()
$handler.AllowAutoRedirect = $false
$client = [System.Net.Http.HttpClient]::new($handler)
try {
    $client.Timeout = [TimeSpan]::FromSeconds(90)
    $client.MaxResponseContentBufferSize = $limit
    $client.DefaultRequestHeaders.UserAgent.ParseAdd("Airdows-Update")
    $hosts = 'api.github.com','github.com','release-assets.githubusercontent.com','objects.githubusercontent.com'
    for ($i=0; $i -lt 4; $i++) {
        if ($url.Scheme -ne 'https' -or $url.Host -notin $hosts -or $url.Port -ne 443) {
            throw 'Unexpected release host'
        }
        $r = $client.GetAsync($url).GetAwaiter().GetResult()
        try {
            if ([int]$r.StatusCode -in (301,302,303,307,308)) {
                $url = [Uri]::new($url,$r.Headers.Location)
                continue
            }
            [void]$r.EnsureSuccessStatusCode()
            [IO.File]::WriteAllBytes($dest,$r.Content.ReadAsByteArrayAsync().GetAwaiter().GetResult())
            return
        } finally { $r.Dispose() }
    }
    throw 'Too many redirects'
} finally { $client.Dispose() }
"""


def _fetch(url, limit):
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp) / "download"
        script = (
            "$url = [uri]'" + url.replace("'", "''") + "'\n"
            "$dest = '" + str(dest).replace("'", "''") + "'\n"
            f"$limit = {int(limit)}\n"
        )
        result = run_script(script + _DOWNLOAD, 110)
        if result.returncode or not dest.is_file() or dest.stat().st_size > limit:
            raise OSError("Could not retrieve release file")
        return dest.read_bytes()


def _version(tag):
    if not isinstance(tag, str) or not re.fullmatch(r"v[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}", tag):
        raise ValueError("Invalid release version")
    return tuple(map(int, tag[1:].split(".")))


def needs_legacy_settings(version):
    return _version("v" + version) < (0, 9, 1)


def _setup_path(base, tag):
    folder = base / tag
    path = folder / _SETUP
    for entry in (base, folder, path):
        if entry.is_symlink() or entry.is_junction():
            raise ValueError("Unexpected update link")
    return path


def _verified_file(path, digest, size=None):
    if not path.is_file():
        return False
    with path.open("rb") as f:
        length = os.fstat(f.fileno()).st_size
        if not 1_000_000 <= length <= 120_000_000 or (size is not None and size != length):
            return False
        return hashlib.file_digest(f, "sha256").hexdigest() == digest


def previous_release():
    releases = json.loads(_fetch(_API + "?per_page=20", 4_000_000))
    candidates = []
    for item in releases:
        if item.get("draft") is not False or item.get("prerelease") is not False:
            continue
        if not any(a.get("name") == _SETUP for a in item.get("assets", [])):
            continue
        try:
            v = _version(item.get("tag_name"))
        except ValueError:
            continue
        if v < _version("v" + __version__):
            candidates.append(v)
    if not candidates:
        raise ValueError("No earlier installer available")
    return ".".join(map(str, max(candidates)))


def verified_installer(version, *, rollback=False, directory=None):
    """Constrain update direction and validate both published checksums."""
    tag = "v" + version
    target, current = _version(tag), _version("v" + __version__)
    if (rollback and target >= current) or (not rollback and target <= current):
        raise ValueError("Unexpected update direction")
    meta = json.loads(_fetch(_API + "/tags/" + tag, 262144))
    if (
        meta.get("tag_name") != tag
        or meta.get("draft") is not False
        or meta.get("prerelease") is not False
    ):
        raise ValueError("Expected a stable release")
    assets = [a for a in meta["assets"] if a["name"] == _SETUP and a["state"] == "uploaded"]
    if len(assets) != 1 or not re.fullmatch("sha256:[0-9a-f]{64}", assets[0].get("digest") or ""):
        raise ValueError("Missing GitHub digest")
    digest = assets[0]["digest"][7:]
    size = assets[0]["size"]
    if type(size) is not int or not 1_000_000 <= size <= 120_000_000:
        raise ValueError("Invalid installer size")
    root = REPOSITORY + "/releases/download/" + tag + "/"
    sums = _fetch(root + "SHA256SUMS-Windows.txt", 4096).decode("ascii")
    entries = [line for line in sums.splitlines() if line.endswith("  " + _SETUP)]
    if entries != [f"{digest}  {_SETUP}"]:
        raise ValueError("Conflicting release checksums")
    dest = _setup_path(directory or default_config_dir() / "updates", tag)
    folder = dest.parent
    folder.mkdir(parents=True, exist_ok=True)
    if _verified_file(dest, digest, size):
        return version, dest, digest
    data = _fetch(root + _SETUP, size)
    if not data.startswith(b"MZ") or len(data) != size or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Setup verification failed")
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as f:
        path = Path(f.name)
        f.write(data)
    try:
        if os.name == "nt":
            Path(str(path) + ":Zone.Identifier").write_text(
                "[ZoneTransfer]\r\nZoneId=3\r\n", encoding="ascii"
            )
        path.replace(dest)
    finally:
        path.unlink(missing_ok=True)
    return version, dest, digest


def install_pending():
    """Called only after Windows releases the receiver mutex and the user chose Setup."""
    if pending is None:
        return
    version, path, digest = pending
    _version("v" + version)
    if path != _setup_path(default_config_dir() / "updates", "v" + version):
        raise ValueError("Invalid installer path")
    if not _verified_file(path, digest):
        raise ValueError("Installer changed")
    config = None
    if needs_legacy_settings(version):
        if not legacy_approved:
            raise ValueError("Legacy settings conversion requires confirmation")
        config = AirdowsConfig.load()
        config.save(legacy=True)
    try:
        os.startfile(str(path))
    except OSError:
        if config:
            config.save()
        raise
