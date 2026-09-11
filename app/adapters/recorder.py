"""Microphone recording used by Listening Agent.

The optional third-party dependencies are imported lazily so importing this
module (or showing the CLI help) does not require access to an audio device.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import queue
import time
import wave
from pathlib import Path
from typing import Any


class RecorderError(RuntimeError):
    """Raised when recording cannot be started or completed."""


@dataclass(frozen=True)
class RecorderConfig:
    sample_rate: int = 16_000
    channels: int = 1
    block_duration: float = 0.1
    silence_threshold: float = 0.015
    silence_duration: float = 1.0
    min_speech_duration: float = 0.3
    pre_roll_duration: float = 0.3
    max_duration: float = 30.0

    def __post_init__(self) -> None:
        if self.sample_rate <= 0:
            raise ValueError("sample_rate 必须大于 0")
        if self.channels != 1:
            raise ValueError("SenseVoice 录音目前仅支持单声道")
        for name in (
            "block_duration",
            "silence_threshold",
            "silence_duration",
            "min_speech_duration",
            "max_duration",
        ):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} 必须大于 0")
        if self.pre_roll_duration < 0:
            raise ValueError("pre_roll_duration 不能小于 0")


def _audio_dependencies() -> tuple[Any, Any]:
    try:
        import numpy as np
        import sounddevice as sd
    except ImportError as exc:
        raise RecorderError(
            "缺少录音依赖，请在项目目录执行: uv sync"
        ) from exc
    return np, sd


class AudioRecorder:
    """Record fixed-length audio or one voice-activated utterance."""

    def __init__(self, config: RecorderConfig | None = None, device: Any = None):
        self.config = config or RecorderConfig()
        self.device = device

    @staticmethod
    def list_devices() -> Any:
        """Return the device table supplied by sounddevice."""
        _, sd = _audio_dependencies()
        return sd.query_devices()

    def record(self, duration: float) -> Any:
        """Record *duration* seconds and return a one-dimensional float array."""
        if duration <= 0:
            raise ValueError("录音时长必须大于 0")
        np, sd = _audio_dependencies()
        frames = round(duration * self.config.sample_rate)
        try:
            audio = sd.rec(
                frames,
                samplerate=self.config.sample_rate,
                channels=self.config.channels,
                dtype="float32",
                device=self.device,
            )
            sd.wait()
        except Exception as exc:
            raise RecorderError(f"录音失败: {exc}") from exc
        return np.asarray(audio, dtype=np.float32).reshape(-1)

    def record_utterance(self, wait_timeout: float | None = None) -> Any | None:
        """Wait for speech and stop after trailing silence.

        ``None`` is returned when no speech starts before ``wait_timeout``.
        Once speech starts, recording is limited by ``max_duration``.
        """
        if wait_timeout is not None and wait_timeout <= 0:
            raise ValueError("wait_timeout 必须大于 0 或为 None")

        np, sd = _audio_dependencies()
        cfg = self.config
        block_size = max(1, round(cfg.sample_rate * cfg.block_duration))
        pre_roll_blocks = max(1, round(cfg.pre_roll_duration / cfg.block_duration))
        silence_blocks_needed = max(1, round(cfg.silence_duration / cfg.block_duration))
        min_speech_frames = round(cfg.min_speech_duration * cfg.sample_rate)
        max_frames = round(cfg.max_duration * cfg.sample_rate)
        chunks: queue.Queue[Any] = queue.Queue()

        def callback(indata: Any, frames: int, time_info: Any, status: Any) -> None:
            del frames, time_info
            if status:
                # Callback exceptions are swallowed by PortAudio; queueing the
                # status lets the foreground code report it correctly.
                chunks.put(RecorderError(f"音频设备状态异常: {status}"))
                return
            chunks.put(indata.copy())

        history: deque[Any] = deque(maxlen=pre_roll_blocks)
        captured: list[Any] = []
        speaking = False
        silent_blocks = 0
        captured_frames = 0
        voiced_frames = 0
        started_at = time.monotonic()

        try:
            with sd.InputStream(
                samplerate=cfg.sample_rate,
                channels=cfg.channels,
                dtype="float32",
                blocksize=block_size,
                device=self.device,
                callback=callback,
            ):
                while True:
                    if not speaking and wait_timeout is not None:
                        remaining = wait_timeout - (time.monotonic() - started_at)
                        if remaining <= 0:
                            return None
                        queue_timeout = min(0.5, remaining)
                    else:
                        queue_timeout = 0.5

                    try:
                        chunk = chunks.get(timeout=queue_timeout)
                    except queue.Empty:
                        if not speaking:
                            continue
                        raise RecorderError("录音流意外停止响应")
                    if isinstance(chunk, RecorderError):
                        raise chunk

                    mono = np.asarray(chunk, dtype=np.float32).reshape(-1)
                    rms = float(np.sqrt(np.mean(np.square(mono), dtype=np.float64)))
                    is_voice = rms >= cfg.silence_threshold

                    if not speaking:
                        history.append(mono)
                        if not is_voice:
                            continue
                        speaking = True
                        captured.extend(history)
                        captured_frames = sum(part.size for part in history)
                        voiced_frames += mono.size
                        history.clear()
                    else:
                        captured.append(mono)
                        captured_frames += mono.size
                        if is_voice:
                            voiced_frames += mono.size

                    silent_blocks = 0 if is_voice else silent_blocks + 1
                    if captured_frames >= max_frames:
                        break
                    if silent_blocks >= silence_blocks_needed:
                        break
        except RecorderError:
            raise
        except Exception as exc:
            raise RecorderError(f"无法打开麦克风: {exc}") from exc

        if not captured:
            return None
        audio = np.concatenate(captured)
        if voiced_frames < min_speech_frames:
            return None
        return audio[:max_frames]


def save_wav(path: str | Path, audio: Any, sample_rate: int = 16_000) -> Path:
    """Save normalized floating-point audio as 16-bit mono PCM WAV."""
    if sample_rate <= 0:
        raise ValueError("sample_rate 必须大于 0")
    np, _ = _audio_dependencies()
    output = Path(path).expanduser()
    output.parent.mkdir(parents=True, exist_ok=True)
    samples = np.asarray(audio, dtype=np.float32).reshape(-1)
    pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2")
    with wave.open(str(output), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(pcm.tobytes())
    return output
