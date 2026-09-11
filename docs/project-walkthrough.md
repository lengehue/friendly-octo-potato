# Listening Agent 项目完整导读

本文从程序入口、核心数据模型、处理流水线、技术适配器、存储、配置、测试和部署等方面，完整梳理 Listening Agent 项目。

## 1. 项目定位

Listening Agent 是一个面向 Mac Studio 本地部署的录音理解项目。它的核心目标是把录音转换为文字，再结合企业知识库，由本地大模型生成结构化管理分析，并将全过程保存到 PostgreSQL。

完整处理链路如下：

```text
录音设备或音频文件
        ↓
FunASR SenseVoiceSmall 语音转写
        ↓
BGE-M3 向量检索 + 可选 Reranker 重排
        ↓
Ollama 或 OpenAI-compatible 本地大模型分析
        ↓
销售与订单、采购风险、流程堵点、证据
        ↓
PostgreSQL 持久化
```

项目既可以命令行运行，也提供 FastAPI 管理后端和 Streamlit 管理界面。通用设备安全上传、断点续传和补传已经实现；录音设备厂商的文件导出或拉取协议尚未正式接入。

## 2. 整体架构

项目可以分为四层：

| 层次 | 主要文件 | 职责 |
| --- | --- | --- |
| 命令入口层 | `main.py` | 解析命令行参数，调用对应功能 |
| 业务编排层 | `app/pipeline.py` | 串联转写、检索、分析和持久化 |
| 抽象接口层 | `app/interfaces.py` | 约定各模块需要提供的能力 |
| 技术适配层 | `app/adapters/` | 对接麦克风、FunASR、Ollama、Xinference 和 PostgreSQL |

此外：

- `app/models.py` 定义系统内部流转的数据模型和任务状态。
- `app/config.py` 负责读取环境变量、生成配置并校验参数。
- `app/factory.py` 根据配置创建具体组件并组装处理流水线。

这种结构让业务流程不直接依赖某一个具体模型或存储方案。后续替换 ASR、向量库、大模型或录音设备时，可以主要修改适配器和工厂，而不必重写核心 Pipeline。

## 3. 项目目录

```text
listening-agent/
├── main.py                         # 唯一应用入口
├── app/
│   ├── config.py                   # 配置读取与参数校验
│   ├── models.py                   # 核心数据模型和任务状态
│   ├── interfaces.py               # 模块协议
│   ├── pipeline.py                 # 核心处理流程和管理分析
│   ├── retrieval.py                # 长录音查询规划和多路召回
│   ├── query_router.py             # 查询意图分流和安全问答
│   ├── factory.py                  # 组件创建与装配
│   ├── api.py                      # FastAPI 管理后端
│   ├── dashboard.py                # Streamlit 管理界面
│   ├── device_security.py          # 设备凭据、请求签名和防重放
│   ├── device_uploads.py           # 断点续传、校验和原子发布
│   ├── sessions.py                 # 全天录音分片、聚合、存储和留存
│   └── adapters/
│       ├── audio_sources.py        # 多声源目录和硬件协议入口
│       ├── device_client.py        # 设备侧 outbox、重连和补传参考客户端
│       ├── recorder.py             # 麦克风录音和静音断句
│       ├── sensevoice.py           # FunASR SenseVoice 集成
│       ├── rag.py                  # 文档导入、向量检索和重排
│       ├── llm.py                  # Ollama/OpenAI-compatible 客户端
│       └── database.py             # PostgreSQL 任务持久化
├── config/
│   └── devices.example.json        # 录音设备配置示例
├── data/
│   ├── inbox/                      # Worker 扫描的音频收件目录
│   ├── recordings/                 # 与 Worker 隔离的班次原始录音
│   ├── staging/                    # 班次临时 FLAC 分片
│   ├── device-uploads/             # 未完成的设备上传分片
│   ├── knowledge/                  # 知识库原始文件目录
│   └── listening_agent.db          # 迁移前 SQLite 历史文件（应用不再读取）
├── deploy/
│   └── com.company.listening-agent.plist.example
├── docs/
│   ├── architecture.md             # 架构说明
│   ├── work-progress.md            # 当前进度和待办事项
│   └── project-walkthrough.md      # 本文
└── tests/                          # 自动化测试
```

## 4. 程序启动过程

`main.py` 是项目唯一入口。例如执行：

