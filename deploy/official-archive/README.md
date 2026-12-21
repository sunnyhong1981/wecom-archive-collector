# 企业微信官方会话存档采集器

适用于已开通官方会话存档、需要采集大量群消息的部署。采集器运行在 Linux x86_64 服务器，
不依赖企业微信桌面窗口。默认只采集入库，不会创建 AI 回复或向群发送消息。

## 数据流

官方 GetChatData → 按公钥版本 RSA 解密随机密钥 → 官方 DecryptData → Chatwoot API → PostgreSQL。

PostgreSQL 中 `rpa_archive_streams` 保存企业、员工过滤列表、已提交 seq 和心跳；
`rpa_archive_events` 保存官方 msgid、seq、群 roomid、发送者 ID、原始解密 JSON、处理状态和关联消息。
不在采集服务器另建 SQLite。消息与游标同一事务提交；断电或 HTTP 响应丢失后重新读取服务端游标。
消息 ID 和 seq 都有唯一索引。密钥缺失、SDK 错误、解密错误不会跳过消息或推进游标。

## 准备文件

在本目录按 `.env.example` 准备 `.env`，并建立以下目录。真实凭证、私钥和 SDK 都已排除 Git：

```text
deploy/official-archive/
  .env
  sdk/
    libWeWorkFinanceSdk_C.so
    ...官方 SDK 配套动态库（如有）
  secrets/
    chatwoot-api-token
    archive-secret
    private-keys.json
    archive-rsa-v1.pem
```

`chatwoot-api-token` 使用有目标账号管理员权限的专用服务账号 Token；不使用个人会话 Cookie。
采集器使用 api-access-token 认证头，Rails 会正常识别；使用连字符可避免部分 Nginx 配置丢弃下划线认证头。
`archive-secret` 是企业微信“会话内容存档”的 Secret，不是应用 Secret。
若 gettoken 成功但存档接口返回 48002，可用 agent/list 查询当前凭证对应的应用；
普通自建客服应用的 Secret 不能代替会话内容存档专用 Secret。此时无需更换 RSA 密钥。
`private-keys.json` 参照同目录示例，键是企业微信公钥版本号，值是容器中的对应私钥绝对路径。
只列实际存在的版本；轮换期间保留旧版本，修改映射后重启采集器。

SDK 从企业微信官方后台/官方文档取得，不从第三方仓库复制二进制。
Linux x86_64 官方 SDK v3.0 下载地址（官方文档提供，OpenSSL 3.0 版）：
https://wwcdn.weixin.qq.com/node/wwcomm/sdk_x86_v3_20250205.tgz 。
压缩包中的 C_sdk/libWeWorkFinanceSdk_C.so 放到 sdk/ 根目录。
本实现的 C ABI 对照 `WeWorkFinanceSdk_C.h`：GetChatData 从 seq+1 返回，DecryptData 不传 SDK 句柄。
可参考官方文档 https://developer.work.weixin.qq.com/document/path/91774 。
如 SDK 依赖额外系统库，先在镜像内用 `ldd /opt/wecom-sdk/libWeWorkFinanceSdk_C.so` 检查并按官方要求补齐。
当前 Dockerfile 提供 libcurl4、libssl3、libstdc++6；上述官方 x86 SDK 已在服务器镜像中通过动态依赖检查和 Init 验证。
企业权限、实际拉取和解密仍须使用对应会话存档 Secret、成员范围及私钥验证。

企业微信后台还须配置采集服务器出口 IP 白名单、存档成员范围及所需外部联系人的同意状态。
只有官方实际提供的记录能被采集，不能补回超过官方可拉取期限或未获授权的历史内容。

在 Chatwoot 服务端确认当前企业的存档流，将其数字 ID 填入 `WECOM_ARCHIVE_STREAM_ID`。
首次部署时先使用下方 POST 接口创建存档流。已有部署沿用原流 ID 和服务端游标，删除本地 `WECOM_ARCHIVE_STAFF_IDS`。
员工和 RPA 身份由服务端管理，采集机无需保存员工名单。升级前先用新配置运行 `--status` 核实绑定。

容器以 UID/GID 10001 运行。私钥及 Secret 文件建议 root 属主、GID 10001、权限 0640，
secrets 目录权限 0750，确保容器可读而其他用户不可读；不要使用 0777。

## 部署和观察模式测试

先部署包含存档流接口的 Chatwoot 版本并执行迁移
`20261014130000_create_rpa_archive_streams.rb`，再从本目录运行：

```sh
docker compose build
docker compose run --rm collector --status
docker compose run --rm collector --once
docker compose up -d
docker compose logs --tail 50 -f collector
```

`--status` 不加载本机 SDK，仅通过 GET 校验企业 ID、流 ID 和服务端游标，流不存在或绑定不符时退出。
`--once` 采集一页，默认最多 100 条；常驻服务连续清理积压，追平后每 3 秒拉取。
日志只记录 seq、条数、错误类型，不记录正文、Secret、私钥或 Token。
错误时最多等待 30 秒再试；无自动跳过坏消息或退回读屏的行为。

POST `/api/v1/accounts/{account_id}/rpa_archive_streams`：

```json
{"stream":{"corp_id":"实际企业ID","staff_user_ids":["内部成员userid","RPA发送者userid"]}}
```

