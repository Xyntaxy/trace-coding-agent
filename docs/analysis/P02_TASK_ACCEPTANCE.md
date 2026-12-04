# P0.2 · 任务验收与执行可靠性

2026-12-04，`fix/p0-runtime-correctness`，HEAD `d7eb582`。Ubuntu 本机沿用 P0.1 的 Python 3.13.11 环境。修改前 68 项通过；新增 28 项离线回归后，96 项在 ext4、NTFS 两种临时工作区均通过。本轮真实模型请求数为 0。

## 原门禁的实测缺口

原调用链为 `send → complete → ToolRouter → reconcile/observe → 模型给出最终回答 → workspace_dirty → finish_task/TaskReport`。同一 Session 已会保留待验证文件，识别文件改写、删除和重命名，记录检查命令与文件哈希；已有 10 项运行时回归覆盖其中多项边界。本轮保留了这些机制。[上一轮验证](P01_MAGPIE_ACCEPTANCE.md)及[原门禁说明](../learning/VERIFICATION_GATE.md)

修改前单独建立三个故障工作区，写入代码，再让 Mock 请求真实 pytest 子进程。`pytest --version`、`pytest --collect-only -q`、只有一个跳过测试的 `pytest -q`，三种情况均报告 `completed / verified`。当时没有独立的任务验收字段。还有两个代码路径值得区分：编译通过可满足文件检查门槛；模型推理期间文件被外部改写时，原流程先完成任务、结束记忆，再在生成报告时扫描工作区。

## 入口与调用关系

任务目标仍使用传给 `send` 的用户任务文本。新增可选 `TaskContract`，由调用方传入。CLI 一次性任务可用 `--contract /path/to/criteria.json`。JSON 与 Python 构造参数对应，程序在创建模型 Session 前验证配置。已有 `send(task)`、CLI、REPL 和 Web 调用保持兼容。Web/REPL 可显示独立的验收状态，目前配置契约的入口是一次性 CLI 和 Python API。

以下示例使用订单样例的原始测试名称。工作区应为含相应源码和测试的独立目录，示例中的一次性 CLI **未在本轮连接真实模型运行**。

```json
{
  "kind": "code",
  "allowed_files": ["pricing.py"],
  "pytest_nodes": [
    "pricing_check.py::test_discounted_price_reduces_price",
    "pricing_check.py::test_zero_discount_keeps_price",
    "order_check.py::test_order_total_applies_discount_to_every_item"
  ],
  "require_change": true,
  "max_attempts": 2,
  "timeout": 15
}
```

```bash
trace-agent '修复折扣计算并验证订单总价' --workspace "$trial" --contract "$criteria" --max-steps 8
```

| 任务类型 | 调用方指定的终止条件 |
|---|---|
| `read_only` | 直接写入、替换和 shell 工具被拒绝。可使用读取、列目录和搜索。最终工作区须与本任务起点一致。验收范围是只读约束，文本分析质量仍需另评 |
| `documentation` | 写入限定文件，由调用方的文档检查器验证实际内容。可执行拼写、标题、链接等检查，按 `check_argv` 与 `required_checks` 配置，无需运行代码测试 |
| `code` | 写入限定文件，默认要求存在实际内容差异。可选冻结的具体 pytest 节点，或可信外部检查器及命名断言。`require_change=false` 可用于检查已满足条件的代码 |
| 开放任务 | 沿用文件门禁，并返回 `acceptance.status=unspecified`。Report 中列出实际检查范围；即使模型给出最终回答，也没有调用方任务级验收结论 |

`pytest_nodes` 与 `check_argv` 二选一。pytest 运行器通过当前解释器独立启动，读取 pytest 的 call/skip/失败事件，逐个核实固定节点有通过的测试体，进程还须正常退出。缺节点、只有收集、全跳过、预期失败均不能满足此规则。运行器忽略环境中额外的 pytest 参数与插件加载设置，关闭第三方插件自动加载，使用独立字节码缓存路径。依赖特殊插件的项目可配置专用外部检查器。

外部检查器使用参数数组、工作区 cwd 和超时，无 shell 包装。其最后一行必须是 JSON，例如 `{"checks":{"heading":true,"links":true}}`，进程须以 0 退出，所有 `required_checks` 必须显式为布尔 `true`。调用方应使用仓库外受控的评分器，并确认它实际执行了相关断言。允许修改的路径是精确文件名；测试节点文件与常见 pytest 配置不能同时列入可写范围。工具命令的成功退出只作为执行观察。

