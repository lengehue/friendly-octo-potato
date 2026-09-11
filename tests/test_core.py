from __future__ import annotations

import contextlib
from dataclasses import replace
import io
from pathlib import Path
import tempfile
import hashlib
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from main import build_parser, main
from app.adapters.recorder import RecorderConfig
from app.adapters.sensevoice import DEFAULT_MODEL_PATH, SenseVoiceASR, SenseVoiceError
from app.config import Settings
from app.security import SecurityManager
from app.device_security import DeviceAuthenticationError, DeviceSecurityManager
from app.api import _safe_filename, create_app


class SenseVoiceTests(unittest.TestCase):
    def test_uses_required_local_model_by_default(self) -> None:
        self.assertEqual(SenseVoiceASR().model_path, DEFAULT_MODEL_PATH)

    def test_missing_local_model_fails_before_importing_funasr(self) -> None:
        asr = SenseVoiceASR("/definitely/missing/model")
        with self.assertRaisesRegex(SenseVoiceError, "找不到本地"):
            asr.load()

    def test_rejects_unknown_language(self) -> None:
        with self.assertRaises(ValueError):
            SenseVoiceASR(language="xx")

    def test_transcribe_normalizes_response(self) -> None:
        asr = SenseVoiceASR(use_vad=False)
        asr._model = Mock()
        asr._model.generate.return_value = [
            {"text": "<|zh|><|NEUTRAL|>你好", "key": "sample"}
        ]
        asr._postprocess = None

        with tempfile.NamedTemporaryFile(suffix=".wav") as source:
            result = asr.transcribe(source.name)

        self.assertEqual(result.text, "你好")
        self.assertEqual(result.metadata, {"key": "sample"})
        self.assertFalse(asr._model.generate.call_args.kwargs["merge_vad"])


class RecorderConfigTests(unittest.TestCase):
    def test_invalid_threshold_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            RecorderConfig(silence_threshold=0)


class SettingsTests(unittest.TestCase):
    def test_invalid_rag_limits_are_rejected_early(self) -> None:
        with self.assertRaisesRegex(ValueError, "RAG_TOP_K"):
            replace(Settings.from_env(), rag_top_k=0)

    def test_invalid_rag_score_threshold_is_rejected_early(self) -> None:
        with self.assertRaisesRegex(ValueError, "RAG_MIN_SCORE"):
            replace(Settings.from_env(), rag_min_score=2.0)

    def test_invalid_audio_retention_is_rejected_early(self) -> None:
        with self.assertRaisesRegex(ValueError, "AUDIO_RETENTION_DAYS"):
            replace(Settings.from_env(), audio_retention_days=0)

    def test_invalid_device_capacity_is_rejected_early(self) -> None:
        with self.assertRaisesRegex(ValueError, "MAX_RECORDING_DEVICES"):
            replace(Settings.from_env(), max_recording_devices=0)


class SecurityTests(unittest.TestCase):
    def test_role_permissions_follow_least_privilege(self) -> None:
        manager = SecurityManager("postgresql://unused")
        self.assertTrue(manager.is_allowed({"roles": ["admin"]}, "users.manage"))
        self.assertTrue(manager.is_allowed({"roles": ["analyst"]}, "analysis.run"))
        self.assertFalse(manager.is_allowed({"roles": ["viewer"]}, "analysis.run"))

    def test_passwords_use_argon2_hashes(self) -> None:
        manager = SecurityManager("postgresql://unused")
        encoded = manager.hasher.hash("a-secure-password-value")
        self.assertNotIn("a-secure-password-value", encoded)
        self.assertTrue(manager.hasher.verify(encoded, "a-secure-password-value"))


class FakeDeviceSecurityRepository:
    def __init__(self) -> None:
        self.device = {
            "id": "recorder-01", "enabled": True, "credential_hash": None,
            "credential_version": 0, "signing_public_key": None,
        }
        self.nonces: set[str] = set()
        self.events = []

    def get_device(self, device_id):
        return self.device if device_id == self.device["id"] else None

    def rotate_device_credential(self, device_id, credential_hash, signing_public_key):
        if device_id != self.device["id"]:
            return None
        self.device["credential_hash"] = credential_hash
        self.device["signing_public_key"] = signing_public_key
        self.device["credential_version"] += 1
        return self.device

    def consume_device_nonce(self, device_id, nonce, ttl_seconds):
        del device_id, ttl_seconds
        if nonce in self.nonces:
            return False
        self.nonces.add(nonce)
        return True

    def record_device_event(self, *args):
        self.events.append(args)


