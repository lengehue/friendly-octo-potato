# Listening Agent 架构

## 当前边界

```text
录音硬件/音频文件
        │ 设备注册表（设备→员工）/ Ed25519 签名 / 可续传上传 / 厂商适配器
        ▼
全天班次 ──► PostgreSQL 租约队列 ──► 静音边界/重叠 FLAC 分片 ──► 去重与句级定位
        │
        ├──► 原始录音七天留存 / 分片成功后立即删除
        └──► 风险线索 ──► 原音回放 ──► 确认/驳回/申诉

  AudioItem 标准事件
        ▼
FunASR / SenseVoiceSmall ──► 转写文本 ──► BGE-M3 / PostgreSQL pgvector
                                           │ 可选 BGE reranker
                                           ▼
                                  本地大模型分析接口
                                           │
                    ┌──────────────────────┼──────────────────────┐
                    ▼                      ▼                      ▼
                销售/飞单              采购风险               流程堵点

全过程状态、转写和分析结果 ──► PostgreSQL 17

Streamlit 管理端 ──HTTP──► FastAPI ──► 既有 factory / pipeline / repository

交互问题 ──► 意图路由 ──┬──► 业务任务/班次/设备/复核表
                         ├──► 企业知识：向量 + 关键词 + 阈值 + Reranker
                         └──► 通用知识：本地通用模型
```

`app/interfaces.py` 定义稳定接口，`app/adapters/` 放具体技术实现。
后续更换录音设备、向量库、Embedding 模型或本地大模型时，不需要改动处理流水线。

## 目录职责

| 目录 | 职责 |
| --- | --- |
| `main.py` | 项目唯一程序入口，统一启动 CLI、FastAPI 或 Streamlit |
| `app/api.py` | 管理端 HTTP 边界、上传校验和脱敏系统信息 |
| `app/dashboard.py` | Streamlit 管理工作台 |
| `app/device_security.py` | 每设备凭据签发、Ed25519 请求签名、时间戳与 nonce 防重放 |
| `app/device_uploads.py` | 幂等上传会话、偏移校验、整文件摘要校验与原子发布 |
| `app/sessions.py` | 长录音分片、班次聚合、存储统计和留存清理 |
| `app/pipeline.py` | 转写、检索、分段分析的用例编排 |
| `app/retrieval.py` | 从长转写提取有限业务查询，多路召回并去重 |
| `app/query_router.py` | 业务数据、企业知识与通用问题的安全路由和回答策略 |
| `app/models.py` | 任务、音频、知识命中和分析结果模型 |
| `app/interfaces.py` | 各模块之间的稳定接口 |
| `app/adapters/` | 麦克风、硬件入口、FunASR、LLM、RAG、PostgreSQL 适配器 |
| `config/` | 设备等部署配置示例 |
| `deploy/` | Mac Studio launchd 服务模板 |
| `data/inbox/<source-id>/` | 目录协议入口，可同时区分多个声源 |
| `data/recordings/<employee-or-device-id>/` | 班次原始录音；与普通 Worker 扫描目录隔离 |
| `data/staging/<session-id>/` | 临时 FLAC 分片；成功后立即删除，异常残留最多保留 24 小时 |
| `data/device-uploads/` | 设备断点续传 `.part` 文件；默认 24 小时过期 |
| `data/knowledge/` | 未来交付后放入的知识库原始文档 |

`recording_devices` 保存设备与员工的稳定绑定，`recording_sessions.device_id` 保存每次班次录音的
实际来源。该绑定只表达录音归属，不声明录音中每句话都是绑定员工所说。

## 已留出的替换点

- 录音协议：实现 `AudioSource.poll()`，将厂商录音归一化为 `AudioItem`。
- 多设备网关：通用登记、签名心跳、幂等断点续传和失败补传已实现；厂商适配器在设备文件关闭后
  写入 `DeviceOutbox`，并统一进入现有班次队列。
- RAG：当前使用 Ollama `bge-m3:latest`、PostgreSQL 17 和 pgvector HNSW，并合并关键词候选、
  置信度阈值和可选 Reranker。