```bash
uv run python main.py process ./example.wav
```

实际调用过程为：

```text
main()
  ├── build_parser()              解析命令和参数
  ├── Settings.from_env()         加载 .env 和系统环境变量
  └── run()
       └── build_pipeline()
            └── pipeline.process()
```

管理端同样由 `main.py` 启动：`api` 子命令运行 FastAPI，`ui` 子命令运行
Streamlit。浏览器只访问 Streamlit，Streamlit 再通过 HTTP 请求 `app/api.py`；前端不会绕过
API 直接读取 PostgreSQL，也不会接触数据库口令。FastAPI 继续调用 `app/factory.py` 装配已有
Repository、RAG、Analyzer 和 Pipeline，所以命令行与管理端使用的是同一条业务实现。

`main()` 还统一负责顶层错误处理：

- 用户按下 `Ctrl-C` 时返回退出码 `130`。
- 文件不存在、参数不合法或运行失败时，在标准错误中输出原因并返回退出码 `1`。
- 正常执行时通常返回退出码 `0`。

因此，下层模块只需抛出明确异常，CLI 层负责统一向用户展示。

## 5. 命令行功能

### 5.1 初始化：`init`

```bash
uv run python main.py init
```

它会：

1. 创建数据目录。
2. 创建音频收件目录。
3. 创建知识库目录。
4. 初始化 PostgreSQL 任务表。

这个命令不会加载模型，也不会启动 Worker。

### 5.2 处理单个音频：`process`

```bash
uv run python main.py process ./meeting.wav --source-id meeting-room-01
```

这是单个文件的完整处理入口：

```text
音频文件 → 新建任务 → ASR → RAG → LLM → PostgreSQL
```

完成后会在终端输出任务 JSON，其中包含任务状态、转写文本、结构化分析和错误信息。

### 5.3 Worker：`worker`

```bash
uv run python main.py worker --interval 5 --stability-seconds 2 --max-attempts 3
```

Worker 持续扫描：

```text
data/inbox/<source-id>/
```

例如：

```text
data/inbox/
├── meeting-room-01/
│   └── meeting.wav
└── procurement-desk-01/
    └── call.m4a
```

第一层目录名会成为音频的 `source_id`。Worker 每轮扫描时：

1. 查找支持的音频文件。
2. 跳过仍处于稳定等待窗口内的文件。
3. 计算文件的 SHA-256 内容哈希。
4. 根据“绝对路径 + 内容哈希”查询数据库。
5. 跳过已经成功处理的相同内容。
6. 重试失败内容，达到最大尝试次数后停止重试。
7. 将新文件交给完整 Pipeline。
8. 等待指定间隔后再次扫描。
9. 每小时执行一次受管录音留存清理，默认删除超过七天的原始录音。

使用 `--once` 可以只扫描一轮：

```bash
uv run python main.py worker --once
```

### 5.4 全天班次录音：`session-process`

```bash
uv run python main.py session-process ./employee-001.m4a \
  --employee-id employee-001 --work-date 2026-09-04 --chunk-minutes 30
```

该入口先创建 `recording_sessions` 父任务。管理端上传只负责持久化入队，API 内置 Worker 或 CLI
Worker 使用 PostgreSQL 租约领取任务；进程中断后租约到期即可继续。FFmpeg 会在目标切片时长附近
优先寻找静音中点，并为相邻分片保留重叠。每个分片只执行 ASR，恢复任务会跳过已完成分片；最后
消除边界重复文本、生成标记为 `estimated` 的句级时间范围，再执行一次 RAG 和管理分析。责任风险
会进入 `analysis_reviews`，通过原录音定位完成确认、驳回或申诉。

### 5.5 固定时长录音：`record`

```bash
uv run python main.py record --duration 8 --save ./recording.wav
```

处理流程是：

```text
麦克风录音 → SenseVoice 转写 → 终端输出
```

`--save` 可以把录音保存成 16 位单声道 WAV。

需要特别注意：`record` 不会进入完整 Pipeline，因此不会执行 RAG、LLM 分析或任务持久化。

### 5.6 持续监听：`listen`

```bash
uv run python main.py listen
```

程序会持续等待说话，在检测到连续静音后结束当前语句并转写，然后重新等待下一句话。

这个命令同样只完成录音和转写，不会执行 RAG、LLM 或任务入库。

### 5.7 知识库命令

