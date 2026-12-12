-- 默认表前缀：astrbot_fapi
-- 插件启动时会自动执行等价的 CREATE TABLE IF NOT EXISTS。

CREATE TABLE IF NOT EXISTS `astrbot_fapi_users` (
    `openid` VARCHAR(64) NOT NULL,
    `fapi_user_id` BIGINT NULL,
    `username` VARCHAR(255) NULL,
    `status` VARCHAR(32) NULL,
    `balance` DECIMAL(20, 8) NULL,
    `bound_at` VARCHAR(64) NULL,
    `last_group_id` VARCHAR(191) NULL,
    `last_seen_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    `updated_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (`openid`),
    KEY `idx_fapi_user_id` (`fapi_user_id`),
    KEY `idx_last_seen_at` (`last_seen_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `astrbot_fapi_preferences` (
    `openid` VARCHAR(64) NOT NULL,
    `group_id` VARCHAR(191) NOT NULL,
    `balance_mode` VARCHAR(16) NOT NULL DEFAULT 'exact',
    `low_balance_threshold` DECIMAL(20, 8) NOT NULL DEFAULT 3,
    `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    `updated_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (`openid`, `group_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `astrbot_fapi_pending_actions` (
    `action` VARCHAR(32) NOT NULL,
    `openid` VARCHAR(64) NOT NULL,
    `group_id` VARCHAR(191) NOT NULL,
    `nonce` VARCHAR(64) NOT NULL,
    `expires_at` DATETIME(6) NOT NULL,
    `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (`action`, `openid`, `group_id`),
    KEY `idx_expires_at` (`expires_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `astrbot_fapi_action_logs` (
    `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    `openid` VARCHAR(64) NOT NULL,
    `group_id` VARCHAR(191) NOT NULL,
    `action` VARCHAR(64) NOT NULL,
    `success` TINYINT(1) NOT NULL,
    `reason` VARCHAR(128) NULL,
    `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (`id`),
    KEY `idx_openid_created_at` (`openid`, `created_at`),
    KEY `idx_action_created_at` (`action`, `created_at`),
    KEY `idx_created_at` (`created_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `astrbot_fapi_group_push_targets` (
    `group_id` VARCHAR(191) NOT NULL,
    `unified_msg_origin` VARCHAR(1024) NOT NULL,
    `availability_enabled` TINYINT(1) NOT NULL DEFAULT 1,
    `announcement_enabled` TINYINT(1) NOT NULL DEFAULT 1,
    `last_announcement_key` VARCHAR(255) NULL,
    `last_availability_push_at` DATETIME(6) NULL,
    `last_announcement_push_at` DATETIME(6) NULL,
    `last_push_error` VARCHAR(500) NULL,
    `last_seen_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    `updated_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (`group_id`),
    KEY `idx_last_seen_at` (`last_seen_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