模型提出完成时，Session 先重新扫描文件，再运行独立验收。检查失败及输出进入下一次模型上下文；尚有预算即可继续修改。`max_steps` 限制一次 `send` 的模型步骤，`max_attempts` 限制该契约总验收尝试次数，`timeout` 以秒限制每次验收子进程。检查使用独立调用路径，不消耗模型请求。每次检查前后和报告最终定稿前均核对快照，随后才以最终状态写记忆。

## 状态、证据与跨轮行为

| 层次 | 字段或信号 | 解释 |
|---|---|---|
| 执行生命周期 | 运行时 `[STEP]` 事件，终态 `TaskReport.status` | `completed`、`step_limit`、`acceptance_failed`、`verification_invalidated`、`model_error`、`cancelled`。Web 原有 `session.running` 保留；运行中无需生成最终报告 |
| 文件检查 | `verification_status`、`verification_evidence` | 无需、待验、部分、失败、已验证；证据区分指定文件编译、工作区测试及契约检查。范围未知的定向工具测试不解除全部待验文件 |
| 任务验收 | `TaskReport.acceptance` | `unspecified`、`pending`、`failed`、`accepted`；包含最初目标、规则、原因和有序尝试。`step_limit` 可伴随 `pending` 或 `failed`；最后一次检查失败且验收次数用尽返回 `acceptance_failed` |

每次验收记录轮次、步骤、来源、实际命令、cwd、检查类别、终态输出、退出码、超时及有效标记；文件对比以排除缓存等目录后的相对路径和文件 SHA-256 为基础，记录基线和检查时的整体指纹，以及相对基线的改动文件。实际通过的检查另向 Runtime 登记文件哈希。普通工具执行可在 `tool_executions` 中核对命令、退出和输出；超时保留结构化 `timed_out=true` 和空退出码。`verification_commands` 列出本轮仍有有效证据的模型工具命令；运行时发起的独立检查按 argv 记录在验收尝试中。

工作区级测试证据会因后续源码、测试或配置变化而失效；单文件语法证据按受影响路径失效。显式契约比较任务开始时的冻结状态与当前状态，shell 或外部编辑留下的越界修改也会阻止验收。校验器运行期间发生变化会拒绝本次结果。最后一次快照检查若发现变化，运行返回 `verification_invalidated`，并在结束记忆前撤销成功判定。历史报告描述当时的状态。

同一 Session 中，未完成契约默认延续，重复传入相同规则也会保留原基线和已用验收次数。成功结束后下一个普通任务恢复开放模式。新 Session 不复用以前的验收证据。SQLite 最终 L0 事件保存验收摘要与证据；正常 Session 的层级归纳使用当前报告中有效的工具证据生成验证关系，`acceptance_failed` 和 `verification_invalidated` 只保留原始轨迹。本轮没有迁移或重写已有 SQLite 库。

## 确定性回归与实际运行

验收夹具调用 `MockModelClient` 驱动 Session，文件写入、pytest、外部检查器、超时和 SQLite 均在本机执行。两个原有脚本 Router 夹具补充了成功 pytest 的 stdout，原断言全部保留。

| 验收场景 | 本轮依据 |
|---|---|
| 修改后直接宣告结束；步数耗尽仍有修改 | 保留原 `test_agent`、`test_runtime_correctness`，另验证 `step_limit / pending` 续办与尝试预算耗尽后零模型调用 |
| 语法通过、功能失败；第一次错误、第二次正确 | 同一契约先写 `x=1`、编译、独立断言失败，失败输出进入下一次请求，再写 `x=2`、通过；另固定相同 mtime 与源码长度，验证旧 `.pyc` 不影响独立评分 |
| 无关命令、掩盖退出码、零收集、全跳过 | 实跑 `true`、`echo pytest`、`pytest ... \|\| true`、版本查询、仅收集、空套件和全跳过；显式规则另测缺失节点及跳过节点 |
| 多文件覆盖不足、测试和配置被修改 | 指定两个断言，模型只运行其中一个成功，独立复验仍失败；直接改测试受阻，shell 改测试或配置会使最终范围检查失败 |
| 验证后再写、外部变动、跨轮失效 | 原有改写、删除、重命名及部分覆盖回归继续通过；新增模型推理期间改配置、定稿前改源文件、续办时改受保护测试三类场景 |
| 超时和异常 | 验收子进程超时有独立尝试记录；普通命令超时有结构化工具结果。原有模型错误、取消和报告用量回归继续通过 |
| 只读与文档 | 拒绝只读任务中的写工具和 shell；文档任务执行独立命名检查。只有退出 0、缺少结果或错报其他断言都无法通过 |
| 入口与持久化 | 在一次性 CLI 中加载 JSON、走真实 Session 并使用 Mock 模型；从 SQLite 检查最终 L0 中的失败证据和缺失的虚假 `VERIFIES`、L3 |

