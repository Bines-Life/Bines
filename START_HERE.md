# 项目启动说明（Docker 优先，宿主机兜底）

QQ 与记忆链路默认使用 Docker；桌面显示、视觉、听觉和桌面 Thinking 仍在宿主机运行。

## 一键安装

首次运行 `python install.py` 安装全部 6 组环境并构建 Docker launcher 镜像；只使用 QQ 可运行 `python install.py --profile chatbot`。需要同时构建 Docker thinking 镜像时加 `--docker-full`。Windows 可双击 `install.bat`，macOS 可双击 `install.command`。

安装器自动寻找或下载兼容 Python、创建/复用虚拟环境、安装并检查依赖，保留原 `.env` 和记忆。macOS/Windows 缺少 Docker Desktop 时会自动下载安装并触发一次系统授权，首次协议仍由用户在 Docker 窗口确认；使用外部 NapCat 时可加 `--skip-docker`。系统音视频库可加 `--system` 通过已有包管理器安装。部分失败可用 `--only visual hearing` 单独重试；完整说明见 [依赖安装](docs/INSTALL.md)。

## 一个启动入口

```bash
python bines.py
```

默认使用 Docker 启动 QQ 链路和记忆服务；完整模式再启动宿主机的桌面模块并打开管理页。只运行 QQ：

```bash
python bines.py --profile chatbot
```

强制回到纯宿主机模式（不启动 Docker）：

```bash
python bines.py --host
python bines.py --host --profile chatbot
```

`python bines.py --profile chatbot` 会启动 NapCat、Memory Server、ChatBot、QQ Thinking、Memory Worker，只有源码内容或构建参数变化时才构建镜像。构建后按 4 GB 目标回收专用构建缓存并停止构建器，保留近期依赖层，避免每次改源码都重新下载 Torch；Ctrl+C 删除本次启动的容器及其日志，清理 Bines 旧镜像，保留记忆、登录数据、模型、当前镜像和构建缓存。启动失败时，会先将失败服务的状态、退出码、健康检查和筛选后的错误日志保存到 `logs/docker-startup-*.log`，再清理容器；诊断文件仅当前用户可读写，并过滤常见凭据与普通对话输出。扫码提示会在等待依赖前显示，首次登录二维码在容器日志中：

```bash
docker compose --env-file deploy/napcat/.env -f deploy/docker/compose.yaml logs -f napcat
```

已有外部 NapCat 时使用 `--external-napcat`，会走宿主机模式。仅打开管理器、不自动启动服务使用 `--manager-only`。

按 Ctrl+C 会清理本次启动的宿主服务和容器；已经在外部运行的容器不受影响。强制结束进程可能跳过退出清理，此时运行 `python bines.py --docker-down` 可停止并清理整个 Bines Docker 项目，同时保留记忆和当前镜像。每个容器的 Docker 日志按 10 MB × 3 个文件轮转。Windows Docker/WSL 虚拟磁盘删除文件后可能不会立即缩小，Docker 可复用其中释放的空间；这和容器未删除是两回事。

单独在管理页启动 Thinking 会自动补启其依赖，停止前置服务会先停止依赖它的服务。状态显示“启动中 / 已就绪 / 依赖阻塞 / 失败”，失败原因和日志保留。

Memory Server 在两种模式都会启动并统一持有 SQLite 和 Chroma 向量索引，ChatBot 通过网关使用同一套 RAG；只有 `--host` 且本机 Memory Server 未运行时才退回网关内置的词面检索。完整模式另有 RAG Web。唱歌流水线收到唱歌请求时才运行。

## QQ / 纯 ChatBot

NapCat 由 Docker 隔离运行。首次启动：

```bash
python install.py --profile chatbot
```

设置 `.env` 中的 `DEEPSEEK_API_KEY` 和 `BINES_OWNER_QQ_IDS=主人QQ号`，再启动：

```bash
python bines.py --profile chatbot
```

默认 Docker 模式运行 NapCat、Memory Server、ChatBot、QQ Thinking 和独立 Memory Worker。Memory Server 使用 SQLite、Chroma 向量检索和中文关键词匹配，QQ Thinking 经鉴权 HTTP 网关读写同一套记忆；不会启动桌面摄像头、麦克风、语音或屏幕模块。Memory Worker 负责动态状态、摘要、长期事实和日记，避免占用对话进程。`--host --profile chatbot` 且没有 Memory Server 时，才使用网关内置词面检索。首次登录二维码打印在 `python3 napcat.py logs` 的容器日志中；`http://127.0.0.1:6099` 是需要 WebUI token 的管理页，可用 `python3 napcat.py webui` 自动携带 token 打开。令牌位于 `deploy/napcat/.env`，已有配置保持原样。旧 `start_modules.py` 仍兼容同样参数。

