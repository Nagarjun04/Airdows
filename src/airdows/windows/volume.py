"""Link AirPlay's -30..0 slider to the Windows render endpoint active for this stream."""

from __future__ import annotations

import logging
import math
import os

log = logging.getLogger("airdows.windows.volume")


def airplay_to_scalar(db: float) -> float:
    """Windows applies its own audio taper. A half slider is -15 on AirPlay."""
    if not math.isfinite(db):
        raise ValueError("Invalid volume")
    return min(1.0, max(0.0, (db + 30.0) / 30.0))


def scalar_to_airplay(level: float) -> float:
    if not math.isfinite(level):
        raise ValueError("Invalid volume")
    return -144.0 if level <= 0 else (min(1.0, level) - 1.0) * 30.0


def _session_level(sessions, pid):
    """Read only this process's active session, never another app's volume."""
    for session in sessions:
        if session.ProcessId == pid and session.State == 1:
            volume = session.SimpleAudioVolume
            return "Muted" if volume.GetMute() else f"{volume.GetMasterVolume():.0%}"
    return None


def app_mixer_level(name):
    """Look up the per-app slider for the actual output on a background worker."""
    try:
        import comtypes
        from pycaw.pycaw import AudioSession, AudioUtilities, IAudioSessionControl2

        comtypes.CoInitialize()
        try:
            matches = [
                d
                for d in AudioUtilities.GetAllDevices(data_flow=0, device_state=1)
                if d.FriendlyName == name
            ]
            if len(matches) != 1:
                return None
            entries = matches[0].AudioSessionManager.GetSessionEnumerator()
            return _session_level(
                (
                    AudioSession(entries.GetSession(i).QueryInterface(IAudioSessionControl2))
                    for i in range(entries.GetCount())
                ),
                os.getpid(),
            )
        finally:
            comtypes.CoUninitialize()
    except Exception:
        log.debug("App mixer reading unavailable", exc_info=True)
        return None


def windows_volume():
    """Import comtypes on the STA tray thread before using Core Audio on the MTA receiver."""
    try:
        from pycaw.pycaw import AudioUtilities
    except Exception:
        log.warning("Windows volume link unavailable", exc_info=True)
        return None

    def resolve(name: str | None):
        if name is None:
            return AudioUtilities.GetSpeakers().EndpointVolume
        # Only active render devices. Never guess between similarly named outputs.
        matches = [
            device
            for device in AudioUtilities.GetAllDevices(data_flow=0, device_state=1)
            if device.FriendlyName == name
        ]
        if len(matches) == 1:
            return matches[0].EndpointVolume
        return None

    return VolumeLink(resolve)


class VolumeLink:
    """Own the endpoint on the receiver thread, never on the PortAudio callback."""

    def __init__(self, resolve):
        self.resolve = resolve
        self.endpoint = None

    def begin(self, name: str | None):
        self.endpoint = None
        try:
            self.endpoint = self.resolve(name)
        except Exception:
            log.warning("Could not open the Windows volume endpoint", exc_info=True)
        return self.endpoint is not None

    def end(self):
        self.endpoint = None

    def read(self, name=None, *, idle=False) -> float | None:
        try:
            device = self.resolve(name) if idle else self.endpoint
            if device is not None:
                if device.GetMute():
                    return -144.0
                return scalar_to_airplay(device.GetMasterVolumeLevelScalar())
        except Exception:
            if not idle:
                self.end()
            log.debug("Windows volume unavailable", exc_info=True)
        return None

    def apply(self, db: float) -> bool:
        if self.endpoint is None:
            return False
        try:
            level = airplay_to_scalar(db)
            # A zero Phone slider sets level zero. Preserve a separate Windows mute.
            if abs(self.endpoint.GetMasterVolumeLevelScalar() - level) > 0.0001:
                self.endpoint.SetMasterVolumeLevelScalar(level, None)
            return True
        except Exception:
            log.warning("Windows volume write failed, using app volume", exc_info=True)
            self.end()
            return False