```bash
uv run python main.py knowledge-status
uv run python main.py knowledge-ingest
uv run python main.py knowledge-ingest ./documents/company-rules
uv run python main.py knowledge-search "采购延期如何上报"
```

- `knowledge-status`：查看文档数、分块数、模型和 Reranker 状态。
- `knowledge-ingest`：读取文档、分块、生成向量并写入 PostgreSQL。
- `knowledge-search`：单独验证查询向量、召回和重排效果。

### 5.8 直接分析文本：`analyze-text`

```bash
uv run python main.py analyze-text ./transcript.txt
```

该命令跳过语音识别，直接执行：

```text
已有文本 → RAG → LLM 分析 → 终端输出
```

它适合调试知识库和提示词，但不会创建 `ProcessingJob`，分析结果也不会进入任务表。

### 5.9 环境检查：`doctor`

```bash
uv run python main.py doctor
```

它会检查：

- 数据目录是否存在。
- SenseVoice 模型目录是否存在。
- Ollama 是否可访问。
- LLM 和 Embedding 模型是否出现在 Ollama 模型列表中。
- Xinference Reranker 是否在线。
- 本地 Reranker 目录是否存在。

### 5.10 查询任务和录音设备

```bash
uv run python main.py jobs --limit 20
uv run python main.py devices
```

- `jobs` 从 PostgreSQL 查询最近任务。
- `devices` 输出 `sounddevice` 检测到的音频设备。

## 6. 核心数据模型

核心模型位于 `app/models.py`。

### 6.1 `JobState`

任务状态包括：

```text
received → transcribing → analyzing → completed
                         └──────────→ failed
```

实际发生异常时，任务可以从任意处理中状态进入 `failed`。

### 6.2 `AudioItem`

`AudioItem` 是标准化的音频输入：

```python
AudioItem(
    path=Path("meeting.wav"),
    source_id="meeting-room-01",
    captured_at="...",
    metadata={},
)
```

未来不论音频来自文件、麦克风、厂商 SDK 还是协议网关，都应该先转换成这个模型。

字段含义：

- `path`：本地音频文件路径。
- `source_id`：录音来源标识。
- `captured_at`：音频采集时间，默认为当前 UTC 时间。
- `metadata`：供未来设备信息、录音属性等扩展使用。

### 6.3 `KnowledgeHit`

表示一条被知识库召回的片段：

- `content`：知识片段内容。
- `source`：原始文档路径。
- `score`：向量相似度或重排分数。
- `metadata`：当前主要保存分块序号。

### 6.4 `AnalysisReport`

表示大模型的结构化分析：

- `status`：分析状态。
- `summary`：整体摘要。
- `sales_and_orders`：销售和订单信息。
- `procurement_risks`：采购风险。
- `process_blockers`：流程堵点。
- `evidence`：支持结论的原文证据。
- `raw_response`：模型原始输出，用于审计和排错。

### 6.5 `ProcessingJob`

表示一条完整音频处理任务，包含：

- 唯一任务 ID。
- 音频信息。
- 当前状态。
- 转写文本。
- 分析报告。
- 错误信息。
- 创建时间和更新时间。

调用 `transition()` 会切换状态并更新 `updated_at`。

## 7. 抽象接口

`app/interfaces.py` 使用 Python `Protocol` 定义模块契约：

| 接口 | 职责 |
| --- | --- |
| `AudioSource` | 提供标准化音频输入 |
| `Transcriber` | 将音频转换为文本 |
| `KnowledgeBase` | 导入、检索和报告知识库状态 |
| `TextGenerator` | 根据系统提示和用户输入生成文本 |
| `Embedder` | 把文本转换成向量 |
| `Reranker` | 对候选知识片段重新打分 |
| `Analyzer` | 生成结构化分析报告 |
| `JobRepository` | 保存和查询处理任务 |

Pipeline 只依赖这些接口，不直接依赖 SenseVoice、Ollama 或 PostgreSQL。这使测试能够使用 Fake 实现，也让后续技术替换更加容易。

## 8. 工厂与组件装配

`app/factory.py` 根据 `Settings` 组装真实组件：

```text
Settings
  ├── FunASRTranscriber
  ├── PostgresKnowledgeBase
  │    ├── OllamaEmbedder
  │    └── 可选 Reranker
  ├── ManagementAnalyzer
  │    └── OllamaTextGenerator 或 OpenAICompatibleLocalLLM
  └── PostgresJobRepository
```

