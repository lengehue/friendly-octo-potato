# Listening Agent

面向 Mac Studio 本地部署的录音理解项目。当前可完成本地麦克风或音频文件录入、
FunASR SenseVoiceSmall 转写、本地 RAG 检索、Ollama 大模型分析、任务持久化，
并提供 FastAPI + Streamlit 本机管理端。
设备登记、员工绑定、独立签名凭据、断点续传和失败补传已经实现；具体厂商的录音导出/拉取协议仍保留为适配层。

## 处理链路

```text
多录音源 → 协议适配/inbox → FunASR 转写 → BGE-M3 向量检索/可选重排
                                      → Ollama 本地 LLM
                                      → 销售/采购/流程分析 → PostgreSQL 17
                                                                  ↑
                                         Streamlit 管理端 → FastAPI
```

详细设计见 [docs/architecture.md](docs/architecture.md)。
产品定位、完整业务流程、功能模块和分阶段建设方案见
[docs/product-requirements.md](docs/product-requirements.md)。
当前阶段的完成项和待办项见 [docs/work-progress.md](docs/work-progress.md)。
从入口到各模块的完整源码导读见 [docs/project-walkthrough.md](docs/project-walkthrough.md)。

## 界面预览

### Listening Agent 管理端

深色本机工作台集中展示任务、录音来源、知识片段、处理状态和服务健康情况。

![Listening Agent Streamlit 管理端](docs/images/management-console.jpg)

### FastAPI 接口文档

后端自动生成 Swagger UI，覆盖系统状态、任务处理、知识库、文本分析和用户查询接口。

![Listening Agent FastAPI Swagger UI](docs/images/api-documentation.jpg)

## 当前实现状态

| 模块 | 状态 | 说明 |
| --- | --- | --- |
| 麦克风录音 | 已实现 | 支持固定时长录音和按静音自动断句 |
| FunASR 转写 | 已实现 | 只读加载本地 SenseVoiceSmall 模型 |
| 多设备归属与接入网关 | 已实现 | 设备登记、员工绑定、签名心跳、断点续传以及最多 50 台逻辑设备上限 |
| 设备认证与补传 | 已实现 | 每设备 Ed25519 私钥、时间戳/nonce 防重放、内容摘要、持久化 outbox 和指数退避 |
| 全天班次录音 | 已实现 | 在静音附近切为最长约 30 分钟的 16kHz 单声道 FLAC，保留 5 秒重叠并消除重复转写 |
| 可恢复班次队列 | 已实现 | PostgreSQL 租约队列由 API 内置 Worker 或 CLI Worker 消费，进程重启后跳过已完成分片继续处理 |
| 句级定位与证据回放 | 已实现（估算） | SenseVoiceSmall 无原生时间戳，当前按句长估算原音位置并明确标记 `estimated` |
| 人工复核 | 已实现 | 责任风险线索进入待复核、确认、驳回、申诉流程，可从原录音定位回听 |
| 录音与数据留存 | 已实现 | 原音 7 天、转写 90 天、报告 365 天；待复核/申诉记录暂停文本和报告清理 |
| 任务持久化 | 已实现 | 使用 PostgreSQL 17 保存任务、转写和分析结果 |
| 录音硬件厂商协议 | 待实现 | 通用安全上传与补传已完成；厂商 SDK、文件导出或拉取仍等待品牌、型号及协议资料 |
| RAG 检索与导入 | 已实现 | pgvector 向量与关键词混合召回、置信度过滤、可选 Reranker 和来源追踪 |
| 查询路由 | 已实现 | 先区分业务数据、企业知识和通用问题，再选择结构化查询、RAG 或通用模型 |
| Reranker | 已实现 | Xinference 在线时使用 `bge-reranker-v2-m3`；自动模式下启动失败或运行中断均降级为向量召回 |
| 本地大模型分析 | 已实现 | 当前使用 Ollama 的 `qwen3.8:27b-mlx` |
| 说话人分离 | 待模型 | 本机未发现兼容的本地说话人模型，配置与诊断入口已预留，不生成虚假说话人标签 |
| 管理端 API | 已实现 | FastAPI 提供任务、上传处理、知识库、分析、用户和系统状态接口 |
| 管理端界面 | 已实现 | Streamlit 提供总览、录音任务、人工复核、知识库、文本分析、用户与系统页面 |