- 重排：默认探测本机 Xinference `127.0.0.1:9997` 的 `bge-reranker-v2-m3`；
  `auto` 模式在启动失败或运行中请求失败时自动保留向量召回结果，也可切换为直接加载本地模型目录。
- 本地模型：当前使用 Ollama `qwen3.8:27b-mlx`，也保留 OpenAI-compatible HTTP API。
- 分析规则：系统提示词集中在 `app/pipeline.py`，后续可版本化并增加不同岗位模板。
- 输出系统：目前落 PostgreSQL；BI、告警和管理驾驶舱可作为新的输出适配器增加。
- 管理端：FastAPI 只负责编排现有服务，Streamlit 只通过 HTTP 调用 API，不直接连接数据库。

## 当前可靠性约束

- 任务表和知识片段表位于 PostgreSQL 17；JSON 使用 JSONB，向量使用 `vector(1024)`。
- pgvector 使用 HNSW 余弦索引在数据库端完成候选召回，不再全量读取向量到应用内存。
- Worker 默认等待文件最后修改时间超过两秒，再计算 SHA-256 并开始处理；硬件适配器应以
  `.part` 暂存并使用 `app.audio_files.publish_staged_audio()` 在同一文件系统中原子发布。
- Worker 按音频绝对路径和内容哈希联合去重，同一路径内容变化后会作为新录音处理；
  失败内容默认最多尝试三次。
- Embedding 和 Reranker 的返回数量会在写入或排序前校验，避免静默丢失知识片段。
- 查询先路由再访问数据源；企业知识无可靠命中时拒答，不回退到通用模型生成内部规则。
- 长录音最多选择 6 个高业务相关片段检索，避免整段转写形成单个主题发散的查询向量。
- 大模型结构化结果会校验字段类型；不符合约定的响应保留为 `unstructured`，便于审计和后续重试。
- Worker 每小时执行一次留存清理；班次原始录音和普通任务录音默认保留 7 天。
- 清理器只删除受管目录中的文件，并持久化删除时间、字节数、哈希和原因。
- 班次任务使用 PostgreSQL 行锁和租约领取；API/Worker 重启后可重新领取中断任务，并跳过已完成分片。
- 设备请求使用独立 Ed25519 私钥、请求体 SHA-256、时间戳和 nonce；服务端只保存公钥与凭据哈希。
- 设备本地 outbox 记录录音哈希、服务端 upload id、偏移、尝试次数和下次重试时间；重启后可继续补传。
- 单设备默认最多同时打开 2 个上传任务，单分片 32 MiB，整文件 3 GiB，并预留 10 GiB 磁盘安全空间。
- 班次切点优先贴近静音中点，相邻片段保留可配置重叠，合并时消除完全相同的边界文本。
- 句级时间当前由分片内文本比例估算并标记 `estimated`；精确时间戳与说话人分离等待兼容本地模型。
- 转写、报告拥有独立留存周期；待复核与申诉记录受留存保护。
- 管理服务默认绑定 loopback；设备认证可从 `optional` 渐进切至 `required`，对外开放前仍需补齐管理端会话、限速和 TLS。
- 默认允许登记 50 台逻辑设备，但 Worker/ASR 当前串行；50 路同时上传、实时流和全天吞吐尚未验收。
- 设备安全删除仅允许本机管理请求，并在同一数据库事务中确认不存在班次和上传历史；有历史的设备只能停用。

## 生产化前仍需确认

1. 录音设备品牌、型号、文件导出协议，以及是由网关推送还是服务端通过厂商 SDK 拉取。
2. 是否需要实时流式识别，还是设备生成完整录音后批处理。
3. Mac Studio 的芯片、统一内存和磁盘规格，用于确定 ASR/LLM 并发度。
4. Mac Studio 上最终使用的模型量化版本与并发数；当前不包含任何 4090 方案。
5. 录音是否需要静态加密，以及 90/365 天文本与报告默认周期是否满足合规要求。
6. 知识库将来的文件类型、中文 Embedding 模型及更新策略。