### 8.1 LLM 模式

- `disabled`：不调用大模型，分析状态为 `skipped`。
- `ollama`：调用 Ollama 原生接口。
- `openai-compatible`：调用兼容 `/chat/completions` 的本地服务。

### 8.2 Reranker 模式

- `disabled`：不重排，只使用向量相似度。
- `auto`：尝试连接 Xinference；不可用时自动退回向量召回。
- `xinference`：强制使用 Xinference，失败时报告错误。
- `local`：通过 Transformers 直接加载本地 Cross Encoder。

默认使用 `auto`，兼顾重排能力和可用性。

## 9. 核心处理流水线

`AudioProcessingPipeline.process()` 是完整业务链路的核心。

### 9.1 验证音频

输入路径会先展开为绝对路径，并检查文件是否存在。不存在时立即抛出 `FileNotFoundError`。

### 9.2 创建任务

Pipeline 创建 `ProcessingJob` 并立即保存，此时状态为 `received`。

先保存的意义是，即使后续失败，数据库仍能保留任务痕迹。

### 9.3 语音转写

状态切换为 `transcribing` 并保存，然后调用 Transcriber。转写结果写入 `job.transcript`。

### 9.4 检索与分析

状态切换为 `analyzing` 并保存。Pipeline 从转写中挑选最多六个业务相关片段，分别执行混合检索，
对来源和分块去重后取默认五条上下文，再把完整转写和知识上下文交给 Analyzer。

### 9.5 完成

分析成功后，任务状态变为 `completed`，转写、分析报告和最终状态一起写入 PostgreSQL。

### 9.6 失败

任何阶段抛出异常时，Pipeline 会：

1. 将异常文本写入 `job.error`。
2. 把状态切换为 `failed`。
3. 保存失败任务。
4. 继续向上抛出异常，由 CLI 展示。

## 10. 管理分析模块

`ManagementAnalyzer` 使用简化的 Map/Reduce 方式处理长转写。

### 10.1 分段分析

转写默认每 `12,000` 个字符切成一段。每段都附带相同的知识库上下文，分别调用一次大模型。

### 10.2 合并分析

如果只有一段，直接解析该响应；如果有多段，会再次调用模型合并所有分段结果，并要求模型去重、保留证据且不得增加事实。

### 10.3 输出结构

系统提示词要求返回：

```json
{
  "summary": "整体摘要",
  "sales_and_orders": ["销售或订单事项"],
  "procurement_risks": ["采购风险"],
  "process_blockers": ["流程堵点"],
  "evidence": ["可核对的原文证据"]
}
```

项目会校验：

- `summary` 必须是字符串。
- 其余四个字段必须是字符串数组。

如果找不到有效 JSON 或字段类型错误，报告状态会变为 `unstructured`，并完整保留原始模型响应。

需要区分两个状态：

- `ProcessingJob.state=completed` 表示技术链路已经执行完毕。
- `AnalysisReport.status=unstructured` 表示模型输出没有满足结构约定。

## 11. SenseVoice 语音识别

`app/adapters/sensevoice.py` 对接本地 FunASR SenseVoiceSmall。

默认模型目录为：

```text
/Users/admin/funasr-project/models/SenseVoiceSmall
```

加载前会检查模型目录以及 `config.yaml`、`model.pt`。模型参数中设置 `disable_update=True`，项目不会自动下载、覆盖或更新本地模型。

模型采用懒加载：只有第一次转写时才加载，并通过线程锁避免并发重复加载。

支持的输入包括：

- 音频文件路径。
- 16 kHz 单声道 NumPy 波形。

SenseVoice 输出可能带有语言、情绪等标签。项目优先调用 FunASR 后处理函数；后处理不可用时，用正则移除类似 `<|zh|>` 的标签。

默认不开启额外 VAD。通过 `record` 或 `listen` 的 `--vad` 参数可以启用 `fsmn-vad`。

## 12. 麦克风录音

`app/adapters/recorder.py` 使用 `sounddevice` 和 NumPy 实现录音。

默认格式：

```text
采样率：16000 Hz
声道：单声道
数据类型：float32
```

### 12.1 固定时长

`record(duration)` 录制指定秒数，并返回一维浮点音频数组。

### 12.2 静音断句

`record_utterance()` 的流程为：