## 项目结构

```text
listening-agent/
├── main.py                  # 唯一程序入口
├── app/
│   ├── config.py            # 环境变量与路径配置
│   ├── models.py            # 任务、录音和分析结果模型
│   ├── interfaces.py        # ASR、RAG、LLM、数据库接口
│   ├── pipeline.py          # 转写、检索和分析流水线
│   ├── retrieval.py         # 录音分析查询规划与多路召回
│   ├── query_router.py      # 业务数据、企业知识和通用问答路由
│   ├── factory.py           # 创建并连接各模块
│   ├── api.py               # FastAPI 管理后端
│   ├── dashboard.py         # Streamlit 管理界面
│   ├── device_security.py   # 设备凭据、Ed25519 签名与防重放
│   ├── device_uploads.py    # 幂等、断点续传上传管理
│   ├── sessions.py          # 全天录音分片、班次汇总、存储与留存
│   └── adapters/
│       ├── recorder.py      # 麦克风录音
│       ├── audio_sources.py # 多声源文件及硬件协议入口
│       ├── device_client.py # 设备侧持久化 outbox 与失败补传参考客户端
│       ├── sensevoice.py    # FunASR SenseVoice 集成
│       ├── rag.py           # 文档导入、向量检索和可选重排
│       ├── llm.py           # 本地大模型客户端
│       └── database.py      # PostgreSQL 任务持久化
├── config/                  # 设备配置示例
├── deploy/                  # Mac Studio launchd 模板
├── docs/                    # 架构文档
└── tests/                   # 自动化测试
```

## 安装

要求 Python 3.10–3.12，当前本机使用 Python 3.12；全天录音分片还要求系统已安装
`ffmpeg` 和 `ffprobe`。推荐使用 `uv`：

```bash
uv sync
cp .env.example .env
```

项目依赖以 `pyproject.toml` 为准，`uv.lock` 用于保证开发机和部署机器使用相同版本。

应用启动时会自动读取项目根目录的 `.env`；没有 `.env` 时也会使用本机已检测到的默认配置。

## PostgreSQL 17 与 pgvector

应用数据库已经从 SQLite 切换为 PostgreSQL 17 + pgvector。当前本机专用实例为：

```text
容器：postgres
镜像：pgvector/pgvector:pg17
地址：127.0.0.1:5432
数据库：mydb
```

它与 Dify 的 `docker-db_postgres-1`（PostgreSQL 15）是两个独立容器。Listening Agent
只能通过 `LISTENING_DATABASE_URL` 连接上面的 PG17 实例，不要把该地址改成 Dify 的内部数据库。
真实密码只写入被 `.gitignore` 忽略的 `.env`，不要提交到 README 或部署模板：

```text
LISTENING_DATABASE_URL=postgresql://用户名:密码@127.0.0.1:5432/数据库名
LISTENING_DATABASE_ADMIN_URL=postgresql://迁移用户:密码@127.0.0.1:5432/数据库名
LISTENING_EMBEDDING_DIMENSIONS=1024
```

首次执行 `uv run python main.py init` 会创建 `processing_jobs`、`recording_sessions`、
`recording_devices`、`analysis_reviews`、`audio_retention_events`、`data_retention_events`、`knowledge_chunks`、
普通索引和 pgvector HNSW 余弦索引。
已有数据库升级后也必须再运行一次 `init`。数据库用户需要有建表权限；创建扩展需要相应权限。旧的
`data/listening_agent.db` 不再被应用读取，但会保留为历史数据源，不会自动删除。

## 安全与权限管理