停止服务后，旧 JSON 和 Chroma 记忆可导入新版库；原文件保留，重复执行不会重复写入：

```bash
python -m chatBot.migrate_memory
```

主人私聊与桌面共享记忆；其他私聊独立；群聊只能读取当前群公开记录，个人状态按群和用户分别保存。默认只回复私聊、群内 @机器人和引用机器人消息；`BINES_QQ_GROUP_REPLY=all` 可启用群内全部消息回复。通知、撤回和请求保留原事件，不自动审批。

自主意愿默认每分钟获得一次取舍机会，独立思考不要求对话闲置；正在处理的真人消息仍优先。最近 15 分钟的主人对话可在回复结束 20 秒后自然接续，普通回复中也允许表达自己的感受、好奇点或相关新话题。是否开口由模型根据具体内容决定；未回复的主动消息仍有两小时冷却，免打扰、忙碌和安静时段仍有效。可通过 `.env.example` 中的 `BINES_PROACTIVE_FOLLOWUP_DELAY`、`BINES_PROACTIVE_FOLLOWUP_WINDOW` 和 `BINES_PROACTIVE_DECISION_INTERVAL` 调整节奏。

网站浏览器保留各平台的登录目录，启动时连接同一目录下仍存活的 Chrome for Testing。仅有旧 `DevToolsActivePort` 文件、对应进程已经退出时，可正常重新打开；真实窗口无响应时暂停操作，避免重复开窗。浏览器桥就绪仅表示通信可用，具体页面打开和读取结果以网站工具回执为准。

`python napcat.py status|logs|down|update` 管理容器；`down` 保留数据。媒体宿主目录 `deploy/napcat/data/media` 在容器中为 `/bines-media`。完整能力使用 `napcat_discover` + `napcat_call`，支持所有运行中 NapCat action；`napcat_events` 查看请求原始 flag，`napcat_operation` 查询发送回执。结果不确定的写操作不自动重发。

全部 API 暴露检查：本机与显式绑定主人（含群聊）的技能提示词包含 NapCatDocs 4.18.38 的 **178 个 API 索引**；`napcat_discover()` 返回完整目录，指定 `action` 返回参数和响应 schema。项目附带完整官方文档，即使缺少 WebUI token 也可以查询。`napcat_catalog()` 返回文档数量、当前身份允许数量、连接状态和运行时目录差异；`runtime_supported=null` 表示未确认，不能当作 QQ 已支持。配置 WebUI token 后自动合并运行时新增接口。普通 QQ 会话继续限制为当前会话的 14 个 API。主人在群聊可操作完整 QQ 账号能力，但记忆只读取本群，网站与外部 MCP 仍只允许本机和主人私聊。

NapCat MCP 列出 **178 个独立 API 工具及 4 个通用工具**，每个独立工具的 `params` 为该 API 的参数 schema；以点号开头的 API 自动映射为合法 MCP 工具名，原始 action 保存在工具 `_meta.napcat_action`。官方目录可使用 `python -m chatBot.update_catalog 版本号` 更新，生成来源与内容哈希 manifest。更新后重启进程使模型索引和目录缓存生效。

常用消息使用 `napcat_send`：支持私聊、群聊、`reply_to` 引用回复，以及 `text`、`image`、`face`、`mface` 消息段。图文要放在同一个消息段数组中一次发送，成功返回一个 message_id；自定义图片表情使用 `image.data.sub_type=1`。收藏表情可用 `napcat_send_custom_face(index=0, text="正文")` 携带文本；只发送媒体后仍可补充最终文字，已经发送的相同正文不会重复发送。多选消息使用 `napcat_forward(message_ids=[...])` 按列表顺序合并转发，成功后不会再自动补发重复文字。

