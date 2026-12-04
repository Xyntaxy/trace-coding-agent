# P0.1：统一 Provider 契约与确定性 Mock

本模块截至 2026-12-02 已完成离线验收。功能边界是文本/函数调用消息与脚本回放；usage、流式、异步与多模态后续单独设计。

## 1. 实际问题

原 ModelClient.complete 返回 Any，Session 实际依赖 OpenAI 消息的 content、tool_calls 和 model_dump。测试各自定义 FakeClient/FakeMessage，没有 SDK 到 Runtime 的统一输出边界。新实现把依赖具体化为 ModelMessage，同时提供无需 key 的脚本 Provider，能把模型决策送入真实工具与门禁。

## 2. 基础原理

依赖倒置：Session 接收 ModelClient Protocol，调用 complete，不关心远端或内存脚本。适配器负责把 SDK 对象转换为内部消息；Runtime 负责路由和状态。结构类型允许测试实现不继承特定基类。确定性脚本固定模型决策顺序，真实文件、命令和 SQLite 操作仍执行，因此能检验跨模块契约。

## 3. 数据结构及接口

| 类型 | 字段/语义 |
|---|---|
| ModelFunction | name、arguments：JSON 参数字符串，留给 Router 解析 |
| ModelToolCall | id、function：ID 用于关联返回的 tool observation |
| ModelMessage | content、tool_calls tuple：frozen dataclass，model_dump 产生 wire 字典 |
| ModelClient | complete(messages, tools) → ModelMessage |
| OpenAIModelClient | 维持原配置/超时/重试，调用 Chat Completions，转换消息；拒绝非 function 工具调用 |
| MockModelClient | 保存有限脚本，每次调用消费一个 ModelMessage 或 Exception；单独 cursor 计数 |
| MockScriptExhausted | 脚本耗尽时明确失败，由 Session 收束为 model_error |

Mock 请求历史写入和读出均 deepcopy，修改传入消息或读取到的快照不会污染证据，也不能通过清空 calls 重置脚本进度。它只适合单个顺序执行 Session，不承诺线程安全或多 run 并发共享。frozen dataclass 提供赋值限制，并非对任意运行时构造输入做完整 schema 校验。

## 4. 对应源码与完整调用链

源文件：[llm.py](../../src/trace_agent/llm.py)、[session.py](../../src/trace_agent/session.py)、[tools.py](../../src/trace_agent/tools.py)、[runtime.py](../../src/trace_agent/runtime.py)。

```text
examples/mock_provider_demo.py:main
  → MockModelClient(script) + MemoryService + ToolRuntime/ToolRouter
  → AgentSession.send(task)
  → MemoryService.begin_task/retrieve → client.complete(messages, TOOL_SCHEMAS)
  → ModelMessage.model_dump → messages.append
  → ToolRouter.execute → ToolRuntime.write_file / run_command
  → RuntimeState.observe → MemoryService.record_tool_result → tool observation
  → final proposal → workspace_dirty gate → next model call
  → successful verification → final → MemoryService.finish_task → TaskReport
```

真实适配器从同一 complete 入口进入 OpenAI SDK，再转换 ModelMessage。Session 无需增加 Provider 分支。错误脚本在 complete 抛异常，走现有失败报告；下一用户 turn 可继续消费下一条脚本。

## 5. 方案与取舍

选择小型 dataclass DTO，便于保留原 Session 和 ToolRouter 的接口，且不新增运行依赖。没有将 SDK 扩展字段原样写回历史。参数保留字符串，是为了让坏 JSON 能在 Router 转成模型可见观察；未来 registry 再验证参数 schema。

可选方案：直接把 OpenAI SDK 类型作为通用类型，改动少但其他 Provider 必须伪造 SDK 对象；完全用 dict，灵活但字段契约弱；Pydantic 能加强验证，但本轮没有新增依赖的必要。Mock 也可以匹配输入而非按序回复，适合复杂条件分支；当前有限脚本更容易看清执行顺序与漏配响应。