安全模块目前采用可选的 `development` 模式，不会拦截 `process`、`worker`、`record`、
`listen`、RAG、管理 API 或其他核心开发入口。设置 `LISTENING_SECURITY_MODE=off` 可以关闭应用用户命令；
管理端现阶段仅默认绑定 `127.0.0.1`，未强制登录，避免项目开发期过早绑定会话方案。
正式对局域网或公网开放之前，再启用 API 鉴权、登录限速和 TLS。

本机 PG17 仅监听 `127.0.0.1:5432`，并使用分离账户：`postgres` 只用于紧急管理，
`listening_agent_owner` 只用于 `init` 建表迁移，Worker 使用最小权限的
`listening_agent_app`，另提供 `listening_agent_readonly` 只读账户。Dify PostgreSQL 15
不在这些授权范围内。

数据库角色名也不是代码常量。`LISTENING_DATABASE_RUNTIME_ROLE` 和
`LISTENING_DATABASE_READONLY_ROLE` 为空时，`init` 只建表、不执行角色授权；不同开发机可以使用
自己的 PostgreSQL 角色。当前本机 `.env` 才配置为现有的两个 Listening Agent 角色。

应用用户密码使用 Argon2id 保存，支持 `admin`、`operator`、`analyst`、`auditor` 和
`viewer` 五种角色，并通过 `audit_logs` 记录登录、用户创建和用户状态变更：

```bash
uv run python main.py security-bootstrap --username admin
uv run python main.py user-add alice --role analyst --admin admin
uv run python main.py users --admin admin
uv run python main.py user-state alice disable --admin admin
uv run python main.py user-state alice enable --admin admin
```

密码均通过隐藏提示输入。本机账户和初始管理员凭据保存在
`.secrets/listening-agent-credentials.txt`；目录权限为 `700`，凭据文件与 `.env` 为 `600`，
并已加入 `.gitignore`。不要截图、发送或提交该文件。正式部署建议迁移到 macOS Keychain
或专用密钥管理服务。安全改造前的数据库备份位于
`data/listening-agent-before-security.dump`，权限为 `600`。

macOS 首次使用时需要允许终端访问麦克风。本项目默认只读加载本地模型：

```text
/Users/admin/funasr-project/models/SenseVoiceSmall
```

程序不会下载或修改 SenseVoiceSmall 模型文件。

## 当前本机模型

项目已经按本机实际模型名称配置：

```text
ASR:       /Users/admin/funasr-project/models/SenseVoiceSmall
LLM:       qwen3.8:27b-mlx（Ollama）
Embedding: bge-m3:latest（Ollama，1024 维）
Reranker:  bge-reranker-v2-m3（Xinference，模型缓存已定位）
```

默认 Ollama 地址为 `http://127.0.0.1:11434`。
Xinference 地址为 `http://127.0.0.1:9997`，模型缓存位于：

```text
/Users/admin/.xinference/cache/v2/bge-reranker-v2-m3-pytorch-none
```

默认 `LISTENING_RERANKER_MODE=auto`：Xinference 和 rerank 模型在线时自动使用重排，
服务未启动或处理过程中请求失败时继续使用 BGE-M3 向量召回，不会中断整条任务。

需要启动 Xinference 时，可分别在两个终端运行：

```bash
XINFERENCE_AUTH_ADVANCED=0 \
  /Users/admin/xinference-env/bin/xinference-local -H 127.0.0.1 -p 9997

/Users/admin/xinference-env/bin/xinference launch \
  -e http://127.0.0.1:9997 \
  -n bge-reranker-v2-m3 \
  -t rerank \
  -u bge-reranker-v2-m3
```

这里的无鉴权模式只适用于绑定 `127.0.0.1` 的本机验证环境，不要将该服务监听到
`0.0.0.0` 或暴露到局域网。项目也支持通过 `LISTENING_XINFERENCE_API_KEY`
连接启用了 API Key 的 Xinference。