| 运行 | 结果 |
|---|---|
| 原工作区完整基线 | 68 passed in 3.29s |
| 新增专项首次运行（前 21 项） | 20 passed、1 failed，第二次修改遇到旧字节码；修复后 21 passed in 4.14s |
| 专项最终复核 | 28 passed in 5.52s |
| 完整主测试，ext4 临时工作区 | 96 passed in 9.00s |
| 完整主测试，NTFS 临时工作区 | 96 passed in 7.91s |
| 原 Mock 演示、Web 静态脚本 | 演示 4 次 Mock、2 次工具调用，通过指定文件的语法检查；本机 Node `--check` 退出 0 |

日志在 `~/.local/state/traceagent/p02-dYV8zbOL/`。`old-gate.json` 为旧误判，`base.log`、`first.log`、`target.log`、`final.log` 和 `ntfs.log` 对应上述运行；`ntfs-path.txt` 指向本轮新建的、已忽略的 NTFS 夹具目录。

## 能力边界

- 调用方负责选择有区分力的断言、允许修改的文件和可信 checker。通过固定节点只证明这些节点通过；文件名单描述检查所绑定的任务版本，未测量逐行覆盖。自然语言中的标准不会被自动转换为可信可执行规则。
- 文件快照只观测离散时点，排除 `.git`、记忆和缓存等目录；没有进程锁、系统调用隔离、后代进程资源控制或防恶意插件能力。shell、用户代码和外部检查器仍按当前用户权限运行，须用于可信实验副本。只读验收只涵盖观测到的工作区约束。
- 保留原有内存会话模型。进程重启后须从调用方保存的可信夹具和原规则重新建立基线、执行验收；尚不能从记忆重建预算或恢复未知副作用。旧记忆为历史观察。当前版本不会对历史库中已有的证据重新评分。
- 常规工具路径使用保守的命令形态与输出摘要，可能对自定义输出、复杂参数给出待验证。凭据、交互程序、外部服务语义以及收费模型能力均未在本轮验证。

## 下一轮真实模型实验设计（待授权）

建议仍走 P0.1 已验证的 Magpie 固定线路，首先免费确认模型列表。拟设**总上限 18 次推理 POST**，包含失败、超时和重试，SDK 自动重试设为 0；不跨任务借用额外预算。每个任务固定源码和验收文件 SHA-256，保存 pristine 副本与外部评分器，在独立临时目录先采集故障基线。模型完成后，用新进程只把允许修改的实现文件覆盖到另一份 pristine 副本，再执行完整评分。

| 任务 | 分配 | 独立验收及成功标准 |
|---|---:|---|
| 订单跨文件修复 | 7 POST，最多 2 次契约验收 | 在 `pricing.py` 和 `order.py` 设置不同故障，冻结单品、零折扣、多行汇总及舍入测试。所有必选节点与外部全套通过，测试指纹一致，未越界修改 |
| 计算器边界修复 | 5 POST，最多 2 次验收 | 固定正负数、零分子、零除异常和类型边界。错误实现必须在基线中失败；独立评分器逐项核对值与异常类型 |
| 多轮失败反馈 | 6 POST，最多 3 次验收 | 冻结同时约束主逻辑与边界的任务。若首次编辑仍失败，记录失败断言进入下一请求、后续实际编辑、外部复测。首次即通过记为任务成功且未观测到二次修复；不得人为改坏模型提交来制造样本 |

分别保存总账、usage（缺失保留未知）、每次工具调用、验收尝试、指纹、耗时和停止原因。预算、认证、超时或验证失败即按对应状态报告；只有外部评分通过才计入真实任务成功。

## 修改范围

新增 `src/trace_agent/acceptance.py`（契约、快照指纹和检查器）、`src/trace_agent/_pytest_check.py`（节点执行结果）、`tests/test_task_acceptance.py` 和本报告。在现有 `session.py` 接入契约与收尾，在 `runtime.py` 完善文件证据失效，`tools.py` 记录命令超时；`__init__.py`、`cli.py`、`repl.py` 和 `web/app.js` 负责入口和结果展示。`memory/service.py`、`recorder.py`、`consolidator.py` 记录最终状态和有效证据。更新 `tests/test_agent.py`、`tests/test_session.py` 的两份模拟工具输出，追加 `VALIDATION.md`。

相对 P0.1 起点，本轮涉及 13 个已有文件，另增 4 个文件。相对 HEAD 的累计工作区还含 P0.1 的两份报告、用量实现及测试，以及此前的搜索顺序修复。没有变更依赖、原示例、验收断言或 Git 历史。
