"""Progressively enforceable authentication for recording devices."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import base64
import hashlib
import hmac
import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey, Ed25519PublicKey,
)

from app.adapters.database import PostgresJobRepository
from app.config import Settings


class DeviceAuthenticationError(RuntimeError):
    pass


@dataclass(frozen=True)
class DeviceAuthentication:
    device: dict[str, object]
    authenticated: bool
    warning: str | None = None
    content_sha256: str | None = None


class DeviceSecurityManager:
    def __init__(self, settings: Settings, repository: PostgresJobRepository) -> None:
        self.settings = settings
        self.repository = repository

    def rotate_credential(self, device_id: str) -> dict[str, object]:
        private_key = Ed25519PrivateKey.generate()
        private_bytes = private_key.private_bytes(
            serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        )
        public_bytes = private_key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw,
        )
        token = self._encode(private_bytes)
        device = self.repository.rotate_device_credential(
            device_id, hashlib.sha256(token.encode("utf-8")).hexdigest(),
            self._encode(public_bytes),
        )
        if not device:
            raise DeviceAuthenticationError("录音设备未登记")
        return {
            "device_id": device_id,
            "token": token,
            "signing_algorithm": "Ed25519",
            "credential_version": device["credential_version"],
            "warning": "密钥只显示一次，请立即写入设备安全存储。",
        }

    def authenticate(
        self, device_id: str, *, authorization: str | None,
        timestamp: str | None, nonce: str | None, method: str = "GET",
        path: str = "/", content_sha256: str | None = None,
        signature: str | None = None,
    ) -> DeviceAuthentication:
        device = self.repository.get_device(device_id)
        if not device:
            raise DeviceAuthenticationError("录音设备未登记")
        if not device["enabled"]:
            raise DeviceAuthenticationError("录音设备已停用")
        if self.settings.device_security_mode == "off":
            return DeviceAuthentication(device, False, "设备认证已关闭")

        supplied = any((authorization, timestamp, nonce, content_sha256, signature))
        if not supplied and self.settings.device_security_mode == "optional":
            self.repository.record_device_event(
                device_id, "authentication_skipped", False,
                {"reason": "optional-mode"},
            )
            return DeviceAuthentication(device, False, "开发模式未提供设备认证")
        if not all((authorization, timestamp, nonce)):
            self._reject(device_id, "认证头不完整")
        credential_hash = str(device.get("credential_hash") or "")
        if not credential_hash:
            self._reject(device_id, "设备尚未签发密钥")
        assert authorization is not None and timestamp is not None and nonce is not None
        if not authorization.startswith("Bearer "):
            self._reject(device_id, "Authorization 必须使用 Bearer")
        token = authorization[7:].strip()
        presented_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        if not hmac.compare_digest(credential_hash, presented_hash):
            self._reject(device_id, "设备密钥无效")
        if self.settings.device_security_mode == "required" and not signature:
            self._reject(device_id, "生产模式要求 Ed25519 请求签名")
        if signature:
            if not content_sha256 or not re.fullmatch(r"[0-9a-fA-F]{64}", content_sha256):
                self._reject(device_id, "签名请求缺少有效的内容摘要")
            public_key = str(device.get("signing_public_key") or "")
            if not public_key:
                self._reject(device_id, "设备尚未签发签名密钥")
            canonical = self.canonical_message(
                method, path, timestamp, nonce, content_sha256.lower()
            )
            try:
                Ed25519PublicKey.from_public_bytes(self._decode(public_key)).verify(
                    self._decode(signature), canonical
                )
            except (ValueError, InvalidSignature):
                self._reject(device_id, "设备请求签名无效")
        try:
            request_time = datetime.fromtimestamp(int(timestamp), timezone.utc)
        except (ValueError, OverflowError):
            self._reject(device_id, "设备时间戳无效")
        skew = abs((datetime.now(timezone.utc) - request_time).total_seconds())
        if skew > self.settings.device_timestamp_tolerance_seconds:
            self._reject(device_id, "设备时间戳已过期")
        if not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", nonce):
            self._reject(device_id, "设备 nonce 格式无效")
        if not self.repository.consume_device_nonce(
            device_id, nonce, self.settings.device_timestamp_tolerance_seconds * 2
        ):
            self._reject(device_id, "检测到重复请求")
        self.repository.record_device_event(device_id, "authenticated", True, {})
        return DeviceAuthentication(
            device, True, content_sha256=content_sha256.lower() if content_sha256 else None
        )

    @staticmethod
    def canonical_message(
        method: str, path: str, timestamp: str, nonce: str, content_sha256: str,
    ) -> bytes:
        return f"{method.upper()}\n{path}\n{timestamp}\n{nonce}\n{content_sha256}".encode()

    @classmethod
    def sign_request(
        cls, private_token: str, method: str, path: str,
        timestamp: str, nonce: str, content_sha256: str,
    ) -> str:
        private_key = Ed25519PrivateKey.from_private_bytes(cls._decode(private_token))
        return cls._encode(private_key.sign(cls.canonical_message(
            method, path, timestamp, nonce, content_sha256.lower()
        )))

    @staticmethod
    def _encode(value: bytes) -> str:
        return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")

    @staticmethod
    def _decode(value: str) -> bytes:
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))

    def _reject(self, device_id: str, reason: str) -> None:
        self.repository.record_device_event(
            device_id, "authentication_failed", False, {"reason": reason}
        )
        raise DeviceAuthenticationError(reason)
