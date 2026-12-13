from __future__ import annotations

import json
import re
import secrets
import ssl
from dataclasses import dataclass
from datetime import datetime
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
        points_accounts = self.table("points_accounts")
        point_transactions = self.table("point_transactions")
        lottery_prizes = self.table("lottery_prizes")
        lottery_records = self.table("lottery_records")
        speech_counts = self.table("speech_daily_counts")
        speech_runs = self.table("speech_ranking_runs")
        speech_rewards = self.table("speech_ranking_rewards")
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
                announcement_seen LONGTEXT NULL,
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
            f"""
            CREATE TABLE IF NOT EXISTS {points_accounts} (
                openid VARCHAR(64) NOT NULL,
                points BIGINT NOT NULL DEFAULT 0,
                total_earned BIGINT NOT NULL DEFAULT 0,
                total_spent BIGINT NOT NULL DEFAULT 0,
                checkin_count INT UNSIGNED NOT NULL DEFAULT 0,
                current_streak INT UNSIGNED NOT NULL DEFAULT 0,
                best_streak INT UNSIGNED NOT NULL DEFAULT 0,
                last_checkin_date DATE NULL,
                last_group_id VARCHAR(191) NULL,
                created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
                PRIMARY KEY (openid),
                KEY idx_points (points),
                KEY idx_last_checkin_date (last_checkin_date)
            ) ENGINE=InnoDB DEFAULT CHARSET={self.charset}
            """,
            f"""
            CREATE TABLE IF NOT EXISTS {point_transactions} (
                id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
                openid VARCHAR(64) NOT NULL,
                group_id VARCHAR(191) NOT NULL,
                amount BIGINT NOT NULL,
                balance_after BIGINT NOT NULL,
                action VARCHAR(32) NOT NULL,
                detail VARCHAR(255) NULL,
                created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                PRIMARY KEY (id),
                KEY idx_openid_created_at (openid, created_at),
                KEY idx_action_created_at (action, created_at)
            ) ENGINE=InnoDB DEFAULT CHARSET={self.charset}
            """,
            f"""
            CREATE TABLE IF NOT EXISTS {lottery_prizes} (
                id INT UNSIGNED NOT NULL AUTO_INCREMENT,
                name VARCHAR(100) NOT NULL,
                prize_type VARCHAR(16) NOT NULL DEFAULT 'points',
                points_amount INT UNSIGNED NOT NULL DEFAULT 0,
                balance_amount DECIMAL(20, 8) NOT NULL DEFAULT 0,
                description VARCHAR(255) NULL,
                weight INT UNSIGNED NOT NULL DEFAULT 1,
                stock INT NULL,
                enabled TINYINT(1) NOT NULL DEFAULT 1,
                sort_order INT NOT NULL DEFAULT 0,
                created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
                PRIMARY KEY (id),
                KEY idx_enabled_sort (enabled, sort_order)
            ) ENGINE=InnoDB DEFAULT CHARSET={self.charset}
            """,
            f"""
            CREATE TABLE IF NOT EXISTS {lottery_records} (
                id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
                openid VARCHAR(64) NOT NULL,
                group_id VARCHAR(191) NOT NULL,
                draw_date DATE NOT NULL,
                prize_id INT UNSIGNED NULL,
                prize_name VARCHAR(100) NOT NULL,
                prize_type VARCHAR(16) NOT NULL,
                prize_value DECIMAL(20, 8) NOT NULL DEFAULT 0,
                fapi_user_id BIGINT NULL,
                cost_points INT UNSIGNED NOT NULL DEFAULT 0,
                balance_after BIGINT NOT NULL,
                status VARCHAR(16) NOT NULL DEFAULT 'completed',
                delivery_error VARCHAR(500) NULL,
                delivery_started_at DATETIME(6) NULL,
                created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                delivered_at DATETIME(6) NULL,
                PRIMARY KEY (id),
                KEY idx_openid_draw_date (openid, draw_date),
                KEY idx_draw_date (draw_date),
                KEY idx_status_created_at (status, created_at)
            ) ENGINE=InnoDB DEFAULT CHARSET={self.charset}
            """,
            f"""
            CREATE TABLE IF NOT EXISTS {speech_counts} (
                rank_date DATE NOT NULL,
                group_id VARCHAR(191) NOT NULL,
                openid VARCHAR(64) NOT NULL,
                display_name VARCHAR(255) NOT NULL,
                message_count INT UNSIGNED NOT NULL DEFAULT 0,
                first_message_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                last_message_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                PRIMARY KEY (rank_date, group_id, openid),
                KEY idx_group_date_count (group_id, rank_date, message_count)
            ) ENGINE=InnoDB DEFAULT CHARSET={self.charset}
            """,
            f"""
            CREATE TABLE IF NOT EXISTS {speech_runs} (
                rank_date DATE NOT NULL,
                group_id VARCHAR(191) NOT NULL,
                cutoff_at DATETIME(6) NOT NULL,
                published_at DATETIME(6) NULL,
                last_error VARCHAR(500) NULL,
                created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
                PRIMARY KEY (rank_date, group_id)
            ) ENGINE=InnoDB DEFAULT CHARSET={self.charset}
            """,
            f"""
            CREATE TABLE IF NOT EXISTS {speech_rewards} (
                id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
                rank_date DATE NOT NULL,
                group_id VARCHAR(191) NOT NULL,
                rank_no INT UNSIGNED NOT NULL,
                openid VARCHAR(64) NOT NULL,
                display_name VARCHAR(255) NOT NULL,
                message_count INT UNSIGNED NOT NULL,
                balance_amount DECIMAL(20, 8) NOT NULL DEFAULT 0,
                fapi_user_id BIGINT NULL,
                status VARCHAR(16) NOT NULL DEFAULT 'pending',
                delivery_error VARCHAR(500) NULL,
                delivered_at DATETIME(6) NULL,
                created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
                PRIMARY KEY (id),
                UNIQUE KEY uq_speech_group_date_rank (rank_date, group_id, rank_no),
                KEY idx_speech_reward_status (status, created_at)
            ) ENGINE=InnoDB DEFAULT CHARSET={self.charset}
            """,
        ]
        for statement in statements:
            await self._execute(statement)
        await self._migrate_group_push_targets()
        await self._migrate_lottery_tables()
        await self._seed_lottery_prizes()

    async def _seed_lottery_prizes(self) -> None:
        row = await self._fetchone(
            f"SELECT COUNT(*) AS total FROM {self.table('lottery_prizes')}"
        )
        if row and int(row.get("total") or 0) > 0:
            return
        defaults = [
            ("谢谢参与", "none", 0, Decimal("0"), "本次没有获得额外积分", 45, None, 1, 10),
            ("5 积分", "points", 5, Decimal("0"), "立即增加 5 积分", 30, None, 1, 20),
            ("10 积分", "points", 10, Decimal("0"), "立即增加 10 积分", 18, None, 1, 30),
            ("30 积分", "points", 30, Decimal("0"), "立即增加 30 积分", 6, None, 1, 40),
            ("100 积分", "points", 100, Decimal("0"), "立即增加 100 积分", 1, None, 1, 50),
        ]
        for item in defaults:
            await self._execute(
                f"""
                INSERT INTO {self.table('lottery_prizes')}
                    (name, prize_type, points_amount, balance_amount, description,
                     weight, stock, enabled, sort_order)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                item,
            )

    async def _migrate_group_push_targets(self) -> None:
        table_name = f"{self.table_prefix}_group_push_targets"
        columns = {
            "availability_enabled": "TINYINT(1) NOT NULL DEFAULT 1",
            "announcement_enabled": "TINYINT(1) NOT NULL DEFAULT 1",
            "announcement_seen": "LONGTEXT NULL",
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

    async def _migrate_lottery_tables(self) -> None:
        table_columns = {
            "lottery_prizes": {
                "balance_amount": "DECIMAL(20, 8) NOT NULL DEFAULT 0 AFTER `points_amount`",
            },
            "lottery_records": {
                "fapi_user_id": "BIGINT NULL AFTER `prize_value`",
                "delivery_error": "VARCHAR(500) NULL AFTER `status`",
                "delivery_started_at": "DATETIME(6) NULL",
            },
        }
        for suffix, columns in table_columns.items():
            table_name = f"{self.table_prefix}_{suffix}"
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
                        f"ALTER TABLE {self.table(suffix)} ADD COLUMN `{column}` {definition}"
                    )
                    if column == "delivery_started_at":
                        await self._execute(
                            f"""UPDATE {self.table('lottery_records')}
                                SET status = 'review'
                                WHERE prize_type = 'balance' AND status IN ('pending', 'failed')"""
                        )
        prize_value_column = await self._fetchone(
            """
            SELECT DATA_TYPE, NUMERIC_PRECISION, NUMERIC_SCALE
            FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s AND COLUMN_NAME = 'prize_value'
            LIMIT 1
            """,
            (self.database, f"{self.table_prefix}_lottery_records"),
        )
        if (
            not prize_value_column
            or str(prize_value_column.get("DATA_TYPE") or "").lower() != "decimal"
            or int(prize_value_column.get("NUMERIC_PRECISION") or 0) != 20
            or int(prize_value_column.get("NUMERIC_SCALE") or 0) != 8
        ):
            await self._execute(
                f"ALTER TABLE {self.table('lottery_records')} MODIFY COLUMN `prize_value` DECIMAL(20, 8) NOT NULL DEFAULT 0"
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

    async def get_user(self, openid: str) -> dict[str, Any] | None:
        return await self._fetchone(
            f"""
            SELECT openid, fapi_user_id, username, status, balance, bound_at,
                   last_group_id, last_seen_at, created_at, updated_at
            FROM {self.table('users')}
            WHERE openid = %s
            LIMIT 1
            """,
            (str(openid or "")[:64],),
        )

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

    async def record_group_message(
        self, rank_date: str, group_id: str, openid: str, display_name: str
    ) -> None:
        await self._execute(
            f"""
            INSERT INTO {self.table('speech_daily_counts')}
                (rank_date, group_id, openid, display_name, message_count)
            VALUES (%s, %s, %s, %s, 1)
            ON DUPLICATE KEY UPDATE
                display_name = VALUES(display_name),
                message_count = message_count + 1,
                last_message_at = UTC_TIMESTAMP(6)
            """,
            (
                str(rank_date)[:10],
                str(group_id or "")[:191],
                str(openid or "")[:64],
                str(display_name or openid or "用户")[:255],
            ),
        )

    async def get_speech_ranking(
        self, rank_date: str, group_id: str, limit: int = 10
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 100))
        return await self._fetchall(
            f"""
            SELECT openid, display_name, message_count
            FROM {self.table('speech_daily_counts')}
            WHERE rank_date = %s AND group_id = %s
            ORDER BY message_count DESC, first_message_at ASC, openid ASC
            LIMIT {limit}
            """,
            (str(rank_date)[:10], str(group_id or "")[:191]),
        )

    async def create_speech_ranking_run(
        self, rank_date: str, group_id: str, cutoff_at: datetime
    ) -> dict[str, Any]:
        await self._execute(
            f"""
            INSERT IGNORE INTO {self.table('speech_ranking_runs')}
                (rank_date, group_id, cutoff_at)
            VALUES (%s, %s, %s)
            """,
            (str(rank_date)[:10], str(group_id or "")[:191], cutoff_at),
        )
        return await self._fetchone(
            f"""
            SELECT rank_date, group_id, cutoff_at, published_at, last_error
            FROM {self.table('speech_ranking_runs')}
            WHERE rank_date = %s AND group_id = %s
            """,
            (str(rank_date)[:10], str(group_id or "")[:191]),
        ) or {}

    async def create_speech_reward(
        self,
        rank_date: str,
        group_id: str,
        rank_no: int,
        openid: str,
        display_name: str,
        message_count: int,
        balance_amount: float,
    ) -> dict[str, Any]:
        await self._execute(
            f"""
            INSERT IGNORE INTO {self.table('speech_ranking_rewards')}
                (rank_date, group_id, rank_no, openid, display_name, message_count, balance_amount)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (
                str(rank_date)[:10], str(group_id or "")[:191], max(1, int(rank_no)),
                str(openid or "")[:64], str(display_name or openid or "用户")[:255],
                max(0, int(message_count)), max(0.0, float(balance_amount)),
            ),
        )
        return await self._fetchone(
            f"""
            SELECT id, rank_date, group_id, rank_no, openid, display_name,
                   message_count, balance_amount, fapi_user_id, status, delivery_error
            FROM {self.table('speech_ranking_rewards')}
            WHERE rank_date = %s AND group_id = %s AND rank_no = %s
            """,
            (str(rank_date)[:10], str(group_id or "")[:191], max(1, int(rank_no))),
        ) or {}

    async def mark_speech_reward(
        self,
        record_id: int,
        status: str,
        *,
        fapi_user_id: int = 0,
        error: str = "",
    ) -> None:
        await self._execute(
            f"""
            UPDATE {self.table('speech_ranking_rewards')}
            SET status = %s, fapi_user_id = NULLIF(%s, 0), delivery_error = %s,
                delivered_at = IF(%s = 'delivered', UTC_TIMESTAMP(6), delivered_at)
            WHERE id = %s
            """,
            (status[:16], max(0, int(fapi_user_id)), str(error or "")[:500] or None,
             status[:16], int(record_id)),
        )

    async def mark_speech_ranking_run(
        self, rank_date: str, group_id: str, *, published: bool, error: str = ""
    ) -> None:
        await self._execute(
            f"""
            UPDATE {self.table('speech_ranking_runs')}
            SET published_at = IF(%s = 1, UTC_TIMESTAMP(6), published_at), last_error = %s
            WHERE rank_date = %s AND group_id = %s
            """,
            (1 if published else 0, str(error or "")[:500] or None,
             str(rank_date)[:10], str(group_id or "")[:191]),
        )

    async def list_push_targets(self, push_type: str = "") -> list[dict[str, Any]]:
        where = "WHERE unified_msg_origin <> ''"
        extra = "announcement_seen," if push_type == "announcement" else ""
        if push_type == "availability":
            where += " AND availability_enabled = 1"
        elif push_type == "announcement":
            where += " AND announcement_enabled = 1"
        return await self._fetchall(
            f"""
            SELECT group_id, unified_msg_origin,
                   availability_enabled, announcement_enabled,
                   last_announcement_key, {extra}
                   last_availability_push_at, last_announcement_push_at,
                   last_push_error, last_seen_at, created_at
            FROM {self.table('group_push_targets')}
            {where}
            ORDER BY created_at ASC
            """
        )

    async def set_announcement_cursor(self, group_id: str, announcement_key: str, seen: set[int]) -> None:
        await self._execute(
            f"""
            UPDATE {self.table('group_push_targets')}
            SET last_announcement_key = %s, announcement_seen = %s
            WHERE group_id = %s
            """,
            (announcement_key, json.dumps(sorted(seen)), group_id),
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

    async def get_points_account(self, openid: str, group_id: str = "") -> dict[str, Any]:
        openid = str(openid or "")[:64]
        await self._execute(
            f"""
            INSERT INTO {self.table('points_accounts')} (openid, last_group_id)
            VALUES (%s, %s)
            ON DUPLICATE KEY UPDATE
                last_group_id = CASE WHEN VALUES(last_group_id) <> '' THEN VALUES(last_group_id) ELSE last_group_id END
            """,
            (openid, str(group_id or "")[:191]),
        )
        row = await self._fetchone(
            f"""
            SELECT openid, points, total_earned, total_spent, checkin_count,
                   current_streak, best_streak, last_checkin_date, updated_at
            FROM {self.table('points_accounts')}
            WHERE openid = %s
            """,
            (openid,),
        )
        return row or {
            "openid": openid,
            "points": 0,
            "total_earned": 0,
            "total_spent": 0,
            "checkin_count": 0,
            "current_streak": 0,
            "best_streak": 0,
            "last_checkin_date": None,
        }

    async def daily_checkin(
        self,
        openid: str,
        group_id: str,
        day_key: str,
        yesterday_key: str,
        base_reward: int,
        streak_bonus: int,
        streak_bonus_cap: int,
    ) -> dict[str, Any]:
        self.ensure_ready()
        assert self.pool is not None
        openid = str(openid or "")[:64]
        group_id = str(group_id or "")[:191]
        base_reward = max(0, int(base_reward))
        streak_bonus = max(0, int(streak_bonus))
        streak_bonus_cap = max(0, int(streak_bonus_cap))
        try:
            async with self.pool.acquire() as connection:
                await connection.begin()
                try:
                    async with connection.cursor(aiomysql.DictCursor) as cursor:
                        await cursor.execute(
                            f"""
                            INSERT IGNORE INTO {self.table('points_accounts')}
                                (openid, last_group_id)
                            VALUES (%s, %s)
                            """,
                            (openid, group_id),
                        )
                        await cursor.execute(
                            f"""
                            SELECT points, total_earned, checkin_count, current_streak,
                                   best_streak, last_checkin_date
                            FROM {self.table('points_accounts')}
                            WHERE openid = %s
                            FOR UPDATE
                            """,
                            (openid,),
                        )
                        row = dict(await cursor.fetchone() or {})
                        last_date = str(row.get("last_checkin_date") or "")
                        if last_date == day_key:
                            await connection.commit()
                            return {
                                "ok": False,
                                "reason": "already_checked_in",
                                "points": int(row.get("points") or 0),
                                "streak": int(row.get("current_streak") or 0),
                            }
                        streak = int(row.get("current_streak") or 0) + 1 if last_date == yesterday_key else 1
                        bonus = min(max(streak - 1, 0) * streak_bonus, streak_bonus_cap)
                        reward = base_reward + bonus
                        points = int(row.get("points") or 0) + reward
                        best_streak = max(int(row.get("best_streak") or 0), streak)
                        await cursor.execute(
                            f"""
                            UPDATE {self.table('points_accounts')}
                            SET points = %s,
                                total_earned = total_earned + %s,
                                checkin_count = checkin_count + 1,
                                current_streak = %s,
                                best_streak = %s,
                                last_checkin_date = %s,
                                last_group_id = %s
                            WHERE openid = %s
                            """,
                            (points, reward, streak, best_streak, day_key, group_id, openid),
                        )
                        await cursor.execute(
                            f"""
                            INSERT INTO {self.table('point_transactions')}
                                (openid, group_id, amount, balance_after, action, detail)
                            VALUES (%s, %s, %s, %s, 'checkin', %s)
                            """,
                            (openid, group_id, reward, points, f"连续签到 {streak} 天"),
                        )
                    await connection.commit()
                    return {
                        "ok": True,
                        "reward": reward,
                        "base_reward": base_reward,
                        "bonus": bonus,
                        "points": points,
                        "streak": streak,
                        "best_streak": best_streak,
                    }
                except Exception:
                    await connection.rollback()
                    raise
        except DatabaseError:
            raise
        except Exception as exc:
            self.last_error = str(exc)
            raise DatabaseError(f"签到事务失败：{exc}") from exc

    async def list_lottery_prizes(self, *, enabled_only: bool = False) -> list[dict[str, Any]]:
        where = "WHERE enabled = 1 AND weight > 0 AND (stock IS NULL OR stock > 0)" if enabled_only else ""
        return await self._fetchall(
            f"""
            SELECT id, name, prize_type, points_amount, balance_amount, description, weight,
                   stock, enabled, sort_order, created_at, updated_at
            FROM {self.table('lottery_prizes')}
            {where}
            ORDER BY sort_order ASC, id ASC
            """
        )

    async def replace_lottery_prizes(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        normalized: list[tuple[Any, ...]] = []
        for index, item in enumerate(items[:50]):
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()[:100]
            if not name:
                continue
            prize_type = str(item.get("prize_type") or "points").strip().lower()
            if prize_type not in {"points", "balance", "item", "none"}:
                prize_type = "points"
            try:
                points_amount = max(0, min(int(item.get("points_amount") or 0), 1000000))
                balance_amount = max(
                    Decimal("0"),
                    min(_decimal(item.get("balance_amount")), Decimal("100000")),
                ).quantize(Decimal("0.01"))
                weight = max(0, min(int(item.get("weight") or 0), 1000000))
                stock_value = item.get("stock")
                stock_text = "" if stock_value is None else str(stock_value).strip()
                stock = (
                    None
                    if stock_text in {"", "-1"}
                    else max(0, min(int(stock_text), 1000000))
                )
                sort_order = max(
                    -100000,
                    min(int(item.get("sort_order", (index + 1) * 10)), 100000),
                )
            except (InvalidOperation, TypeError, ValueError) as exc:
                raise DatabaseError(f"奖项“{name}”的积分、余额、权重或库存格式错误") from exc
            if prize_type != "points":
                points_amount = 0
            if prize_type != "balance":
                balance_amount = Decimal("0")
            if prize_type == "balance" and balance_amount <= 0:
                raise DatabaseError(f"奖项“{name}”的站内余额必须大于 0")
            enabled = 1 if bool(item.get("enabled", True)) else 0
            description = str(item.get("description") or "").strip()[:255] or None
            normalized.append(
                (
                    name,
                    prize_type,
                    points_amount,
                    balance_amount,
                    description,
                    weight,
                    stock,
                    enabled,
                    sort_order,
                )
            )
        if not normalized or not any(row[7] and row[5] > 0 for row in normalized):
            raise DatabaseError("奖池至少需要一个已启用且权重大于 0 的奖项")
        self.ensure_ready()
        assert self.pool is not None
        try:
            async with self.pool.acquire() as connection:
                await connection.begin()
                try:
                    async with connection.cursor() as cursor:
                        await cursor.execute(f"DELETE FROM {self.table('lottery_prizes')}")
                        await cursor.executemany(
                            f"""
                            INSERT INTO {self.table('lottery_prizes')}
                                (name, prize_type, points_amount, balance_amount, description,
                                 weight, stock, enabled, sort_order)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                            """,
                            normalized,
                        )
                    await connection.commit()
                except Exception:
                    await connection.rollback()
                    raise
        except DatabaseError:
            raise
        except Exception as exc:
            self.last_error = str(exc)
            raise DatabaseError(f"保存奖池失败：{exc}") from exc
        return await self.list_lottery_prizes()

    async def draw_lottery(
        self,
        openid: str,
        group_id: str,
        day_key: str,
        cost_points: int,
        daily_limit: int,
        fapi_user_id: int = 0,
    ) -> dict[str, Any]:
        self.ensure_ready()
        assert self.pool is not None
        openid = str(openid or "")[:64]
        group_id = str(group_id or "")[:191]
        cost_points = max(0, int(cost_points))
        daily_limit = max(1, int(daily_limit))
        fapi_user_id = max(0, int(fapi_user_id or 0))
        try:
            async with self.pool.acquire() as connection:
                await connection.begin()
                try:
                    async with connection.cursor(aiomysql.DictCursor) as cursor:
                        await cursor.execute(
                            f"""
                            INSERT IGNORE INTO {self.table('points_accounts')}
                                (openid, last_group_id)
                            VALUES (%s, %s)
                            """,
                            (openid, group_id),
                        )
                        await cursor.execute(
                            f"""
                            SELECT points
                            FROM {self.table('points_accounts')}
                            WHERE openid = %s
                            FOR UPDATE
                            """,
                            (openid,),
                        )
                        account = dict(await cursor.fetchone() or {})
                        current_points = int(account.get("points") or 0)
                        await cursor.execute(
                            f"""
                            SELECT COUNT(*) AS total
                            FROM {self.table('lottery_records')}
                            WHERE openid = %s AND draw_date = %s
                            """,
                            (openid, day_key),
                        )
                        draw_count = int((await cursor.fetchone() or {}).get("total") or 0)
                        if draw_count >= daily_limit:
                            await connection.commit()
                            return {
                                "ok": False,
                                "reason": "daily_limit",
                                "points": current_points,
                                "draw_count": draw_count,
                                "daily_limit": daily_limit,
                            }
                        if current_points < cost_points:
                            await connection.commit()
                            return {
                                "ok": False,
                                "reason": "insufficient_points",
                                "points": current_points,
                                "cost_points": cost_points,
                            }
                        await cursor.execute(
                            f"""
                            SELECT id, name, prize_type, points_amount, balance_amount,
                                   description, weight, stock
                            FROM {self.table('lottery_prizes')}
                            WHERE enabled = 1 AND weight > 0 AND (stock IS NULL OR stock > 0)
                              AND (prize_type <> 'balance' OR %s > 0)
                            ORDER BY sort_order ASC, id ASC
                            FOR UPDATE
                            """,
                            (fapi_user_id,),
                        )
                        prizes = [dict(row) for row in await cursor.fetchall()]
                        total_weight = sum(int(item.get("weight") or 0) for item in prizes)
                        if total_weight <= 0:
                            if fapi_user_id <= 0:
                                await cursor.execute(
                                    f"""
                                    SELECT COUNT(*) AS total
                                    FROM {self.table('lottery_prizes')}
                                    WHERE enabled = 1 AND weight > 0
                                      AND (stock IS NULL OR stock > 0)
                                      AND prize_type = 'balance'
                                    """
                                )
                                balance_total = int((await cursor.fetchone() or {}).get("total") or 0)
                                if balance_total > 0:
                                    await connection.commit()
                                    return {
                                        "ok": False,
                                        "reason": "binding_required",
                                        "points": current_points,
                                    }
                            await connection.commit()
                            return {"ok": False, "reason": "empty_pool", "points": current_points}
                        roll = secrets.randbelow(total_weight) + 1
                        selected = prizes[-1]
                        cursor_weight = 0
                        for item in prizes:
                            cursor_weight += int(item.get("weight") or 0)
                            if roll <= cursor_weight:
                                selected = item
                                break
                        prize_type = str(selected.get("prize_type") or "none")
                        reward_points = int(selected.get("points_amount") or 0) if prize_type == "points" else 0
                        reward_balance = (
                            _decimal(selected.get("balance_amount"))
                            if prize_type == "balance"
                            else Decimal("0")
                        )
                        balance_after = current_points - cost_points + reward_points
                        await cursor.execute(
                            f"""
                            UPDATE {self.table('points_accounts')}
                            SET points = %s,
                                total_spent = total_spent + %s,
                                total_earned = total_earned + %s,
                                last_group_id = %s
                            WHERE openid = %s
                            """,
                            (balance_after, cost_points, reward_points, group_id, openid),
                        )
                        if selected.get("stock") is not None:
                            await cursor.execute(
                                f"""
                                UPDATE {self.table('lottery_prizes')}
                                SET stock = stock - 1
                                WHERE id = %s AND stock > 0
                                """,
                                (selected["id"],),
                            )
                        status = "pending" if prize_type in {"item", "balance"} else "completed"
                        prize_value = reward_balance if prize_type == "balance" else Decimal(reward_points)
                        await cursor.execute(
                            f"""
                            INSERT INTO {self.table('lottery_records')}
                                (openid, group_id, draw_date, prize_id, prize_name, prize_type,
                                 prize_value, fapi_user_id, cost_points, balance_after, status)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                            """,
                            (
                                openid,
                                group_id,
                                day_key,
                                selected.get("id"),
                                str(selected.get("name") or "奖品")[:100],
                                prize_type,
                                prize_value,
                                fapi_user_id or None,
                                cost_points,
                                balance_after,
                                status,
                            ),
                        )
                        record_id = cursor.lastrowid
                        await cursor.execute(
                            f"""
                            INSERT INTO {self.table('point_transactions')}
                                (openid, group_id, amount, balance_after, action, detail)
                            VALUES (%s, %s, %s, %s, 'lottery', %s)
                            """,
                            (
                                openid,
                                group_id,
                                reward_points - cost_points,
                                balance_after,
                                f"抽中 {str(selected.get('name') or '奖品')[:100]}",
                            ),
                        )
                    await connection.commit()
                    return {
                        "ok": True,
                        "record_id": record_id,
                        "prize": selected,
                        "reward_points": reward_points,
                        "reward_balance": float(reward_balance),
                        "fapi_user_id": fapi_user_id,
                        "cost_points": cost_points,
                        "points": balance_after,
                        "draw_count": draw_count + 1,
                        "daily_limit": daily_limit,
                        "status": status,
                    }
                except Exception:
                    await connection.rollback()
                    raise
        except DatabaseError:
            raise
        except Exception as exc:
            self.last_error = str(exc)
            raise DatabaseError(f"抽奖事务失败：{exc}") from exc

    async def get_reward_stats(self, day_key: str) -> dict[str, Any]:
        account = await self._fetchone(
            f"""
            SELECT COUNT(*) AS user_count,
                   COALESCE(SUM(points), 0) AS points_total,
                   COALESCE(SUM(total_earned), 0) AS earned_total,
                   COALESCE(SUM(total_spent), 0) AS spent_total,
                   COALESCE(SUM(last_checkin_date = %s), 0) AS checkins_today
            FROM {self.table('points_accounts')}
            """,
            (day_key,),
        ) or {}
        draws = await self._fetchone(
            f"""
            SELECT COUNT(*) AS draws_today,
                   (SELECT COUNT(*) FROM {self.table('lottery_records')}
                    WHERE status IN ('pending', 'failed', 'sending', 'review')) AS pending_items
            FROM {self.table('lottery_records')}
            WHERE draw_date = %s
            """,
            (day_key,),
        ) or {}
        return {**account, **draws}

    async def list_lottery_records(self, limit: int = 100) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        return await self._fetchall(
            f"""
            SELECT id, openid, group_id, draw_date, prize_name, prize_type,
                   prize_value, fapi_user_id, cost_points, balance_after, status,
                   delivery_error, created_at, delivered_at,
                   (status = 'sending' AND delivery_started_at < UTC_TIMESTAMP(6) - INTERVAL 10 MINUTE) AS stalled
            FROM {self.table('lottery_records')}
            ORDER BY (status = 'completed') ASC, id DESC
            LIMIT {limit}
            """
        )

    async def get_lottery_record(self, record_id: int) -> dict[str, Any] | None:
        return await self._fetchone(
            f"""
            SELECT id, openid, group_id, draw_date, prize_name, prize_type,
                   prize_value, fapi_user_id, cost_points, balance_after, status,
                   delivery_error, created_at, delivered_at
            FROM {self.table('lottery_records')}
            WHERE id = %s
            LIMIT 1
            """,
            (max(1, int(record_id)),),
        )

    async def claim_balance_delivery(self, record_id: int) -> bool:
        # A previous process may have disappeared after the remote credit. Do not
        # reclaim ambiguous writes automatically: reconcile the ledger first.
        affected = await self._execute(
            f"""
            UPDATE {self.table('lottery_records')}
            SET status = 'sending', delivery_started_at = UTC_TIMESTAMP(6), delivery_error = NULL
            WHERE id = %s AND prize_type = 'balance' AND status IN ('pending', 'failed')
            """,
            (record_id,),
        )
        return affected == 1

    async def mark_lottery_delivered(self, record_id: int) -> bool:
        affected = await self._execute(
            f"""
            UPDATE {self.table('lottery_records')}
            SET status = 'completed', delivery_error = NULL, delivered_at = UTC_TIMESTAMP(6)
            WHERE id = %s AND ((prize_type = 'balance' AND status = 'sending')
                OR (prize_type = 'item' AND status IN ('pending', 'failed')))
            """,
            (max(1, int(record_id)),),
        )
        return affected > 0

    async def mark_lottery_delivery_failed(self, record_id: int, error: str, *, review: bool = False) -> bool:
        affected = await self._execute(
            f"""
            UPDATE {self.table('lottery_records')}
            SET status = %s, delivery_error = %s
            WHERE id = %s AND prize_type = 'balance' AND status = 'sending'
            """,
            ("review" if review else "failed", str(error or "发放失败")[:500], record_id),
        )
        return affected > 0

    async def reconcile_balance_delivery(self, record_id: int, credited: bool) -> bool:
        affected = await self._execute(
            f"""
            UPDATE {self.table('lottery_records')}
            SET status = %s, delivery_error = NULL, delivered_at = IF(%s, UTC_TIMESTAMP(6), NULL)
            WHERE id = %s AND prize_type = 'balance' AND (status = 'review'
                OR (status = 'sending' AND delivery_started_at < UTC_TIMESTAMP(6) - INTERVAL 10 MINUTE))
            """,
            ('completed' if credited else 'failed', int(credited), record_id),
        )
        return affected == 1

