# HomeAPI-CN · 家庭局域网 AI 网关面板

> A self-hosted, LAN-only AI gateway panel for families: one OpenAI-compatible endpoint,
> per-device/per-app API keys, per-person usage attribution, and a Chinese admin panel.
> Pure Python standard library, no third-party dependencies.

把家里的本地大模型变成"家庭 AI 服务"：家人设备在浏览器里自助领取 API 钥匙，
管理员在中文面板上按 **成员 / 设备 / 应用** 查看用量、停用钥匙、设置限额。
只面向家庭局域网，不做公网暴露。

## 架构

```
设备/应用 ──OpenAI 兼容──▶ agentgateway :4000 ──▶ llama-swap :8092 ──▶ 本地模型
                              ▲ 管理 API :15001
浏览器 ──▶ server.py 面板 :8081 ──▶ agw_adapter :4003 ─┘
手机连 WiFi ──▶ 门户 :80（captive portal 弹窗）──▶ /join 自助领钥匙
```

| 组件 | 角色 | 端口 |
| --- | --- | --- |
| [agentgateway](https://agentgateway.dev) v1.6.0 | 推理入口：设备钥匙鉴权、路由、日志 | 4000（推理）/ 15000（管理，映射到宿主 15001） |
| llama-swap | 本地模型进程管理，按需加载/卸载模型 | 8092 |
| `agw_adapter.py` | 管理翻译层：把 agentgateway 管理 API 翻译成面板需要的钥匙/成员/用量接口 | 4003 |
| `server.py` | 中文面板 + `/join` 自助领钥匙 + 80 门户弹窗 | 8081（面板）/ 80（门户） |
| `portal80.py` | 可选：独立 80→8081 TCP 转发器（与内置门户二选一） | 80 |

### 钥匙分组模型

- **应用层（app）**：挂在某个家庭成员名下的应用/智能体钥匙，如"Alice 的笔记助手"。
- **设备层（device）**：不挂成员的设备钥匙，如"Bob 的笔记本"。
- **共用层（shared）**：全家共用设备，如客厅电视。
- 另按 **家庭成员** 维度聚合用量（每人一个归属视图）。

## 快速开始

前置：Docker、Python 3.11+、一个已在 8092 端口提供 OpenAI 兼容接口的 llama-swap
（或任何 OpenAI 兼容后端，改 `examples/agentgateway-config.yaml` 的 `baseUrl` 即可）。

### 1. 启动 agentgateway

```bash
docker volume create agentgateway-data
docker run -d --name agentgateway \
  -p 4000:4000 -p 127.0.0.1:15001:15000 \
  -e LLAMA_SWAP_KEY="你的-llama-swap-key" \
  -v "$(pwd)/examples/agentgateway-config.yaml:/config.yaml:ro" \
  -v agentgateway-data:/data \
  ghcr.io/agentgateway/agentgateway:v1.6.0 -f /config.yaml
```

- 示例配置把 `example-chat` / `example-reasoner` 两个模型转发到
  `host.docker.internal:8092`，按需改名；`LLAMA_SWAP_KEY` 通过环境变量注入，不落盘。
- 镜像默认以非 root 运行；若 SQLite 报 `unable to open database file`，
  先以 `--user 0` 初始化一次数据卷，或调整卷权限。
- Windows PowerShell 下把 `$(pwd)` 换成 `${PWD}`。

### 2. 准备密钥与配置

```bash
mkdir -p ~/.homeapi
python -c "import secrets; print('sk-home-' + secrets.token_hex(24))" > ~/.homeapi/master_key.txt
echo "你的-llama-swap-key" > ~/.homeapi/llama_key.txt
cp .env.example .env
```

编辑 `.env`：把 `HOMEAPI_PUBLIC_URL` / `HOMEAPI_API_BASE` 里的文档示例地址
`192.0.2.10` 换成你的面板主机局域网 IP；模型名与第 1 步保持一致
（`HOMEAPI_MODELS`）。其余默认值开箱即用。

### 3. 启动适配层与面板

```bash
python agw_adapter.py   # 管理翻译层 :4003
python server.py        # 中文面板 :8081 + 门户 :80
```

数据文件（`key_meta.json` / `people.json` / `labels.json` / `issued_keys.json`）
首次启动自动创建，结构示例见 `examples/`。

### 4. 使用

- 管理员：浏览器打开 `http://127.0.0.1:8081`（局域网内用面板主机 IP）。
- 家人设备：浏览器打开 `http://<面板主机IP>:8081/join`，填设备名/成员/应用名，
  点"领取钥匙"，得到 `api_key` 与 `base_url`，任何 OpenAI 兼容客户端即可使用。
- 手机连 WiFi 自动弹窗：`server.py` 内置 80 门户会应答 captive portal 探测并跳转领取页；
  80 端口被占用时可改用 `python portal80.py` 做纯转发，或设 `HOMEAPI_PORTAL_PORT=0` 关闭。

## 配置项（环境变量 / .env）

已设置的环境变量优先于 `.env`；全部未设置时使用下表默认值。

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `HOMEAPI_BIND` | `0.0.0.0` | 面板/门户监听地址 |
| `HOMEAPI_PORT` | `8081` | 面板端口 |
| `HOMEAPI_PORTAL_PORT` | `80` | 门户端口，`0` 关闭内置门户 |
| `HOMEAPI_PUBLIC_URL` | 空 | 门户跳转的面板基址；空则按请求 Host 头动态生成 |
| `HOMEAPI_UPSTREAM` | `http://127.0.0.1:4003` | 面板/领钥匙指向的适配层地址 |
| `HOMEAPI_MASTER_KEY_FILE` | `~/.homeapi/master_key.txt` | 面板↔适配层共享的 master key 文件 |
| `HOMEAPI_LLAMA_KEY_FILE` | `~/.homeapi/llama_key.txt` | llama-swap API key 文件 |
| `HOMEAPI_ADAPTER_BIND` | `127.0.0.1` | 适配层监听地址 |
| `HOMEAPI_ADAPTER_PORT` | `4003` | 适配层端口 |
| `HOMEAPI_AGW_ADMIN` | `http://127.0.0.1:15001` | agentgateway 管理 API 地址 |
| `HOMEAPI_LLAMA_URL` | `http://127.0.0.1:8092` | llama-swap 地址 |
| `HOMEAPI_API_BASE` | `http://127.0.0.1:4000/v1` | 领取钥匙时返回给设备的推理地址 |
| `HOMEAPI_LAN_CIDR` | 空 | `/join` 放行网段（逗号分隔 CIDR）；空 = 本机 + 私有网段（10/8、172.16/12、192.168/16、100.64/10） |
| `HOMEAPI_MODELS` | `qwen3.6-uncensored,qwen3.6,bonsai-2.5-27b` | 模型列表，需与 agentgateway / llama-swap 一致 |

## 安全模型

- **master key 不出服务端**：只存在于面板↔适配层之间；面板反代会把响应里的 master key 替换为 `[已隐藏]`，设备只拿到自己的钥匙。
- **LAN 白名单**：`/join` 默认只放行本机与私有网段，可用 `HOMEAPI_LAN_CIDR` 收紧到指定子网。
- **每 IP 限 3 把钥匙**：同一 IP 重复领取返回同一把；10 分钟内最多 5 次尝试；停用的钥匙不能靠重复领取绕过。
- 适配层默认只监听 `127.0.0.1`；agentgateway 管理端口建议只映射到宿主回环。

## 非目标

- 不做公网暴露（无 TLS/公网鉴权设计，请只在家庭局域网使用）。
- 不做用户注册/账号体系（成员只是归属标签）。
- 不做通知推送（新设备入网提醒等功能已移除）。

## 开发

```bash
python selftest.py              # 纯逻辑自测，无外部依赖
bash scripts/scan-secrets.sh .  # 敏感信息扫描（只扫 git 跟踪文件）
```

CI 在 Ubuntu / Windows + Python 3.11 上跑同一套自测与扫描。

## License

[MIT](LICENSE) © 2026 ValueMoon2025
