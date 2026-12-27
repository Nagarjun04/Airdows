"""Tests for AudioPlayer callback mixing, gain conversion, and legacy RAOP flow."""

import asyncio
import plistlib
from unittest.mock import patch

import numpy as np
import pytest

from airdows.app import AirdowsEngine
from airdows.audio.player import AudioPlayer, airplay_db_to_gain, list_wasapi_output_devices
from airdows.config import AirdowsConfig
from airdows.protocol import AirPlayControlSession, AudioCodec, RtspRequest


@pytest.mark.parametrize(
    "sdp,codec",
    [
        (b"a=rtpmap:96 L24/48000/2\r\n", AudioCodec.PCM),
        (
            b"a=rtpmap:96 AppleLossless\r\na=fmtp:96 352 0 24 40 10 14 2 255 0 0 48000\r\n",
            AudioCodec.ALAC,
        ),
    ],
)
async def test_classic_24_bit_negotiation(sdp, codec):
    cfg = AirdowsConfig()
    session = AirPlayControlSession(cfg.ensure_identity(), cfg.device_id, dict)
    response = await session.handle(RtspRequest("ANNOUNCE", "/", "RTSP/1.0", {}, sdp))
    assert response.status == 200
    fmt = session._raop_stream_cfg
    assert (fmt.codec, fmt.sample_rate, fmt.channels, fmt.bit_depth) == (codec, 48000, 2, 24)


async def test_unsupported_surround_is_not_mislabeled_as_stereo_lossless():
    cfg = AirdowsConfig()
    session = AirPlayControlSession(cfg.ensure_identity(), cfg.device_id, dict)
    body = plistlib.dumps({"streams": [{"type": 103, "audioFormat": 1 << 39}]})
    response = await session.handle(RtspRequest("SETUP", "/", "RTSP/1.0", {}, body))
    assert response.status == 415
    assert not session.has_audio


def test_airplay_db_to_gain_curve() -> None:
    assert airplay_db_to_gain(-144.0) == 0.0
    assert airplay_db_to_gain(-160.0) == 0.0
    assert airplay_db_to_gain(0.0) == 1.0
    assert airplay_db_to_gain(5.0) == 1.0
    assert airplay_db_to_gain(-20.0) == pytest.approx(0.1, rel=1e-4)


def test_audio_player_ring_buffer_and_volume() -> None:
    player = AudioPlayer(buffer_ms=40, latency_offset_ms=0, master_volume=0.5)
    player.set_volume_db(-20.0)  # gain = 0.1 * 0.5 = 0.05
    # Prebuffer at 44100Hz * 0.04s = 1764 frames.
    pcm = np.ones((2000, 2), dtype=np.float32)
    player.enqueue(pcm)

    out = np.zeros((512, 2), dtype=np.float32)
    player._audio_callback(out, 512, None, None)
    assert np.allclose(out, 0.05, atol=1e-6)

    player.flush()
    out2 = np.ones((512, 2), dtype=np.float32)
    player._audio_callback(out2, 512, None, None)
    assert np.allclose(out2, 0.0)


@pytest.mark.hardware
def test_list_wasapi_devices_returns_list() -> None:
    devices = list_wasapi_output_devices()
    assert isinstance(devices, list)
    assert len(devices) >= 1
    assert all(dev.default_samplerate > 0 for dev in devices)


@pytest.mark.asyncio
async def test_legacy_raop_handshake_and_buffered_tcp_setup() -> None:
    cfg = AirdowsConfig(
        speaker_name="RaopTest",
        port=0,
        bind_address="127.0.0.1",
        enable_ptp=False,
        enable_raop=True,
    )
    cfg.ensure_identity()
    engine = AirdowsEngine(cfg)

    with (
        patch("airdows.discovery.AirPlayAdvertiser.start", return_value=None),
        patch("airdows.discovery.AirPlayAdvertiser.stop", return_value=None),
        patch.object(engine.player, "start", return_value=44100),
        patch.object(engine.player, "stop", return_value=None),
    ):
        port = await engine.start()
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            writer.write(b"OPTIONS * RTSP/1.0\r\nCSeq: 1\r\n\r\n")
            await writer.drain()
            resp = await asyncio.wait_for(reader.read(4096), timeout=2.0)
            assert b"200 OK" in resp and b"ANNOUNCE" in resp

            sdp = (
                b"v=0\r\n"
                b"i=iPhone\r\n"
                b"m=audio 0 RTP/AVP 96\r\n"
                b"a=rtpmap:96 AppleLossless\r\n"
                b"a=fmtp:96 352 0 16 40 10 14 2 255 0 0 44100\r\n"
            )
            writer.write(
                f"ANNOUNCE rtsp://127.0.0.1/{port} RTSP/1.0\r\nCSeq: 2\r\nContent-Type: application/sdp\r\nContent-Length: {len(sdp)}\r\n\r\n".encode()
                + sdp
            )
            await writer.drain()
            resp = await asyncio.wait_for(reader.read(4096), timeout=2.0)
            assert b"200 OK" in resp

            writer.write(
                f"SETUP rtsp://127.0.0.1/{port} RTSP/1.0\r\nCSeq: 3\r\nTransport: RTP/AVP/UDP;unicast;mode=record\r\n\r\n".encode()
            )
            await writer.drain()
            resp = await asyncio.wait_for(reader.read(4096), timeout=2.0)
            assert b"server_port=" in resp and b"timing_port=" in resp

            # Also verify AirPlay 2 buffered type 103 TCP SETUP negotiation
            buf_plist = plistlib.dumps(
                {
                    "streams": [
                        {
                            "type": 103,
                            "streamID": 2,
                            "ct": 3,
                            "audioFormat": 0x400000,
                            "sr": 44100,
                            "ch": 2,
                            "spf": 1024,
                            "shk": b"k" * 32,
                        }
                    ]
                },
                fmt=plistlib.FMT_BINARY,
            )
            writer.write(
                f"SETUP rtsp://127.0.0.1/{port} RTSP/1.0\r\nCSeq: 4\r\nContent-Type: application/x-apple-binary-plist\r\nContent-Length: {len(buf_plist)}\r\n\r\n".encode()
                + buf_plist
            )
            await writer.drain()
            resp = await asyncio.wait_for(reader.read(4096), timeout=2.0)
            sep = resp.find(b"\r\n\r\n")
            parsed = plistlib.loads(resp[sep + 4 :])
            assert parsed["streams"][0]["type"] == 103
            assert parsed["streams"][0]["dataPort"] > 0

            writer.write(f"TEARDOWN rtsp://127.0.0.1/{port} RTSP/1.0\r\nCSeq: 5\r\n\r\n".encode())
            await writer.drain()
            resp = await asyncio.wait_for(reader.read(4096), timeout=2.0)
            assert b"200 OK" in resp
        finally:
            writer.close()
            await engine.stop()
