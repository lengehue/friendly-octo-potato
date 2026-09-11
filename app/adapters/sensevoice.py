"""Local FunASR SenseVoice model integration."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import threading
from typing import Any


DEFAULT_MODEL_PATH = Path("/Users/admin/funasr-project/models/SenseVoiceSmall")
_REQUIRED_MODEL_FILES = ("config.yaml", "model.pt")


class SenseVoiceError(RuntimeError):
    """Raised when the model cannot be loaded or transcription fails."""


@dataclass(frozen=True)
class TranscriptionResult:
    text: str
    raw_text: str
    metadata: dict[str, Any]


class SenseVoiceASR:
    """Transcribe files or 16 kHz numpy waveforms with SenseVoiceSmall."""

    SUPPORTED_LANGUAGES = {"auto", "zh", "en", "yue", "ja", "ko", "nospeech"}

    def __init__(
        self,
        model_name: str | Path = DEFAULT_MODEL_PATH,
        *,
        device: str = "cpu",
        language: str = "auto",
        use_itn: bool = True,
        use_vad: bool = False,
    ) -> None:
        if language not in self.SUPPORTED_LANGUAGES:
            choices = ", ".join(sorted(self.SUPPORTED_LANGUAGES))
            raise ValueError(f"不支持的语言 {language!r}，可选值: {choices}")
        self.model_path = Path(model_name).expanduser()
        self.device = device
        self.language = language
        self.use_itn = use_itn
        self.use_vad = use_vad
        self._model: Any | None = None
        self._postprocess: Any | None = None
        self._load_lock = threading.Lock()

    def load(self) -> None:
        """Load the local model directory once without updating its files."""
        if self._model is not None:
            return
        with self._load_lock:
            if self._model is not None:
                return
            if not self.model_path.is_dir():
                raise SenseVoiceError(f"找不到本地 SenseVoice 模型目录: {self.model_path}")
            missing = [
                name for name in _REQUIRED_MODEL_FILES
                if not (self.model_path / name).is_file()
            ]
            if missing:
                raise SenseVoiceError(
                    f"本地 SenseVoice 模型不完整，缺少: {', '.join(missing)}"
                )
            try:
                from funasr import AutoModel
                from funasr.utils.postprocess_utils import rich_transcription_postprocess
            except ImportError as exc:
                raise SenseVoiceError(
                    "缺少识别依赖，请在项目目录执行: uv sync"
                ) from exc

            kwargs: dict[str, Any] = {
                "model": str(self.model_path.resolve()),
                "device": self.device,
                "disable_update": True,
            }
            if self.use_vad:
                kwargs.update(
                    vad_model="fsmn-vad",
                    vad_kwargs={"max_single_segment_time": 30_000},
                )
            try:
                self._model = AutoModel(**kwargs)
                self._postprocess = rich_transcription_postprocess
            except Exception as exc:
                raise SenseVoiceError(f"SenseVoice 模型加载失败: {exc}") from exc

    def transcribe(self, audio: str | Path | Any) -> TranscriptionResult:
        """Transcribe an audio path or a mono numpy waveform."""
        if isinstance(audio, (str, Path)):
            source = Path(audio).expanduser()
            if not source.is_file():
                raise FileNotFoundError(f"找不到音频文件: {source}")
            model_input: Any = str(source)
        else:
            model_input = audio

        self.load()
        try:
            response = self._model.generate(
                input=model_input,
                cache={},
                language=self.language,
                use_itn=self.use_itn,
                batch_size_s=60,
                merge_vad=self.use_vad,
                merge_length_s=15,
            )
        except Exception as exc:
            raise SenseVoiceError(f"语音识别失败: {exc}") from exc

        item = self._first_result(response)
        raw_text = str(item.get("text", "")).strip()
        text = self._clean_text(raw_text)
        metadata = {key: value for key, value in item.items() if key != "text"}
        return TranscriptionResult(text=text, raw_text=raw_text, metadata=metadata)

    @staticmethod
    def _first_result(response: Any) -> dict[str, Any]:
        if isinstance(response, dict):
            return response
        if isinstance(response, (list, tuple)) and response:
            first = response[0]
            if isinstance(first, dict):
                return first
            return {"text": str(first)}
        return {"text": ""}

    def _clean_text(self, text: str) -> str:
        if self._postprocess is not None:
            try:
                return str(self._postprocess(text)).strip()
            except Exception:
                pass
        # Fallback for output such as <|zh|><|NEUTRAL|><|Speech|>你好。
        return re.sub(r"<\|[^|]+\|>", "", text).strip()


class FunASRTranscriber:
    """Expose SenseVoice through the text-only pipeline interface."""

    def __init__(self, model_path: Path, *, device: str = "cpu") -> None:
        self._asr = SenseVoiceASR(model_path, device=device)

    def transcribe(self, audio: str | Path | Any) -> str:
        return self._asr.transcribe(audio).text
