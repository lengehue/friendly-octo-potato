"""Replaceable audio input adapters.

The directory adapter is immediately usable and is also a stable integration
boundary for a future recorder vendor SDK or protocol gateway.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import time
from typing import Iterable

from app.audio_files import SUPPORTED_AUDIO_SUFFIXES
from app.models import AudioItem


class DirectoryAudioSource:
    """Poll ``inbox/<source-id>/`` so multiple recording sources stay distinct."""

    def __init__(self, inbox: Path, *, min_age_seconds: float = 0.0) -> None:
        if min_age_seconds < 0:
            raise ValueError("min_age_seconds 不能小于 0")
        self.inbox = inbox
        self.min_age_seconds = min_age_seconds

    def poll(self) -> Iterable[AudioItem]:
        if not self.inbox.exists():
            return []
        items: list[AudioItem] = []
        now = time.time()
        for path in sorted(self.inbox.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in SUPPORTED_AUDIO_SUFFIXES:
                continue
            relative = path.relative_to(self.inbox)
            if any(part.startswith(".") for part in relative.parts):
                continue
            try:
                if now - path.stat().st_mtime < self.min_age_seconds:
                    continue
            except FileNotFoundError:
                continue
            source_id = relative.parts[0] if len(relative.parts) > 1 else "default"
            items.append(AudioItem(path=path, source_id=source_id))
        return items


@dataclass(frozen=True)
class DeviceBinding:
    device_id: str
    employee_id: str
    name: str = ""


class RecorderProtocolAdapter:
    """Contract placeholder for the recording device vendor protocol.

    Implement authentication/session handling in ``poll`` and normalize each
    downloaded recording to an ``AudioItem``. No vendor assumptions are made here.
    """

    def __init__(self, binding: DeviceBinding) -> None:
        self.binding = binding

    def audio_item(self, path: Path, **metadata: object) -> AudioItem:
        """Normalize one vendor recording without guessing the actual speaker."""
        return AudioItem(
            path=path,
            source_id=self.binding.device_id,
            metadata={
                "device_id": self.binding.device_id,
                "assigned_employee_id": self.binding.employee_id,
                "attribution_method": "device_assignment",
                **metadata,
            },
        )

    def poll(self) -> Iterable[AudioItem]:
        raise NotImplementedError("录音设备协议尚未配置，请实现厂商协议适配器")


class MultiDeviceAudioSource:
    """Aggregate independent vendor adapters behind one polling interface."""

    def __init__(
        self, adapters: Iterable[RecorderProtocolAdapter], *, max_devices: int = 50,
    ) -> None:
        self.adapters = list(adapters)
        ids = [adapter.binding.device_id for adapter in self.adapters]
        if len(ids) > max_devices:
            raise ValueError(f"录音设备数量超过配置上限 {max_devices}")
        if len(ids) != len(set(ids)):
            raise ValueError("录音设备 ID 不能重复")

    def poll(self) -> Iterable[AudioItem]:
        items: list[AudioItem] = []
        for adapter in self.adapters:
            items.extend(adapter.poll())
        return items
