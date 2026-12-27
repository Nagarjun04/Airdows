"""End-to-end loopback AirPlay 2 & RAOP audio streaming tests."""

import asyncio
import hashlib
import os
import plistlib
import socket
import struct
from unittest.mock import patch

import av
import numpy as np
import pytest
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

from airdows.app import AirdowsEngine, PlaybackState
from airdows.config import AirdowsConfig
from airdows.crypto import SecureChannel, Tag, control_channel_keys, tlv_decode, tlv_encode
from airdows.crypto.hap import FLAG_TRANSIENT
from airdows.crypto.srp import WIDTH, G, N
from airdows.protocol import AudioCodec
from airdows.windows.tray import render_tray_icon


def _H(*chunks: bytes) -> bytes:
    h = hashlib.sha512()
    for c in chunks:
        h.update(c)
    return h.digest()


def _pad(x: int) -> bytes:
    return x.to_bytes(WIDTH, "big")


def _srp_client(pin: bytes, salt: bytes, server_pub: bytes) -> tuple[bytes, bytes, bytes]:
    a = int.from_bytes(os.urandom(32), "big")
    A = pow(G, a, N)
    B = int.from_bytes(server_pub, "big")
    u = int.from_bytes(_H(_pad(A), _pad(B)), "big")
    k = int.from_bytes(_H(_pad(N), _pad(G)), "big")
    x = int.from_bytes(_H(salt, _H(b"Pair-Setup:" + pin)), "big")
    S = pow((B - k * pow(G, x, N)) % N, a + u * x, N)
    K = _H(_pad(S))
    hn = int.from_bytes(_H(_pad(N)), "big")
    hg = int.from_bytes(_H(G.to_bytes(1, "big")), "big")
    m1 = _H((hn ^ hg).to_bytes(64, "big"), _H(b"Pair-Setup"), salt, _pad(A), _pad(B), K)
    return _pad(A), m1, K


async def _read_rtsp_response(
    reader: asyncio.StreamReader, secure: SecureChannel | None = None
) -> tuple[int, dict[str, str], bytes]:
    buf = bytearray()
    while True:
        chunk = await asyncio.wait_for(reader.read(65536), timeout=3.0)
        assert chunk
        if secure is not None:
            for block in secure.feed(chunk):
                buf.extend(block)
        else:
            buf.extend(chunk)
        sep = buf.find(b"\r\n\r\n")
        if sep == -1:
            continue
        head = bytes(buf[:sep]).decode("utf-8")
        lines = head.split("\r\n")
        status = int(lines[0].split(" ", 2)[1])
        headers = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        clen = int(headers.get("content-length", "0"))
        if len(buf) >= sep + 4 + clen:
            return status, headers, bytes(buf[sep + 4 : sep + 4 + clen])


class _RecordingPlayer:
    """In-memory stand-in for WASAPI AudioPlayer capturing decoded PCM & control events."""

    def __init__(self, rate: int = 44100) -> None:
        self.rate = rate
        self.started = False
        self.chunks: list[np.ndarray] = []
        self.volume_dbs: list[float] = []
        self.flushed = 0

    def start(self, preferred_rate: int = 44100) -> int:
        _ = preferred_rate
        self.started = True
        return self.rate

    def enqueue(self, pcm: np.ndarray, timestamp, clock, quality) -> None:
        self.chunks.append(pcm.copy())

    def set_volume_db(self, volume_db: float) -> None:
        self.volume_dbs.append(volume_db)

    def flush(self) -> None:
        self.flushed += 1

    def buffer_full(self) -> bool:
        return False

    def set_paused(self, paused: bool) -> None:
        self.paused = paused

    def stop(self) -> None:
        self.started = False

    def switch_device(self, _device_name: str | None) -> int:
        return self.rate

    def set_latency_offset_ms(self, _offset_ms: int) -> None:
        pass


def _build_dmap_payload(title: str, artist: str, album: str) -> bytes:
    def item(tag: bytes, text: str) -> bytes:
        val = text.encode("utf-8")
        return tag + struct.pack(">I", len(val)) + val

    inner = item(b"minm", title) + item(b"asar", artist) + item(b"asal", album)
    return b"mlit" + struct.pack(">I", len(inner)) + inner


