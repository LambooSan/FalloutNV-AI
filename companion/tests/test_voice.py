import numpy as np

from fnvai.audio import SAMPLE_RATE, to_16k
from fnvai.stt import is_hallucination


def test_resample_integer_ratio():
    one_second_48k = np.ones(48000, dtype=np.float32)
    out = to_16k(one_second_48k, 48000)
    assert out.size == SAMPLE_RATE
    assert np.allclose(out, 1.0)


def test_resample_fractional_ratio():
    out = to_16k(np.zeros(44100, dtype=np.float32), 44100)
    assert out.size == SAMPLE_RATE


def test_subtitle_credits_are_hallucinations():
    assert is_hallucination("Продолжение следует...")
    assert is_hallucination("Субтитры сделал DimaTorzok")
    assert is_hallucination(" Thanks for watching!")


def test_real_speech_is_kept():
    assert not is_hallucination("Привет, Санни, где тут взять воды?")
    assert not is_hallucination("Kill Benny")
