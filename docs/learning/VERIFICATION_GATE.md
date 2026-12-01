# Verification Gate：证据必须对应当前文件

## 触发案例与原理

原实现用一个 `workspace_dirty` 布尔值表示未检查修改。`write_file → pytest → write_file → 达到步数上限` 中，第二次写入重新置位，但报告只要发现本轮出现过成功的 pytest，就把结果写为 `verified`。另外，`echo pytest` 等包含关键词的命令也会被当成检查。失败命令或任意命令修改的文件没有被完整纳入报告。

验证证据由命令、检查类别、所覆盖文件及检查后的 SHA-256 构成。`RuntimeState` 保存 `pending_files`、`verified_files`、工作区快照和 `evidence`。每次工具执行前后对比工作区文件；新增、覆盖、删除、重命名都改变文件路径及哈希，失效的文件回到待验证集合。命令写入文件时，即使命令本身是检查命令，也不将本次执行当作该改动的有效验证。执行前、下一轮开始及生成报告前还会重新检查快照。

## 范围和调用链

`AgentSession.send → ToolRouter.execute → RuntimeState.reconcile → RuntimeState.observe → AgentSession._finish_result`。`runtime.py` 的 `_verification_scope` 仅识别简单的 `pytest` 全量调用与 `compileall` 指定路径；拒绝管道、重定向和复合 shell 命令。无目标的 pytest 被记为 `workspace_tests`，明确指定文件的 compileall 是 `syntax`，指定测试文件的 pytest 是 `targeted_tests`，无法推断其覆盖的业务文件，不解除待验证状态。`verified` 表示**记录的改动均有成功的、未失效的受支持检查证据**，不保证业务需求正确；语法通过也不等于单元测试或任务级验收。`verification_evidence` 给出命令、范围、文件和哈希，报告只显示仍有效的证据。

Web 报告把字段标注为“文件检查状态（不代表任务验收）”，并展示当前证据的检查类型、文件和命令；部分完成时显示 `partial` 对应的中文状态。

其他命令，包括 `echo pytest`、任意 Python 脚本或含 shell 连接符的组合，不能清除待验证状态。若执行前后发现命令修改文件，即便以 0 退出，文件也待重新检查。检查失败保持 `failed`，后续编辑使失败状态变为待验证，重新检查成功后才成为 `verified`。部分文件完成检查为 `partial`。

## 最小可运行示例

在仓库根目录运行：

```powershell
python -m pytest -q tests/test_runtime_correctness.py::test_edit_after_verification_invalidates_evidence --basetemp .pytest-tmp\learning-gate
```

该测试使用 `MockModelClient` 与真实文件工具，依次写入、语法检查、再次写入；报告必须是 `unverified`。`tests/test_runtime_correctness.py` 还覆盖部分文件、删除与重命名、外部修改和命令写入。第二轮初始回归测试 7 项中 6 项失败、1 项通过；修复后该文件 10 passed，完整结果记录在 `docs/analysis/VALIDATION.md`。

## 方案取舍、局限与面试问题

选择当前进程内的文件哈希快照，以免为一个门禁引入数据库版本系统。代价是每次工具运行前后都扫描工作区，大型仓库有性能压力；特定生成目录被排除。快照不能保证捕获扫描间瞬时发生又恢复的修改；直接外部进程修改、不可读取文件、符号链接目标变动、跨进程会话及重启恢复需要更严格的事件记录或隔离执行。失败的工作区扫描保守地保持未验证。当前只支持有限命令形式；针对某个测试文件运行 pytest 不能自动证明业务代码覆盖范围。任务验收需未来引入显式任务级检查与可审计标准。

**问：为什么验证后写入必须失效？** 答：检查只对执行时的文件内容提供证据；后来版本的哈希已变化。

**问：语法通过可以报告任务完成吗？** 答：不可以；报告里的 `verified` 仅指改动文件具有已记录的检查证据，必须展示 `scope=syntax`，不能宣称任务级正确性。

**问：为什么保留快照而不只数命令次数？** 答：次数无法区分验证前后的修改，也看不见 shell 命令删除或重命名文件。