普通用户可发送当前会话的图片、base64 图片或 `deploy/napcat/data/media/public/` 公开素材（容器路径 `/bines-media/public/`）；只能引用和转发当前会话中未撤回的消息。本机与显式绑定主人可按请求跨会话发送。上述参数已对照 [NapCatDocs 4.18.38](https://github.com/NapNeko/NapCatDocs/blob/main/src/api/4.18.38/openapi.json) 和 NapCat 消息处理源码核验；接口可调用不代表每个 QQ 账号、客户端或所有 API 已完成实机验证。

NapCat MCP：`python -m chatBot.mcp_server`，通过 stdio 连接；先启动网关。其他 MCP 将 `mcp.servers.example.json` 复制为 `mcp.servers.json`，启用相应配置，再用 `mcp_discover/mcp_call` 发现和调用。只有本机与主人私聊可调用外部 MCP。Ark 现有适配继续保留。

协议模拟回归（不连接真实 QQ）：`python -m unittest verification.napcat_integration verification.napcat_api_exposure -v`。暴露检查遍历全部 178 个 API，验证模型索引、Skill 调度、网关参数传递、MCP schema 和真实 stdio 客户端。该检查不证明 QQ 业务执行成功，真实部署与 QQ API 尚需实机核验。

### ChatBot 分身

```bash
python bines.py --profile chatbot --mode clone
```

普通 ChatBot 也可用 `python bines.py --chatbot` 启动，使用 `thingking/persona/persona.yaml` 的碧波人格。分身使用 `thingking/persona/persona_clone.yaml` 的茉莉人格，独立积累对话、记忆和状态。它使用 `bines-clone` Docker 项目，持久化文件放在 `.tools/chatbot-clone/`，网关、Redis 和 Qdrant 也各有独立的 Docker 卷。分身可以和主实例同时运行，需要用另一个 QQ 账号扫码登录。

- 查看分身扫码日志：`python napcat.py logs --mode clone`
- 打开分身 NapCat 管理页：`python napcat.py webui --mode clone`
- 查看分身记忆和状态：[http://127.0.0.1:15001](http://127.0.0.1:15001)
- 停止分身：按 `Ctrl+C`，或运行 `python bines.py --profile chatbot --mode clone --docker-down`。重启时保留分身数据。

分身需要 Docker Compose 2.24.4 或更高版本，不能与 `--host` 或 `--external-napcat` 一起使用。主实例的浏览器会话和外部 MCP 配置不会挂载到分身。修改分身人格文件后，重新启动分身即可生效。

### 重置 ChatBot 记忆与状态

先按 `Ctrl+C` 退出目标实例。如果还有残留容器，用同一实例的 `--docker-down` 清理，然后运行：

```bash
python bines.py --profile chatbot --mode clone --reset-memory  # 茉莉，确认时输入 bines-clone
python bines.py --profile chatbot --reset-memory               # 碧波，确认时输入 bines
```

该命令用于本机 Docker 部署，会永久清空目标实例的对话、记忆、日记、关系、自主活动状态、待处理任务和索引，以及实例记忆目录里的历史备份。重启后从当前人格和默认状态开始，也不会自动导入内置语感语料。人格 YAML、QQ 登录、部署配置和另一个实例的数据不受影响。碧波的桌面模式共用主实例记忆，重置碧波前也要退出桌面服务。

如果重置中断，重新运行同一条重置命令；完成前启动器会阻止该实例启动。

## 日常启动

从管理页或记忆库点击 **设置与控制**，也可直接打开 [宿主机控制中心](http://127.0.0.1:5000/control) 或 [记忆服务控制中心](http://127.0.0.1:5001/control)。端口可在配置中调整。

- **环境配置**支持按名称搜索、修改、替换密钥和恢复默认。页面分别显示磁盘配置与管理器当前进程的信息。保存后需重启使用该配置的服务，Docker 环境需重新创建对应容器。配置目录、环境文件路径和容器部署标记由启动环境指定，在页面中只读。
- **人格与能力**可编辑人格、MCP 服务、技能开关和实时屏幕设置。MCP 凭据占位符可原样保留。Docker 启动器会在下次运行 `python bines.py` 时重新挂载更新后的 MCP 文件，并按需重建包含人格或技能的镜像。自定义 MCP 文件如放在 Docker 构建目录内，应将其路径加入 `.dockerignore`。
- **运行状态**可按作用域修改动态记忆和已有扩展字段，调节生命节律和自主活动，查看调度、重试符合条件的失败任务，以及重建索引。多个窗口编辑同一份配置或动态记忆时，较早版本的保存请求会提示冲突。
- **宿主服务**可查看进程、日志，启停模块，修改在线状态和游戏模式，并应用已保存的屏幕配置。记忆服务入口提供通往宿主机的链接。服务在线情况、历史用量和队列计数由运行结果生成，在状态总览中查看。

统一状态与记忆迁移入口：在管理页点击“Bines 状态与记忆迁移”，或访问 `http://127.0.0.1:5001/status`（需要 RAG Web）。可汇总服务、QQ、记忆、后台任务与模型用量，并下载/校验完整记忆包。跨机器迁移步骤和备份范围见 [记忆导出与迁移](docs/MEMORY_PORTABILITY.md)。

1. 运行 `python bines.py`，或双击本机启动脚本；服务会自动启动。
2. 管理页 `http://127.0.0.1:5000` 展示依赖就绪状态与失败原因，无需记忆服务启动顺序。
3. 需要管理记忆时，在服务列表中单独启动 **RAG Web**，访问 `http://127.0.0.1:5001`。
4. 完整模式的本机 GPT-SoVITS 可通过 `.env` 的 `GPT_SOVITS_DIR` 自动启动；它缺失时不会被伪装成已配置服务。使用远程 TTS 时配置 `BINES_TTS_URL`。

管理页直接从本机打开后自动取得 24 小时会话；跨站页面和未鉴权 API 请求会被拒绝。远程管理需显式配置 `BINES_ADMIN_ALLOWED_HOSTS` 并携带 `Authorization: Bearer <BINES_ADMIN_TOKEN>`。未设置凭据时会在记忆数据目录生成 `admin.token` 与 `memory-rpc.token`，无需手工复制到前端。Memory RPC 默认只监听本机；跨机器连接必须给服务与客户端配置相同的 `BINES_MEMORY_RPC_TOKEN`，修改凭据后一起重启相关进程。

Docker 启动探针验证记忆 RPC、网关事件消费线程、QQ worker 心跳、后台记忆线程和管理 API。网关与 QQ Thinking 分别使用 `gateway-ready`、`qq-thinking-ready`，允许等待 NapCat 扫码登录；服务就绪不代表 QQ 已连接。`python -m common.healthcheck <组件>` 可单独诊断，`gateway`、`qq-thinking` 额外要求 NapCat 已连接，其余组件为 `memory`、`memory-worker`、`admin`；worker 探针应在对应容器内执行。

停止时在管理页点击“停止所有服务”，再关闭管理器。日志和服务状态都在管理页查看。

## 启动顺序

服务定义集中在根目录 `process_registry.py`。管理器按依赖启动：

```mermaid
flowchart TD
    A[统一启动器] --> Q[NapCat Docker → ChatBot 网关 → QQ Thinking]
    Q --> W[Memory Worker：动态状态 / 摘要 / 事实 / 日记]
    A --> C[ZMQ Bus]
    C --> D[Classification / Display / Speaking / Visual / Hearing]
    A --> M[Memory Server：SQLite + Chroma RAG]
    M --> Q
    M --> T
    D --> T[桌面 Thinking]
    T --> B[Bored Detector]
    M -.按需.-> R[RAG Web 记忆管理]
```

依赖由 `process_registry.py` 定义，执行与就绪检查由 `service_supervisor.py` 统一负责。模块标记只对本次启动 token 有效，避免把旧状态当成就绪。QQ 链路独立启动，不等待 Visual/Hearing 模型。管理方式不再使用 Classification 的一次性启动消息，Thinking 重启不会卡在旧握手上。

备用控制台模式：

```powershell
python bines.py --console
```

控制台与 Web 使用相同调度；Ctrl+C 会清理子进程。普通服务等待就绪 120 秒，Visual/Hearing/Memory Server 600 秒，可在 `.env` 用 `BINES_STARTUP_TIMEOUT` 覆盖。

## 记忆系统与人格

- 无论完整模式还是纯 QQ 模式，**RAG Server** 都独占 `thingking/memory_data/memory.db` 和 `index/`（可重建的 Chroma 索引），桌面客户端直接使用 `5560`；QQ 客户端经 ChatBot 网关转发到同一个 RAG Server。Docker 中 ChatBot 显式使用 `BINES_MEMORY_BACKEND=remote`，即使 Memory Server 仍在加载模型也不会回退到内置检索，避免两个进程同时写同一个库；启动最多等待 `BINES_MEMORY_READY_TIMEOUT`（默认 300 秒）。`--host --profile chatbot` 且本机没有 RAG Server 时才使用内置词面检索。
- QQ 原始消息、事件队列和发送回执保存在独立的 `gateway.db`，提交成功后同步到记忆库。Docker 中该数据库位于独立命名卷 `bines-gateway`（`BINES_GATEWAY_DIR=/app/gateway_data`），避免多个容器在 macOS bind mount 上并发访问 SQLite 导致 Bus error；宿主机模式仍默认放在 `thingking/memory_data`。启动时自动识别旧 NapCat `memory.db` 的表结构并迁移到 `gateway.db`，不会覆盖新版库；同步可恢复且去重。
- 自主意图状态（冷却、权重、兴趣、待执行意图、活动进度、桌面交接和主人暂停控制）在 Docker 模式使用 Redis，数据保存在独立的 `bines-autonomy` 卷，启用 AOF 与逐次同步。启动器自动生成私有凭据并迁移旧 `proactive_sessions` 和 JSON 文件；旧资料保留但不再写入。QQ 事件与回执继续使用 `gateway.db` 的事务。Redis 不可用时暂停自主调度，恢复后重新加载；不会静默切换后端或重放不确定操作。
- Redis 宿主端口默认为 `127.0.0.1:6380`，容器内为 `redis:6379`。完整 Docker 模式下宿主桌面调度也连接此 Redis。纯 `--host` 模式未配置时使用 SQLite 数据库；可通过 `BINES_AUTONOMY_BACKEND=redis` 和 `BINES_AUTONOMY_REDIS_URL` 指定 Redis。直接使用 Compose 前先运行 `python -m common.autonomy_store` 准备配置，并将 `BINES_UID` / `BINES_GID` 设置为数据文件的属主；统一启动器自动完成这些步骤。
- QQ 自主门控日志分别显示“自主任务执行中”“自主任务待执行”“用户消息待处理”“QQ 连接断开”；同时有多种阻塞时保留队列数量和持续时间，只有状态变化才再次打印。
- 自主意图生成与执行使用独立时钟：执行某个活动时仍可产生其他目标，最多保存 8 个待执行意图；执行通道空闲后，新目标与未完成活动在批次边界轮流获得机会。暂停、人工验证和不确定回执只保留对应目标的障碍。模型本轮没有新目标使用 `review`，仅等联系使用 `contact`，明确整体休息才使用 `all`；主人暂停/停止、安静时段、联系权限和回执保护仍生效。
- 本机与 `BINES_OWNER_QQ_IDS` 显式绑定的主人私聊共享 owner 记忆和状态；其他私聊按机器人账号与用户隔离，群聊按账号与群号隔离，个人状态再按发言人区分。群管理员角色不赋予主人身份。
- 独立的 Memory Worker 为每条真实新消息更新动态状态。普通问候、记忆查询和假设不改变好感度，明确的情感事件才使用小幅增量。任务完成和写库在同一事务中提交，重试不会重复加分。撤回消息会取消对应的状态更新。同一消息调用 `update_status` 时，手动更新的字段优先，后台仍会提取其余信息，例如约定。群聊个人状态按群和用户分别保存。
- 记忆召回采用“原始事件＋派生检索键”：`messages`/`memories` 保存原文，`retrieval_keys` 保存可重建的片段、上下文、实体和关键词；中文 FTS5 与向量通道分别排名，再用 RRF 融合并按主题覆盖重排。每个结果带 `evidence`，优先回指原始消息；只有找不到原文的旧数据才标记为摘要或旧版记忆。`BINES_MEMORY_CANDIDATES` 控制候选数，`BINES_MEMORY_RERANKER` 可挂载本地 CrossEncoder。
- 动态状态保留 `state_history`，单值事实保留 `fact_versions`（主体、谓词、值、有效期、来源）。普通查询只返回当前有效版本，明确问“以前/当时/变化”时可读带时间标记的历史；“为什么”本身不会打开历史查询。状态更新按来源消息顺序生效，旧任务重试不能覆盖新状态。当前状态仍直接注入提示词，不把“现在的好感度/物品”变成概率检索。
- 召回质量用私有标注集评测：`verification/memory_retrieval_eval.py`。基线（旧实现）28 题 Evidence Recall@10 为 40.48%、MRR 0.2722；2026-10-22 的混合检索版本在同一批题上为 80.95%、MRR 0.6611，多证据全召回 4/6，延迟 P50 约 18 ms（词面模式）。无答案样本仍有误报，答案正确率未用 LLM 评测，不能把检索指标当成回答正确率。这组历史数字未代表后续改动的真实语料效果，详见 [评测说明](docs/MEMORY_EVALUATION.md)。
- 摘要、长期事实提取和每日日记也由 Memory Worker 统一处理所有渠道，任务状态记在 SQLite，失败会重试。除累计触发外，短会话空闲 30 分钟（`BINES_MEMORY_IDLE_SUMMARY_SECONDS`）且达到最少条数（`BINES_MEMORY_IDLE_SUMMARY_MIN`）也会生成摘要，避免长期停留在原始消息。后台更新不阻塞 QQ 回复，刚发生的变化可能要等任务完成后才能读到；每次状态任务会调用一次文本模型，可用 `BINES_MEMORY_STATE_UPDATES=false` 关闭自动更新。
- 当前状态、画像、命中证据和近期对话按实际展示片段去重并共享预算；命中长文时展示相关连续片段。`BINES_CONTEXT_MAX_TOKENS`默认65536，是上下文整理目标，兼容原32768配置；每次请求都计算工具声明、调用及回执，可用本地tokenizer计内容token，否则使用明确标注的UTF-8字节上界。历史和工具结果会按目标压缩，完整必需内容超过整理目标只记录诊断；显式设置`BINES_MODEL_CONTEXT_TOKENS`时才校验模型硬窗口并拒绝超限请求。`search_memory`返回有界片段，需要原文时通过`read_memory_source`在当前权限范围内分页读取。
- 向量只维护一套检索键集合，按embedding tokenizer切片，未变化片段复用内容缓存；坏片段逐条隔离，持续新增不会拖住已完成构建的切换。后台采用小批次并优先让查询使用模型，忙碌降级会记录诊断。模型或构建配置指纹变化自动重建，期间全文检索继续可用。同步队列有逐条退避和隔离，前台不排空其他会话积压；任务租约恢复和累计模型调用均有上限。身份绑定变化按来源会话迁移派生数据，混合来源进入重建。配置和边界见 [ChatBot记忆模式](docs/CHATBOT_MEMORY.md)。
- 冷原文保留按需全文检索，精确问题、编号和原话不依赖随机召回；图关联保留绝对强度。曝光不增加权重，核验引用产生有时效的有界奖励。自主探索默认关闭。日记按变更日期增量维护，纠错和身份迁移共用来源依赖索引。
- 人格只在 `thingking/persona/persona.yaml` 中维护，修改后运行 `python thingking/persona/render_doc.py` 更新 `PERSONA.md`。
- 维护命令：`python thingking/memory_admin.py stats | verify | rebuild-index`。离线迁移、校验或重建前停止 RAG Server、ChatBot、QQ Thinking 及其他记忆客户端。迁移快照放在 `legacy_backup/`；`restore-legacy <备份目录>` 可恢复旧文件。
- 测试：`python -m unittest discover -s thingking/tests`；QQ 回归见上面的 verification 命令。

## Python 环境

安装器与启动器共用 `runtime_environments.py` 中的环境路径；`python bines.py` 自动进入 `.venv`：

- `.venv`：管理器、ChatBot、QQ Thinking、Memory Worker（纯 QQ 安装只创建这一组）
- `server/server_venv`：ZMQ Bus、Classification、Display、Speaking
- `visual/envs/runtime_venv`：Visual、本地视频 BVR 音画分析
- `hearing/envs/runtime_venv`：Hearing、BVR 流式识别与声纹
- `thingking/thinking_venv`：RAG Server、按需 RAG Web、Bored Detector、桌面 Thinking、实时屏幕
- `singing/singing_venv`：唱歌分离与混音；so-vits-svc 换声仍使用整合包环境

启动器不在运行时安装依赖；安装和验证统一使用 `python install.py` / `python install.py --check`。兼容环境会复用，不兼容的已有目录会明确报错，安装器不会自动删除。

## 端口与通信

管理器把每个服务（连同 venv 启动器派生的真正解释器）放进 Windows Job Object：在页面上停止服务、关闭管理器窗口或管理器崩溃时，整棵进程树都会被系统结束，不会再留下占端口的残留进程。

启动前管理器会检查服务端口；若已被占用，该服务不会启动，并提示占用者 PID。管理器不会终止这些进程，需要手动结束（以管理员身份启动的残留进程需在管理员终端里执行 `taskkill /PID <pid> /T /F`）。管理器自身端口被占用时 `start_web_manager.bat` 会直接退出，说明已有一个管理器在运行。

所有项目内端口集中在根目录 `config.py` 的 `ZMQ_PORTS` 和 `HTTP_PORTS`，可通过 `BINES_*_PORT` 环境变量覆盖。PUB/SUB 消息统一经过一个本地总线，topic 区分消息类型；REQ/REP 只用于需要请求响应的服务。

- `5000`：模块管理 Web 页面
- `5001`：RAG 记忆 Web 页面
- `5550`：PUB/SUB 总线发布入口
- `5551`：PUB/SUB 总线订阅出口
- `5557`：Visual 请求响应
- `5560`：完整模式 Memory Server 请求响应
- `5570 / 5571`：兼容旧直接启动的就绪/握手端口；统一启动器不使用
- `9880`：GPT-SoVITS TTS HTTP 接口（由 `BINES_TTS_URL` 决定）

GPT-SoVITS 是外部服务；NapCat 由 `napcat.py` 管理 Docker 生命周期。NapCat 使用 `BINES_NAPCAT_WS_URL` 配置 WebSocket 地址，鉴权令牌从 `BINES_NAPCAT_ACCESS_TOKEN` 读取。网关默认 `6102`、WebUI 默认 `6099`。

## 模型与配置

- 文本对话、总结、记忆维护、无聊检测和音乐相关文本任务共用 `DEEPSEEK_API_KEY`、`DEEPSEEK_BASE_URL`、`DEEPSEEK_MODEL`。`deepseek-flash` 默认会先推理再回答，项目通过 `DEEPSEEK_THINKING`（默认 `disabled`）统一关闭，避免短回复类调用被推理耗尽 token 而返回空内容。
- QQ 图片、屏幕、相册、摄像头场景和视频帧统一使用 DeepSeek 视觉模型，默认 `DEEPSEEK_VISION_MODEL=deepseek-flash`，与文本共用 `DEEPSEEK_API_KEY`。Visual 人脸身份识别仍使用 `VISUAL_FACE_MODEL`（默认 `buffalo_l`）；Hearing ASR/声纹与本地视频音轨分析使用固定版本 BVR Python 包，TTS 保持原方案。实时屏幕、浏览器、摄像头和 QQ 视频仍不分析声音，本地视频文件见 [See Now](docs/SEE_NOW.md)。
- `browser_search` 调用 DeepSeek Search API，`web_fetch` 调用 Fetch API，返回来源 URL、标题、日期/摘要或 Markdown 正文。桌面与纯 ChatBot 均可调用，无需 Selenium 或启动 Chrome。旧浏览器实现保留为未注册的兼容参考，失败时不自动回退。
- 技能说明放在 `skills/**/SKILL.md`，Python 动作由 Thinking 的 `SkillRunner` 调度；管理页“本地技能”可启停动作。
- 在项目根目录 `.env` 配置凭据、模型、QQ 身份和连接信息，模板见 `.env.example`。`config.py` 仅保留默认值加载逻辑。QQ、桌面、NapCat 部署、记忆和 MCP 入口均自动加载 `.env`，不受启动时工作目录影响。
- **`.env` 中的值优先于同名系统环境变量**，包括显式空值；文件未指定的项才读取进程环境或代码默认值。修改后重启服务。支持单行引号、行尾注释、`export KEY=value` 和 `${NAME}` 引用；`BINES_ENV_FILE` 可指定独立配置文件用于测试或多实例。示例：

```ini
DEEPSEEK_API_KEY=sk-...
DEEPSEEK_MODEL=deepseek-flash
DEEPSEEK_VISION_MODEL=deepseek-flash
BINES_OWNER_QQ_IDS=你的QQ号
# 按需填写
BINES_NAPCAT_ACCESS_TOKEN=
MOMENTS_UID=
MOMENTS_TOKEN=
TOGGLE_STATUS_TOKEN=
```

不要把真实密钥提交到仓库。

截至 2026-10-20，官方 [Vision 文档](https://api-docs.deepseek.com/guides/vision/) 明确 `deepseek-flash` 支持图文输入；[Search / Fetch 文档](https://api-docs.deepseek.com/guides/search/) 提供 `/v1/tools/search`、`/v1/tools/fetch`，使用同一 API Key。本项目使用独立搜索接口，避免依赖仅 V4 Pro 支持的 Responses `web_search` 工具。Search / Fetch 按请求单独计费，参考官方文档。