## 6. 最小可运行示例

安装项目依赖后，在仓库根目录运行（PowerShell）：

```powershell
$env:PYTHONPATH = 'src'
python examples/mock_provider_demo.py
```

示例用 TemporaryDirectory 隔离文件和 SQLite。四个模型决策依次是写 answer.py、提前完成、执行语法检查、最终完成；提前完成被现有门禁拦下。实际输出：

```json
{"status":"completed","model_calls":4,"tool_calls":2,"changed_files":["answer.py"],"verification":"verified","check":"Python syntax compilation; no functional correctness claim"}
```

此例的验证是 compileall 语法检查，不是函数功能正确性测试。真实 shell 工具仍运行于宿主机，示例仅在自身临时目录执行固定命令。

## 7. 实际测试与结果

[test_mock_provider.py](../../tests/test_mock_provider.py) 新增五项测试：真实文件/门禁流程；脚本耗尽；嵌套请求快照隔离及防止回放游标被篡改；模型错误后下一轮恢复；通过 httpx.MockTransport 喂入真实 SDK 响应，验证 OpenAI 与 Mock 的内部消息和 wire 字典一致。

主项目原基线 48 passed；初步 Mock 50 passed；统一契约后的完整 suite **53 passed in 6.05s**。运行 `python -m pytest -q --basetemp .pytest-tmp/provider-contract-01 --tb=short`，父目录需先存在。MockTransport 拦截全部请求；未调用真实服务。更多环境/失败尝试记录见 [VALIDATION.md](../analysis/VALIDATION.md)。

## 8. 已知问题与方向

- 未保存 Token usage/finish_reason，不能据此统计成本或识别输出截断。
- 标准 CLI 仍创建真实 Provider；离线入口为该示例或 Python 注入。真实配置错误不会静默回退 Mock。
- scripts/测试中的旧 FakeClient 保留以控制迁移范围；新核心场景优先用统一 Mock。
- 现有 Verification Gate 有关键词识别、跨轮 dirty 重置和报告顺序问题；本模块没有修复它们，见审查 R2–R4。
- Provider 异常脱敏、取消中断、消息协议验证、资源关闭与并发生命周期仍需后续专项设计。SDK 响应包含非 function 调用会明确报错。

## 9. 面试问题与参考回答

**Mock 为什么仍要执行真实工具？** 模型脚本固定决策，工具仍真实产生 diff、命令结果和记忆，能检验回填 ID、门禁、报告等契约。只测 Mock 返回值看不到这些错误。

**Protocol 与基类的区别？** Protocol 描述调用方需要的方法，兼容对象无需继承；基类适合共享实现或强制运行时层级。本例只需要 complete 契约。

**为何深拷贝两次？** 写入快照防调用方后续原地修改；读取快照防测试本身修改证据。cursor 与 calls 长度分离，检查历史不能改变回放顺序。

**通过 Mock 能证明模型会解决任务吗？** 不能，只证明给定决策脚本下执行机制正确。模型能力需固定任务集和真实 Provider 独立评测，Token、耗时与错误完成率单独记录。

**ModelMessage 为何还有 model_dump？** 保留现有 wire 序列化入口，内部实现已独立于 SDK。之后可将 wire codec 拆到 Provider 边界，但不必在本轮重构整个 Session。

**耗尽为什么不循环回复或自动切换真实服务？** 耗尽表示测试脚本与执行步数不符，应可观察地失败；自动循环会掩盖问题，切真实服务会引入费用与不确定性。

## 10. 模块交付记录

修改：src/trace_agent/llm.py。新增：tests/test_mock_provider.py、examples/mock_provider_demo.py、本学习文档。运行命令和结果见第7节及运行记录。人工应掌握：协议适配、工具消息关联、脚本化故障注入、共享可变状态隔离、门禁证据与模型能力的区别。审查/设计文档和 README 导航随模块一起交付；没有直接复用第三方代码或自动推送。
