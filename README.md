# 企业微信官方会话存档采集器

本项目在 Linux x86_64 服务器上通过企业微信官方 SDK 拉取会话存档，将消息和游标提交给 Chatwoot。采集器可在没有桌面企微客户端的环境中独立运行。员工身份识别、消息分流和告警由 Chatwoot 负责，桌面发送程序由 [wecom-cs-rpa](https://github.com/sunnyhong1981/wecom-cs-rpa) 维护。

## 启动前检查

1. 在 Chatwoot 确认企业 ID 和存档流 ID。已有部署沿用原流，保留服务端游标及已启用的加密原文存储路径。
2. 参照[部署说明](deploy/official-archive/README.md)准备 SDK、配置和凭据。实际配置、密钥、消息和官方二进制文件均应保留在部署环境。
3. 运行只读检查。成功时输出存档流 ID、游标、最后轮询时间和追平时间。

```sh
cd deploy/official-archive
docker compose build
docker compose run --rm collector --status
```

同一条流只运行一个采集实例。确认旧实例已停止后，再按部署说明启动新实例。只迁移代码仓库时，运行中的服务无需切换或重启。

## 本地测试

在 Linux 或 macOS 上使用 Python 3.12 或 3.13，安装 C 编译器以运行 SDK 测试替身。测试使用模拟服务和临时文件，无需企业凭据。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -m unittest discover -s tests
python -m archive_collector --help
```

## 源码来源

从 [wecom-cs-rpa 的 1bc861b](https://github.com/sunnyhong1981/wecom-cs-rpa/commit/1bc861b44e6c0126e226bfa976259152af14adb4) 拆分，保留采集器、部署模板和独立测试的相关提交历史。与桌面客户端共用的附件测试已按职责拆开。生产使用的加密原文落盘和可选 SDK 代理支持也已纳入本仓库。
