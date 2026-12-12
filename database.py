from __future__ import annotations

import re
import secrets
import ssl
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

import aiomysql


class DatabaseError(Exception):
    pass


def validate_table_prefix(value: str) -> str:
    prefix = (value or "astrbot_fapi").strip()
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,31}", prefix):
        raise DatabaseError("MySQL 表前缀只能包含字母、数字和下划线，并且必须以字母开头")
    return prefix


def _decimal(value: Any) -> Decimal:
    try:
        return Decimal(str(value or 0))
    except (InvalidOperation, ValueError):
        return Decimal("0")


@dataclass(slots=True)
class UserPreferences:
    balance_mode: str
    low_balance_threshold: float

    @property
    def show_exact_balance(self) -> bool:
        return self.balance_mode == "exact"


class MySQLStorage:
    """插件侧远程 MySQL 持久化。F-API 仍是账号数据的主数据源。"""

    def __init__(self, config: Any) -> None:
        self.host = str(config.get("mysql_host", "127.0.0.1")).strip()
        self.port = int(config.get("mysql_port", 3306))
        self.user = str(config.get("mysql_user", "astrbot")).strip()
        self.password = str(config.get("mysql_password", ""))
        self.database = str(config.get("mysql_database", "astrbot")).strip()
        self.charset = str(config.get("mysql_charset", "utf8mb4")).strip() or "utf8mb4"
        if not re.fullmatch(r"[A-Za-z0-9_]{1,32}", self.charset):
            raise DatabaseError("MySQL 字符集名称格式不正确")
        self.minsize = max(1, min(int(config.get("mysql_pool_min", 1)), 10))
        self.maxsize = max(self.minsize, min(int(config.get("mysql_pool_max", 5)), 30))
        self.connect_timeout = max(3, min(int(config.get("mysql_connect_timeout", 10)), 60))
        self.use_ssl = bool(config.get("mysql_ssl", False))
        self.table_prefix = validate_table_prefix(str(config.get("mysql_table_prefix", "astrbot_fapi")))
        self.log_retention_days = max(1, min(int(config.get("mysql_log_retention_days", 30)), 3650))
        self.pool: aiomysql.Pool | None = None
        self.last_error = ""

    @property
    def ready(self) -> bool:
        return self.pool is not None and not self.pool.closed

    def table(self, suffix: str) -> str:
        return f"`{self.table_prefix}_{suffix}`"

    async def initialize(self) -> None:
        if not self.host or not self.user or not self.database:
            raise DatabaseError("MySQL 主机、用户名和数据库名必须填写")
        ssl_context = ssl.create_default_context() if self.use_ssl else None
        try:
            self.pool = await aiomysql.create_pool(
                host=self.host,
                port=self.port,
                user=self.user,
                password=self.password,
                db=self.database,
                charset=self.charset,
                autocommit=True,
                minsize=self.minsize,
                maxsize=self.maxsize,
                connect_timeout=self.connect_timeout,
                ssl=ssl_context,
            )
            await self._create_tables()
            await self.cleanup()
            self.last_error = ""
        except Exception as exc:
            await self.close()
            self.last_error = str(exc)
            raise DatabaseError(f"MySQL 初始化失败：{exc}") from exc

    async def close(self) -> None:
        if self.pool is not None:
            self.pool.close()
            await self.pool.wait_closed()
        self.pool = None

    def ensure_ready(self) -> None:
        if not self.ready:
            detail = f"：{self.last_error}" if self.last_error else ""
            raise DatabaseError(f"远程 MySQL 尚未连接{detail}")

    async def _execute(self, sql: str, args: tuple[Any, ...] = ()) -> int:
        self.ensure_ready()
        assert self.pool is not None
        try:
            async with self.pool.acquire() as connection:
                async with connection.cursor() as cursor:
                    await cursor.execute(sql, args)
                    return cursor.rowcount
        except Exception as exc:
            self.last_error = str(exc)
            raise DatabaseError(f"MySQL 执行失败：{exc}") from exc

    async def _fetchone(self, sql: str, args: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        self.ensure_ready()
        assert self.pool is not None
        try:
            async with self.pool.acquire() as connection:
                async with connection.cursor(aiomysql.DictCursor) as cursor:
                    await cursor.execute(sql, args)
                    row = await cursor.fetchone()
                    return dict(row) if row else None
        except Exception as exc:
            self.last_error = str(exc)
            raise DatabaseError(f"MySQL 查询失败：{exc}") from exc

    async def _fetchall(self, sql: str, args: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        self.ensure_ready()
        assert self.pool is not None
        try:
            async with self.pool.acquire() as connection:
                async with connection.cursor(aiomysql.DictCursor) as cursor:
                    await cursor.execute(sql, args)
                    rows = await cursor.fetchall()
                    return [dict(row) for row in rows]
        except Exception as exc:
            self.last_error = str(exc)
            raise DatabaseError(f"MySQL 查询失败：{exc}") from exc

    async def _create_tables(self) -> None:
        users = self.table("users")
        preferences = self.table("preferences")
        actions = self.table("pending_actions")
        logs = self.table("action_logs")
        push_targets = self.table("group_push_targets")
        statements = [
            f"""
            CREATE TABLE IF NOT EXISTS {users} (
                openid VARCHAR(64) NOT NULL,
                fapi_user_id BIGINT NULL,
                username VARCHAR(255) NULL,
                status VARCHAR(32) NULL,
                balance DECIMAL(20, 8) NULL,
                bound_at VARCHAR(64) NULL,
                last_group_id VARCHAR(191) NULL,
                last_seen_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
                PRIMARY KEY (openid),
                KEY idx_fapi_user_id (fapi_user_id),
                KEY idx_last_seen_at (last_seen_at)
            ) ENGINE=InnoDB DEFAULT CHARSET={self.charset}
            """,
            f"""
            CREATE TABLE IF NOT EXISTS {preferences} (
                openid VARCHAR(64) NOT NULL,
                group_id VARCHAR(191) NOT NULL,
                balance_mode VARCHAR(16) NOT NULL DEFAULT 'exact',
                low_balance_threshold DECIMAL(20, 8) NOT NULL DEFAULT 3,
                created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
                PRIMARY KEY (openid, group_id)
            ) ENGINE=InnoDB DEFAULT CHARSET={self.charset}
            """,
            f"""
            CREATE TABLE IF NOT EXISTS {actions} (
                action VARCHAR(32) NOT NULL,
                openid VARCHAR(64) NOT NULL,
                group_id VARCHAR(191) NOT NULL,
                nonce VARCHAR(64) NOT NULL,
                expires_at DATETIME(6) NOT NULL,
                created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                PRIMARY KEY (action, openid, group_id),
                KEY idx_expires_at (expires_at)
            ) ENGINE=InnoDB DEFAULT CHARSET={self.charset}
            """,
            f"""
            CREATE TABLE IF NOT EXISTS {logs} (
                id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
                openid VARCHAR(64) NOT NULL,
                group_id VARCHAR(191) NOT NULL,
                action VARCHAR(64) NOT NULL,
                success TINYINT(1) NOT NULL,
                reason VARCHAR(128) NULL,
                created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                PRIMARY KEY (id),
                KEY idx_openid_created_at (openid, created_at),
                KEY idx_action_created_at (action, created_at),
                KEY idx_created_at (created_at)
            ) ENGINE=InnoDB DEFAULT CHARSET={self.charset}
            """,
            f"""
            CREATE TABLE IF NOT EXISTS {push_targets} (
                group_id VARCHAR(191) NOT NULL,
                unified_msg_origin VARCHAR(1024) NOT NULL,
                availability_enabled TINYINT(1) NOT NULL DEFAULT 1,
                announcement_enabled TINYINT(1) NOT NULL DEFAULT 1,
                last_announcement_key VARCHAR(255) NULL,
                last_availability_push_at DATETIME(6) NULL,
                last_announcement_push_at DATETIME(6) NULL,
                last_push_error VARCHAR(500) NULL,
                last_seen_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
                PRIMARY KEY (group_id),
                KEY idx_last_seen_at (last_seen_at)
            ) ENGINE=InnoDB DEFAULT CHARSET={self.charset}
            """,
        ]
        for statement in statements:
            await self._execute(statement)
        await self._migrate_group_push_targets()

    async def _migrate_group_push_targets(self) -> None:
        table_name = f"{self.table_prefix}_group_push_targets"
        columns = {
            "availability_enabled": "TINYINT(1) NOT NULL DEFAULT 1",
            "announcement_enabled": "TINYINT(1) NOT NULL DEFAULT 1",
            "last_availability_push_at": "DATETIME(6) NULL",
            "last_announcement_push_at": "DATETIME(6) NULL",
            "last_push_error": "VARCHAR(500) NULL",
        }
        for column, definition in columns.items():
            row = await self._fetchone(
                """
                SELECT 1 AS found
                FROM information_schema.COLUMNS
                WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s AND COLUMN_NAME = %s
                LIMIT 1
                """,
                (self.database, table_name, column),
            )
            if row is None:
                await self._execute(
                    f"ALTER TABLE {self.table('group_push_targets')} ADD COLUMN `{column}` {definition}"
                )

    async def health_check(self) -> bool:
        row = await self._fetchone("SELECT 1 AS ok")
        return bool(row and row.get("ok") == 1)

    async def cleanup(self) -> None:
        await self._execute(
            f"DELETE FROM {self.table('pending_actions')} WHERE expires_at <= UTC_TIMESTAMP(6)"
        )
        await self._execute(
            f"DELETE FROM {self.table('action_logs')} WHERE created_at < DATE_SUB(UTC_TIMESTAMP(6), INTERVAL %s DAY)",
            (self.log_retention_days,),
        )

    async def upsert_user(self, openid: str, group_id: str, data: dict[str, Any]) -> None:
        await self._execute(
            f"""
            INSERT INTO {self.table('users')}
                (openid, fapi_user_id, username, status, balance, bound_at, last_group_id, last_seen_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, UTC_TIMESTAMP(6))
            ON DUPLICATE KEY UPDATE
                fapi_user_id = VALUES(fapi_user_id),
                username = VALUES(username),
                status = VALUES(status),
                balance = VALUES(balance),
                bound_at = VALUES(bound_at),
                last_group_id = VALUES(last_group_id),
                last_seen_at = UTC_TIMESTAMP(6)
            """,
            (
                openid,
                data.get("user_id"),
                data.get("username") or data.get("email"),
                data.get("status"),
                _decimal(data.get("balance")),
                data.get("bound_at"),
                group_id,
            ),
        )

    async def delete_user(self, openid: str) -> None:
        await self._execute(f"DELETE FROM {self.table('users')} WHERE openid = %s", (openid,))

    async def get_preferences(
        self,
        openid: str,
        group_id: str,
        *,
        default_exact: bool,
        default_threshold: float,
    ) -> UserPreferences:
        row = await self._fetchone(
            f"SELECT balance_mode, low_balance_threshold FROM {self.table('preferences')} WHERE openid = %s AND group_id = %s",
            (openid, group_id),
        )
        if row is None:
            mode = "exact" if default_exact else "status"
            await self._execute(
                f"""
                INSERT INTO {self.table('preferences')}
                    (openid, group_id, balance_mode, low_balance_threshold)
                VALUES (%s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE openid = VALUES(openid)
                """,
                (openid, group_id, mode, _decimal(default_threshold)),
            )
            return UserPreferences(mode, float(default_threshold))
        return UserPreferences(
            str(row.get("balance_mode") or "exact"),
            float(row.get("low_balance_threshold") or default_threshold),
        )

    async def set_balance_mode(self, openid: str, group_id: str, mode: str, threshold: float) -> None:
        if mode not in {"exact", "status"}:
            raise DatabaseError("余额模式必须是 exact 或 status")
        await self._execute(
            f"""
            INSERT INTO {self.table('preferences')}
                (openid, group_id, balance_mode, low_balance_threshold)
            VALUES (%s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE balance_mode = VALUES(balance_mode)
            """,
            (openid, group_id, mode, _decimal(threshold)),
        )

    async def set_balance_threshold(self, openid: str, group_id: str, threshold: float, exact: bool) -> None:
        await self._execute(
            f"""
            INSERT INTO {self.table('preferences')}
                (openid, group_id, balance_mode, low_balance_threshold)
            VALUES (%s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE low_balance_threshold = VALUES(low_balance_threshold)
            """,
            (openid, group_id, "exact" if exact else "status", _decimal(threshold)),
        )

    async def create_pending_action(self, action: str, openid: str, group_id: str, ttl: int) -> str:
        nonce = secrets.token_urlsafe(16)
        await self._execute(
            f"""
            INSERT INTO {self.table('pending_actions')}
                (action, openid, group_id, nonce, expires_at)
            VALUES (%s, %s, %s, %s, DATE_ADD(UTC_TIMESTAMP(6), INTERVAL %s SECOND))
            ON DUPLICATE KEY UPDATE
                nonce = VALUES(nonce),
                expires_at = VALUES(expires_at),
                created_at = UTC_TIMESTAMP(6)
            """,
            (action, openid, group_id, nonce, max(10, min(int(ttl), 300))),
        )
        return nonce

    async def consume_pending_action(self, action: str, openid: str, group_id: str) -> bool:
        self.ensure_ready()
        assert self.pool is not None
        try:
            async with self.pool.acquire() as connection:
                await connection.begin()
                try:
                    async with connection.cursor(aiomysql.DictCursor) as cursor:
                        await cursor.execute(
                            f"""
                            SELECT nonce FROM {self.table('pending_actions')}
                            WHERE action = %s AND openid = %s AND group_id = %s
                              AND expires_at > UTC_TIMESTAMP(6)
                            FOR UPDATE
                            """,
                            (action, openid, group_id),
                        )
                        row = await cursor.fetchone()
                        if row:
                            await cursor.execute(
                                f"DELETE FROM {self.table('pending_actions')} WHERE action = %s AND openid = %s AND group_id = %s",
                                (action, openid, group_id),
                            )
                    await connection.commit()
                    return bool(row)
                except Exception:
                    await connection.rollback()
                    raise
        except Exception as exc:
            self.last_error = str(exc)
            raise DatabaseError(f"MySQL 会话处理失败：{exc}") from exc

    async def cancel_pending_action(self, action: str, openid: str, group_id: str) -> bool:
        affected = await self._execute(
            f"DELETE FROM {self.table('pending_actions')} WHERE action = %s AND openid = %s AND group_id = %s",
            (action, openid, group_id),
        )
        return affected > 0

    async def log_action(
        self,
        openid: str,
        group_id: str,
        action: str,
        success: bool,
        reason: str = "",
    ) -> None:
        await self._execute(
            f"""
            INSERT INTO {self.table('action_logs')}
                (openid, group_id, action, success, reason)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (openid, group_id, action[:64], 1 if success else 0, reason[:128] or None),
        )

    async def remember_group(self, group_id: str, unified_msg_origin: str) -> None:
        group_id = str(group_id or "").strip()
        unified_msg_origin = str(unified_msg_origin or "").strip()
        if not group_id or not unified_msg_origin:
            return
        await self._execute(
            f"""
            INSERT INTO {self.table('group_push_targets')}
                (group_id, unified_msg_origin, last_seen_at)
            VALUES (%s, %s, UTC_TIMESTAMP(6))
            ON DUPLICATE KEY UPDATE
                unified_msg_origin = VALUES(unified_msg_origin),
                last_seen_at = UTC_TIMESTAMP(6)
            """,
            (group_id[:191], unified_msg_origin[:1024]),
        )

    async def list_push_targets(self, push_type: str = "") -> list[dict[str, Any]]:
        where = "WHERE unified_msg_origin <> ''"
        if push_type == "availability":
            where += " AND availability_enabled = 1"
        elif push_type == "announcement":
            where += " AND announcement_enabled = 1"
        return await self._fetchall(
            f"""
            SELECT group_id, unified_msg_origin,
                   availability_enabled, announcement_enabled,
                   last_announcement_key,
                   last_availability_push_at, last_announcement_push_at,
                   last_push_error, last_seen_at, created_at
            FROM {self.table('group_push_targets')}
            {where}
            ORDER BY created_at ASC
            """
        )

    async def set_announcement_cursor(self, group_id: str, announcement_key: str) -> None:
        await self._execute(
            f"""
            UPDATE {self.table('group_push_targets')}
            SET last_announcement_key = %s
            WHERE group_id = %s
            """,
            (str(announcement_key or "")[:255] or None, str(group_id or "")[:191]),
        )

    async def set_group_push_enabled(
        self,
        group_id: str,
        *,
        availability_enabled: bool,
        announcement_enabled: bool,
    ) -> bool:
        affected = await self._execute(
            f"""
            UPDATE {self.table('group_push_targets')}
            SET availability_enabled = %s, announcement_enabled = %s
            WHERE group_id = %s
            """,
            (
                1 if availability_enabled else 0,
                1 if announcement_enabled else 0,
                str(group_id or "")[:191],
            ),
        )
        return affected > 0

    async def mark_group_push_result(
        self,
        group_id: str,
        push_type: str,
        *,
        error: str = "",
    ) -> None:
        timestamp_column = (
            "last_announcement_push_at"
            if push_type == "announcement"
            else "last_availability_push_at"
        )
        await self._execute(
            f"""
            UPDATE {self.table('group_push_targets')}
            SET `{timestamp_column}` = UTC_TIMESTAMP(6), last_push_error = %s
            WHERE group_id = %s
            """,
            (str(error or "")[:500] or None, str(group_id or "")[:191]),
        )

    async def get_dashboard_stats(self, days: int = 7) -> dict[str, Any]:
        days = max(1, min(int(days), 365))
        row = await self._fetchone(
            f"""
            SELECT COUNT(*) AS action_count,
                   COALESCE(SUM(success), 0) AS success_count,
                   COUNT(DISTINCT openid) AS user_count,
                   COUNT(DISTINCT group_id) AS active_group_count
            FROM {self.table('action_logs')}
            WHERE created_at >= DATE_SUB(UTC_TIMESTAMP(6), INTERVAL %s DAY)
            """,
            (days,),
        )
        return row or {
            "action_count": 0,
            "success_count": 0,
            "user_count": 0,
            "active_group_count": 0,
        }

    async def list_recent_logs(self, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 200))
        return await self._fetchall(
            f"""
            SELECT id, openid, group_id, action, success, reason, created_at
            FROM {self.table('action_logs')}
            ORDER BY id DESC
            LIMIT {limit}
            """
        )

