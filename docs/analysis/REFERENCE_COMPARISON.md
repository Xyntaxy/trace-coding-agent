# 参考源码对照与复用决策

审查日期：2026-12-02。本报告针对固定归档版本，不把 README、设计计划或参考项目自己的验收数字视为本轮测试结果。源码通过 GitHub codeload 获取，仅在仓库外阅读和运行选定测试；没有将第三方实现复制进 TraceAgent。

## 1. 来源、版本与许可证

| 项目 | 仓库与归档 commit（ZIP comment） | 归档 SHA-256 |
|---|---|---|
| Toolkit | [Xyntaxy/LLM-Agent-Toolkit](https://github.com/Xyntaxy/LLM-Agent-Toolkit/tree/9472fd557148732cbed32ad94aa356ee02efbba4) · `9472fd557148732cbed32ad94aa356ee02efbba4` | `f0a937a42ee65092e00398dd6e4982ca44b015fb3476bbe7847613c54ee4edfd` |
| Tomato | [AbelTomato/Tomato-Agent](https://github.com/AbelTomato/Tomato-Agent/tree/ab93e9be94bce65c7b21cacd286625ab76992c07) · `ab93e9be94bce65c7b21cacd286625ab76992c07` | `086d22638f5c96881c63fa8c3b96761c9913be04ed04a420ef37b1f0e8ad67fa` |
| Arena | [AbelTomato/Multi-Agent-Algorithmic-Arena](https://github.com/AbelTomato/Multi-Agent-Algorithmic-Arena/tree/1ce21e4444b2449a4a915e72ed50e411c56585fb) · `1ce21e4444b2449a4a915e72ed50e411c56585fb` | `6c6deebcb05bf5ad8ea2b650d55f374619aa1a3acd4f408fc29a346ee6483b51` |

三个归档递归检查文件名 LICENSE/LICENCE/COPYING/NOTICE（不区分大小写及常见后缀），均未发现对应文件。本轮没有找到代码复用许可；不代表作者没有其他授权渠道。未经许可不移植源文件或代码段。实现思路按自身接口独立设计，未来直接复用需另行核实许可和依赖条件。

原本地 Toolkit 检出未找到；本轮使用上述公开快照，不能声称它与用户其他磁盘或历史分支上的版本一致。Git/raw/API 请求曾失败，后改用 codeload 成功取得归档，因此早先“仅核对 README”的限制已解除。

## 2. Toolkit 的模块复用价值

| 模块 | 源码证据（相对 Toolkit 根目录） | 结论及整合方式 |
|---|---|---|
| 入口/循环 | `main.py`、`backend_main.py` → `ToolCallingAgent.run/think/act/summarize` | run 每次清空记忆；若有 content 就返回；工具执行后总结并 return。虽有 max_step，正常路径只执行一轮 Think/Act。不能替换主项目的多轮修复循环 |
| Provider | `src/mymanus/agent/llm.py:LLM.chat` | AsyncOpenAI、采样参数、输出上限；非流式直接读取可选 reasoning_content，流式用单个 current_tool_call 拼接，交错多调用有风险。参考异步边界，独立实现统一响应和错误 |
| 工具注册 | `src/mymanus/agent/tool_manager.py:FunctionTool/ToolManager` | 反射类型提示、docstring 生成 schema；有注册/删除。schema 生成不等于执行校验；同步工具的返回值被 Agent 无条件 await 会报错，异步工具才适配该路径 |
| Context/Memory | `src/mymanus/agent/memory_manager.py` | list 超过 max_memory 从头 pop，返回内部列表；可能裁掉 system 或拆开 tool call/result。无 SQLite、来源图和 Token 预算，不替换现有 L0–L3 |
| MCP | `src/mymcp/client.py`、`mcp_adapter.py`、`mymanus/agent/mcp_agent.py` | 存在 stdio/SSE 初始化、list_tools、schema 转换。独立 client 的 process_query 只调用最后一个拼接工具，零工具时访问空对象；传 input=JSON 字符串需按 SDK 契约重验；未见配套 close 接口。作为 P1 试验资料 |
| Web | `backend_main.py:/ws` | 每连接创建 Agent，通过异步 generator 发送 thinking/tool/final；动态扫描工具目录。无鉴权、持久游标或断线恢复，不能直接作为生产服务 |
| 文件权限 | `src/mymanus/tool/file_system.py:_get_safe_path` | abspath(...).startswith(workspace) 不能区分 workspace 与同前缀兄弟目录，且未解析符号链接，不移植该安全检查 |
| 文档/测试 | `docs/agent.md`、`docs/mymanus.md`；`src/mymcp/test.py` | 文档主要是自动 API 引用；test.py 是打印式实验。实际 pytest：no tests ran in 0.03s，无回归基线可复用 |

Toolkit 声明 Python >=3.13，比 TraceAgent >=3.11 更窄。整包合并会引入搜索、爬虫、新闻、天气与文档构建依赖，本轮核心 Runtime 用不到这些能力。结论：保持项目边界，以 TraceAgent 为主；Toolkit 的参考价值集中在工具元数据、MCP 生命周期和异步 Web 适配。

## 3. Tomato：Harness 的设计参考

阅读范围包括 `backend/app/agent/{runtime,context,state_store}.py`、`backend/app/tools/registry.py`、`backend/tests/test_context.py`、`test_runtime_tracing.py`、`test_scripted_runtime.py`，以及 `docs/实施计划/2026.10.12-统一助手Runtime决策协议与长期恢复设计.md`。

- AgentRuntime 注入 LLMClient、ContextManager、ToolRegistry、RunStateStore；启动或恢复 run 后从 checkpoint 和事件重建状态，计数包含循环、工具调用与累计耗时。TraceAgent 可逐步抽出这些职责，无需引入其桌面和知识业务栈。
- ContextManager 支持 token_counter 注入、Token 限额和截断，将记忆/摘要包装为不可信资料；测试可用确定性计数器检查边界。TraceAgent 还需固定工具调用组完整性和当前目标保留规则。
- RunStateStore 将会话、run、事件、checkpoint 操作抽象为协议。设计文档区分完成提议与服务端终态、未知副作用和人工恢复。这些是设计参考，不能证明所有外部副作用安全。
- 脚本 Runtime 测试覆盖等待输入、版本冲突、恢复原 run、事件去重与取消；追踪测试覆盖父子 span、错误类别及不保存异常正文。后续应转为 TraceAgent 自己的验收场景。

本轮独立环境执行上述三个测试文件：**27 passed in 8.75s**。只覆盖选定部分；未执行桌面/Rust、Docker、OpenShell 或真实 Provider 验收。

## 4. Arena：评测、计量与执行隔离

阅读范围包括 `backend/app/providers/{base,openai_compatible}.py`、`backend/app/benchmarks/runner.py`、`backend/app/contests/{contracts,worker}.py`、`sandbox/internal/executor/runner.go`，Provider/Benchmark 测试及 `docs/实施计划/2026-09-20-阶段D账户主体与纯评测Spec.md`。

- CompletionResult/TokenUsage/MeteredProvider 分离正文与 usage；缺失 usage 保留未知，不用零代替。OpenAICompatibleProvider 注入 httpx transport，隐藏上游原始错误。参考这些计量语义和离线测试方式。
- Benchmark 固定题目/用例/源码/镜像指纹，拒绝覆盖已有实验目录；真实模式校验成本边界与计量可靠性。P2 应记录同类实验条件。
- Go Runner 区分超时、取消、输出上限、OOM、编译失败和 Docker 错误，通过接口注入执行器。未来 Kernel Agent 需独立定义数值容差和 GPU 资源边界，不能用退出码替代正确性。
- 归档已有账户、不可变 Submission、contest 状态和 worker lease。网页缓存 README 所述“没有比赛状态机”不适用于此快照；也不能据此推出真实多 Agent 对抗或生产部署已验收。

选定四个 Provider/Benchmark 测试文件：**92 passed、5 failed in 8.96s**。两项符号链接创建遇到 WinError 1314；三项临时 Benchmark DB 测试出现 SQLite unable to open database file。源码在 NamedTemporaryFile 未关闭时由 SQLite 再次打开，同 Windows 文件共享语义冲突相符；本轮未改第三方源码验证修复，将其记为待确认的跨平台问题。未调用 PostgreSQL、Docker 控制器或真实模型。

## 5. 整合决策

直接保留 TraceAgent Runtime、文件路径解析、MemoryService/SQLite 来源图与现有测试。独立扩展 Provider 契约、Mock、registry、预算和事件协议。参考 Toolkit MCP/Web 试验、Tomato 恢复设计、Arena Benchmark/执行控制器设计。整包合并或重写主项目没有足够收益证据。

完整命令、环境与未验证范围见 [VALIDATION.md](VALIDATION.md)。
