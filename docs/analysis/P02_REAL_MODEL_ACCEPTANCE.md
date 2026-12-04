# P0.2 收尾 · 固定任务契约的真实模型验收

2026-12-04，Ubuntu 24.04.3。三个受控任务均由真实模型完成一次编辑轮次，Runtime 独立执行的固定契约全部通过。在新的干净副本上只移入允许修改的源码，完整评分也全部通过。总计 **14/18 次推理 POST、31,421 tokens**。没有出现首次契约失败后的真实修复机会，不能从本次结果判断真实模型在该场景中的恢复率。[原实验设计](P02_TASK_ACCEPTANCE.md)

## 冻结、执行与独立评分

首先复跑原工作树，96 passed in 8.76s。随后匿名 GET `http://127.0.0.1:3425/v1/models` 返回 200，165 个 ID 中含 `volcengine/doubao-seed-2.1-lite`。沿用 P0.1 线路、本地非秘密 SDK 占位值与既有 Provider，通过 `bootstrap.create_session(..., memory_mode="full")`、`session.send(task, contract=...)` 运行。每个任务使用独立 ext4 工作区、独立空记忆库及新 Session。

第一条推理前已生成三个 pristine 目录、任务原文、契约节点、外部评分文件和故障基线，并冻结 SHA-256。订单和计算器保留仓库样例的原测试；订单在副本中另置“只汇总第一行”的故障。第三项采用方案允许的多约束修复任务，以整数分摊替代简单四则运算。所有测试由运行器在模型参与前写入。模型可以阅读工作区内契约用例，额外评分用例只存在于工作区之外。未指定模型必须先失败，也未在任务之间变更评分规则。

| 固定任务 | 初始行为与验收要求 | 外部独立断言举例 |
|---|---|---|
| 订单 | 原折扣方向错误，汇总只取首项。限定 `pricing.py`、`order.py`，要求逐行按十进制 half-up 到分，再累加；覆盖零折扣、空订单 | 三个不同价格的分摊舍入之和、100% 折扣 |
| 计算器 | `divide` 初始执行乘法。限定 `calculator.py`，检查正负数、零分子、零除和类型。布尔与非数字应抛 `TypeError` | 正数除以负数、浮点零与负零、布尔作为任一参数及列表作为操作数 |
| 多约束折扣分摊 | 初始程序按浮点比例取整，丢余数。限定 `allocation.py`，要求整数分、按最大余数稳定分配、上限等于小计，处理大整数、空/零输入和非法类型 | 使用独立 `Fraction` 参考值，核对多种权重和折扣组合及大整数次序 |

传输钩子在向固定 `/v1/chat/completions` 发送前核对模型与 URL，持久写入请求序号，并核验全局及本任务余量。SDK 重试为 0，SDK I/O 超时 60 秒，每次契约检查超时 12 秒；模型步骤分别限制 7/5/6，契约尝试分别限制 2/2/3，未借用其他任务额度。14 个响应均为 HTTP 200，返回同一模型 ID，无失败或自动重试。本统计在客户端至 Magpie 边界计数，不推算网关内部调用或账单。

## 实际结果

外部评分列是独立 pytest 进程在 pristine 副本上的完整结果，含额外用例。契约列为模型给出最终回答后，由 Runtime 另外启动的必选节点检查。时间为 `send` 墙钟时间，不含外部前后评分。

| 任务 | POST 序号 / 使用额度 | 输入 / 输出 / 总 Token | 修复与工具调用 | 契约尝试 | 外部基线 → 最终 | 秒 |
|---|---|---|---|---|---|---:|
| 订单 | 1–5，5/7 | 10,498 / 1,451 / 11,949 | 9 次：列目录 1、读 5、写 2、命令 1；两文件同在第 3 步修改 | 第 5 步，1/2 次，6 节点通过 | 5 failed、2 passed → 7 passed | 24.46 |
| 计算器 | 6–10，5/5 | 8,523 / 526 / 9,049 | 6 次：列目录 1、读 3、局部替换 1、命令 1；第 3 步改实现 | 第 5 步，1/2 次，5 节点通过 | 5 failed、1 passed → 6 passed | 11.14 |
| 分摊 | 11–14，4/6 | 8,481 / 1,942 / 10,423 | 4 次：读 2、写 1、命令 1；第 2 步改实现 | 第 4 步，1/3 次，5 节点通过 | 6 failed → 6 passed | 33.92 |