@pytest.mark.asyncio
async def test_e2e_airplay2_pairing_audio_and_metadata(tmp_path) -> None:
    cfg = AirdowsConfig(
        speaker_name="TestAirdows",
        port=0,
        bind_address="127.0.0.1",
        enable_ptp=False,
        enable_raop=False,
    )
    cfg.ensure_identity()
    engine = AirdowsEngine(cfg)
    recorder = _RecordingPlayer(rate=44100)
    engine.player = recorder  # type: ignore[assignment]

    # Stub Zeroconf start/stop so test stays purely loopback without LAN multicast.
    with (
        patch("airdows.discovery.AirPlayAdvertiser.start", return_value=None),
        patch("airdows.discovery.AirPlayAdvertiser.stop", return_value=None),
    ):
        port = await engine.start()
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            # 1. GET /info
            writer.write(b"GET /info RTSP/1.0\r\nCSeq: 1\r\n\r\n")
            await writer.drain()
            st, _, body = await _read_rtsp_response(reader)
            assert st == 200
            info = plistlib.loads(body)
            assert info["name"] == "TestAirdows"

            # 2. Transient Pair-Setup M1 -> M4
            m1_body = tlv_encode(
                {
                    Tag.STATE: b"\x01",
                    Tag.METHOD: b"\x00",
                    Tag.FLAGS: FLAG_TRANSIENT.to_bytes(4, "little"),
                }
            )
            writer.write(
                f"POST /pair-setup RTSP/1.0\r\nCSeq: 2\r\nContent-Type: application/pairing+tlv8\r\nContent-Length: {len(m1_body)}\r\n\r\n".encode()
                + m1_body
            )
            await writer.drain()
            st, _, m2_raw = await _read_rtsp_response(reader)
            assert st == 200
            m2 = tlv_decode(m2_raw)
            A_bytes, m1_proof, shared_k = _srp_client(b"3939", m2[Tag.SALT], m2[Tag.PUBLIC_KEY])

            m3_body = tlv_encode({Tag.STATE: b"\x03", Tag.PUBLIC_KEY: A_bytes, Tag.PROOF: m1_proof})
            writer.write(
                f"POST /pair-setup RTSP/1.0\r\nCSeq: 3\r\nContent-Type: application/pairing+tlv8\r\nContent-Length: {len(m3_body)}\r\n\r\n".encode()
                + m3_body
            )
            await writer.drain()
            st, _, m4_raw = await _read_rtsp_response(reader)
            assert st == 200
            assert tlv_decode(m4_raw)[Tag.STATE] == b"\x04"

            # Upgrade client control socket to HAP SecureChannel (client swaps read/write keys).
            srv_read, srv_write = control_channel_keys(shared_k)
            client_sec = SecureChannel(read_key=srv_write, write_key=srv_read)

            async def send_enc(method: str, uri: str, cseq: int, ct: str = "", payload: bytes = b""):
                hdrs = f"{method} {uri} RTSP/1.0\r\nCSeq: {cseq}\r\n"
                if ct:
                    hdrs += f"Content-Type: {ct}\r\n"
                if payload:
                    hdrs += f"Content-Length: {len(payload)}\r\n"
                raw = hdrs.encode() + b"\r\n" + payload
                writer.write(client_sec.encrypt(raw))
                await writer.drain()
                return await _read_rtsp_response(reader, secure=client_sec)

            # 3. SETUP Phase 1 (event + timing)
            p1 = plistlib.dumps(
                {"name": "Test iPhone", "timingProtocol": "NTP"}, fmt=plistlib.FMT_BINARY
            )
            st, _, p1_resp = await send_enc(
                "SETUP", f"rtsp://127.0.0.1/{port}", 4, "application/x-apple-binary-plist", p1
            )
            assert st == 200
            ports = plistlib.loads(p1_resp)
            assert ports["eventPort"] > 0 and ports["timingPort"] > 0
            events, event_writer = await asyncio.open_connection("127.0.0.1", ports["eventPort"])

            # 4. SETUP Phase 2 (Realtime ALAC stream type 96 with shk)
            shk = os.urandom(32)
            p2 = plistlib.dumps(
                {
                    "streams": [
                        {
                            "type": 96,
                            "streamID": 1,
                            "ct": 2,
                            "audioFormat": 0x40000,
                            "sr": 44100,
                            "ch": 2,
                            "ss": 16,
                            "spf": 4096,
                            "shk": shk,
                        }
                    ]
                },
                fmt=plistlib.FMT_BINARY,
            )
            st, _, p2_resp = await send_enc(
                "SETUP", f"rtsp://127.0.0.1/{port}", 5, "application/x-apple-binary-plist", p2
            )
            assert st == 200
            stream_info = plistlib.loads(p2_resp)["streams"][0]
            data_port = stream_info["dataPort"]
            assert data_port > 0
            assert engine.status.state == PlaybackState.STREAMING
            assert engine.status.client_name == "Test iPhone"

            # Remote requests travel over the paired audio event socket, independently of RTSP control.
            from airdows.crypto.keys import event_channel_keys
            from airdows.protocol import RtspMessageParser

            event_read, event_write = event_channel_keys(shared_k)
            phone = SecureChannel(event_write, event_read)
            session = engine.server.active_session
            assert session is not None
            parser = RtspMessageParser()
            for i, (action, number) in enumerate((("previous", 5), ("toggle", 2), ("next", 4)), 1):
                command = asyncio.create_task(session.send_control(action, False))
                async with asyncio.timeout(2):
                    requests = []
                    while not requests:
                        chunk = await events.read(4096)
                        assert chunk
                        for block in phone.feed(chunk):
                            requests.extend(parser.feed(block))
                    req = requests[0]
                    assert (req.method, req.uri, req.cseq) == ("POST", "/command", str(i))
                    assert plistlib.loads(req.body) == {
                        "type": "sendMediaRemoteCommand",
                        "modernMediaRemoteCommand": number,
                    }
                    reply = phone.encrypt(
                        f"RTSP/1.0 200 OK\r\nCSeq: {i}\r\nContent-Length: 0\r\n\r\n".encode()
                    )
                    event_writer.write(reply[:7])
                    await event_writer.drain()
                    event_writer.write(reply[7:])
                    assert await command
            event_writer.close()
            await event_writer.wait_closed()

            # 5. RECORD + SET_PARAMETER volume & DMAP metadata
            st, _, _ = await send_enc("RECORD", f"rtsp://127.0.0.1/{port}", 6)
            assert st == 200
            st, _, _ = await send_enc(
                "SET_PARAMETER",
                f"rtsp://127.0.0.1/{port}",
                7,
                "text/parameters",
                b"volume: -12.500000\r\n",
            )
            assert st == 200
            assert recorder.volume_dbs[-1] == pytest.approx(-12.5)

            dmap = _build_dmap_payload("Midnight City", "M83", "Hurry Up")
            st, _, _ = await send_enc(
                "SET_PARAMETER", f"rtsp://127.0.0.1/{port}", 8, "application/x-dmap-tagged", dmap
            )
            assert st == 200
            assert engine.status.track_title == "Midnight City"
            assert engine.status.track_artist == "M83"

            # 6. Stream real ChaCha20-Poly1305 encrypted ALAC packets over UDP
            alac_enc = av.CodecContext.create("alac", "w")
            alac_enc.sample_rate = 44100
            alac_enc.layout = "stereo"
            alac_enc.format = "s16p"
            alac_enc.open()
            n = alac_enc.frame_size or 4096
            t = np.arange(n, dtype=np.float32) / 44100.0
            wave = (0.5 * np.sin(2.0 * np.pi * 440.0 * t) * 32767.0).astype(np.int16)
            pcm_s16p = np.ascontiguousarray(np.vstack([wave, wave]))
            af = av.AudioFrame.from_ndarray(pcm_s16p, format="s16p", layout="stereo")
            af.sample_rate = 44100
            af.pts = 0
            alac_pkts = alac_enc.encode(af) + alac_enc.encode(None)

            udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                for seq, pkt_obj in enumerate(alac_pkts, start=1):
                    hdr = struct.pack(">BBHII", 0x80, 96, seq, seq * n, 0x11223344)
                    nonce_tail = seq.to_bytes(2, "little") + b"\x00" * 6
                    nonce = b"\x00\x00\x00\x00" + nonce_tail
                    ct_tag = ChaCha20Poly1305(shk).encrypt(nonce, bytes(pkt_obj), hdr[4:12])
                    udp_sock.sendto(hdr + ct_tag + nonce_tail, ("127.0.0.1", data_port))
            finally:
                udp_sock.close()

            # Wait briefly for UDP packet delivery & ALAC decoding
            for _ in range(30):
                if recorder.chunks:
                    break
                await asyncio.sleep(0.05)

            assert recorder.chunks
            decoded = np.vstack(recorder.chunks)
            assert decoded.shape[1] == 2
            assert np.max(np.abs(decoded)) > 0.35

            # 7. FLUSH and TEARDOWN
            st, _, _ = await send_enc("FLUSH", f"rtsp://127.0.0.1/{port}", 9)
            assert st == 200
            assert recorder.flushed >= 1

            st, _, _ = await send_enc("TEARDOWN", f"rtsp://127.0.0.1/{port}", 10)
            assert st == 200
        finally:
            writer.close()
            await engine.stop()
            assert engine.status.state == PlaybackState.IDLE


