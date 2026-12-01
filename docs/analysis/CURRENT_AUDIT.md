# 当前源码审查与运行基线

## P0 第二轮勘误（2026-12-02）

旧文中 R2–R5 的“待修复”描述记录的是 Provider 分支的历史状态。当前 `fix/p0-runtime-correctness` 已对 R2–R5 做增量修复：`runtime.py` 用文件 SHA-256 快照及受限检查命令的作用域绑定证据；`session.py` 保留跨轮未验证状态并拒绝同一会话并发运行；`ui.py` 的 ID 独立于 500 条缓存长度递增，旧游标明确标记 `gap`。修复前新增 10 个 Runtime 测试中 7 个测试首次执行时已有 6 个失败；事件新增两个边界测试首次执行均失败。修复后完整套件 66 passed（原来 53 passed，新增 13 项）。详见 [运行记录](VALIDATION.md)及三份 [学习文档](../learning/VERIFICATION_GATE.md)。

当前 `verified` 只表示已记录改动文件通过受支持的、证据未过期的检查；语法检查、全量单元测试、任务级验收必须区分。检查命令识别仍有限；进程重启后无 checkpoint，无法恢复证据；快照扫描间发生又恢复的外部变动及不同会话同时使用同一工作区仍需隔离方案。R1/R6–R10 未因此完成。

日期：2026-12-02。主项目基线 `c1aa1a5`，新工作目录从原仓库 fetch 后检出 `feat/p0-mock-provider`，继承原有 35 个提交。原仓库工作树干净。本目录原先是无提交的空仓库，未覆盖已有工程文件。原 Toolkit 本地检出未找到，采用固定公开快照审查，版本和许可记录见 [REFERENCE_COMPARISON.md](REFERENCE_COMPARISON.md)。

## 1. 基线与范围

Windows、CPython 3.13.5、pytest 8.3.4、openai 2.48.0。原项目直接运行 pytest：29 passed、19 setup errors，来自系统 pytest 临时目录权限；独立 --basetemp 后 **48 passed in 3.87s**。Provider 改造后 **53 passed in 6.05s**。测试数不是行覆盖率；未测覆盖率、真实模型效果、长期负载或生产部署。命令见 [VALIDATION.md](VALIDATION.md)。

## 2. 入口和调用链

```text
pyproject.toml: trace-agent → cli.main → bootstrap.create_session
  Settings → OpenAIModelClient + ToolRuntime/ToolRouter + MemoryService
  CLI/REPL 或 ui.serve → AgentSession.send
  retrieve → complete → append assistant → execute tools → RuntimeState.observe
  → append tool observation → next complete → gate → finish_task/TaskReport
```

Agent 是兼容门面。trace-agent-ui 进入 ui.main；本轮 Mock 示例直接构造 Session，无须环境凭据。界面是 ThreadingHTTPServer + 静态 JS，前端每 700ms 拉取 /api/events，并非 FastAPI/SSE。

## 3. 逐模块对照

“已实现基础版”不等于生产可用。Toolkit 路径相对其固定快照。

| 模块 | TraceAgent 证据与状态 | Toolkit 证据与状态 | 决策 |
|---|---|---|---|
| 目录/入口 | src 布局，CLI/REPL/Web，bootstrap 集中装配，已实现 | main.py、backend_main.py；动态导入依赖 cwd，原型 | 保留主入口 |
| Loop | session.py 多步观察、步数停止、取消、错误报告，基础版 | agent.py:run 一轮动作后总结退出，content 优先于调用，原型 | 保留主循环 |
| 生命周期 | 每 turn 新 RuntimeState，内存 session/report | max_step 但正常路径只一轮，无持久 run | 新增状态/预算 |
| Provider | llm.py 原同步 OpenAI；本轮统一 ModelMessage/脚本 Mock | AsyncOpenAI，采样/stream；可选字段和交错流需修复 | 独立契约、后续 usage/异步 |
| Tool Calling | tools.py 六工具、JSON 对象检查和错误观察，基础版 | tool_manager.py 反射 schema、注册；同步工具 await 不匹配 | 独立 registry/校验 |
| 权限 | 文件 resolve/relative_to；shell 无隔离，需修复 | 文件字符串前缀检查，无策略门禁，需修复 | P0 先定义可信本地边界 |
| Context | 持续追加、手动 clear，无限增长 | 消息条数窗口，可拆断调用组/删除 system | Token 预算与成组裁剪 |
| Memory | memory/ 的 L0–L3、FTS5、实体/来源边，基础版 | MemoryManager 是 list，无长期来源图 | 保留主实现 |
| Verification | 修改标记+成功命令关键词，基础版/需修复 | 未发现相应门禁 | 深化证据关联 |
| 持久化 | SQLite projects/tasks/nodes/edges/entities/node_entities/FTS；无会话恢复 | 未见任务/记忆数据库 | 迁移与事件/checkpoint 表 |
| 事件/恢复 | L0 任务证据；UI 解析 trace 文本，内存游标有缺陷；无恢复 | Web generator 瞬时事件，无持久化 | 单调事件、事务 checkpoint |
| MCP | 缺失 | mymcp/client.py stdio/SSE + adapter，原型 | P1 策略和生命周期适配 |
| Web | 本地线程 HTTP、轮询、轨迹/diff/取消；无鉴权 | FastAPI/WebSocket、每连接 Agent；无恢复 | P1 新 API 适配 |
| Skills/Docker | 缺失 | 未发现平台级实现 | P1 新增 |
| 测试 | 原48：工具10、记忆7、Agent7、Session9、REPL4、CLI3、配置2、演示2、UI4 | pytest 无测试收集；打印式实验 | 主项目新增5个 Provider 测试 |

