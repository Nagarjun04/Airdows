"""Read-only stable release check. Browser targets never come from the response."""

import json
import re

from . import __version__
from .windows.powershell import run_script

REPOSITORY = "https://github.com/Nagarjun04/Airdows"
SUPPORT = "https://buymeacoffee.com/nagarjun4"
RELEASES = REPOSITORY + "/releases/latest"


def parse_release(data, installed=__version__):
    if (
        not isinstance(data, dict)
        or data.get("draft") is not False
        or data.get("prerelease") is not False
    ):
        raise ValueError("Expected a stable release")
    tag = data.get("tag_name")
    if not isinstance(tag, str) or not re.fullmatch(r"v[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}", tag):
        raise ValueError("Invalid version")
    if tuple(map(int, tag[1:].split("."))) > tuple(map(int, installed.split("."))):
        return tag[1:]
    return None


# Rely on the same system trust store and TLS policy as other Windows apps.
_CHECK = r"""
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Net.Http
$handler=[System.Net.Http.HttpClientHandler]::new()
$handler.AllowAutoRedirect=$false
$client=[System.Net.Http.HttpClient]::new($handler)
try {
 $client.Timeout=[TimeSpan]::FromSeconds(7)
 $client.MaxResponseContentBufferSize=262144
 $client.DefaultRequestHeaders.UserAgent.ParseAdd("Airdows")
 $body=$client.GetStringAsync("https://api.github.com/repos/Nagarjun04/Airdows/releases/latest").GetAwaiter().GetResult()
 $obj=$body | ConvertFrom-Json
 $obj | Select-Object tag_name,draft,prerelease | ConvertTo-Json -Compress
} finally { $client.Dispose() }
"""


def check_update():
    result = run_script(_CHECK, 12)
    if result.returncode or len(result.stdout) > 1024:
        raise OSError("Cannot read GitHub releases")
    return parse_release(json.loads(result.stdout))
