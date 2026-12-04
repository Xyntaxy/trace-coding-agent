# Web 事件流：编号、缓存与游标

## 问题与基础原理

原 `AgentWebApp.record_event` 以 `len(events) + 1` 生成 ID。缓存最多 500 条，第 501 条后列表仍长 500，后续事件反复取得相同 ID。浏览器按 `after=已见最大 ID` 轮询，重复编号让新事件被漏掉或难以去重。缓存长度描述保留量，不能充当事件的全局序号。

## 当前实现与调用链

`AgentSession.trace → AgentWebApp.record_event → events_after → GET /api/events → web/app.js.pollEvents`。每个 `AgentWebApp` 初始化 `_next_event_id=1`；在 `event_lock` 内分配 ID、追加事件、递增计数并淘汰最早的事件。锁还保护轮询快照，所以同一个 Web App 实例内多线程写入的 ID 严格递增且互不重复；服务器重启或新建 Web App 会重新从 1 开始。

响应包含 `events/running/gap/cursor_ahead/oldest_available/latest_id`。若 `after < oldest_available - 1`，`gap=true`，返回当前仍保留的事件，明确告知旧事件无法补齐；未来游标标为 `cursor_ahead` 并返回可用缓存，浏览器重置本地游标。浏览器阻止并发轮询、按 ID 跳过已展示事件，并显示历史淘汰提示。当前协议只有进程内最近 500 条事件，没有持久化及可靠重放；重启后的 ID 仅在新进程内有意义，持久化时需要流身份及数据库中的连续序号。

## 最小可运行示例与实测

```powershell
python -m pytest -q tests/test_ui.py -k "retention or parallel_event or old_event_cursor" --basetemp .pytest-tmp\learning-events
```

`test_event_ids_remain_monotonic_after_retention_and_old_cursor_reports_gap` 连续写入 605 条，保留 ID 106–605。`test_parallel_event_writers_and_future_cursor` 用 12 个工作线程写入 950 条。HTTP 测试用 `after=1` 请求 502 条后的淘汰信息。修复前新增的两个边界测试均失败；修复后按上述测试和完整套件验证，完整结果见 `docs/analysis/VALIDATION.md`。

## 取舍与面试问题

内存计数器延续现有简单轮询架构；日后改为 SSE 或数据库事件表时，应把 `stream_id` 与 `event_id` 作为组合游标，保证重启及多进程路由能判断连续性。当前旧事件被淘汰后不能恢复；浏览器只能显示缺口并读取现存事件。事件来自当前 AgentSession，事件缓存上限仍是 500；`_upstream_trace` 发生在分配 ID 之后，外部打印顺序可能不同于分配顺序，但查询结果的顺序由锁保证。

**问：为什么 `len(events)+1` 不可靠？** 答：删除老事件后长度保持 500，无法表示累计写入次数。

**问：断线后旧游标怎么办？** 答：接口明确返回 `gap=true` 和最老可用 ID；客户端显示缺口并消费剩余事件。

**问：多进程共享编号怎么办？** 答：需要共享持久事件存储与流身份，进程内锁无法协调不同进程。
