# TraceAgent 路线图

## 第二轮进度（2026-12-02）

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
