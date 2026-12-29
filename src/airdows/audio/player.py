"""Windows WASAPI audio output stream with ring buffering and smooth gain."""

from __future__ import annotations

import contextlib
import logging
import math
import threading
import time
from collections import deque
from dataclasses import dataclass, replace

import numpy as np
import sounddevice as sd

from ..protocol.session import AudioCodec
from ..protocol.timing import PlaybackClock, PtpClockService
from .drift import BLOCK_SIZE as _BLOCK_SIZE
from .drift import ClockSlew
from .effects import Equalizer, PeakGuard, PlaybackBoost, design_filter
from .listening import Listening
from .native import IntegerOutput
from .quality import AudioQuality

log = logging.getLogger("airdows.audio.player")


@dataclass(frozen=True)
class AudioOutputDevice:
    """Represents a selectable Windows audio output device."""

    index: int
    name: str
    hostapi: str
    default_samplerate: int
    is_default: bool = False


def list_wasapi_output_devices() -> list[AudioOutputDevice]:
    """Enumerate Windows WASAPI output devices (falling back to all outputs if none)."""
    hostapis = sd.query_hostapis()
    wasapi_idx = next(
        (idx for idx, api in enumerate(hostapis) if "wasapi" in api["name"].lower()),
        None,
    )
    # sounddevice.default refers to MME on Windows, even when using WASAPI.
    default_out = sd.default.device[1]
    if wasapi_idx is not None:
        default_out = hostapis[wasapi_idx]["default_output_device"]
    devices = sd.query_devices()

    results: list[AudioOutputDevice] = []
    for idx, dev in enumerate(devices):
        if dev["max_output_channels"] < 2:
            continue
        if wasapi_idx is not None and dev["hostapi"] != wasapi_idx:
            continue
        api_name = hostapis[dev["hostapi"]]["name"]
        results.append(
            AudioOutputDevice(
                index=idx,
                name=dev["name"],
                hostapi=api_name,
                default_samplerate=int(dev["default_samplerate"] or 44100),
                is_default=(idx == default_out),
            )
        )
    if not results:
        for idx, dev in enumerate(devices):
            if dev["max_output_channels"] >= 2:
                api_name = hostapis[dev["hostapi"]]["name"]
                results.append(
                    AudioOutputDevice(
                        index=idx,
                        name=dev["name"],
                        hostapi=api_name,
                        default_samplerate=int(dev["default_samplerate"] or 44100),
                        is_default=(idx == default_out),
                    )
                )
    return results


def resolve_output_device(device_name: str | None) -> tuple[int | None, int]:
    """Resolve ``device_name`` to ``(device_index, preferred_sample_rate)``."""
    devices = list_wasapi_output_devices()
    if device_name:
        for dev in devices:
            if dev.name == device_name:
                return dev.index, dev.default_samplerate
        for dev in devices:
            if device_name.lower() in dev.name.lower():
                return dev.index, dev.default_samplerate
    for dev in devices:
        if dev.is_default:
            return dev.index, dev.default_samplerate
    if devices:
        return devices[0].index, devices[0].default_samplerate
    return None, 44100


def _output_candidates(device_name: str | None):
    """Try WASAPI first, then the same endpoint via a shared Windows backend."""
    index, rate = resolve_output_device(device_name)
    yield index, rate
    if index is None:
        return
    devices = sd.query_devices()
    hostapis = sd.query_hostapis()
    name = devices[index]["name"]
    for api_name in ("Windows DirectSound", "MME"):
        for other, dev in enumerate(devices):
            if other == index or dev["max_output_channels"] < 2:
                continue
            api = hostapis[dev["hostapi"]]
            if api["name"] != api_name:
                continue
            if dev["name"] == name or (not device_name and other == api["default_output_device"]):
                yield other, int(dev["default_samplerate"] or rate)
                break


def airplay_db_to_gain(volume_db: float) -> float:
    """Convert AirPlay dB attenuation (``-144.0`` mute to ``0.0`` max) to linear gain."""
    if volume_db <= -144.0:
        return 0.0
    if volume_db >= 0.0:
        return 1.0
    return float(10.0 ** (volume_db / 20.0))


@dataclass(slots=True)
class _Block:
    pcm: np.ndarray
    timestamp: int
    clock: PlaybackClock | None
    quality: AudioQuality | None
    pos: int = 0


