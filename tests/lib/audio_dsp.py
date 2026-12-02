"""Per-PID WASAPI loopback audio capture and quantitative DSP verification.

Captures audio rendered by a specific process via Windows WASAPI Process Loopback
(introduced in Windows 10 Build 20348). Runs scct_audio_probe.exe as a subprocess,
then applies Hann-windowed FFT analysis for RMS dBFS, dominant frequency detection,
and in-band SNR computation.
"""

from __future__ import annotations

import math
import struct
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass
class AudioMetrics:
    rms_dbfs: float
    peak_freq_hz: float
    peak_magnitude: float
    in_band_snr_db: float
    band_energy_ratio: float
    zero_sample_ratio: float
    clip_ratio: float
    duration_s: float
    sample_rate: int


def capture_process_audio(
    pid: int,
    duration_s: float = 5.0,
    probe_exe: Optional[str] = None,
) -> bytes:
    """Capture audio from a target PID via WASAPI Process Loopback.

    Returns raw 16-bit mono PCM bytes at 48 kHz.
    """
    if probe_exe is None:
        probe_exe = str(
            Path(__file__).resolve().parent.parent.parent
            / "coop-net"
            / "build"
            / "Release"
            / "scct_audio_probe.exe"
        )

    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        wav_path = tmp.name

    try:
        subprocess.run(
            [probe_exe, "--pid", str(pid), "--duration", str(duration_s), "--out", wav_path],
            capture_output=True,
            timeout=int(duration_s) + 10,
            check=True,
        )
        with open(wav_path, "rb") as f:
            return f.read()
    finally:
        import os as _os

        try:
            _os.unlink(wav_path)
        except OSError:
            pass


def pcm_from_wav(wav_bytes: bytes) -> tuple[list[int], int]:
    """Extract 16-bit mono PCM samples and sample rate from a WAV file."""
    if len(wav_bytes) < 44 or wav_bytes[:4] != b"RIFF":
        raise ValueError("Not a valid WAV file")
    sample_rate = struct.unpack_from("<I", wav_bytes, 24)[0]
    num_channels = struct.unpack_from("<H", wav_bytes, 22)[0]
    bits_per_sample = struct.unpack_from("<H", wav_bytes, 34)[0]
    data_offset = 12
    # Skip non-'data' chunks (e.g. 'fmt ', 'LIST', 'fact').
    while data_offset + 8 <= len(wav_bytes) and wav_bytes[data_offset : data_offset + 4] != b"data":
        chunk_size = struct.unpack_from("<I", wav_bytes, data_offset + 4)[0]
        data_offset += 8 + chunk_size + (chunk_size & 1)
    if wav_bytes[data_offset : data_offset + 4] != b"data":
        raise ValueError("Missing 'data' chunk in WAV")
    data_offset += 8
    samples = []
    for i in range(data_offset, len(wav_bytes) - 1, bits_per_sample // 8 * num_channels):
        val = struct.unpack_from("<h", wav_bytes, i)[0]
        samples.append(val)
    return samples, sample_rate


def analyze_audio(
    samples: list[int],
    sample_rate: int,
    target_freq_hz: float = 1000.0,
    freq_tolerance_hz: float = 50.0,
) -> AudioMetrics:
    """Compute RMS, FFT peak, and in-band SNR for a PCM signal."""
    import math as _math

    n = len(samples)
    if n < 256:
        raise ValueError(f"Need at least 256 samples, got {n}")

    # RMS dBFS (16-bit full scale = 32768).
    sum_sq = sum(s * s for s in samples)
    rms = _math.sqrt(sum_sq / n)
    rms_dbfs = 20.0 * _math.log10(max(rms, 1e-12) / 32768.0)

    # Hann window.
    window = [0.5 * (1.0 - _math.cos(2.0 * _math.pi * i / (n - 1))) for i in range(n)]
    windowed = [samples[i] * window[i] for i in range(n)]

    # Real FFT (power-of-2 zero-padding).
    fft_n = 1
    while fft_n < n:
        fft_n <<= 1
    fft_n = min(fft_n, 16384)

    real = windowed + [0.0] * (fft_n - n)
    imag = [0.0] * fft_n

    # Cooley-Tukey radix-2 FFT.
    bits = fft_n.bit_length() - 1
    rev = [0] * fft_n
    for i in range(fft_n):
        rev[i] = (rev[i >> 1] >> 1) | ((i & 1) << (bits - 1))
    for i in range(fft_n):
        if i < rev[i]:
            real[i], real[rev[i]] = real[rev[i]], real[i]
            imag[i], imag[rev[i]] = imag[rev[i]], imag[i]

    step = 1
    while step < fft_n:
        half = step
        step <<= 1
        angle = -_math.pi / half
        w_real = 1.0
        w_imag = 0.0
        w_delta_real = _math.cos(angle)
        w_delta_imag = _math.sin(angle)
        for j in range(half):
            for i in range(j, fft_n, step):
                k = i + half
                tr = w_real * real[k] - w_imag * imag[k]
                ti = w_real * imag[k] + w_imag * real[k]
                real[k] = real[i] - tr
                imag[k] = imag[i] - ti
                real[i] += tr
                imag[i] += ti
            w_real_new = w_real * w_delta_real - w_imag * w_delta_imag
            w_imag = w_real * w_delta_imag + w_imag * w_delta_real
            w_real = w_real_new

    mag = [_math.sqrt(real[i] ** 2 + imag[i] ** 2) for i in range(fft_n // 2)]

    # Frequency bins.
    bin_hz = sample_rate / fft_n
    peak_idx = max(range(1, len(mag)), key=lambda i: mag[i])
    peak_freq = peak_idx * bin_hz

    # In-band power around target frequency.
    low_bin = max(1, int((target_freq_hz - freq_tolerance_hz) / bin_hz))
    high_bin = min(len(mag) - 1, int((target_freq_hz + freq_tolerance_hz) / bin_hz))
    in_band_power = sum(mag[i] ** 2 for i in range(low_bin, high_bin + 1))
    total_power = sum(m ** 2 for m in mag[1:])
    noise_power = total_power - in_band_power
    snr_db = 10.0 * _math.log10(max(in_band_power, 1e-12) / max(noise_power, 1e-12))
    band_ratio = in_band_power / max(total_power, 1e-12)

    # Zero sample and clip ratios.
    zero_count = sum(1 for s in samples if s == 0)
    clip_count = sum(1 for s in samples if abs(s) >= 32767)

    return AudioMetrics(
        rms_dbfs=rms_dbfs,
        peak_freq_hz=peak_freq,
        peak_magnitude=mag[peak_idx],
        in_band_snr_db=snr_db,
        band_energy_ratio=band_ratio,
        zero_sample_ratio=zero_count / n,
        clip_ratio=clip_count / n,
        duration_s=n / sample_rate,
        sample_rate=sample_rate,
    )