```text
等待 RMS 超过阈值
      ↓
判定开始说话
      ↓
加入说话前的 pre-roll 音频
      ↓
持续录制
      ↓
连续静音达到指定时长
      ↓
结束当前语句
```

默认参数：

- RMS 阈值：`0.015`。
- 断句静音：`1.0` 秒。
- 最短有效语音：`0.3` 秒。
- 预录音：`0.3` 秒。
- 单句话最长：`30` 秒。

回调线程遇到的音频设备状态错误会通过队列传到主线程，以便输出明确错误，而不是静默失败。

## 13. 多声源与硬件协议

`app/adapters/audio_sources.py` 包含目录入口、厂商适配器基类和多设备聚合入口。

### 13.1 `DirectoryAudioSource`

负责扫描收件目录，支持：

- `.wav`
- `.mp3`
- `.m4a`
- `.flac`
- `.aac`
- `.ogg`

它通过一级目录区分声源，是当前已经可用的多声源入口。

### 13.2 `RecorderProtocolAdapter`

这是录音硬件协议的基类。`DeviceBinding` 固定保存 `device_id → employee_id` 映射，
`audio_item()` 会统一写入 `device_assignment` 元数据；未实现厂商 `poll()` 时仍会明确报错。

### 13.3 `MultiDeviceAudioSource` 与 HTTP 网关

`MultiDeviceAudioSource` 聚合多个厂商适配器，拒绝重复设备 ID，并按配置限制设备数量。FastAPI
同时提供设备登记、签名心跳和断点续传接口，整文件摘要验证通过后才创建班次任务。默认容量是 50 台逻辑
设备，但当前处理端仍为串行队列，尚不能称为 50 路实时并发处理。

`app/device_security.py` 为每台设备签发独立 Ed25519 私钥，并验证时间戳、nonce、内容摘要和请求签名；
`app/device_uploads.py` 管理幂等上传 ID、偏移与原子发布；`app/adapters/device_client.py` 在设备本地使用
SQLite outbox 保存重试状态。这里的 SQLite 不属于服务端业务数据库。

获取设备协议资料后，仍需要实现：

- 厂商 SDK 的登录/会话与文件导出。
- 把厂商文件关闭事件接到 `DeviceOutbox.enqueue()`。
- 厂商数据到 `AudioItem` 的标准化转换。

因此，当前已经具备厂商无关的安全文件接入和补传能力；仍缺少具体厂商的文件获取协议。

## 14. RAG 知识库

`app/adapters/rag.py` 负责文档导入、分块、Embedding、向量存储、相似度召回和重排。

### 14.1 支持的文档

- `.txt`
- `.md`
- `.markdown`
- `.json`
- `.csv`

文件需要能够以 UTF-8 读取。JSON 会先解析，再格式化成普通文本。

### 14.2 文本分块

默认参数：

```text
chunk_size = 800
chunk_overlap = 120
step = 680
```

相邻分块保留重叠，降低关键信息被分块边界切断的概率。

### 14.3 内容去重

每个文档都会计算 SHA-256 checksum。如果内容 checksum 和 Embedding 模型都没有变化，则跳过导入。

如果内容或模型发生变化，会重新生成向量，并替换该来源的旧分块。

### 14.4 Embedding

当前通过 Ollama 的 `/api/embed` 调用 `bge-m3:latest`。知识片段默认按每批 16 条生成向量。

系统会检查向量数量以及空向量，避免不完整数据被写入数据库。

### 14.5 混合召回与阈值

查询文本先生成查询向量，由 PostgreSQL pgvector 使用 HNSW 余弦索引执行候选召回；同时从查询中
提取有限的中文双字关键词或英文词，补充关键词候选。

默认先选出 20 条候选，向量分权重为 0.8。向量分低于 0.35 且关键词覆盖不足的片段会被过滤，
最终返回 5 条。每条结果元数据保留向量分、关键词分和融合分。

候选向量不再全量读入 Python 内存，召回后仍可交给 Xinference 或本地 Cross Encoder 重排。

### 14.6 Reranker

候选知识片段可以经过 Cross Encoder 再次打分，支持：

- Xinference `/v1/rerank` 接口。
- Transformers 直接加载本地模型。

`auto` 模式下，Xinference 启动失败或运行中断不会导致整个任务失败。系统会记录最近错误并保留原始向量排序。

强制 `xinference` 或 `local` 模式下，重排失败会向上报告错误。