class AudioPlayer:
    """Low-latency thread-safe ring-buffered audio output for Windows WASAPI."""

    def __init__(
        self,
        device_name: str | None = None,
        buffer_ms: int = 180,
        latency_offset_ms: int = 0,
        master_volume: float = 1.0,
    ) -> None:
        self.device_name = device_name
        self.buffer_ms = max(40, buffer_ms)
        self.latency_offset_ms = max(0, latency_offset_ms)
        self.master_volume = max(0.0, min(1.0, master_volume))

        self._lock = threading.Lock()
        self._queue: deque[_Block] = deque()
        self._slew = ClockSlew()
        self._outlier = 0
        self._queued_frames = 0
        self._nudge = 0
        self._first_audio_ns = 0
        self._filtered_error = 0.0
        self._output_latency = 0.0
        self.sync_active = False
        self.playing_quality: AudioQuality | None = None
        self.endpoint_name = None
        self._stream: sd.OutputStream | sd.RawOutputStream | None = None
        self._output_format = "float32"
        self._sample_rate = 44100
        self._airplay_gain = 1.0
        self._applied_gain: float | None = None
        self._ramp_position = 0
        self._ramp_start = 1.0
        self._ramp_target = 1.0
        self._fade = self._gain_ramp(self._sample_rate)
        self._prebuffering = True
        self._started = False
        self._paused = False

        self.peaks = ()
        self.compare = ""
        self.enhancements = (False, False, False)
        self.muted = False
        self.levels = (0,) * 10
        self.boost_db = 0
        self._reset_output()
        self.mode = "Standard"
        self.channel = "Stereo"
        self.exclusive = self.exclusive_active = False
        self.visualizer = False
        self.samples = None
        self.extra_ms = self.underruns = 0
        self._last_adjust = 0
        self.peer_ms = 0.0
        self.peer_timeline = 0
        self.timeline = 0
        self.dac_ms = 0.0

    def _reset_output(self):
        self.eq = Equalizer(self._sample_rate, self.levels, self.peaks)
        self.listening = Listening(self._sample_rate)
        self.guard = PeakGuard(self._sample_rate)
        self.boost = PlaybackBoost(self._sample_rate)
        self._scratch = np.empty((_BLOCK_SIZE + self.guard.lookahead, 2), np.float32)
        self._edge = np.linspace(0, 1, max(2, round(self._sample_rate * 0.003)), dtype=np.float32)[
            :, None
        ]
        self._recover = False

    def configure(self, config):
        levels = (
            (0,) * 10
            if config.eq_bypass or config.original
            else tuple(level + config.eq_preamp_db for level in config.eq_db)
        )
        peaks = () if config.eq_bypass or config.original else tuple(map(tuple, config.parametric))
        if levels != self.levels or peaks != self.peaks:
            response = design_filter(self._sample_rate, levels, peaks)
            with self._lock:
                self.levels = levels
                self.peaks = peaks
                self.eq.change(response, self._started and not self._prebuffering)
        self.enhancements = (
            (False,) * 3
            if config.original
            else (config.normalize, config.dynamic_bass, config.crossfeed)
        )
        if config.original:
            self.compare = ""
        self.boost_db = 0 if config.original else config.boost_db
        self.exclusive = config.exclusive
        self.mode = config.buffer_mode
        self.channel = config.channel
        self.visualizer = config.visualizer
        if not self.visualizer:
            self.samples = None
        self.set_master_volume(config.master_volume)
        self.set_latency_offset_ms(config.latency_offset_ms)

    def stats(self):
        with self._lock:
            return {
                "normalization_db": round(self.listening.level_db, 1),
                "speaker_level": round(self.master_volume * 100),
                "muted": self.muted,
                "output_hz": self._sample_rate if self._started else None,
                "exclusive": self.exclusive_active,
                "queued_ms": round(self._queued_frames * 1000 / self._sample_rate, 1),
                "buffer_ms": round(self._target_prebuffer_frames() * 1000 / self._sample_rate),
                "dac_ms": round(self.dac_ms, 2),
                "underruns": self.underruns,
                "peak_reduction_db": abs(round(20 * math.log10(max(self.guard.gain, 1e-9)), 1)),
                "sync": self.sync_active,
                "error_ms": round(self._filtered_error * 1000 / self._sample_rate, 3)
                if self.sync_active
                else None,
            }

    def _underrun(self, now):
        self.underruns += 1
        if self.mode == "Adaptive":
            self.extra_ms = min(320, self.extra_ms + 40)
            self._last_adjust = now

    @property
    def sample_rate(self) -> int:
        return self._sample_rate

    def set_volume_db(self, volume_db: float) -> None:
        with self._lock:
            self._airplay_gain = airplay_db_to_gain(volume_db)

    def set_master_volume(self, gain: float) -> None:
        with self._lock:
            self.master_volume = max(0.0, min(1.0, gain))

    def set_latency_offset_ms(self, offset_ms: int) -> None:
        with self._lock:
            offset_ms = min(1500, max(0, offset_ms))
            if not self._prebuffering:
                self._nudge += round((offset_ms - self.latency_offset_ms) * self._sample_rate / 1000)
            self.latency_offset_ms = offset_ms

    def set_paused(self, paused: bool) -> None:
        with self._lock:
            self._paused = paused
            if paused:
                self.playing_quality = None

    def buffer_full(self) -> bool:
        """Let buffered senders build extra headroom without delaying playback."""
        with self._lock:
            return self._queued_frames >= self._target_prebuffer_frames() + self._sample_rate * 3 // 4

    def start(self, preferred_rate: int = 44100) -> int:
        """Prefer the Windows device mix rate and resample decoded audio to match."""
        self.stop()
        self.underruns = self.extra_ms = 0
        errors = []
        for device_idx, default_rate in _output_candidates(self.device_name):
            rate = self._open_device(device_idx, default_rate, preferred_rate, errors)
            if rate is not None:
                return rate
        log.error("Unable to open Windows audio: %s", " | ".join(errors))
        raise RuntimeError("No working Windows audio output stream could be opened")

    def active_output_name(self) -> str | None:
        """Resolve the device we actually opened, including backend fallbacks."""
        if self._stream is not None:
            return sd.query_devices(self._stream.device, "output")["name"]
        return self.device_name

    def _open_device(
        self, device_idx: int | None, default_rate: int, preferred_rate: int, errors: list[str]
    ) -> int | None:
        attempts = []
        if self.exclusive and device_idx is not None:
            api = sd.query_devices(device_idx)["hostapi"]
            if "wasapi" in sd.query_hostapis(api)["name"].lower():
                # Avoid implicit backend conversion when the device supports
                # a precise native format. Older sounddevice builds and other
                # exclusive endpoints still get the original negotiated path.
                try:
                    native = sd.WasapiSettings(exclusive=True, explicit_sample_format=True)
                except TypeError:
                    native = None
                for rate in dict.fromkeys((preferred_rate, default_rate)):
                    if native is not None:
                        attempts.extend((rate, dtype, native) for dtype in ("float32", "int32", "int24"))
                    attempts.append((rate, "float32", sd.WasapiSettings(exclusive=True)))
        attempts.extend(
            (r, "float32", None) for r in dict.fromkeys((default_rate, preferred_rate, 48000, 44100))
        )
        for candidate_rate, dtype, settings in attempts:
            stream = None
            try:
                callback = self._audio_callback
                if dtype != "float32":
                    callback = IntegerOutput(callback, 24 if dtype == "int24" else 32)
                open_stream = sd.RawOutputStream if dtype == "int24" else sd.OutputStream
                stream = open_stream(
                    samplerate=candidate_rate,
                    device=device_idx,
                    channels=2,
                    dtype=dtype,
                    blocksize=_BLOCK_SIZE,
                    # A few driver periods of headroom let Windows absorb
                    # scheduler stalls. The sync clock uses measured DAC time.
                    latency="low" if self.mode == "Low latency" else 0.030,
                    callback=callback,
                    **({"extra_settings": settings} if settings is not None else {}),
                )
                stream.start()
                self._stream = stream
                latency = getattr(stream, "latency", 0)
                self._output_latency = latency if isinstance(latency, (int, float)) else 0.0
                self._sample_rate = round(stream.samplerate)
                with contextlib.suppress(Exception):
                    self.endpoint_name = self.active_output_name()
                self._fade = self._gain_ramp(self._sample_rate)
                self._reset_output()
                self.exclusive_active = settings is not None
                self._output_format = dtype
                self.dac_ms = 1000 * self._output_latency
                self._started = True
                self._prebuffering = True
                log.info(
                    "Audio output started: device=%s index=%s rate=%dHz format=%s exclusive=%s",
                    self.device_name or "System Default",
                    device_idx,
                    self._sample_rate,
                    dtype,
                    self.exclusive_active,
                )
                return self._sample_rate
            except (sd.PortAudioError, OSError, ValueError, RuntimeError) as exc:
                if stream is not None:
                    with contextlib.suppress(sd.PortAudioError, OSError):
                        stream.close()
                errors.append(f"device {device_idx} at {candidate_rate}Hz: {exc}")
                log.debug(
                    "OutputStream open failed at %dHz (dev=%s): %s", candidate_rate, device_idx, exc
                )
        return None

    def switch_device(self, device_name: str | None) -> int:
        """Switch audio output device cleanly."""
        previous = self.device_name
        self.device_name = device_name
        if self._started:
            old_rate = self._sample_rate
            with self._lock:
                queued, self._queue = self._queue, deque()
                frames, self._queued_frames = self._queued_frames, 0
                paused = self._paused
                prime = self._prebuffering
            try:
                return self.start(old_rate)
            except RuntimeError:
                self.device_name = previous
                self.start(old_rate)
                raise
            finally:
                if self._started and self._sample_rate == old_rate:
                    for block in queued:
                        if block.quality:
                            block.quality = replace(block.quality, output_format=self._output_format)
                    with self._lock:
                        self._queue, self._queued_frames = queued, frames
                        self._paused, self._prebuffering = paused, prime
                        self._recover = True
        _, rate = resolve_output_device(device_name)
        return rate

    def enqueue(
        self,
        pcm: np.ndarray,
        timestamp: int = 0,
        clock: PlaybackClock | None = None,
        quality: AudioQuality | None = None,
    ) -> None:
        """Queue decoded float32 stereo PCM frames for playback."""
        if pcm.size == 0:
            return
        max_frames = int(self._sample_rate * (2.5 + self.latency_offset_ms / 1000))
        with self._lock:
            if not self._queue:
                self._first_audio_ns = time.monotonic_ns()
            if quality is not None and quality.output_format != self._output_format:
                quality = replace(quality, output_format=self._output_format)
            self._queue.append(_Block(pcm, timestamp, clock, quality))
            self._queued_frames += len(pcm)
            # Prevent runaway latency buildup on clock drift.
            while self._queued_frames > max_frames and len(self._queue) > 1:
                dropped = self._queue.popleft()
                self._queued_frames -= len(dropped.pcm) - dropped.pos

    def flush(self) -> None:
        """Drop all queued audio immediately (e.g., on seek or track skip)."""
        with self._lock:
            self._queue.clear()
            self.samples = None
            self.peer_ms = self.timeline = self.peer_timeline = 0
            self.eq.reset()
            self.listening.reset()
            self.guard.reset()
            self.boost.position = 0
            self._slew.reset()
            self._outlier = 0
            self._recover = False
            self.playing_quality = None
            self._nudge = 0
            self._filtered_error = 0.0
            self._applied_gain = None
            self._ramp_position = 0
            self.sync_active = False
            self._queued_frames = 0
            self._prebuffering = True

    def stop(self) -> None:
        """Close the WASAPI stream and clear buffers."""
        self.flush()
        self.exclusive_active = False
        self.endpoint_name = None
        self._output_format = "float32"
        self.dac_ms = 0.0
        self._started = False
        self._paused = False
        if self._stream is not None:
            with contextlib.suppress(Exception):
                self._stream.stop()
            with contextlib.suppress(Exception):
                self._stream.close()
            self._stream = None

    def _target_prebuffer_frames(self) -> int:
        base = 55 if self.mode == "Low latency" else self.buffer_ms
        total_ms = min(
            2000, base + (self.extra_ms if self.mode == "Adaptive" else 0) + self.latency_offset_ms
        )
        return int(self._sample_rate * (total_ms / 1000.0))

    @staticmethod
    def _gain_ramp(rate: int) -> np.ndarray:
        # Prepare the 5 ms transition outside the Windows audio callback.
        return np.linspace(0, 1, max(2, round(rate * 0.005)), dtype=np.float32)[:, None]

    def _apply_gain(self, samples: np.ndarray) -> None:
        gain = 0.0 if self.muted else min(1.0, self._airplay_gain * self.master_volume)
        previous = self._applied_gain
        if previous is not None and previous != gain:
            if not self._ramp_position or self._ramp_target != gain:
                self._ramp_target = gain
                self._ramp_start = previous
                self._ramp_position = 0
            count = min(len(samples), len(self._fade) - self._ramp_position)
            ramp = self._fade[self._ramp_position : self._ramp_position + count]
            delta = gain - self._ramp_start
            samples[:count] *= self._ramp_start + delta * ramp
            self._ramp_position += count
            if self._ramp_position < len(self._fade):
                self._applied_gain = self._ramp_start + delta * float(ramp[-1, 0])
                return
            samples = samples[count:]
        self._ramp_position = 0
        if gain != 1.0:
            samples *= gain
        self._applied_gain = gain

    def _read(self, count: int, output: np.ndarray | None = None) -> int:
        """Consume frames from the queue. No output means discard late samples."""
        read = 0
        while read < count and self._queue:
            head = self._queue[0]
            take = min(count - read, len(head.pcm) - head.pos)
            if output is not None:
                output[read : read + take] = head.pcm[head.pos : head.pos + take]
                self.playing_quality = head.quality
            head.pos += take
            read += take
            self._queued_frames -= take
            if head.pos == len(head.pcm):
                self._queue.popleft()
        return read

    def _preview(self, dest):
        """Peek into the next queued packets without consuming any timestamps."""
        pos = 0
        for block in self._queue:
            take = min(len(dest) - pos, len(block.pcm) - block.pos)
            dest[pos : pos + take] = block.pcm[block.pos : block.pos + take]
            pos += take
            if pos == len(dest):
                break
        return pos

    def _render(self, target, corrected=0):
        n = len(target)
        if not n:
            return
        # Use the rendered stream's history even when Flat, so switching EQ
        # doesn't introduce a cold start. Future frames only inform the limiter.
        scratch = self._scratch
        if n > _BLOCK_SIZE:
            scratch = np.empty((n + self.guard.lookahead, 2), np.float32)
        if not corrected:
            scratch[:n] = target
            corrected = n + self._preview(scratch[n : n + self.guard.lookahead])
        dry = scratch[:corrected]
        signal = self.eq.process(dry, advance=n)
        if signal is dry and (self.compare or self.listening.mix or self.listening.adjusted != 1):
            signal = dry.copy()
        boosted = self.boost.apply(signal, n, self.boost_db)
        signal = self.listening.process(
            signal, dry, n, (*self.enhancements, self.compare), self.master_volume * self._airplay_gain
        )
        if self.channel == "Left":
            signal[:, 1] = signal[:, 0]
        elif self.channel == "Right":
            signal[:, 0] = signal[:, 1]
        target[:] = signal[:n]
        future = signal[n:]
        if boosted or any(self.enhancements) or self.compare:
            # Constrain boosted audio *before* the listener's volume. A
            # boost must never defeat mute, a phone cap or speaker level.
            self.guard.apply(target, future, intersample=True)
            self._apply_gain(target)
            return
        self._apply_gain(target)
        future *= self.master_volume * self._airplay_gain
        # Keep untouched native-rate lossless PCM transparent. Protect decoded
        # lossy audio, converted rates and EQ boosts against peaks between
        # samples, which a sample-only meter cannot see.
        q = self.playing_quality
        processed = self.eq.filter is not None or (
            q is not None
            and (q.codec not in (AudioCodec.ALAC, AudioCodec.PCM) or q.sample_rate != self._sample_rate)
        )
        self.guard.apply(target, future, intersample=processed)

    def _timing_error(self, now_ns: int, time_info) -> int | None:
        """Positive means the first sample is early. Compare at the DAC, not callback entry."""
        head = self._queue[0]
        if not head.clock:
            return None
        deadline = head.clock.deadline_ns(
            head.timestamp, now_ns, head.quality.sample_rate if head.quality else None
        )
        if deadline is None:
            return None
        latency = self._output_latency
        if time_info is not None:
            reported = time_info.outputBufferDacTime - time_info.currentTime
            if 0 < reported < 1:
                latency = reported
        self.dac_ms = latency * 1000
        anchor = getattr(head.clock, "anchor", None)
        self.timeline = anchor[2] if isinstance(anchor, tuple) else 0
        correction = self.peer_ms if self.timeline and self.timeline == self.peer_timeline else 0
        seconds = (deadline - now_ns) / 1e9 + (self.latency_offset_ms + correction) / 1000 - latency
        if abs(seconds) > 8:
            # Incompatible timebase or a seek without a replacement anchor.
            return None
        return round(seconds * self._sample_rate) + head.pos

    def _audio_callback(self, outdata: np.ndarray, frames: int, _time_info, _status) -> None:
        now = time.monotonic_ns()
        outdata.fill(0.0)
        with self._lock:
            if self.mode == "Adaptive" and self.extra_ms and now - self._last_adjust > 20_000_000_000:
                self.extra_ms = max(0, self.extra_ms - 10)
                self._last_adjust = now
            if self._prebuffering:
                self.playing_quality = None
            if self._paused or not self._queue:
                self.playing_quality = None
                self.samples = None
                if not self._queue:
                    if not self._prebuffering and not self._paused:
                        self._underrun(now)
                        self._recover = True
                    self._prebuffering = True
                    self.sync_active = False
                return

            error = self._timing_error(now, _time_info)
            locked = error is not None
            acquiring = locked and not self.sync_active
            self.sync_active = locked
            drift = 0.0
            if error is None:
                if self._prebuffering:
                    if self._queued_frames < self._target_prebuffer_frames():
                        return
                    clock = self._queue[0].clock
                    # Buffered audio can arrive in a burst before SETRATEANCHORTIME.
                    if (
                        clock
                        and isinstance(clock.service, PtpClockService)
                        and now - self._first_audio_ns < 500_000_000
                    ):
                        return
                error = self._nudge
                self._nudge = 0
            else:
                manual = self._nudge != 0
                self._nudge = 0
                initial = self._prebuffering or acquiring or manual
                # A single delayed callback or erratic driver timestamp must
                # not discard a block of music or introduce a silent gap.
                if not initial and abs(error) > self._sample_rate * 0.025:
                    sign = 1 if error > 0 else -1
                    self._outlier = self._outlier + sign if sign * self._outlier > 0 else sign
                    if abs(self._outlier) < 3:
                        error = 0
                else:
                    self._outlier = 0
                if initial or abs(self._outlier) >= 3:
                    self._filtered_error = 0.0
                    self._outlier = 0
                else:
                    self._filtered_error += 0.08 * (error - self._filtered_error)
                    drift = self._filtered_error / self._sample_rate
                    error = 0

            if self._prebuffering or error:
                self._slew.reset()
            if error < 0:
                skipped = self._read(-error)
                if not self._queue:
                    self._prebuffering = True
                    if not locked:
                        self._nudge = error + skipped
                    return
            elif error >= frames:
                if locked:
                    # Keep scheduling to the exact frame until the deadline
                    # lands inside this callback, even during live adjustments.
                    self._prebuffering = True
                else:
                    self._nudge = error - frames
                return

            self._prebuffering = False
            start = max(0, error)
            count = frames - start
            target = outdata[start:]
            read = count
            corrected = 0
            if count == _BLOCK_SIZE and self._queued_frames >= count + 34:
                corrected = self._slew.render(
                    self._scratch, drift, self._read, self._preview, self._queued_frames
                )
            if not corrected:
                read = self._read(count, target)
                self._slew.remember(target[:read])
                if read < count:
                    self._prebuffering = True
                    self._underrun(now)
            self._render(target[:read], corrected)
            if read and (self._recover or read < count):
                # Ease partial-block gaps to silence and back. Use the entire
                # ramp even when only a few frames remain in the queue.
                ramp = (
                    self._edge
                    if read >= len(self._edge)
                    else np.linspace(0, 1, read, dtype=np.float32)[:, None]
                )
                if self._recover:
                    target[: len(ramp)] *= ramp
                self._recover = read < count
                if self._recover:
                    target[read - len(ramp) : read] *= ramp[::-1]
            if _status and getattr(_status, "output_underflow", False):
                self._underrun(now)
            if self.visualizer:
                self.samples = outdata.copy()
