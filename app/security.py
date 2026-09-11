"""Application users, password verification, RBAC and security auditing."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Mapping
from uuid import uuid4

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb


DEFAULT_ROLE_PERMISSIONS = {
    "admin": {"*"},
    "operator": {"jobs.read", "jobs.process", "knowledge.read", "devices.manage"},
    "analyst": {"jobs.read", "knowledge.read", "analysis.run"},
    "auditor": {"jobs.read", "audit.read"},
    "viewer": {"jobs.read"},
}


class SecurityManager:
    def __init__(
        self, database_url: str, *, min_password_length: int = 8,
        role_permissions: Mapping[str, set[str]] | None = None,
    ) -> None:
        self.database_url = database_url
        self.min_password_length = min_password_length
        self.role_permissions = dict(role_permissions or DEFAULT_ROLE_PERMISSIONS)
        self.hasher = PasswordHasher()

    def _connect(self):
        return psycopg.connect(self.database_url, row_factory=dict_row)

    def create_user(
        self, username: str, password: str, roles: list[str],
        actor_user_id: str | None = None,
    ) -> dict[str, object]:
        normalized = username.strip().lower()
        if len(normalized) < 3:
            raise ValueError("用户名至少需要 3 个字符")
        if len(password) < self.min_password_length:
            raise ValueError(f"密码至少需要 {self.min_password_length} 个字符")
        unknown = set(roles) - self.role_permissions.keys()
        if unknown or not roles:
            raise ValueError(f"角色无效: {', '.join(sorted(unknown)) or '不能为空'}")
        user_id = uuid4().hex
        now = datetime.now(timezone.utc)
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO app_users (id, username, password_hash, created_at, updated_at) "
                "VALUES (%s, %s, %s, %s, %s)",
                (user_id, normalized, self.hasher.hash(password), now, now),
            )
            with connection.cursor() as cursor:
                cursor.executemany(
                    "INSERT INTO user_roles (user_id, role) VALUES (%s, %s)",
                    [(user_id, role) for role in sorted(set(roles))],
                )
        self.audit(
            actor_user_id or user_id, "user.create", "user", user_id, True,
            {"roles": roles},
        )
        return {"id": user_id, "username": normalized, "roles": sorted(set(roles))}

    def authenticate(self, username: str, password: str) -> dict[str, object] | None:
        normalized = username.strip().lower()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT id, username, password_hash, is_active FROM app_users "
                "WHERE username = %s", (normalized,),
            ).fetchone()
            if not row or not row["is_active"]:
                self.audit(None, "auth.login", "user", normalized, False)
                return None
            try:
                self.hasher.verify(row["password_hash"], password)
            except (VerifyMismatchError, InvalidHashError):
                self.audit(row["id"], "auth.login", "user", row["id"], False)
                return None
            roles = [item["role"] for item in connection.execute(
                "SELECT role FROM user_roles WHERE user_id = %s ORDER BY role", (row["id"],)
            ).fetchall()]
        self.audit(row["id"], "auth.login", "user", row["id"], True)
        return {"id": row["id"], "username": row["username"], "roles": roles}

    def is_allowed(self, user: dict[str, object], permission: str) -> bool:
        return any(
            "*" in self.role_permissions.get(role, set())
            or permission in self.role_permissions.get(role, set())
            for role in user.get("roles", [])
        )

    def list_users(self) -> list[dict[str, object]]:
        with self._connect() as connection:
            return list(connection.execute("""
                SELECT u.id, u.username, u.is_active,
                       COALESCE(array_agg(r.role ORDER BY r.role)
                       FILTER (WHERE r.role IS NOT NULL), '{}') AS roles,
                       u.created_at, u.updated_at
                FROM app_users u LEFT JOIN user_roles r ON r.user_id = u.id
                GROUP BY u.id ORDER BY u.username
            """).fetchall())

    def count_users(self) -> int:
        with self._connect() as connection:
            row = connection.execute("SELECT COUNT(*) AS count FROM app_users").fetchone()
        return int(row["count"])

    def set_active(self, username: str, active: bool, actor_user_id: str) -> None:
        with self._connect() as connection:
            row = connection.execute(
                "UPDATE app_users SET is_active = %s, updated_at = %s "
                "WHERE username = %s RETURNING id",
                (active, datetime.now(timezone.utc), username.strip().lower()),
            ).fetchone()
        if not row:
            raise ValueError("找不到用户")
        self.audit(
            actor_user_id, "user.enable" if active else "user.disable",
            "user", row["id"], True,
        )

    def audit(
        self, actor_user_id: str | None, action: str, resource_type: str,
        resource_id: str | None, success: bool, details: dict[str, object] | None = None,
    ) -> None:
        with self._connect() as connection:
            connection.execute("""
                INSERT INTO audit_logs (
                    id, actor_user_id, action, resource_type, resource_id,
                    success, details, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """, (
                uuid4().hex, actor_user_id, action, resource_type, resource_id,
                success, Jsonb(details or {}), datetime.now(timezone.utc),
            ))
