# Session 与 Run 状态

## 真实问题及基本概念

原来每次 `AgentSession.send` 都新建 `RuntimeState`。某轮写入后取消、出错或达到步数上限，下一轮的门禁认为工作区干净；报告的验证状态仅根据当轮执行列表计算。会话是同一进程内持续使用的对话与工作区；一次 `send` 是一次运行。未验证文件与检查证据属于会话中的工作区状态；步骤、工具调用记录、检索到的记忆、当前任务答案和本轮变动列表属于单次运行。

## 数据和执行路径

`AgentSession.__init__` 创建并持有 `RuntimeState` 和初始工作区快照；每次 `send` 开始及工具前后调用 `workspace_snapshot/reconcile`；`_finish_result` 以持续状态生成报告。本轮步数仍从 1 计数，`_turn_changes` 每轮重置。`pending_files`、`verified_files`、`evidence` 跨轮保留；状态可能是 `not_required/unverified/failed/partial/verified`。`clear_context` 只清空对话，不抹掉工作区修改。`_send_lock` 拒绝同一会话并发 `send`，以免对话、状态和步骤交错。

失败路径示例：轮一写入 `a.py` 后达到步数上限；轮二执行编译发现语法错误；轮三修复并重新编译。原实现报告依次为 `unverified/not_required/not_required`；现在为 `unverified/failed/verified`。两个独立 `AgentSession` 不共享 Python 状态；新建会话以当时的工作区快照为初始基准，不能知道建立前已有的未验证修改。已存在的会话下次扫描会发现外部改动。

## 最小示例和实际测试

```powershell
python -m pytest -q tests/test_runtime_correctness.py::test_unverified_state_survives_next_run_failure_and_success --basetemp .pytest-tmp\learning-session
```

测试使用真实工作区工具和脚本 Mock，另有跨轮部分验证、不同会话证据隔离、并发运行拒绝与外部修改的测试。测试命令和结果详见 `docs/analysis/VALIDATION.md`。

## 取舍、边界与面试问题

这里没有修改 SQLite 表结构：状态只在当前 Session 进程存活期间持续。进程重启、另一进程中的同名会话以及未经过本工具写入的旧改动没有可恢复证据。下一轮 Checkpoint 需要保存文件哈希、待检查集合、会话和工作区身份，并在恢复时比对真实文件；不能直接相信旧的 `verified`。不同 Session 共享同一个工作区仍可能相互修改；各自的快照会在下一次边界扫描时检测改动，但扫描与修改之间没有跨 Session 事务隔离。生产环境需要工作区锁或独立工作树。

**问：为何不在任务结束时重置待验证状态？** 答：步数耗尽是本次运行结束，文件改动依然存在。

**问：两个运行能否同时使用一个 Session？** 答：当前使用非阻塞锁拒绝第二次调用，避免混合消息和验证证据。

**问：持久化需要什么迁移？** 答：本次无 SQLite 变更；未来增加 checkpoint 表及版本迁移后，恢复时仍需重新比对文件哈希。
