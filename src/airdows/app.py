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
from .protocol.session import STREAM_TYPE_BUFFERED, STREAM_TYPE_REALTIME, buffered_format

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
    ) -> None:
        self.config = config
        self.on_status_change = on_status_change
        self.status = ReceiverStatus()
        self.player = AudioPlayer(
            device_name=config.output_device,
            buffer_ms=config.buffer_ms,
            latency_offset_ms=config.latency_offset_ms,
            master_volume=config.master_volume,
        )
        self._decoder_lock = threading.Lock()
        self._decoder: AudioDecoder | None = None
        self._active_cfg: AudioStreamConfig | None = None
        self._decoded = False
        self._packets = 0

        callbacks = ReceiverCallbacks(
            on_session_start=self._on_session_start,
            on_audio_packet=self._on_audio_packet,
            on_volume=self._on_volume,
            on_metadata=self._on_metadata,
            on_flush=self._on_flush,
            on_pause=self._on_pause,
            on_rate=self._on_rate,
            buffer_full=lambda: self.player.buffer_full(),
            on_session_end=self._on_session_end,
            on_pin_requested=self._on_pin_requested,
        )
        self.server = AirPlayServer(config, callbacks=callbacks)

    def _notify(self) -> None:
        if self.on_status_change is not None:
            try:
                self.on_status_change(self.status)
            except Exception:
                log.exception("Status callback failed")

    def _on_session_start(self, client_name: str, cfg: AudioStreamConfig) -> None:
        with self._decoder_lock:
            actual_rate = self.player.start(cfg.sample_rate or 44100)
            self._decoder = AudioDecoder(cfg, target_sample_rate=actual_rate)
            self._active_cfg = cfg
            self._decoded = False
            self._packets = 0
        self.status.state = PlaybackState.STREAMING
        self.status.client_name = client_name
        self.status.codec_name = cfg.codec.name
        log.info("Streaming started from '%s' (%s %dHz)", client_name, cfg.codec.name, cfg.sample_rate)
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

    def _on_volume(self, volume_db: float) -> None:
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
            self.player.stop()
        self.status = ReceiverStatus(state=PlaybackState.IDLE)
        self._notify()

    def _on_pin_requested(self, pin: str) -> None:
        log.info("AirPlay PIN requested")

    def switch_output_device(self, device_name: str | None) -> None:
        with self._decoder_lock:
            new_rate = self.player.switch_device(device_name)
            if self._active_cfg is not None and self._decoder is not None:
                self._decoder = AudioDecoder(self._decoder.cfg, target_sample_rate=new_rate)
                if self._active_cfg.stream_type == STREAM_TYPE_BUFFERED:
                    self.player.set_paused(self.status.state == PlaybackState.PAUSED)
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
