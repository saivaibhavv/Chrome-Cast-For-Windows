import numpy as np
import pytest

from chromecast_audio.capture import LoopbackCapture, to_stereo


def test_mono_is_duplicated():
    out = to_stereo(np.array([0.1, 0.2, 0.3], np.float32), 1)
    assert out.shape == (3, 2) and np.allclose(out[:, 0], out[:, 1])


def test_stereo_passthrough():
    x = np.arange(8, dtype=np.float32)
    assert np.array_equal(to_stereo(x, 2), x.reshape(-1, 2))


def test_51_downmix_includes_center_and_surrounds():
    # FL FR FC LFE BL BR
    frame = np.array([0.0, 0.0, 1.0, 0.0, 0.0, 0.0], np.float32)
    out = to_stereo(frame, 6)
    assert out.shape == (1, 2) and out[0, 0] == pytest.approx(0.7071, abs=1e-3)
    frame = np.array([0.0, 0.0, 0.0, 0.0, 1.0, 0.0], np.float32)
    assert to_stereo(frame, 6)[0, 0] > 0 and to_stereo(frame, 6)[0, 1] == 0


def test_convert_float_to_int16_clips():
    cap = LoopbackCapture(lambda *_: None)
    raw = np.array([2.0, -2.0, 0.5, -0.5], np.float32).tobytes()
    out = np.frombuffer(cap._convert(raw, "float32", 2), np.int16)
    assert list(out) == [32767, -32767, 16383, -16383]


def test_convert_int24():
    cap = LoopbackCapture(lambda *_: None)
    # two stereo frames of 24-bit little-endian: +max/2, -max/2
    vals = [0x400000, -0x400000, 0, 0]
    raw = b"".join((v & 0xFFFFFF).to_bytes(3, "little") for v in vals)
    out = np.frombuffer(cap._convert(raw, "int24", 2), np.int16)
    assert out[0] == pytest.approx(16383, abs=2) and out[1] == pytest.approx(-16383, abs=2)
