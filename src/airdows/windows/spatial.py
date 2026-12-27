"""Read the selected Windows renderer without changing system audio settings."""

import json
import subprocess
import sys

from .powershell import run_script

# Query WinRT only when the user opens audio details. Never interpolate a
# network-supplied name, device name or other variable into the command.
_CHECK = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$media = [Windows.Media.Devices.MediaDevice,Windows.Media,ContentType=WindowsRuntime]
$info = [Windows.Devices.Enumeration.DeviceInformation,Windows.Devices.Enumeration,ContentType=WindowsRuntime]
$list = [Windows.Devices.Enumeration.DeviceInformationCollection,Windows.Devices.Enumeration,ContentType=WindowsRuntime]
$spatial = [Windows.Media.Audio.SpatialAudioDeviceConfiguration,Windows.Media,ContentType=WindowsRuntime]
$subtypes = [Windows.Media.Audio.SpatialAudioFormatSubtype,Windows.Media,ContentType=WindowsRuntime]
$default = $media::GetDefaultAudioRenderId('Default')
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
} | Select-Object -First 1
$operation = $info::FindAllAsync($media::GetAudioRenderSelector())
$task = $asTask.MakeGenericMethod($list).Invoke($null, @($operation))
$results = foreach ($device in $task.GetAwaiter().GetResult()) {
    $cfg = $spatial::GetForDeviceId($device.Id)
    if (!$cfg) { continue }
    $active = if ([guid]$cfg.ActiveSpatialAudioFormat -eq [guid]::Empty) { 'Off' } else { 'Other' }
    $dolby = @()
    foreach ($key in $subtypes.GetProperties().Name) {
        if ($cfg.ActiveSpatialAudioFormat -eq $subtypes::$key) { $active = $key }
        if ($key -like 'DolbyAtmos*' -and $cfg.IsSpatialAudioFormatSupported($subtypes::$key)) {
            $dolby += $key
        }
    }
    @{name=$device.Name; default=($device.Id -eq $default); active=$active; dolby=$dolby}
}
ConvertTo-Json -InputObject @($results) -Compress
"""

_NAMES = {
    "DolbyAtmosForHeadphones": "Dolby Atmos for Headphones",
    "DolbyAtmosForSpeakers": "Dolby Atmos for Speakers",
    "DolbyAtmosForHomeTheater": "Dolby Atmos for Home Theater",
    "WindowsSonic": "Windows Sonic",
    "DTSHeadphoneX": "DTS Headphone:X",
    "DTSXUltra": "DTS:X Ultra",
    "DTSXForHomeTheater": "DTS:X for Home Theater",
}


def spatial_status(device_name: str | None) -> str:
    """Report only an unambiguous endpoint match. Support does not imply activation."""
    unknown = "Check spatial sound in Windows Sound settings."
    if sys.platform != "win32":
        return unknown
    try:
        result = run_script(_CHECK, 8)
        if result.returncode:
            return unknown
        endpoints = json.loads(result.stdout.lstrip("\ufeff"))
        matches = [d for d in endpoints if (d["name"] == device_name if device_name else d["default"])]
        if len(matches) != 1:
            return unknown
        device = matches[0]
        active = device["active"]
        modes = [_NAMES[k].removeprefix("Dolby Atmos for ") for k in device["dolby"] if k in _NAMES]
        supported = (
            f"Dolby Atmos options   ·   {', '.join(modes)}"
            if modes
            else "No Dolby Atmos options reported"
        )
        return f"{device['name']}\nActive   ·   {_NAMES.get(active, active)}\n{supported}"
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
        return unknown