启动后执行 `uv run python main.py doctor`，其中
`xinference_reranker_available` 应为 `true`。

## 项目服务入口

### 启动管理端

先确认 PostgreSQL、Ollama 以及需要使用的本地模型服务已经启动。打开两个终端，均在项目根目录执行：

```bash
# 终端 1：FastAPI 后端（Swagger 文档位于 http://127.0.0.1:8000/docs）
uv run --locked python main.py api

# 终端 2：Streamlit 前端
uv run --locked python main.py ui
```

然后访问 `http://127.0.0.1:8501`。管理端支持：

- 查看任务总量、今日任务、来源数量、知识库容量和最近任务；
- 上传 WAV、MP3、M4A、FLAC、AAC、OGG 或 OPUS 录音并执行完整处理链路；
- 上传最长 2GB 的全天班次录音，由持久化队列完成静音边界分片、逐片转写和全天汇总分析；
- 登记最多 50 台录音设备、绑定员工，并查看设备心跳和已上传班次数量；
- 查看句级定位、回听原音，并对责任风险线索执行确认、驳回或申诉；
- 查看班次分片进度、录音占用、磁盘剩余容量和分层留存预览；
- 查看任务转写及结构化分析结果；
- 上传 UTF-8 文本文档、执行混合检索和分流智能问答；
- 直接分析会议纪要或已有转写文本；
- 查看应用用户和脱敏后的运行配置。

前后端默认只监听本机。需要修改端口或前端所连接的 API 地址时：

```bash
uv run --locked python main.py api --host 127.0.0.1 --port 8000 --reload
uv run --locked python main.py ui --host 127.0.0.1 --port 8501 --api-url http://127.0.0.1:8000
```

`.env` 中可持久配置 `LISTENING_API_URL` 与逗号分隔的 `LISTENING_CORS_ORIGINS`。
不要在尚未增加强制认证和 TLS 前把 `--host` 改为 `0.0.0.0`。

### 命令行入口

```bash
uv run python main.py init
uv run python main.py doctor
uv run python main.py process ./example.wav --source-id meeting-room-01
uv run python main.py jobs
uv run python main.py sessions
uv run python main.py storage-status
uv run python main.py knowledge-status

# 将一整段班次录音切成最长 30 分钟的分片，逐片转写后生成全天汇总
uv run python main.py session-process ./employee-001-2026-09-04.m4a \
  --employee-id employee-001 --work-date 2026-09-04 --chunk-minutes 30

# 先预览，再手动执行到期录音清理
uv run python main.py retention-preview
uv run python main.py retention-cleanup

# 将 data/knowledge 中的文本类文档导入向量库
uv run python main.py knowledge-ingest

# 也可以指定一个或多个文件/目录
uv run python main.py knowledge-ingest ./documents/company-rules

# 单独验证向量检索
uv run python main.py knowledge-search "采购延期如何上报"

# 不经过语音识别，直接验证 RAG + 本地大模型分析
uv run python main.py analyze-text ./transcript.txt

# data/inbox/<source-id>/*.wav：单次扫描或持续扫描
uv run python main.py worker --once
uv run python main.py worker --interval 5 --stability-seconds 2 --max-attempts 3
```

Worker 只处理超过稳定窗口的正式音频文件，并按“绝对路径 + SHA-256 内容哈希”去重。
因此设备覆盖同一文件名后仍会产生新任务，失败内容也会在后续扫描中重试，达到
`--max-attempts` 后停止尝试。硬件下载时应先写入同一文件系统中的 `.part` 临时文件，
校验完成后再通过 `app.audio_files.publish_staged_audio()` 原子发布到 inbox；该函数拒绝
覆盖已有目标文件。Worker 启动后每小时检查一次留存策略：已完成或失败且超过 7 天的
受管录音会被删除，并在 `audio_retention_events` 留下不含音频内容的删除审计记录。

## 多录音设备与员工归属

