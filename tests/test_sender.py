"""Optional interoperability check with an independent AirPlay sender."""

import asyncio
import wave
from ipaddress import IPv4Address
from unittest.mock import patch

import numpy as np
import pytest

from airdows.app import AirdowsEngine, PlaybackState
from airdows.config import AirdowsConfig, QualityMode


@pytest.mark.parametrize("legacy", [False, True], ids=["airplay2", "classic"])
async def test_pyatv_audio(tmp_path, legacy):
    pyatv = pytest.importorskip("pyatv")
    # Generate a short, quiet test signal. Never route it to the real sound card.
    path = tmp_path / "test.wav"
    samples = (300 * np.sin(np.arange(22050) * 2 * np.pi * 440 / 44100)).astype("<i2")
    with wave.open(str(path), "wb") as wav:
        wav.setparams((2, 2, 44100, 0, "NONE", "NONE"))
        wav.writeframes(np.column_stack((samples, -samples)).tobytes())

    cfg = AirdowsConfig(
        port=0,
        bind_address="127.0.0.1",
        enable_ptp=False,
        quality_mode=QualityMode.CLASSIC if legacy else QualityMode.AUTOMATIC,
    )
    engine = AirdowsEngine(cfg)
    chunks = []
    with (
        patch("airdows.discovery.AirPlayAdvertiser.start"),
        patch.object(engine.player, "start", return_value=44100),
        patch.object(engine.player, "enqueue", side_effect=lambda pcm, *_timing: chunks.append(pcm)),
    ):
        port = await engine.start()
        try:
            desc = engine.server.build_descriptor()
            properties = {k.decode(): v.decode() for k, v in desc.raop_txt().items()}
            remote = pyatv.conf.AppleTV(IPv4Address("127.0.0.1"), desc.name)
            remote.add_service(
                pyatv.conf.ManualService(desc.device_id, pyatv.const.Protocol.RAOP, port, properties)
            )
            async with asyncio.timeout(15):
                sender = await pyatv.connect(remote, asyncio.get_running_loop())
                try:
                    await sender.stream.stream_file(str(path))
                finally:
                    await asyncio.gather(*sender.close())
            assert chunks
            pcm = np.vstack(chunks)
            assert np.count_nonzero(pcm[:, 0]) > 20000
            assert 0.008 < np.max(pcm[:, 0]) < 0.011
            assert np.allclose(pcm[:, 0], -pcm[:, 1], atol=1e-4)
        finally:
            await engine.stop()
        assert engine.status.state == PlaybackState.IDLE