## 15. 本地大模型适配器

`app/adapters/llm.py` 使用 Python 标准库 `urllib` 发起 HTTP 请求，不依赖额外的 Ollama 或 OpenAI SDK。

### 15.1 Ollama 文本生成

调用：

```text
POST /api/chat
```

关键参数包括：

```json
{
  "stream": false,
  "think": false,
  "format": "json",
  "options": {"temperature": 0.1}
}
```

低温度和 JSON 格式约束用于提高结构化结果的稳定性。

### 15.2 Ollama Embedding

调用：

```text
POST /api/embed
```

返回后会检查向量数量是否和输入文本数量一致。

### 15.3 OpenAI-compatible 模式

调用：

```text
POST <base_url>/chat/completions
```

该模式可以替换其他兼容服务。但目前知识库 Embedding 仍然使用 Ollama，不会跟随 LLM 模式自动切换。

## 16. PostgreSQL 持久化

默认数据库连接由环境变量提供：

```text
LISTENING_DATABASE_URL=postgresql://用户:密码@127.0.0.1:5432/数据库名
```

任务与知识库位于同一个 PostgreSQL 数据库，但使用不同数据表。

### 16.1 `processing_jobs`

保存：

- 任务 ID。
- 声源 ID。
- 音频绝对路径。
- 任务状态。
- 转写文本。
- 分析 JSON。
- 错误信息。
- 音频元数据。
- 采集、创建和更新时间。

保存使用 UPSERT。同一任务后续状态变化时，会更新状态、转写、分析结果、错误和更新时间。

### 16.2 `knowledge_chunks`

保存：

- 分块 ID。
- 原文档路径。
- 文档 checksum。
- 分块序号。
- 文本内容。
- Embedding 模型名称。
- JSON 格式向量。
- 创建时间。

### 16.3 PostgreSQL 数据类型与索引

任务分析和音频元数据使用 JSONB，时间字段使用 `TIMESTAMPTZ`。知识向量使用
`vector(1024)`，并创建 HNSW 余弦索引。事务、并发访问和崩溃恢复由 PostgreSQL 服务负责。

## 17. 配置系统

`app/config.py` 会加载项目根目录的 `.env`，但不会覆盖系统中已经存在的环境变量。

### 17.1 数据路径

```text
LISTENING_DATA_DIR
LISTENING_INBOX_DIR
LISTENING_KNOWLEDGE_DIR
LISTENING_DATABASE_URL
LISTENING_EMBEDDING_DIMENSIONS
```

### 17.2 ASR

```text
LISTENING_ASR_MODEL_PATH
LISTENING_ASR_DEVICE
```

### 17.3 LLM 和 Embedding

```text
LISTENING_LLM_MODE
LISTENING_OLLAMA_BASE_URL
LISTENING_LLM_BASE_URL
LISTENING_LLM_MODEL
LISTENING_LLM_API_KEY
LISTENING_EMBEDDING_MODEL
```

### 17.4 Reranker

```text
LISTENING_RERANKER_MODE
LISTENING_XINFERENCE_BASE_URL
LISTENING_XINFERENCE_RERANKER_MODEL
LISTENING_XINFERENCE_API_KEY
LISTENING_RERANKER_MODEL_PATH
LISTENING_RERANKER_DEVICE
```

### 17.5 RAG 参数

```text
LISTENING_RAG_TOP_K=5
LISTENING_RAG_CANDIDATE_K=20
LISTENING_RAG_MIN_SCORE=0.35
LISTENING_RAG_VECTOR_WEIGHT=0.8
LISTENING_RAG_CHUNK_SIZE=800
LISTENING_RAG_CHUNK_OVERLAP=120
```

`Settings` 初始化时会校验模式值和数值范围，避免错误配置延迟到任务处理中才暴露。

## 18. 测试

项目测试分为两组。

### 18.1 `tests/test_core.py`

覆盖：

- SenseVoice 默认模型和缺失模型处理。
- 语言参数校验。
- 转写结果和标签清理。
- 录音配置校验。
- RAG 配置校验。
- CLI 错误码。
- 录音设备列表命令。

### 18.2 `tests/test_framework.py`

使用 Fake 组件覆盖：