当每名员工独占一台录音设备、设备不会转借，并且录音主要采集佩戴者声音时，可以采用
“设备 ID → 员工 ID”作为业务归属。系统会把这种结果标记为 `device_assignment`。它不能判断
同一录音中的真实发言人：旁边同事、客户或会议扬声器的声音仍可能进入该员工录音，因此风险证据
仍需人工回听，不能把设备归属当作声纹识别结果。

当前实现支持登记最多 50 台逻辑设备，并提供与厂商无关的通用入口：

```text
POST /api/devices                         登记或更新“设备 → 员工”映射
DELETE /api/devices/{device_id}           安全删除没有班次和上传历史的测试设备
POST /api/devices/{device_id}/heartbeat   上报设备在线心跳
POST /api/devices/{device_id}/uploads     创建幂等的断点续传任务
HEAD /api/devices/{device_id}/uploads/{upload_id} 查询服务端已接收偏移
PATCH /api/devices/{device_id}/uploads/{upload_id} 从指定偏移上传一个分片
POST /api/devices/{device_id}/uploads/{upload_id}/complete 校验整文件并进入处理队列
POST /api/devices/{device_id}/recordings  开发模式下的兼容整文件入口
GET  /api/devices                         查询设备容量、状态和上传统计
```

管理端“设备接入 → 删除测试设备”提供二次确认。只有从本机发起且从未产生班次、从未创建上传任务的
设备可以彻底删除；一旦存在业务历史，API 返回 `409`，应取消“启用设备”改为停用，以保留录音归属。

示例映射见 `config/devices.example.json`，管理端也新增了“设备接入”页面。50 台表示可以登记、区分来源
并把录音可靠排入 PostgreSQL 队列，不表示已经具备 50 路实时音频流或 50 路同时 ASR：当前 ASR
消费仍是串行模式，也尚未完成 50 台同时上传和全天吞吐压力测试。正式上线前需要根据每台设备每天
约 8 小时的文件大小，测试网络、SSD 写入、SenseVoice 处理速度和队列积压时间，再决定 Worker 数量。

设备网关默认处于 `optional`，方便尚未完成适配的开发设备；设置为 `required` 后，每个设备请求都必须
同时通过 Bearer 凭据、Ed25519 请求签名、时间戳窗口和一次性 nonce 校验。签名内容绑定 HTTP 方法、
路径、时间戳、nonce 与请求体 SHA-256；服务端只保存凭据哈希和 Ed25519 公钥，私钥只在轮换时显示一次。
这是一套项目内的精简规范，并非完整的 RFC 9421 HTTP Message Signatures 实现。生产网络还应在反向代理
启用 TLS，并设置 `LISTENING_DEVICE_REQUIRE_HTTPS=true`。

首次启用时先初始化新增数据表、在管理端登记设备，再为每台设备签发私钥：

```bash
uv run --locked python main.py init
uv run --locked python main.py device-credential-rotate recorder-01 --admin admin
```

将命令输出的 `token` 立即写入对应录音网关的安全存储；项目不会把这些设备私钥写入 README 或数据库。
确认全部设备已配置并能正常心跳/上传后，再把 `.env` 的 `LISTENING_DEVICE_SECURITY_MODE` 从
`optional` 改为 `required`。不要跳过这一顺序，否则尚未签发私钥的设备会被拒绝。

设备侧参考客户端将待上传清单持久化在设备自己的 SQLite outbox 中；这里的 SQLite 只属于录音设备，
服务端业务数据仍全部使用 PostgreSQL 17。断网、超时或 5xx 后按带抖动的指数退避重试，重启后先用
`HEAD` 查询服务端偏移再续传；确认服务端完成前不会删除源录音，连续失败 20 次后标记为 `failed`
等待人工处理。下面两条命令可在一台模拟录音网关上验证完整流程：

```bash
uv run --locked python main.py device-enqueue ./recording.wav \
  --recording-id recorder-01-20260904-001 --work-date 2026-09-04

export LISTENING_DEVICE_TOKEN='轮换命令只显示一次的设备私钥'
uv run --locked python main.py device-sync recorder-01 \
  --server-url https://listening-agent.example.internal
```

