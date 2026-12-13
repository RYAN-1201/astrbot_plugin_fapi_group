# F-API 群用户助手

面向 QQ 官方机器人群聊的 AstrBot 插件。用户可以在群内绑定 F-API 网站账号，并查询自己的余额、用量和订阅。

## 功能

- QQ 与网站账号绑定、查询和解绑
- 群内余额查询，可选择精确余额或余额状态
- 当前绑定用户的月度用量查询
- 当前绑定用户的订阅查询
- 当前用户分组倍率、平台公告和模型广场逐分组探测可用率
- 分组可用性定时推送，默认每 60 分钟一次
- 新公告自动检查，只有出现新公告时才推送，默认每 5 分钟检查一次
- AstrBot 独立插件控制台，支持概览、分组状态、推送群、公告、日志和配置
- 每日签到积分、连续签到加成、积分抽奖、奖池权重与库存管理
- 抽奖支持站内余额奖项，中奖后通过 F-API 管理接口自动加到绑定账号，失败记录可在控制台幂等重试
- 每日群发言排行榜：按群统计当天 00:00 至发布时间的消息数，默认 23:00 发布前 10 名，并向前三名绑定账号发放 $1、$0.5、$0.2 余额
- 群用户防刷屏：文字指令和菜单按钮共用频率限制，默认 10 秒 5 次，触发后封锁 60 秒
- QQ Markdown 菜单和交互按钮
- 群菜单按钮可由群内成员共享点击，查询结果按实际点击者返回
- 远程 MySQL 连接池和自动建表
- 用户绑定镜像、群级偏好和查询日志持久化
- 解绑操作按群和用户隔离，并在 MySQL 中保存 60 秒确认会话
- 群聊中账号名称自动脱敏，网站用户 ID 完整显示

## 安装

将整个目录复制到：

```text
AstrBot/data/plugins/astrbot_plugin_fapi_group/
```

在 AstrBot WebUI 插件页面重载插件。

AstrBot 4.30.4 及以上版本会在左侧扩展功能区显示“F-API 群助手控制台”。控制台支持立即推送、公告检查、按群开关和定时任务热更新。

## 配置

必须配置：

- `api_base_url`：例如 `https://www.f-api.site`
- `website_url`：网站首页或充值页
- `qq_bot_token`：后台 QQ 机器人设置中生成的 `qqb_` 令牌
- `mysql_host`：远程 MySQL 地址
- `mysql_port`：默认 `3306`
- `mysql_user`：MySQL 用户名
- `mysql_password`：MySQL 密码
- `mysql_database`：插件使用的数据库
- `mysql_ssl`：云数据库要求 TLS 时开启

启用用量、订阅、分组倍率、公告和站内余额奖项时，填写：

- `admin_api_key`：F-API 管理员 API Key

管理员 Key 仅保存在插件服务端。除查询接口外，插件只在用户抽中站内余额奖项时调用余额增加接口，不提供群内手动改余额命令。

插件账号需要对目标数据库拥有 `CREATE`、`ALTER`、`SELECT`、`INSERT`、`UPDATE`、`DELETE` 权限。启动时自动创建：

```text
astrbot_fapi_users
astrbot_fapi_preferences
astrbot_fapi_pending_actions
astrbot_fapi_action_logs
astrbot_fapi_group_push_targets
astrbot_fapi_points_accounts
astrbot_fapi_point_transactions
astrbot_fapi_lottery_prizes
astrbot_fapi_lottery_records
```

也可以提前执行 `schema.sql`。修改 `mysql_table_prefix` 时，插件会使用新的表名前缀自动建表。

远程 MySQL 初始化示例：

```sql
CREATE DATABASE astrbot
    CHARACTER SET utf8mb4
    COLLATE utf8mb4_unicode_ci;

CREATE USER 'astrbot'@'%' IDENTIFIED BY '替换为强密码';

GRANT CREATE, ALTER, SELECT, INSERT, UPDATE, DELETE
    ON astrbot.* TO 'astrbot'@'%';

FLUSH PRIVILEGES;
```

AstrBot 配置示例：

