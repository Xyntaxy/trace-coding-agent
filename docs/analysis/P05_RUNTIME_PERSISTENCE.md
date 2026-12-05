# P0.5 任务检查点与可靠恢复

2026-12-05，从本地 P0.4 `d115a7e` 创建 `feat/p05-runtime-persistence`。P0.4 直接继承 P0.3 `9036bb9`，两笔分别是 Memory 和 Context 的独立提交。远端 main 与本地 main 均为 `b4a80c1`。开发前工作区和索引干净，原套件 128 passed in 11.02s。本轮在原工作树使用 Ubuntu 虚拟环境，全部推理使用离线脚本。

## 原始故障与恢复单位

在 `d115a7e` 上启动子进程，第一步写文件，第二步进入模型前执行 `os._exit(81)`。新进程读到文件内容 `1`、SQLite 任务 `running`，新 Session 只有一条 system 消息、turn 为 0、待验证集合为空。L0 保存了操作痕迹，原始验收基线、未验证修改、剩余步骤和消息游标均留在已退出的进程中。

`AgentSession` 可处理多个交互轮次，每轮建立自己的 Memory task；同一份未完成契约可跨轮保留。P0.5 的恢复单位是**一个显式开启持久化的交互轮次**。调用方给它独立 ID，检查点关联原 `session_id`、turn、Memory task ID 和规范工作区。正常入口和恢复入口共同进入 `_drive`、`_execute_group`、`_check_contract` 和 `_finish_result`。继续沿用 P0.2 的固定契约与独立检查、P0.3 的协议组装和 P0.4 的证据资格检查。CLI 和 Web 适配器读取同一份 Session 报告及 Journal 状态。

## 落盘、状态与边界

`checkpoint.Journal` 使用本机私有状态目录中按项目隔离的 SQLite，每个任务一个数据库。`head` 包含格式版本、递增 revision、阶段、已用模型步骤、项目/路径及 JSON 负载。写入检查前一 revision 并在事务内替换整行。恢复先验证项目本地 HMAC、格式和身份。签名材料在独立的项目私有文件中，模型、网关线路摘要和工具配置用来核对恢复环境。Session、SDK 对象、环境变量和授权头均不序列化。

活动负载保存用户目标、固定契约及摘要、原基线、验收尝试、RuntimeState 文件指纹与有效位、消息和执行游标、上下文 manifest、usage、预算和记忆来源。多个工具以 assistant 消息索引、组内序号、调用 ID 和 result 索引配对。有 Memory 的本轮工具结果引用已有 L0 并核对原始 wire 内容；执行统计从消息和时间元数据重建。其他超过 1,024 UTF-8 字节的消息存为 P0.4 内容寻址观察页。重开时核对页哈希、候选节点、L0 事件及长观察原文完整性。历史页只有在引用通过校验后才恢复读取权限。

| 持久阶段 | 崩溃后的行为 | 预算与证据 |
|---|---|---|
| `ready`、`paused` | 从下一模型步继续；暂停在完整工具组后的模型步边界生效 | 持久化已用步骤、调用次数、原契约、失败反馈和未验证文件 |
| `model_started` | 原推理是否到达服务端未知。记 usage 为未知，加入中断提示，有余额时进入下一步 | 推理前预扣一个槽；恢复不会补回，持久化模式的 SDK 自动重试为 0 |
| `tools_ready` | 已持久化结果按原 ID 还原；只执行尚未发起的后缀。工作区已改变时，给后缀写入明确的 skipped 结果，再让模型重新判断 | 已完成的调用保持原次数。每个新调用前检查独立工具额度 |
| `tool_started`、`checking` | 原进程退出后返回 `waiting_review`，自动恢复被拒绝。可检查调用、文件变化和 L0，再显式取消该任务 | 执行前记账，未知的写入或验收器调用不重放。部分子进程可能仍在运行，取消记录不会终止已脱离的操作 |
| `accepted` | 工作区、证据和原契约匹配时直接收尾；外部变更会撤销适用的证明 | 已耗用的验收次数继续有效，最后一次通过后失效可能直接导致额度耗尽 |
| `blocked` | 内容或容量检查未通过，保留可用的上一份安全游标用于核查 | 拒绝的正文不写入，操作员可显式结束任务 |
| `terminal` | 重新打开只读结果摘要，再次 resume 被拒绝 | 原 `status`、独立验收状态、验证状态、预算和引用分别保存 |

操作期间使用独立 SQLite 持有排他写锁，进程死亡由 OS 释放。检查状态时区分仍有写者、已中断、待人工核查及已终止。终态 `lifecycle` 将显式契约通过、开放式完成、取消、预算停止及失败分别标为 `succeeded`、`unverified`、`cancelled`、`budget_exhausted`、`failed`。单个工具超时写入工具记录，后续是否成功仍由契约决定。`completed` 的开放任务不会因此获得独立验收通过标记。