def test_tray_icon_renders_all_states() -> None:
    for st in PlaybackState:
        img = render_tray_icon(st, size=64)
        assert img.size == (64, 64)
        assert img.mode == "RGBA"


@pytest.mark.parametrize("initial_format", [1 << 21, 1 << 22])
async def test_buffered_lossless_and_format_changes_reach_output_intact(initial_format):
    engine = AirdowsEngine(AirdowsConfig(port=0, bind_address="127.0.0.1", enable_ptp=False))
    # Use the real queue and callback, with a simulated 48 kHz device.
    player = engine.player
    player._sample_rate = 48000
    samples = np.arange(352, dtype=np.int32) * 43271 - 8000000
    samples[:4] = [-(1 << 23), -1, 1, (1 << 23) - 1]
    planes = np.stack([samples, samples[::-1]])
    encoder = av.CodecContext.create("alac", "w")
    encoder.sample_rate = 48000
    encoder.layout = "stereo"
    encoder.format = "s32p"
    encoder.open()
    frame = av.AudioFrame.from_ndarray(planes << 8, format="s32p", layout="stereo")
    frame.sample_rate = 48000
    (packet,) = encoder.encode(frame) + encoder.encode(None)
    alac = bytes(packet)

    aac = av.CodecContext.create("aac", "w")
    aac.sample_rate = 44100
    aac.layout = "stereo"
    aac.format = "fltp"
    aac.open()
    silence = av.AudioFrame.from_ndarray(np.zeros((2, 1024), np.float32), format="fltp", layout="stereo")
    silence.sample_rate = 44100
    encoded = aac.encode(silence) + aac.encode(None)
    with (
        patch("airdows.discovery.AirPlayAdvertiser.start"),
        patch("airdows.discovery.AirPlayAdvertiser.stop"),
        patch.object(player, "start", return_value=48000) as opened,
    ):
        port = await engine.start()
        reader, control = await asyncio.open_connection("127.0.0.1", port)
        try:
            body = plistlib.dumps(
                {"streams": [{"type": 103, "audioFormat": initial_format}]}, fmt=plistlib.FMT_BINARY
            )
            control.write(
                f"SETUP / RTSP/1.0\r\nCSeq: 1\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body
            )
            status, _, response = await _read_rtsp_response(reader)
            assert status == 200
            data_port = plistlib.loads(response)["streams"][0]["dataPort"]
            _, audio = await asyncio.open_connection("127.0.0.1", data_port)
            first = [(0x15000000, alac, 352)] * 36
            middle = [(0x16000000, bytes(p), 1024) for p in encoded]
            packets = first + middle + [(0x15000000, alac, 352)]
            stamp = 0
            for seq, (ssrc, payload, count) in enumerate(packets):
                header = struct.pack(">HIII", len(payload) + 14, 0x80000000 | seq, stamp, ssrc)
                audio.write(header + payload)
                stamp += count
            await audio.drain()
            audio.close()
            await audio.wait_closed()
            async with asyncio.timeout(3):
                while engine._packets < len(packets):
                    await asyncio.sleep(0.01)
            opened.assert_called_once()
            out = np.empty((352, 2), np.float32)
            for _ in first:
                player._audio_callback(out, len(out), None, None)
                assert np.array_equal(out * (1 << 23), planes.T)
            q = player.playing_quality
            assert (q.codec, q.sample_rate, q.bit_depth) == (AudioCodec.ALAC, 48000, 24)
            assert q.input_kbps == round(len(alac) * 8 * 48 / 352)
            assert q.output_kbps == 3072
            player._audio_callback(out, len(out), None, None)
            assert player.playing_quality.codec == AudioCodec.AAC_LC
            assert player.playing_quality.sample_rate == 44100
            rest = np.empty((player._queued_frames, 2), np.float32)
            player._audio_callback(rest, len(rest), None, None)
            assert np.array_equal(rest[-352:] * (1 << 23), planes.T)
            assert player.playing_quality.codec == AudioCodec.ALAC
            assert player.playing_quality.input_kbps is None
        finally:
            control.close()
            await engine.stop()
        assert player.playing_quality is None