```text
mysql_host = mysql.example.com
mysql_port = 3306
mysql_user = astrbot
mysql_password = [数据库密码]
mysql_database = astrbot
mysql_table_prefix = astrbot_fapi
mysql_ssl = true
enable_availability_auto_push = true
availability_push_interval_minutes = 60
enable_announcement_auto_push = true
announcement_check_interval_minutes = 5
enable_anti_spam = true
spam_window_seconds = 10
spam_max_actions = 5
spam_block_seconds = 60
spam_notice_cooldown_seconds = 15
```

自动推送目标群会在机器人收到群消息或按钮事件时登记。新群首次检查只记录当前公开公告，即使列表为空也会建立基线。升级时沿用旧游标。之后每个群只推送新生效的公开公告，过滤草稿、归档、未到发布时间、已过期与指定受众的公告。一次新增超过 5 条时分批发送，逐批保存进度。定时和控制台检查在同一个插件实例内串行执行。群里发送 `/公告` 或点击「平台公告」仅显示最新一条，控制台保留最近 5 条管理列表。

从 v0.6.2 起，群内查询、自动推送和控制台均展示完整公告正文，保留段落和换行。升级不会重新推送已处理的公告，可在群内发送 `/公告` 查看最新一条全文。

### v0.6.1 升级与发奖核对

重载后自动增加 `announcement_seen` 和 `delivery_started_at` 两列，MySQL 账号需要 `ALTER` 权限。历史未完成的余额奖转入「待核对」。

- 奖池只统计当前用户有资格且有库存的奖项。余额奖要求实时绑定；查询异常时暂停抽奖，不扣积分。发放前再次核对网站用户 ID。
- 发放中断超过 10 分钟、接口超时或到账响应异常时，在「积分抽奖」按抽奖编号和网站 ID 核对网站余额流水。已入账选择「已到账」；确认未入账选择「未到账」，再次点击确认后才能手动重试。核对本身不加款。
- 控制台显示跨天待处理总数，未完成记录优先展示。请避免多个 AstrBot 实例同时运行同一组定时推送任务。

## 群指令

```text
/菜单
/绑定 K7M2QX9P
/账号
/余额
/用量
/订阅
/价格
/公告
/状态
/签到
/积分
/抽奖
/奖池
/余额模式 精确
/余额模式 状态
/余额阈值 3
/解绑
/帮助
```

如果 QQ 交互按钮不可用，解绑可以使用：

```text
/解绑
/确认解绑
```

## 接口

绑定功能调用：

```text
POST   /api/v1/qq-bot/bind
GET    /api/v1/qq-bot/users/{openid}
DELETE /api/v1/qq-bot/users/{openid}
```

扩展只读查询调用：

```text
GET /api/v1/admin/users/{user_id}/usage
GET /api/v1/admin/users/{user_id}/subscriptions
GET /api/v1/admin/groups/all
GET /api/v1/admin/groups/{group_id}/rate-multipliers
GET /api/v1/admin/announcements
GET /api/v1/marketplace/models?include_capacity=false
```

站内余额奖项自动发放调用：

```text
POST /api/v1/admin/users/{user_id}/balance
operation = add
Idempotency-Key = astrbot-fapi-lottery-{抽奖记录ID}
```

## MySQL 数据职责

- `users`：保存 F-API 绑定结果的本地镜像和最后访问群。
- `preferences`：按 `openid + group_id` 保存余额显示模式和低余额阈值。
- `pending_actions`：保存解绑确认会话，AstrBot 重载后仍然有效，过期自动清理。
- `action_logs`：保存用户查询动作、成功状态和错误原因，默认保留 30 天。
- `group_push_targets`：保存群会话地址、公告游标及各群已处理的公告 ID，用于定时主动推送和公告去重。
- `lottery_prizes`：保存积分、站内余额、实物和未中奖奖项；站内余额金额使用美元计价。
- `lottery_records`：保存中奖、F-API 用户 ID、自动发放状态和失败原因；重试使用固定幂等键防止重复到账。

F-API 仍然是绑定关系、余额、用量和订阅的主数据源。MySQL 镜像不会覆盖 F-API 数据。