真实设备适配器只需要在厂商文件落盘并关闭写入后调用 `DeviceOutbox.enqueue()`；`device-sync --once`
可用于计划任务，常驻模式默认每 5 秒检查一次。不要把私钥作为命令行参数，以免进入 shell 历史。

## 全天录音、可恢复队列与分层留存

管理端“录音任务 → 全天班次录音”适合临时导入一个员工或设备的整班录音。Streamlit 单文件
上限已提高为 2GB，前端向 FastAPI 传输时不再额外调用 `getvalue()` 复制整份音频；但正式硬件
接入仍应绕过浏览器，直接以 `.part` 暂存、校验后发布到本机受管目录。

管理端导入的班次原始文件写入 `data/recordings/<employee-id>/`，设备网关录音写入
`data/recordings/<device-id>/`；两者都不会被普通 Worker 当作短录音重复处理。
FFmpeg 在 `data/staging/<session-id>/` 生成最长约 30 分钟的 16kHz 单声道 FLAC 技术分片。
切点会在目标时长前后两分钟内优先选择静音中点，相邻分片默认重叠 5 秒，汇总时消除完全重复的
文本边界。成功转写的分片会立即删除；失败分片最多暂存 24 小时以便排查。班次元数据先写入
PostgreSQL 队列，API 内置 Worker 通过租约领取；API 意外退出后，租约到期会重新领取并跳过已经
完成的分片。CLI `worker` 也会消费同一队列，数据库行锁会避免两个 Worker 同时领取。

默认配置为：

```text
LISTENING_RECORDINGS_DIR=./data/recordings
LISTENING_STAGING_DIR=./data/staging
LISTENING_DEVICE_UPLOADS_DIR=./data/device-uploads
LISTENING_SESSION_CHUNK_MINUTES=30
LISTENING_SESSION_CHUNK_OVERLAP_SECONDS=5
LISTENING_SESSION_SILENCE_WINDOW_SECONDS=120
LISTENING_SESSION_SILENCE_NOISE_DB=-35
LISTENING_SESSION_SILENCE_MIN_SECONDS=0.8
LISTENING_SESSION_QUEUE_ENABLED=true
LISTENING_SESSION_QUEUE_POLL_SECONDS=3
LISTENING_SESSION_LEASE_SECONDS=7200
LISTENING_SESSION_MAX_ATTEMPTS=3
LISTENING_MAX_RECORDING_DEVICES=50
LISTENING_DEVICE_SECURITY_MODE=optional
LISTENING_DEVICE_TIMESTAMP_TOLERANCE_SECONDS=300
LISTENING_DEVICE_UPLOAD_MAX_BYTES=3221225472
LISTENING_DEVICE_UPLOAD_CHUNK_MAX_BYTES=33554432
LISTENING_DEVICE_UPLOAD_EXPIRY_HOURS=24
LISTENING_DEVICE_MAX_OPEN_UPLOADS=2
LISTENING_DEVICE_MIN_FREE_BYTES=10737418240
LISTENING_DEVICE_REQUIRE_HTTPS=false
LISTENING_AUDIO_RETENTION_DAYS=7
LISTENING_TEMP_RETENTION_HOURS=24
LISTENING_TRANSCRIPT_RETENTION_DAYS=90
LISTENING_ANALYSIS_RETENTION_DAYS=365
LISTENING_RETENTION_ENABLED=true
```

清理器只允许删除 `inbox`、`recordings`、`staging` 和 `device-uploads` 受管目录内的文件；管理端手动清理要求
先查看预览并勾选确认。转写文本和分析报告分别按 90 天、365 天清理，周期可以独立配置；存在
`pending` 或 `appealed` 复核项的班次会暂缓清理文本和报告，删除动作写入独立审计表。