@pytest.mark.asyncio
async def test_e2e_buffered_aac_tcp_stream() -> None:
    cfg = AirdowsConfig(
        speaker_name="BufferedTest",
        port=0,
        bind_address="127.0.0.1",
        enable_ptp=False,
        enable_raop=False,
    )
    cfg.ensure_identity()
    engine = AirdowsEngine(cfg)
    recorder = _RecordingPlayer(rate=48000)
    engine.player = recorder  # type: ignore[assignment]

    aac_enc = av.CodecContext.create("aac", "w")
    aac_enc.sample_rate = 44100
    aac_enc.layout = "stereo"
    aac_enc.format = "fltp"
    aac_enc.open()
    n = aac_enc.frame_size or 1024
    aac_pkts = []
    for idx in range(4):
        t = np.arange(n, dtype=np.float32) / 44100.0
        wave = (0.5 * np.sin(2.0 * np.pi * 440.0 * t)).astype(np.float32)
        af = av.AudioFrame.from_ndarray(
            np.ascontiguousarray(np.vstack([wave, wave])), format="fltp", layout="stereo"
        )
        af.sample_rate = 44100
        af.pts = idx * n
        aac_pkts.extend(aac_enc.encode(af))
    aac_pkts.extend(aac_enc.encode(None))

    with (
        patch("airdows.discovery.AirPlayAdvertiser.start", return_value=None),
        patch("airdows.discovery.AirPlayAdvertiser.stop", return_value=None),
    ):
        port = await engine.start()
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            shk = os.urandom(32)
            p2 = plistlib.dumps(
                {
                    "streams": [
                        {
                            "type": 103,
                            "streamID": 1,
                            "ct": 4,
                            "audioFormat": 0x400000,
                            "sr": 44100,
                            "ch": 2,
                            "spf": 1024,
                            "asc": bytes(aac_enc.extradata or b""),
                            "shk": shk,
                        }
                    ]
                },
                fmt=plistlib.FMT_BINARY,
            )
            writer.write(
                f"SETUP rtsp://127.0.0.1/{port} RTSP/1.0\r\nCSeq: 1\r\nContent-Type: application/x-apple-binary-plist\r\nContent-Length: {len(p2)}\r\n\r\n".encode()
                + p2
            )
            await writer.drain()
            st, _, resp_body = await _read_rtsp_response(reader)
            assert st == 200
            data_port = plistlib.loads(resp_body)["streams"][0]["dataPort"]

            _, audio_writer = await asyncio.open_connection("127.0.0.1", data_port)
            try:
                for seq, pkt_obj in enumerate(aac_pkts, start=1):
                    hdr = struct.pack(">BBHII", 0x80, 103, seq, seq * n, 0xCAFEBABE)
                    nonce_tail = seq.to_bytes(8, "little")
                    nonce = b"\x00\x00\x00\x00" + nonce_tail
                    ct_tag = ChaCha20Poly1305(shk).encrypt(nonce, bytes(pkt_obj), hdr[4:12])
                    rtp_pkt = hdr + ct_tag + nonce_tail
                    audio_writer.write(struct.pack(">H", len(rtp_pkt) + 2) + rtp_pkt)
                await audio_writer.drain()
            finally:
                audio_writer.close()

            for _ in range(30):
                if sum(len(c) for c in recorder.chunks) > n:
                    break
                await asyncio.sleep(0.05)

            assert recorder.chunks
            decoded = np.vstack(recorder.chunks)
            assert decoded.shape[1] == 2
            assert np.max(np.abs(decoded)) > 0.25
        finally:
            writer.close()
            await engine.stop()