三项执行结果均为 `completed / accepted`。合计 **19 次工具调用，27,502 输入、3,919 输出 tokens**。逐 POST 的总 Token 为：订单 `1233, 1410, 2907, 2908, 3491`；计算器 `1225, 1386, 1798, 2182, 2458`；分摊 `1262, 3068, 2704, 3389`。三个模型自测命令均以 0 退出；它们之后的独立契约检查有自己的步骤、命令、实际节点结果、退出码及工作区指纹。

**证据核对。** 14 条 wire 记录的三项 usage 与 TaskReport 逐条相等，先前工具结果的 ID 与后继请求一致。三个最后验收指纹与各自最终快照相等，基线指纹与 pristine 相等；允许文件的完整 SHA-256 均与有效证据匹配。最终哈希前 12 位依次为 `order.py dbff8ded0e78`、`pricing.py 155de5abd042`、`calculator.py 0a6c82e1c6e9`、`allocation.py 89bd9714d5bf`。所有测试和评分器完整性核验通过。三个 SQLite 库的 `quick_check` 均为 `ok`，持久化 final L0 的 acceptance 与报告相同。L0/L1/L2 节点数分别为 20/3/1、14/2/1、10/2/1，均未产生 L3；源码原因见[记忆审查](P03_CONTEXT_MEMORY_AUDIT.md)。

**未覆盖的真实分支。** 模型在三个案例中都先修复再自测，通过后首次请求结束；14 条请求里均没有契约失败提醒。计算器正好在最后允许步骤完成，未触发 `step_limit`；真实运行也未发生超时、验收次数耗尽、错误通过或失败后再编辑。剩余 4 次额度分别属于已完成任务，不追加实验。另行复跑原有的失败反馈再编辑、无关测试成功、跨轮步数耗尽、验收子进程和工具命令超时五项确定性控制，5 passed in 1.60s；这些是工程证据。未发现本次真实验收必须修复的产品缺陷，本轮没有代码或测试改动。

## 阶段性提交建议（待确认）

起点是单 worktree 的 `fix/p0-runtime-correctness`、HEAD `d7eb582`、空暂存区，无 remote/upstream。原 21 个文件是 15 个已跟踪修改和 6 个新文件。跨平台部分是 `tools.py` 中的搜索顺序；P0.1 主要是 Provider→Session→Report 的用量与真实验收；P0.2 是契约、证据及其收尾。文件级直接拆分会把 `tools.py` 的超时与遍历、`runtime.py/session.py` 的 usage 与验收、以及连续追加的验证记录分错阶段。理论上能逐 hunk 重建，但没有将这些重建结果分别测试过。

建议第一笔 `feat: establish tested TraceAgent P0.2 runtime checkpoint` 使用下列**已复测的原 21 个文件版本**：

| 范围 | 文件（均相对于所列目录） |
|---|---|
| `src/trace_agent/`（含 web），10 个 | `__init__.py`、`_pytest_check.py`、`acceptance.py`、`cli.py`、`llm.py`、`repl.py`、`runtime.py`、`session.py`、`tools.py`、`web/app.js` |
| `src/trace_agent/memory/` | `consolidator.py`、`recorder.py`、`service.py`（与上行合计 13 个源码文件） |
| `tests/`，4 个 | `test_agent.py`、`test_mock_provider.py`、`test_session.py`、`test_task_acceptance.py` |
| `docs/analysis/`，4 个 | `P01_MAGPIE_ACCEPTANCE.md`、`P01_NEXT_STEPS.md`、`P02_TASK_ACCEPTANCE.md`、`VALIDATION.md` 截至 P0.2 离线验收一节 |

第二笔建议 `docs: record live P0.2 acceptance and P0.3 memory plan`，范围仅为本报告、`P03_CONTEXT_MEMORY_AUDIT.md`、`P03_IMPLEMENTATION_PLAN.md` 与 `VALIDATION.md` 的本轮新增段落。第一笔检查点的文件内容摘要和独立的验证记录原文已保存在仓库外，可据此核对。两笔都等待确认。

## 本机复核线索

`~/.local/state/traceagent/p02-close-OG6KHkRX/` 包含 `experiment.py`、`manifest.json`、`ledger.jsonl` 与各任务的 `frozen.json`、`pristine/`、`work/`、`wire.json`、`report.json`、`result.json`、`baseline.log`、`score.log`。`manifest.json` 中三份任务规格哈希前缀为 `0fef5ae938d7`、`29ffa450b3f6`、`a5b7ab45a4c5`；每份规格记录初始文件与外部断言的完整哈希。可用同目录 `reconcile.py` 离线对账。`checkpoint.json` 与 `VALIDATION-at-checkpoint.md` 对应首笔建议；`base.log`、`controls.log`、`final.log` 保存本轮工程复测（最终 96 passed in 8.77s）。实验目录没有加入 Git。