- 知识文档导入和检索。
- 多声源目录识别。
- Pipeline 状态流转和持久化。
- 禁用 LLM 时的行为。
- 结构化分析解析。
- 错误字段类型处理。
- Embedding 返回数量异常。
- Reranker 自动降级与强制失败。
- Xinference 分数顺序恢复。

测试重点是业务流程、模块边界和异常处理，不用于衡量真实模型识别或分析精度。

执行全部测试：

```bash
uv run --locked python -m unittest discover -s tests -v
```

## 19. 部署模板

`deploy/com.company.listening-agent.plist.example` 是 macOS `launchd` 模板，计划常驻运行：

```bash
python main.py worker
```

模板配置了：

- 启动时运行。
- 进程退出后保持运行。
- 项目工作目录。
- 模型和服务环境变量。
- 标准输出和错误日志。

模板中的 `/opt/listening-agent` 需要在正式部署时替换为目标机器上的真实路径。Xinference 自身的常驻服务目前也需要另行配置。

## 20. 当前完成情况

已经实现：

- 本地音频文件处理。
- 麦克风固定时长录音。
- 按静音自动断句。
- SenseVoice 本地转写。
- Ollama Embedding。
- PostgreSQL 17 + pgvector RAG。
- Xinference 和本地 Reranker。
- Ollama 或 OpenAI-compatible 分析。
- 结构化管理报告。
- 任务状态和结果持久化。
- Worker 收件目录扫描。
- 全天班次父任务、静音边界重叠分片、边界文本去重和班次汇总。
- PostgreSQL 租约队列、进程重启恢复和已完成分片跳过。
- 估算句级时间定位、原音回放及风险确认/驳回/申诉。
- 七天原音、90 天转写、365 天报告分层留存与删除审计。
- 存储容量、班次进度、人工复核和清理预览管理界面。
- CLI 和自动化测试。

## 21. 当前限制

1. `record` 和 `listen` 只输出转写，没有进入 RAG、LLM 和任务持久化流程。
2. Worker 串行处理文件，尚未实现真正的多路并发。
3. 普通 inbox Worker 已支持有限重试，但尚未实现指数退避和重试时间持久化；班次队列已持久化租约与尝试次数。
4. Worker 不会自动归档成功录音或隔离超过最大尝试次数的失败录音。
5. 修改时间稳定窗口只能降低读取未完成录音的概率；硬件端仍需使用 `.part` 和原子发布。
6. 尚未实现说话人分离；本机没有兼容模型，当前不会生成虚假说话人标签。
7. 尚未实现实时流式 ASR。
8. 知识库原文件删除后，旧分块不会自动从数据库删除。
9. 超大规模或超高并发向量检索仍需通过压力测试决定是否引入独立向量数据库。
10. 管理端首版、用户角色、基础审计和分层留存已经实现；强制登录与告警仍待完成。
11. 通用设备签名、续传和补传已实现；具体录音设备厂商协议仍是占位实现。
12. 跨片去重当前只消除完全相同的文本后缀/前缀，ASR 在重叠区产生不同措辞时仍需人工检查。
13. 班次队列可以从进程中断中恢复，但尚未完成真实 8 小时录音的故障注入测试。
14. 句级时间戳由分片内文本比例估算，只用于快速跳转；精确时间戳需要更换或补充支持时间对齐的 ASR 模型。

## 22. 推荐阅读顺序

建议按以下顺序阅读源码：

1. `app/models.py`：理解项目流转的数据。
2. `app/interfaces.py`：理解模块边界。
3. `app/pipeline.py`：理解完整业务流程。
4. `app/factory.py`：理解真实组件如何组装。
5. `app/sessions.py`：理解长录音分片、班次聚合和留存清理。
6. `app/retrieval.py` 与 `app/query_router.py`：理解长录音检索和问答分流。
7. `app/device_security.py` 与 `app/device_uploads.py`：理解设备安全上传边界。
8. `app/adapters/device_client.py`：理解设备端断线恢复与失败补传。
9. `main.py`：理解每条命令如何触发业务。
10. `app/adapters/sensevoice.py`：理解语音识别。
11. `app/adapters/rag.py`：理解知识库和重排。
12. `app/adapters/llm.py`：理解本地模型调用。
13. `app/adapters/database.py`：理解任务持久化。
14. `tests/`：通过 Fake 组件确认各模块预期行为。

掌握这条阅读路径后，再接入真实知识库、录音硬件协议或管理端时，会更容易判断改动应该放在哪一层。