当前 SenseVoiceSmall 返回整段文本而不返回可靠的词/句时间戳，因此句级定位按分片内字符比例估算，
页面会明确提示，适合快速跳转后人工回听，不应当作毫秒级证据。`LISTENING_SPEAKER_MODEL_PATH` 已预留，
但本机目前没有兼容的说话人分离模型，所以不会生成 `speaker-1` 一类伪标签。配置真实本地模型并完成
验证前，`doctor` 和系统页会保持说话人分离未就绪。

员工录音和“责任转移风险线索”属于需要人工复核的高敏感业务场景。系统提示词明确禁止评价人格
或把模型线索写成确定事实；当前结果不得直接用于自动处罚。正式部署前应完成员工告知、合法性基础
确认、个人信息保护影响评估、访问审计和异议复核流程，具体要求以
[《中华人民共和国个人信息保护法》](https://www.samr.gov.cn/wljys/gzzd/art/2023/art_3ef1e889c1e644d4b65b5f5c7f432386.html)
及专业法律意见为准。

知识库当前支持 UTF-8 编码的 `.txt`、`.md`、`.markdown`、`.json` 和 `.csv` 文件。
重复导入内容未变化的文件时不会重复生成向量。向量保存在 PostgreSQL 的
`vector(1024)` 字段中，由 pgvector 完成余弦距离排序。检索时合并向量候选与关键词候选，按配置权重
融合分数，低于 `LISTENING_RAG_MIN_SCORE` 且关键词覆盖不足的结果会被过滤，再交给 Reranker。

`POST /api/ask` 会先进行查询路由：任务、班次、设备和复核状态进入只读结构化数据分支；公司制度、
采购、销售和流程问题进入企业知识库；其余问题才进入通用模型。企业知识没有可靠命中时会明确拒答，
不会降级到通用模型猜测内部规定。结构化问答当前使用最近最多 100 条记录，并在回答提示中明确范围，
不允许模型自行生成 SQL。

长录音分析不再把整段八小时转写作为单一查询。系统最多挑选 6 个包含采购、销售、订单、审批、责任、
延期等业务词的片段分别检索，合并去重后选取上下文；知识不足时，分析器只能描述录音原文中可观察的
线索，不能补造公司制度。

默认检索参数：

```text
LISTENING_RAG_TOP_K=5
LISTENING_RAG_CANDIDATE_K=20
LISTENING_RAG_MIN_SCORE=0.35
LISTENING_RAG_VECTOR_WEIGHT=0.8
```

配置会在启动阶段校验 RAG 数量和分块参数。Embedding 或 Reranker 返回数量异常时，
程序不会静默写入不完整数据；其中只有 `auto` 重排模式会安全降级，显式指定
`xinference` 或 `local` 模式时仍会报告错误。

默认使用 Ollama 原生接口。需要切换其他本地服务时，可设置
`LISTENING_LLM_MODE=openai-compatible` 和 `LISTENING_LLM_BASE_URL`。

## 麦克风工具

```bash
# 查看录音设备
uv run python main.py devices

# 录制 8 秒并转写，可选保存 WAV
uv run python main.py record --duration 8 --save ./recording.wav

# 持续监听并按静音断句
uv run python main.py listen

# 指定声卡或在 Apple Silicon 上尝试 MPS
uv run python main.py listen --input-device 1 --device mps
```

持续监听的灵敏度可通过 `--threshold` 调整。环境噪声较大时提高该值，声音较小时降低该值。默认使用 CPU，以获得更好的 macOS 兼容性。

首次录音时，macOS 会请求麦克风权限。如果没有弹窗，请前往“系统设置 → 隐私与安全性 → 麦克风”授权。

## Mac Studio 常驻运行

`deploy/com.company.listening-agent.plist.example` 是 launchd 模板。部署时替换项目、模型和数据目录，
先运行 `init`，再安装 plist。模板中的模型名称和路径需要按目标 Mac Studio 的实际环境调整。

## 测试

```bash
uv run --locked python -m unittest discover -s tests -v
```
