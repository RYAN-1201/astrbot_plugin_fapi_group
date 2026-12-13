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
    `announcement_seen` LONGTEXT NULL,
    `last_availability_push_at` DATETIME(6) NULL,
    `last_announcement_push_at` DATETIME(6) NULL,
    `last_push_error` VARCHAR(500) NULL,
    `last_seen_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    `updated_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (`group_id`),
    KEY `idx_last_seen_at` (`last_seen_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `astrbot_fapi_points_accounts` (
    `openid` VARCHAR(64) NOT NULL,
    `points` BIGINT NOT NULL DEFAULT 0,
    `total_earned` BIGINT NOT NULL DEFAULT 0,
    `total_spent` BIGINT NOT NULL DEFAULT 0,
    `checkin_count` INT UNSIGNED NOT NULL DEFAULT 0,
    `current_streak` INT UNSIGNED NOT NULL DEFAULT 0,
    `best_streak` INT UNSIGNED NOT NULL DEFAULT 0,
    `last_checkin_date` DATE NULL,
    `last_group_id` VARCHAR(191) NULL,
    `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    `updated_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (`openid`),
    KEY `idx_points` (`points`),
    KEY `idx_last_checkin_date` (`last_checkin_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `astrbot_fapi_point_transactions` (
    `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    `openid` VARCHAR(64) NOT NULL,
    `group_id` VARCHAR(191) NOT NULL,
    `amount` BIGINT NOT NULL,
    `balance_after` BIGINT NOT NULL,
    `action` VARCHAR(32) NOT NULL,
    `detail` VARCHAR(255) NULL,
    `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (`id`),
    KEY `idx_openid_created_at` (`openid`, `created_at`),
    KEY `idx_action_created_at` (`action`, `created_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `astrbot_fapi_lottery_prizes` (
    `id` INT UNSIGNED NOT NULL AUTO_INCREMENT,
    `name` VARCHAR(100) NOT NULL,
    `prize_type` VARCHAR(16) NOT NULL DEFAULT 'points',
    `points_amount` INT UNSIGNED NOT NULL DEFAULT 0,
    `balance_amount` DECIMAL(20, 8) NOT NULL DEFAULT 0,
    `description` VARCHAR(255) NULL,
    `weight` INT UNSIGNED NOT NULL DEFAULT 1,
    `stock` INT NULL,
    `enabled` TINYINT(1) NOT NULL DEFAULT 1,
    `sort_order` INT NOT NULL DEFAULT 0,
    `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    `updated_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (`id`),
    KEY `idx_enabled_sort` (`enabled`, `sort_order`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `astrbot_fapi_lottery_records` (
    `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    `openid` VARCHAR(64) NOT NULL,
    `group_id` VARCHAR(191) NOT NULL,
    `draw_date` DATE NOT NULL,
    `prize_id` INT UNSIGNED NULL,
    `prize_name` VARCHAR(100) NOT NULL,
    `prize_type` VARCHAR(16) NOT NULL,
    `prize_value` DECIMAL(20, 8) NOT NULL DEFAULT 0,
    `fapi_user_id` BIGINT NULL,
    `cost_points` INT UNSIGNED NOT NULL DEFAULT 0,
    `balance_after` BIGINT NOT NULL,
    `status` VARCHAR(16) NOT NULL DEFAULT 'completed',
    `delivery_error` VARCHAR(500) NULL,
    `delivery_started_at` DATETIME(6) NULL,
    `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    `delivered_at` DATETIME(6) NULL,
    PRIMARY KEY (`id`),
    KEY `idx_openid_draw_date` (`openid`, `draw_date`),
    KEY `idx_draw_date` (`draw_date`),
    KEY `idx_status_created_at` (`status`, `created_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