class DeviceSecurityTests(unittest.TestCase):
    def test_required_mode_authenticates_token_and_rejects_replay(self) -> None:
        import time

        repository = FakeDeviceSecurityRepository()
        settings = replace(Settings.from_env(), device_security_mode="required")
        manager = DeviceSecurityManager(settings, repository)
        issued = manager.rotate_credential("recorder-01")
        timestamp = str(int(time.time()))
        nonce = "abcdefghijklmnop"
        digest = hashlib.sha256(b"").hexdigest()
        signature = manager.sign_request(
            issued["token"], "POST", "/heartbeat", timestamp, nonce, digest
        )
        result = manager.authenticate(
            "recorder-01", authorization=f"Bearer {issued['token']}",
            timestamp=timestamp, nonce=nonce, method="POST", path="/heartbeat",
            content_sha256=digest, signature=signature,
        )
        self.assertTrue(result.authenticated)
        with self.assertRaisesRegex(DeviceAuthenticationError, "签名"):
            manager.authenticate(
                "recorder-01", authorization=f"Bearer {issued['token']}",
                timestamp=timestamp, nonce="differentnonce1234", method="POST",
                path="/tampered", content_sha256=digest, signature=signature,
            )
        with self.assertRaisesRegex(DeviceAuthenticationError, "重复"):
            manager.authenticate(
                "recorder-01", authorization=f"Bearer {issued['token']}",
                timestamp=timestamp, nonce=nonce, method="POST", path="/heartbeat",
                content_sha256=digest, signature=signature,
            )

    def test_optional_mode_allows_unsigned_development_request(self) -> None:
        repository = FakeDeviceSecurityRepository()
        settings = replace(Settings.from_env(), device_security_mode="optional")
        result = DeviceSecurityManager(settings, repository).authenticate(
            "recorder-01", authorization=None, timestamp=None, nonce=None,
        )
        self.assertFalse(result.authenticated)
        self.assertIsNotNone(result.warning)


class CliTests(unittest.TestCase):
    def test_cli_uses_local_model_and_disables_extra_vad_by_default(self) -> None:
        args = build_parser().parse_args(["listen"])
        self.assertFalse(args.vad)

    def test_management_service_defaults_are_loopback_only(self) -> None:
        api_args = build_parser().parse_args(["api"])
        ui_args = build_parser().parse_args(["ui"])
        self.assertEqual((api_args.host, api_args.port), ("127.0.0.1", 8000))
        self.assertEqual((ui_args.host, ui_args.port), ("127.0.0.1", 8501))

    @patch("main.build_pipeline")
    def test_missing_file_returns_error(self, build_pipeline: Mock) -> None:
        build_pipeline.return_value.process.side_effect = FileNotFoundError("找不到音频文件")
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = main(["process", "/definitely/missing.wav"])
        self.assertEqual(code, 1)
        self.assertIn("找不到音频文件", stderr.getvalue())

    @patch("main.AudioRecorder.list_devices", return_value="device-list")
    def test_list_devices(self, _: Mock) -> None:
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = main(["devices"])
        self.assertEqual(code, 0)
        self.assertEqual(stdout.getvalue().strip(), "device-list")


class ApiTests(unittest.TestCase):
    def test_upload_names_cannot_escape_managed_directories(self) -> None:
        self.assertEqual(_safe_filename("..", "management-ui"), "management-ui")
        self.assertEqual(_safe_filename("../../meeting.wav", "upload.bin"), "meeting.wav")

    def test_health_does_not_require_database_or_models(self) -> None:
        client = TestClient(create_app(Settings.from_env()))
        response = client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["service"], "listening-agent-api")

    def test_openapi_exposes_shift_and_retention_operations(self) -> None:
        paths = TestClient(create_app(Settings.from_env())).get("/openapi.json").json()["paths"]
        self.assertIn("/api/sessions", paths)
        self.assertIn("/api/retention/preview", paths)
        self.assertIn("/api/retention/cleanup", paths)
        self.assertIn("/api/sessions/{session_id}/audio", paths)
        self.assertIn("/api/reviews", paths)
        self.assertIn("/api/reviews/{review_id}/decision", paths)
        self.assertIn("/api/devices", paths)
        self.assertIn("/api/devices/{device_id}/heartbeat", paths)
        self.assertIn("/api/devices/{device_id}/recordings", paths)
        self.assertIn("/api/ask", paths)
        self.assertIn("/api/devices/{device_id}/credentials/rotate", paths)
        self.assertIn("/api/devices/{device_id}/uploads", paths)
        self.assertIn("/api/devices/{device_id}/uploads/{upload_id}", paths)
        self.assertIn("/api/devices/{device_id}/uploads/{upload_id}/complete", paths)
        self.assertIn("delete", paths["/api/devices/{device_id}"])

    def test_system_endpoint_never_exposes_database_password(self) -> None:
        settings = replace(
            Settings.from_env(),
            database_url="postgresql://app:top-secret@127.0.0.1:5432/mydb",
        )
        response = TestClient(create_app(settings)).get("/api/system")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("top-secret", response.text)
        self.assertEqual(response.json()["database_address"], "127.0.0.1:5432/mydb")

    @patch("app.api.build_repository")
    def test_unused_device_can_be_deleted_from_local_management(self, build_repository: Mock) -> None:
        repository = build_repository.return_value
        repository.delete_device_if_unused.return_value = {
            "id": "test-device", "deleted": True, "credential_hash": "hidden"
        }
        response = TestClient(create_app(Settings.from_env())).delete(
            "/api/devices/test-device"
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["deleted"])
        self.assertNotIn("credential_hash", response.json())

    @patch("app.api.build_repository")
    def test_device_with_history_cannot_be_deleted(self, build_repository: Mock) -> None:
        build_repository.return_value.delete_device_if_unused.side_effect = ValueError(
            "设备已有业务历史，不能删除；请改为停用"
        )
        response = TestClient(create_app(Settings.from_env())).delete(
            "/api/devices/used-device"
        )
        self.assertEqual(response.status_code, 409)
        self.assertIn("停用", response.json()["detail"])


if __name__ == "__main__":
    unittest.main()