开启 Memory 时，第一份 `ready` 与 Memory task 开始、最终摘要与 final L0/任务终态分别通过 SQLite `ATTACH` 同一事务提交。运行工具的外部副作用和 SQLite 提交之间仍有时间间隔；在这一间隔里，即使文件内容看似正确也需要人工核查。恢复不会从一个外部脚本的退出码推导操作一定只执行了一次。子进程终止测试验证的是本机进程故障，未实测断电、远程文件系统和磁盘控制器故障。

## 入口、保留策略和容量

```bash
# repo 根目录，使用已有 Linux Python 环境
export PATH="$HOME/.local/share/traceagent/venv-ubuntu.pg2VbX/bin:$PATH"
export PYTHONPATH=src PYTHONDONTWRITEBYTECODE=1
python -m pytest -q
python scripts/checkpoint_replay.py
python scripts/context_replay.py --compare
python scripts/memory_replay.py
```

下面是实际任务入口示例，`--checkpoint` 和 `--resume` 消耗调用方配置的模型额度。检查、预览和取消可离线使用。

```bash
trace-agent --workspace "$project" --checkpoint repair-01 --contract "$contract" '修复订单小计'
trace-agent --workspace "$project" --inspect-checkpoint repair-01
trace-agent --workspace "$project" --resume repair-01
trace-agent --workspace "$project" --cancel-checkpoint repair-01
trace-agent --workspace "$project" --prune-checkpoint repair-01
```

`Ctrl-C` 请求在安全边界暂停，CLI 暂停退出码为 3。`AgentSession.send(..., checkpoint_id=...)`、`request_pause()`、`request_cancel()` 和 `resume(id)` 可嵌入使用，暂停以 `Paused` 返回控制权。恢复使用新 Session 或该任务原有的暂停 Session。应选择相同 workspace、Memory 模式/数据库、Provider、工具和上下文预算。Web JSON 接口支持 `POST /api/send` 携带 `checkpoint_id`、`POST /api/pause`、`POST /api/resume` 和 `GET /api/checkpoint?id=…`。Web 服务使用持久化请求时设置 `OPENAI_MAX_RETRIES=0`，CLI 持久化入口自动关闭 SDK 重试。

| 配置或保留规则 | 行为 |
|---|---|
| `TRACE_CHECKPOINT_DIR` | 默认为 `$XDG_STATE_HOME/traceagent/checkpoints` 或 `~/.local/state/traceagent/checkpoints`。须位于工作区外。项目私有目录保存任务库、独立锁和签名材料。 |
| `TRACE_CHECKPOINT_MAX_BYTES` | 默认 16 MiB，控制单份活动 JSON 负载。终态和阻止原因可在收尾时落盘。SQLite 文件受高水位和页开销影响，物理大小另行统计。 |
| `--max-steps`、`TRACE_CHECKPOINT_MAX_TOOL_CALLS` | 前者限制模型步，工具默认每任务最多 256 次。恢复采用检查点内原额度；增加新进程的配置不会补充余额。验收次数和超时来自原契约。 |
| 活跃与终止 | 活跃、暂停及结果未知的检查点均禁止清理。已结束任务只保留小型结果摘要，完整原始执行证据按 P0.4 规则保存。`--prune-checkpoint ID` 显示范围和字节数，加 `--apply` 才移除这一个终态库。共享观察、Memory 数据、签名库及锁不在清理范围内。 |

候选凭据在保存正文前检查。当前 Provider 密钥和常见凭据形式会导致拒绝保存。此检查不能识别任意业务数据中的秘密；工作区、原始工具观察及历史库仍属私有数据。签名用于发现状态文件被替换或修改；拥有同一 OS 用户全部权限的程序仍能访问本地状态和签名材料，备份回滚和签名材料丢失需要人工处理。任务总数及所有检查点的磁盘总量没有全局硬配额。

## 进程级验证和三臂实验

`tests/test_checkpoint.py` 在父测试中启动独立解释器，以真实 `os._exit` 中断并由另一进程恢复。覆盖工具执行前、写后结果未知、结果提交后、原验收通过后、模型预算预扣后、验收进行中，以及 SQLite 更新尚未提交就退出。另行核对了暂停后修复首次契约失败、外部修改导致证据失效、两个恢复者竞争、跨项目读取、缺少 L0 或归档、签名或版本错误、重复工具 ID、工具超时、用户取消、上下文和存储超限、工具额度及终态跨库回滚。已有断言保留，完整套件从 128 项增加至 150 项。ext4 与 NTFS 工作区分别为 **150 passed in 26.20s**、**150 passed in 22.91s**。

`scripts/checkpoint_replay.py` 冻结任务为向空 `ledger.txt` 追加一条 `entry`。相同 Mock 根据已收到的工具结果决定下一次请求，运行时契约只允许修改账本，一次验收机会、两个模型槽。外部评分独立读取最终文件并统计行。中断发生在第一次结果提交之后。重跑臂在已修改的工作区开启新任务，因此获得新任务额度；恢复臂沿用原任务剩余的一个模型槽。各臂的下表累计调用包含被中断的第一个进程。