## 4. 缺陷与优先级

以下为源码发现，未在本轮扩大成多个修复模块。已有测试通过不意味着这些场景正确。

| ID/优先级 | 证据和触发方式 | 影响/后续验收 |
|---|---|---|
| R1/P0 | tools.py:run_command 使用 shell=True，仅设 cwd 和拒绝特定文本 | cwd 不是隔离，命令可访问宿主机、环境或网络；增加策略拒绝用例，Docker 前限定可信本地使用 |
| R2/P0 | RuntimeState 按命令含 pytest/build 等识别验证 | echo pytest 退出0也可清 dirty；验证应关联命令契约和变更快照 |
| R3/P0 | _finish_result 遇到任意成功验证命令即标 verified | 先验证、再修改、步数耗尽可能报告 verified；按顺序和最新变更计算 |
| R4/P0 | 每次 send 新建 RuntimeState | 前一 turn 修改后取消/耗尽预算，下轮可直接完成；明确未验证变更继承规则 |
| R5/P0 | ui.py:record_event 用 len(events)+1，超过500截断 | 第502个及以后事件 ID 可重复501，after=501 无新事件；改独立单调计数/过期游标语义 |
| R6/P0 | 多个 tool_calls 执行中可取消 | 未回填调用残留，下一 turn 可能违反 Provider 消息协议；取消时闭合调用组 |
| R7/P0 | 工具 schema 无完整执行校验；search_code 枚举后直接读取 | 类型异常可能逃逸；符号链接可能读工作区外文件；补类型/路径用例 |
| R8/P0 | MemoryService 存储异常后继续，consolidator 多次独立提交，无迁移 | 写入失败/宕机可有部分记忆；区分执行事件完整性与可降级检索 |
| R9/P0 | 命令成功提升 L3；L2 verified 取任意成功命令 | 成功不等于任务正确；同任务多验证命令使用相同 L3 ID，需复核覆盖/来源一致性 |
| R10/P1前置 | UI 无鉴权/Origin检查/请求长度限制，错误原文进入 API/报告 | 不宜绑定公网；部署前鉴权、请求限制、脱敏、工作区隔离 |

其他限制：取消需等同步调用返回；无总耗时/Token/工具次数预算。history() 仅浅拷贝，Session 无内部互斥，Web 锁不能覆盖外部调用。项目 ID 按路径 casefold，跨平台和路径迁移需重新设计身份。SQLite 无 WAL/显式迁移策略，小型本地用例不能外推并发吞吐。CLI 仍显式配置模型和 key，本轮未改变 CLI 默认模式。

## 5. 本轮改造

一个 P0 Provider 模块：真实/OpenAI 适配器与 Mock 返回同一种不可变消息；Mock 支持脚本异常、耗尽检测、请求深拷贝和独立计数；提供真实文件工具、语法验证门禁、SQLite 记忆的离线示例。usage、流式、异步和权限改造后续分别实施。见 [架构](../architecture/TRACEAGENT_DESIGN.md)、[学习文档](../learning/MOCK_PROVIDER.md)。
