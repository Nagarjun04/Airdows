"""Application coordinator wiring AirPlayServer, AudioDecoder, and AudioPlayer."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from enum import StrEnum

from .audio import AudioDecoder, AudioPlayer
from .config import AirdowsConfig
from .protocol import (
    AirPlayServer,
    AudioPacket,
    AudioStreamConfig,
    ReceiverCallbacks,
    TrackMetadata,
)
from .protocol.rooms import RoomLink
from .protocol.session import STREAM_TYPE_BUFFERED, STREAM_TYPE_REALTIME, buffered_format
from .windows.volume import VolumeLink, scalar_to_airplay

log = logging.getLogger("airdows.app")


class PlaybackState(StrEnum):
    IDLE = "idle"
    STREAMING = "streaming"
    PAUSED = "paused"


@dataclass
class ReceiverStatus:
    """Live UI-friendly snapshot of receiver state."""

    state: PlaybackState = PlaybackState.IDLE
    client_name: str = ""
    track_title: str = ""
    track_artist: str = ""
    track_album: str = ""
    artwork: bytes | None = None
    codec_name: str = ""


class AirdowsEngine:
    """Cohesive AirPlay audio receiver pipeline."""

    def __init__(
        self,
        config: AirdowsConfig,
        on_status_change=None,
        *,
        volume_link: VolumeLink | None = None,
    ) -> None:
        self.config = config
        self.on_status_change = on_status_change
        self.status = ReceiverStatus()
        self.volume_link = volume_link
        self.player = AudioPlayer(
            device_name=config.output_device,
            buffer_ms=config.buffer_ms,
            latency_offset_ms=config.latency_offset_ms,
            master_volume=config.master_volume,
        )
        self.player.configure(config)
        self._decoder_lock = threading.Lock()
        self._decoder: AudioDecoder | None = None
        self._active_cfg: AudioStreamConfig | None = None
        self._decoded = False
        self._packets = 0

        callbacks = ReceiverCallbacks(
            on_session_start=self._on_session_start,
            on_audio_packet=self._on_audio_packet,
            on_volume=self._on_volume,
            read_volume=self.read_volume,
            on_metadata=self._on_metadata,
            on_flush=self._on_flush,
            on_pause=self._on_pause,
            on_rate=self._on_rate,
            buffer_full=lambda: self.player.buffer_full(),
            on_session_end=self._on_session_end,
            on_pin_requested=self._on_pin_requested,
        )
        self.server = AirPlayServer(config, callbacks=callbacks)
        self.server.rooms = RoomLink(config, self.player)
        self.server.on_poll = self.check_headphones
        self._headphones = None

    def check_headphones(self):
        if not self.config.follow_headphones and not self.config.follow_default:
            if self._headphones:
                self.switch_output_device(self.config.output_device, temporary=True)
                self._headphones = None
            return
        from pycaw.pycaw import AudioUtilities

        from .audio import list_wasapi_output_devices

        name = AudioUtilities.GetSpeakers().FriendlyName
        is_headset = any(
            k in name.casefold()
            for k in ("headphone", "headset", "earbud", "airpods", "earphone", "buds")
        )
        target = (
            name
            if (self.config.follow_default or is_headset)
            and any(d.name == name for d in list_wasapi_output_devices())
            else None
        )
        if target != self._headphones:
            self.switch_output_device(target or self.config.output_device, temporary=True)
            self._headphones = target
            self._notify()

    def apply_profile(self):
        if not self.config.active_profile and not self.config.sound_profiles:
            return
        name = self.player.endpoint_name or self.player.device_name
        if (isinstance(name, str) or name is None) and self.config.activate_profile(name):
            self.player.configure(self.config)

    def diagnostics(self):
        from . import __version__

        q = self.player.playing_quality
        session = self.server.active_session
        return {
            "version": __version__,
            **self.player.stats(),
            "input_hz": q.sample_rate if q else None,
            "resampling": q.sample_rate != self.player.sample_rate if q else None,
            "udp_gaps": session.udp_gaps if session else None,
            "peer_rtt_ms": self.server.rooms.rtt,
            "calibrated": self.server.rooms.matched,
            "buffer_mode": self.config.buffer_mode,
            "channel": self.config.channel,
            "timing": "PTP" if self.server.ptp_available else "NTP",
            "eq_active": bool(any(self.player.levels) or self.player.peaks),
            "boost_db": self.player.boost_db,
            "eq_bypass": self.config.eq_bypass,
            "preamp_db": self.config.eq_preamp_db,
        }

    def _notify(self) -> None:
        if self.on_status_change is not None:
            try:
                self.on_status_change(self.status)
            except Exception:
                log.exception("Status callback failed")

    def _on_session_start(self, client_name: str, cfg: AudioStreamConfig) -> None:
        with self._decoder_lock:
            actual_rate = self.player.start(cfg.sample_rate or 44100)
            self.apply_profile()
            self._decoder = AudioDecoder(cfg, target_sample_rate=actual_rate)
            self._active_cfg = cfg
            self._bind_volume()
            self._decoded = False
            self._packets = 0
        self.status.state = PlaybackState.STREAMING
        self.status.client_name = client_name
        self.status.codec_name = cfg.codec.name
        log.info("Streaming started (%s %dHz)", cfg.codec.name, cfg.sample_rate)
        self._notify()

    def _on_audio_packet(self, pkt: AudioPacket, cfg: AudioStreamConfig) -> None:
        with self._decoder_lock:
            if self._decoder is None or self._active_cfg is not cfg:
                return
            # Buffered streams can change codec between tracks while keeping
            # the same TCP connection. Preserve queued audio and the open DAC.
            current = self._decoder
            fmt = buffered_format(current.cfg, pkt.ssrc)
            if fmt is not current.cfg:
                self._decoder = AudioDecoder(fmt, current.target_sample_rate)
                tail = current.flush()
                if tail.size:
                    delay = round(len(tail) * current.cfg.sample_rate / current.target_sample_rate)
                    self.player.enqueue(tail, pkt.timestamp - delay, cfg.clock, current.meter.quality)
                self.status.codec_name = fmt.codec.name
                log.info("Buffered audio switched to %s at %d Hz", fmt.codec.name, fmt.sample_rate)
            # The first resampled block is shorter while the filter fills up.
            # Subsequent blocks start a little before the packet timestamp.
            timestamp = pkt.timestamp - self._decoder.pending_samples
            pcm = self._decoder.decode(pkt.payload)
            self._packets += 1
            if pcm.size > 0:
                self.player.enqueue(pcm, timestamp, cfg.clock, self._decoder.meter.quality)
                if not self._decoded:
                    log.info("Decoded %s audio and queued it for Windows playback", fmt.codec.name)
                    self._decoded = True
            elif not self._decoded and self._packets == 30:
                log.warning("Received 30 audio packets without decoded samples (%s)", fmt.codec.name)
        if (
            pcm.size
            and self.status.state == PlaybackState.PAUSED
            and cfg.stream_type == STREAM_TYPE_REALTIME
        ):
            self.status.state = PlaybackState.STREAMING
            self._notify()

    def _bind_volume(self) -> None:
        if self.volume_link is None:
            return
        self.volume_link.end()
        if (
            self.config.link_windows_volume
            and self._active_cfg is not None
            and self.player.exclusive_active is not True
        ):
            try:
                name = self.player.active_output_name()
            except Exception:
                log.warning("Cannot identify active volume endpoint", exc_info=True)
                return
            if self.volume_link.begin(name):
                self.player.set_volume_db(0.0)

    def set_volume_link(self, enabled: bool):
        previous = self.config.link_windows_volume
        self.config.link_windows_volume = enabled
        try:
            self.config.save()
        except OSError:
            self.config.link_windows_volume = previous
            raise
        self._bind_volume()

    def read_volume(self) -> float | None:
        if (
            self.volume_link is not None
            and self.config.link_windows_volume
            and self.player.exclusive_active is not True
        ):
            return self.volume_link.read(self.config.output_device, idle=self._active_cfg is None)
        return None

    def _on_volume(self, volume_db: float) -> None:
        if self._active_cfg is None:
            return
        if self.config.volume_limit < 100:
            volume_db = min(volume_db, scalar_to_airplay(self.config.volume_limit / 100))
        if (
            self.config.link_windows_volume
            and self.volume_link
            and self.volume_link.endpoint is not None
        ):
            # SETUP can repeat the phone's old level before the first audio.
            # It must never turn the whole PC up when a stream opens.
            if not self._decoded:
                return
            if self.volume_link.apply(volume_db):
                self.player.set_volume_db(0.0)
                return
        self.player.set_volume_db(volume_db)

    def _on_metadata(self, meta: TrackMetadata) -> None:
        self.status.track_title = meta.title
        self.status.track_artist = meta.artist
        self.status.track_album = meta.album
        self.status.artwork = meta.artwork
        self._notify()

    def _on_flush(self, _seq: int | None) -> None:
        with self._decoder_lock:
            self.player.flush()
            if self._decoder and self._active_cfg:
                if self._active_cfg.clock:
                    self._active_cfg.clock.anchor = None
                self._decoder = AudioDecoder(self._decoder.cfg, self._decoder.target_sample_rate)

    def _on_rate(self, playing: bool) -> None:
        self.player.set_paused(not playing)
        self.status.state = PlaybackState.STREAMING if playing else PlaybackState.PAUSED
        self._notify()

    def _on_pause(self) -> None:
        if self._active_cfg and self._active_cfg.stream_type == STREAM_TYPE_BUFFERED:
            self._on_rate(False)
            return
        self.player.flush()
        self.status.state = PlaybackState.PAUSED
        self._notify()

    def _on_session_end(self) -> None:
        with self._decoder_lock:
            self._decoder = None
            self._active_cfg = None
            if self.volume_link:
                self.volume_link.end()
            self.player.stop()
        self.status = ReceiverStatus(state=PlaybackState.IDLE)
        self._notify()

    def _on_pin_requested(self, pin: str) -> None:
        log.info("AirPlay PIN requested")

    def switch_output_device(self, device_name: str | None, *, temporary=False) -> None:
        with self._decoder_lock:
            # Preserve the previous linked level if the next device opens
            # in exclusive mode. No endpoint volume is written by the switch.
            level = self.read_volume() if self._active_cfg is not None else None
            if level is not None:
                self.player.set_volume_db(min(level, scalar_to_airplay(self.config.volume_limit / 100)))
            try:
                new_rate = self.player.switch_device(device_name)
            finally:
                self._bind_volume()
            if self._active_cfg is not None and self._decoder is not None:
                if self._decoder.target_sample_rate != new_rate:
                    self._decoder = AudioDecoder(self._decoder.cfg, target_sample_rate=new_rate)
                if self._active_cfg.stream_type == STREAM_TYPE_BUFFERED:
                    self.player.set_paused(self.status.state == PlaybackState.PAUSED)
        self.apply_profile()
        if temporary:
            return
        self._headphones = None
        self.config.output_device = device_name
        self.config.save()

    def set_latency_offset(self, offset_ms: int) -> None:
        self.config.latency_offset_ms = offset_ms
        self.config.save()
        self.player.set_latency_offset_ms(offset_ms)

    async def start(self) -> int:
        return await self.server.start()

    async def serve_forever(self) -> None:
        await self.server.serve_forever()

    async def stop(self) -> None:
        await self.server.stop()
        self.player.stop()
