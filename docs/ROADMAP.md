# TraceAgent 路线图

## P1 后续开发顺序（P1.0 Studio 集成后）

| 阶段 | 已有基础与下一项交付 | 验收方式 |
|---|---|---|
| P1.1 执行隔离 | `ToolRuntime` 的文件方法解析相对路径，`run_command` 在工作区启动宿主 shell，契约 runner 单独启动 pytest 或固定 argv。提取共享执行协议，输入包含 argv 或明确的 shell 模式、cwd、环境允许项、时限、输出和资源上限，输出保留 exit code、超时、流和证据引用。先用 Local Backend 固定兼容行为，再接 Docker Backend。由调用方决定宿主命令审批与网络策略，并记录决定 | 同一可信夹具在两个后端比较结果。以非 root 容器、只写任务目录、只读基础镜像、默认禁网、CPU/内存/PID 配额测试；核查取消和超时后进程树、输出上限及环境变量可见性。模型认证保留在宿主 Provider。评分器使用独立容器和只读原始测试，对导出的 patch 重新评分 |
| P1.2 仓库索引 | `search_code` 提供文本定位，MemoryStore 有实体、关系与项目内 FTS5/BM25 检索。为同一 SQLite 库增加按项目、相对路径、文件哈希、解析器版本索引的源码记录，Python `ast` 提取模块、类、限定函数名、行区间与 import。只有绑定可静态确定时生成调用边，记录解析来源和不确定项 | 增量扫描仅解析新增或变化文件，删除、重命名和语法错误令旧边失效。冻结同名方法、别名导入和动态调用夹具；比较 grep、实体检索、源码与历史联合检索的 Recall@K、MRR、陈旧引用率、索引更新时间及上下文占用 |
| 自适应上下文与失败反馈 | P0.6 版本切换短任务中预算策略累计估算由 58,534 增至 60,356；固定窗口在长日志中丢失关键事实。留出记忆集中仅排序臂仍注入两次陈旧记录。候选策略为短历史延后归档、优先保留失败行与来源、注入前核查版本 | 使用原有固定输入、契约、工具和独立评分，逐项开关，分阶段记录首次有效定位、重复读取、失败后下一次变更、事实保留、实际 Token 及反例。优先跑已有两题配对；首次验收失败后的自主恢复只在自然发生时记录 |
| 真实仓库对照 | 固定 SWE-bench Lite 数据 revision、实例 ID、`base_commit`、镜像 digest 和评分器版本。先用一题已知 patch 校准官方容器评分，再用同一初态分别运行 TraceAgent 和固定版本的 mini-SWE-agent。保存 `instance_id`、`model_name_or_path`、`model_patch` JSONL 与官方结果 | 先通过 P1.1 隔离验收，再另审磁盘/架构与模型预算。两臂锁定模型、可用工具权限、网络、时间、输出及 POST 上限；跨适配器差异单列。独立记录 `resolved`、未应用 patch、构建/基础设施失败和预算停止。本机确认 Docker daemon 为 Linux x86_64，镜像兼容性与官方评分仍待实测。[官方评分](https://www.swebench.com/SWE-bench/guides/evaluation/) · [mini-SWE-agent 入口](https://mini-swe-agent.com/latest/usage/swebench/) |
| 扩展接口 | 已有 `ModelClient`、ToolRouter schema/处理函数、Settings 和 trace 回调。先为需审计的工具增加声明式权限及类型化执行事件；只读 Hook 可订阅已脱敏事件。待出现第二个外部工具或重复任务指令时再试验命名空间、超时、版本化只读 Skills 及受限 MCP 适配器 | 检查未知工具、重名、断线、恶意文本与权限升级，钩子失败与可选组件停用都应保留契约及检查点语义 |

统一真实模型提案使用本机 Magpie 的 `volcengine/doubao-seed-2.1-lite`，诊断题对比全历史/预算策略，登记变更题对比记忆注入/抑制。每臂最多 6 次推理 POST，共 24 次，初始化和预热均为零。失败与重试计入上限，每请求估算输入上限 16,000、输出上限 512。认证失败、线路或计量不符时按现有 pilot 停止。运行前另行批准预算，真实仓库实验另计。[冻结配置](../benchmarks/pilot.json) · [离线结果与评分定义](analysis/P06_EVALUATION.md)

## 历史路线 · 第二轮进度（2026-12-02）

P0.2 中 R2–R5 已完成验证证据失效、跨轮状态延续与事件编号修复，并加入 13 项回归测试；完整套件为 66 passed。R6 的取消时补齐未执行工具调用、R1/R7 的工具与权限问题仍在后续计划，不能把 P0.2 整体标成全部完成。当前 `verified` 不等于任务级正确。下一轮优先设计 Runtime 任务状态机、步骤/工具/时间/Token 执行预算和取消时的工具调用闭合，先用 Mock 固定失败场景，随后再考虑 SQLite checkpoint。详见 [验证门禁](learning/VERIFICATION_GATE.md)、[会话状态](learning/SESSION_AND_RUN_STATE.md)、[事件流](learning/EVENT_STREAM.md)。

更新：2026-12-02。本轮范围是审查、基线、设计和一个 P0 Provider 模块。后续按模块建小分支，每项交付代码、测试、运行记录和中文学习文档，避免一次合并全部平台能力。

| 阶段 | 范围 | 验收标准 | 状态/依赖 |
|---|---|---|---|
| 基线 | 主项目和 Toolkit 审查、两个参考源码/测试/许可检查 | 固定版本、运行结果、模块表、风险与复用依据 | 已完成限定范围；Toolkit 使用公开快照且无自动测试，参考测试非全量 |
| P0.1 | 统一消息契约 + 脚本 Mock Provider | 无网络同契约测试、真实工具/门禁回归、错误恢复、请求快照隔离、可运行示例 | 本轮完成；53 tests passed |
| P0.2 | Verification Gate 与任务状态正确性 | 复现 R2–R6；验证绑定最后变更，跨轮保持未验证状态；取消闭合 tool calls；事件 ID 单调 | 下轮优先；分别小提交 |
| P0.3 | ToolRegistry、schema 校验、权限 | 重名/类型/未知工具拒绝；写入与命令权限；符号链接越界用例 | Web 扩展前完成 R1/R7 |
| P0.4 | usage、执行预算、Context | usage 缺失不计零；步数/工具/耗时/Token 上限；保留 system/目标/完整调用组；摘要可溯源 | 依赖统一 Provider，真实测试显式授权 |
| P0.5 | SQLite 迁移、事件、Checkpoint、记忆一致性 | 旧库升级；故障注入/事务回滚；结果重放不重复副作用；unknown 操作不自动重跑；L0–L3 来源一致 | 依赖稳定任务/工具契约 |
| P1.1 | MCP 与 Skills | 发现/调用/关闭、工具命名空间和权限；Skills 元数据与按需加载记录；错误/断线测试 | 不直接引入 Toolkit 原型 |
| P1.2 | 多文件修复 + Docker | 固定多文件失败 fixture；测试失败后再修复；环境资源限制/取消/输出上限 | 单 Agent 先验收；执行隔离单独集成测试 |
| P1.3 | FastAPI、SSE、Web 轨迹 | run API、鉴权、单调游标、断线补发、diff/验证证据；服务重启可查询 | 依赖持久事件；取代现有轮询需兼容 UI |
| P2.1 | Coding Benchmark 与消融 | 冻结任务/源码/评分器/模型配置，Context/Memory/Verification/Checkpoint 对照；报告成功率、错误完成率、成本、耗时、调用数 | 区分 Mock 工程验证与模型能力评测 |
| P2.2 | CI、部署和演示 | Linux/Windows 默认无网络测试；真实调用独立 opt-in；可复现安装、演示录像和失败案例 | 不自动推送或部署 |
| 后续评估 | Multi-Agent / Kernel Agent | 单 Agent 基线稳定后证明新增能力有收益；Kernel 另验数值精度、GPU 预算与性能 | 本轮不实现 |

每项学习文档必须覆盖九项：实际问题、原理、数据结构/接口、源码与调用链、方案取舍、最小示例、实际测试、限制、面试问答。下一模块开工前先写失败用例及验收条件；不把本轮发现的缺陷列为已修复。第三方直接复用仍需核实授权，见 [参考对照](analysis/REFERENCE_COMPARISON.md)。

入口：[当前审查](analysis/CURRENT_AUDIT.md)、[架构设计](architecture/TRACEAGENT_DESIGN.md)、[运行记录](analysis/VALIDATION.md)、[Provider 学习](learning/MOCK_PROVIDER.md)。