| 条件 | 契约 / 外部评分 | 累计模型 / 工具 / 文件改写 | 最终条数 | 最终任务剩余模型槽 | 本次执行 ms / 含解释器启动 ms | 任务库 / 含锁和签名文件 B |
|---|---|---|---:|---:|---:|---:|
| 不中断 | accepted / 通过 | 2 / 1 / 1 | 1 | 0 | 135.15 / 719.05 | 16,384 / 24,576 |
| 中断后从头执行 | acceptance_failed / 失败 | 3 / 2 / 2 | 2 | 0 | 116.82 / 627.51 | 28,672 / 37,376 |
| 从结果游标恢复 | accepted / 通过 | 2 / 1 / 1 | 1 | 0 | 63.82 / 598.77 | 16,384 / 24,576 |

耗时为单次墙钟样本，中断臂仅计最后一次启动至结束。存储是完成后该臂目录的文件大小，从头重跑臂有两个任务。Memory DB、观察页和实验的外部事件账本单独存放。主动在命令已追加、结果未提交时杀进程的对照中，账本只有一条，恢复明确拒绝，原调用停于 `tool_started`。工具已知结果与未知结果走不同路径，是本轮恢复判断的主要证据。实模费用、成功率及延迟均未从 Mock 数据推断。

本机原始记录在 `~/.local/state/traceagent/p05-wAyegOQU/`，含 `release-ext4.log`、`release-ntfs.log`、`release-recovery.json`、`release-context.json`、`release-memory.json`。P0.3 回放保持 57 次请求、142/142 关键事实、0 次超预算；P0.4 固定检索 B3 的 Recall@2 和 MRR 均为 1，陈旧注入 0/10，登记变更任务通过独立评分。

## 边界、实模准备与 P0.6

进程退出后可继续未结束轮次，原 Session 的全部旧报告列表、Web 事件游标及 UI 连接未持久化。终态库表示结束时的事实。跨工作区移动、丢失观察页、证据与游标失配、Provider 或工具配置变化均需显式处理。当前优先保证一致性，每次落盘扫描历史和 L0，长任务的 CPU、峰值 RAM、写放大及跨主机恢复仍需测量。固定只开放给已知工作区的工具不是 OS 沙箱。

**实模预算待另行授权，本轮 0 POST。** 延续已验收的 `volcengine/doubao-seed-2.1-lite` 与 Magpie Chat Completions；关闭 SDK 重试，失败请求计入每臂上限。P0.2 已完成 3 项真实契约任务，14/18 POST，均首次通过。首次独立验收失败后的自主修复仍待自然观察。

| 配对实验 | 固定材料、唯一变化与独立评分 | 请求上限 |
|---|---|---:|
| Context | 固定 `9036bb9:scripts/context_replay.py`（blob `5f2085b4`）的双版本日志，以及既有 P0.2 订单多文件 pristine、冻结契约及隐藏评分。日志题要求给出对应版本的真实文件位置和诊断；订单题只移入允许修改文件在独立 pristine 上复测。两臂使用相同模型、任务、工具和输出余量，只切换请求选择策略。记录原始 usage、首个失败、反馈可见性及再修复。 | 2 题 × 2 臂 × 6 POST = 24 |
| Memory | 固定 `d115a7e:scripts/memory_replay.py`（blob `76a0d357`）的登记未变、已变及大小写异项目干扰。两臂共享来源库快照和检索器，仅开关注入，核对实际送入的节点 ID、读取顺序、版本判断、最终文件及隐藏评分。项目隔离单列泄漏数及模型是否采取了外项目建议。 | 3 对 × 2 臂 × 6 POST = 36 |

**P0.6 综合 Benchmark** 先把以上种子、契约、允许路径、L0 摘要和独立期望纳入版本化清单。每题固定 workspace 与数据库指纹、预算、环境和故障位置；各臂以独立可写工作区与库运行。第一组固定 Context/Memory，只改变恢复策略并注入四类中断；第二组固定恢复器和模型脚本，分别只改变 Context 或 Memory。所有失败、明确拒绝和额度耗尽样本保留。报告外部正确性、错误完成数、重复副作用、协议完整率、证据有效性、请求及工具差、存储峰值和多次测量的延迟分位数。通过条件为未知效果无自动重放、预算不增加、跨项目零污染、已知安全游标的恢复结果与独立检查一致；性能数据按样本量解释。离线留出集先行，真实组别随机化或交替运行后再比较实际输入 Token 和配对任务结果。

**改动范围**为 `src/trace_agent/checkpoint.py`、`session.py`、`bootstrap.py`、`cli.py`、`ui.py`、`observations.py`、`memory/store.py`，以及 `scripts/checkpoint_replay.py`、`tests/test_checkpoint.py`、本报告和 `VALIDATION.md`。可用 `git diff --stat d115a7e HEAD` 和 `git diff --check d115a7e HEAD` 核对本地检查点。