GET 同一路径加 `/{stream_id}` 返回 cursor、last_polled_at、caught_up_at、各处理状态计数、
最近 1000 条记录涉及的 roomid 列表（最多 1000 个；不是全部群清单）。
如需更新员工列表，PATCH 同一路径，传 `{"stream":{"staff_user_ids":["完整列表"]}}`。
每轮拉取都从服务端读取游标。员工名单变化不会触发采集器写入配置或停止采集。

## 小范围切换为实时 AI 入站

只有观察模式验证成功、已确认官方 roomid 与实际群对应之后才执行。
不要在尚无凭证的模板阶段执行此步骤。

1. 保持采集器运行，确认 caught_up_at 在最近 1 分钟内，且官方流中已采到该 roomid。
2. 停止该群所有旧读屏实例。保存原 RPA 状态数据库，之后复用它，避免丢失待发队列。
3. 确认现有 Chatwoot 群会话的内部数据库 conversation.id（不是页面 display_id）。
   它必须属于目标收件箱，且 custom_attributes.rpa_group 与该收件箱配置群名一致。
4. POST `/api/v1/accounts/{account_id}/rpa_archive_streams/{stream_id}/activate`：

```json
{"cutover":{"inbox_id":467,"conversation_id":12345,"room_id":"实际官方roomid","screen_reader_stopped":true}}
```

5. 下载新的 RPA 连接配置，确认 collection_mode=official_archive、archive_ready=true。
   在桌面客户端导入配置并用原状态库启动，进入 archive_send_only 模式。
6. 用外部客户在已绑定群发配置的 @AI客服 提问，检查入站、AI 和 RPA 送达日志，再测试 10 分钟内追问。

启用后，旧读屏客户端向该群原公共消息接口上传会被 409 拒绝；官方入口继续使用同一个群会话和待发队列。
只接收切换后、距当前不超过 10 分钟的文本提问；先 @触发，随后同一官方发送者 10 分钟内可免 @追问。
启用统一身份管理后，员工可明确 @AI 发起查询。机器人自身的消息默认不触发 AI，未核实的发信人保留存档待核验。
非文本只保留官方 JSON 元数据，尚未下载图片/语音附件或做 OCR/语音识别。
稳定发送者 ID 随消息传递；未接入官方通讯录昵称解析，不把 ID 冒充已核实的姓名。

如需回滚，先停止该群 RPA；在收件箱设置保存 screen，下载配置后重新导入并启动读屏。
回滚会清除旧激活信息，再切换到存档必须重新显式激活。采集器仍可观察入库。
采集器离线不会自动启用第二个读屏入口，避免重复回复。

## 规模边界

官方拉取覆盖企业存档范围，不必轮流打开 3000 个群，但仍需按群绑定收件箱/工作流。
当前 RPA 发送端仍为单群实例，未提供 3000 群的自动切群、发送任务分片或大规模吞吐保障。
扩大自动回复范围前应完成发送端调度、排队和限流设计。此版本不宣称已支持 3000 群同时自动回复。

## 已验证与待验证

本地测试用 C ABI 测试替身和真实 RSA 密钥验证封装、资源释放、解密失败、游标重载及密钥版本。
Chatwoot 验证脚本 `script/verify_rpa_archive.rb` 在事务回滚中测试 PostgreSQL、权限、去重、切换和消息路由，
不会发送真实群消息。每个企业正式上线前还需用真实 SDK、授权成员和实际群完成验证。

2026-10-14 的真实外部群验证已通过：官方拉取、RSA/SDK 解密、PostgreSQL 入库、按官方 ID 去重、
重复提交拒绝、采集器重启续采，以及切换后的物流 AI 回复和 RPA 送达核验。
首次采集样本从消息时间到入库约 4.78 秒；完整咨询样本入站约 7.50 秒，AI 生成约 13.35 秒，
RPA 发送和送达核验约 11.56 秒。这是两个单次样本，不能视为吞吐或长期延迟指标。
成员范围以 get_permit_user_list 的实际返回为准；此次实际生效 3 人，不代表已验证全部 18 人或 3000 群。

## 原生 systemd 部署的无进展保护

`progress-watchdog.conf` 是原生 Linux systemd 服务的可选 drop-in，安装到
`/etc/systemd/system/qunl-prod1-archive.service.d/progress-watchdog.conf` 后运行
`systemctl daemon-reload` 并重启服务。主服务须配置 `Restart=always` 和 `RestartSec=10`。
Docker Compose 部署不使用此文件。

仅成功完成整批采集和提交后发送 watchdog 心跳；连续300秒没有成功周期时，
systemd 终止旧进程并按主服务策略重启。空批次成功也算正常进展；错误和阻塞不会喂心跳。
禁用 core dump，避免进程内存中的会话内容和凭证进入转储文件。
服务启动时仍校验客服名单；采集端配置须与后台已有名单一致，不能通过重启覆盖后台名单。

官方 `DecryptData` 返回的 JSON 字符串偶尔含未转义 C0 控制字符，采集器仅对这种解析错误
允许原样保留字符，提交时由 JSON 序列化器转义。外层 SDK 响应、其他 JSON 格式错误和
消息身份校验仍严格失败，不跳过消息、不手动推进游标。错误日志仅记录调用位置，不输出会话正文。
