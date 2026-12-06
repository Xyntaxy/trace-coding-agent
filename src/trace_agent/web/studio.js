// Every response belongs to an explicit Studio session. A late response cannot switch views.
let handle = '',
  catalog, report, panel = 'trace',
  viewEpoch = 0,
  panelEpoch = 0;
let sending = false,
  online = false,
  events = [],
  gapNotice = '',
  memoryLayer = 'L0',
  memoryOffset = 0,
  suite = '';
const pretty = value => esc(JSON.stringify(value, null, 2));
const block = (title, value) => `<details><summary>${esc(title)}</summary><pre>${pretty(value)}</pre></details>`;
const empty = text => `<p class="empty">${esc(text)}</p>`;
const readButton = ref => `<button class="ghost" data-ref="${esc(ref)}">回读 ${esc(ref.slice(0,22))}</button>`;
const val = value => value === '' || value == null ? '未提供' : value;
const warn = error => {
  $('notice').textContent = error.message || String(error);
};
async function api(path, params = {}, body) {
  const query = new URLSearchParams({
    session: handle,
    view: 'studio',
    ...params
  });
  const options = body === undefined ? {} : {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json'
    },
    body: JSON.stringify(body)
  };
  const response = await fetch(`/api/${path}?${query}`, options);
  const result = await response.json();
  if (!response.ok) throw Error(result.error || `HTTP ${response.status}`);
  return result;
}

function running(value) {
  busy = value;
  $('send').disabled = busy || sending || !online;
  $('cancel').disabled = !busy;
  $('send').textContent = busy ? '运行中…' : '发送任务';
  $('run-state').textContent = busy ? '正在执行' : 'Ctrl+Enter 发送';
}

function connection(ok) {
  online = ok;
  $('health').textContent = ok ? '本地服务已连接' : '连接中断 · 等待重连';
  $('health').dataset.error = String(!ok);
  running(busy);
}

function choices() {
  $('session-choice').replaceChildren(...catalog.sessions.filter(s => s.workspace === $('workspace-choice').value)
    .map(s => new Option(`${s.id}${s.running?' · 运行中':''}`, s.handle)));
  $('session-choice').value = handle;
  $('new-session').disabled = !catalog.can_create;
}
async function start() {
  catalog = await api('sessions', {
    session: ''
  });
  $('workspace-choice').replaceChildren(...catalog.workspaces.map(w => {const option=new Option(w.split(/[\\/]/).filter(Boolean).pop() || w, w);option.title=w;return option;}));
  const saved = sessionStorage.getItem('trace-studio-session');
  await switchTo(catalog.sessions.some(s => s.handle === saved) ? saved : catalog.default);
}
async function switchTo(id) {
  handle = id;
  sessionStorage.setItem('trace-studio-session', id);
  viewEpoch++;
  panelEpoch++;
  currentState = null;
  selectedTurn = null;
  report = null;
  events = [];
  lastEventId = 0;
  gapNotice = '';
  memoryOffset = 0;
  sending = false;
  running(false);
  $('notice').textContent = '';
  $('task').value = '';
  $('checkpoint-id').value = '';
  $('contract-kind').value = '';
  $('pytest-fields').hidden = true;
  $('allowed').value = '';
  $('nodes').value = '';
  $('workspace-choice').value = catalog.sessions.find(s => s.handle === id).workspace;
  choices();
  paintEvents();
  $('diff').textContent = '点击刷新以读取当前工作区差异';
  $('conversation').replaceChildren();
  $('reports').replaceChildren();
  $('inspector').replaceChildren();
  renderReport(null);
  await loadState();
}
async function loadState() {
  const token = viewEpoch;
  const state = await api('state');
  if (token !== viewEpoch) return;
  selectedTurn = selectedTurn ?? state.reports.at(-1)?.turn ?? null;
  render(state);
  running(state.session.running);
  connection(true);
  await selectReport(selectedTurn);
}
let reportEpoch = 0;
async function selectReport(turn) {
  const token = viewEpoch,
    serial = ++reportEpoch;
  selectedTurn = turn;
  const item = turn === null ? null : await api('report', {
    turn
  });
  if (token !== viewEpoch || serial !== reportEpoch) return;
  report = item;
  renderReport(item);
  document.querySelectorAll('.history-item').forEach(b => b.classList.toggle('active', Number(b.dataset.turn) === turn));
  paintEvents();
  await showPanel(panel);
}

function paintEvents() {
  const shown = events.filter(e => !$('filter-events').checked || e.turn === selectedTurn);
  $('activity').replaceChildren();
  if (gapNotice || !shown.length) {
    const note = document.createElement('small');
    note.textContent = gapNotice || '暂无事件';
    $('activity').append(note);
  }
  for (const e of shown) {
    const node = document.createElement('div');
    node.className = 'event';
    node.textContent = `#${e.id} · 第 ${e.turn} 轮${e.step?' · 步骤 '+e.step:''}  ${e.message}`;
    $('activity').append(node);
  }
  $('activity').scrollTop = $('activity').scrollHeight;
}
let lastProofRead = 0,
  displayedProof = '';
async function poll() {
  const token = viewEpoch;
  try {
    if (!currentState) {
      await start();
      return;
    }
    const data = await api('events', {
      after: lastEventId
    });
    if (token !== viewEpoch) return;
    const reconnect = !online, wasRunning = busy;
    connection(true);
    if (data.gap || data.cursor_ahead) {
      events = [];
      lastEventId = data.oldest_available - 1;
      gapNotice = `从保留事件 #${data.oldest_available} 继续。`;
    }
    if (data.events.length || data.cursor_ahead) {
      events = events.concat(data.events.filter(e => e.id > lastEventId)).slice(-500);
      lastEventId = data.latest_id;
      paintEvents();
    }
    running(data.running);
    if(panel==='checkpoints' && wasRunning!==busy)await showPanel(panel);
    if (reconnect || data.revision !== currentState.revision) {
      if (!sending) await loadState();
    } else if (panel === 'verification' && report && !data.running && Date.now() - lastProofRead > 5000) {
      const serial = panelEpoch,
        turn = report.turn;
      lastProofRead = Date.now();
      const proof = await api('verification', {
        turn
      });
      if (serial === panelEpoch && JSON.stringify(proof) !== displayedProof) await showPanel(panel, proof);
    }
  } catch (e) {
    if (token === viewEpoch) {
      connection(false);
      if (e.message === 'unknown Studio session') currentState = null;
    }
  } finally {
    setTimeout(poll, 800);
  }
}
async function run(path, body) {
  if (sending || busy || !online) return;
  const token = viewEpoch;
  sending = true;
  running(true);
  $('notice').textContent = '';
  try {
    const state = await api(path, {}, body);
    if (token !== viewEpoch) return;
    selectedTurn = state.reports.at(-1)?.turn ?? null;
    render(state);
    $('task').value = '';
    await selectReport(selectedTurn);
    await diff();
  } catch (e) {
    if (token === viewEpoch) warn(e);
  } finally {
    if (token === viewEpoch) {
      sending = false;
      running(false);
    }
  }
}

function submit(e) {
  e.preventDefault();
  const task = $('task').value.trim();
  if (!task) return;
  const body = {
      task
    },
    kind = $('contract-kind').value;
  if (kind) {
    body.contract = {
      kind
    };
    if (kind === 'code') {
      const lines = id => $(id).value.split('\n').map(s => s.trim()).filter(Boolean);
      body.contract.allowed_files = lines('allowed');
      body.contract.pytest_nodes = lines('nodes');
    }
  }
  if ($('checkpoint-id').value.trim()) body.checkpoint_id = $('checkpoint-id').value.trim();
  run('send', body);
}
async function diff() {
  const token = viewEpoch;
  try {
    const d = await api('diff');
    if (token === viewEpoch) $('diff').textContent = (d.diff || '暂无 Git 跟踪文件差异') + (d.truncated ? '\n… 输出已截短' : '');
  } catch (e) {
    if (token === viewEpoch) $('diff').textContent = e.message;
  }
}

function contextView() {
  if (!report) return empty('选择已结束的任务查看模型输入。');
  return (report.context_steps || []).map((s, i) => `<article class="row"><h3>步骤 ${Number(s.step)} · ${s.sent?'已发送':'未发送'}</h3>${facts([
    ['输入估算 / 上限',`${val(s.estimated_input)} / ${val(s.input_limit)}`],['Provider 实际输入',val(s.actual_prompt_tokens)],['Provider 实际输出',val(report.model_usage?.[i]?.completion_tokens)],['实际输入 − 估算',val(s.actual_minus_estimate)],['窗口 / 输出预留',`${val(s.budget?.window)} / ${val(s.budget?.output)}`],['记忆注入 / 已召回',`${s.injected?.length??0} / ${val(s.retrieved)}`]])}
    ${s.reason?empty(s.reason):''}${block('来源用量、保留项与裁剪原因',{by_source:s.by_source,retained:s.retained,omitted_groups:s.omitted_groups,tools:s.tool_views,memory:s.memory_views,margin:s.budget?.margin})}${s.history_ref?readButton(s.history_ref):''}</article>`).join('') + refs();
}

function refs() {
  const values = new Set();
  for (const t of report?.tool_executions || [])
    if (t.result?.observation_ref) values.add(t.result.observation_ref);
  for (const s of report?.context_steps || []) {
    for (const tool of s.tool_views || []) if(tool.observation_ref)values.add(tool.observation_ref);
    for (const v of s.memory_views || []) {
      if (v.observation_ref) values.add(v.observation_ref);
      for (const ref of v.source_ids || [])
        if (ref.startsWith('l0:')) values.add(ref);
    }
  }
  return [...values].map(readButton).join('');
}
async function showPanel(name, knownProof) {
  panel = name;
  const token = ++panelEpoch;
  $('trace-panel').hidden = name !== 'trace';
  $('inspector').hidden = name === 'trace';
  document.querySelectorAll('[data-panel]').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.panel === name)));
  if (name === 'trace') return;
  const target = $('inspector');
  target.textContent = '正在读取…';
  let html = '';
  try {
    if (name === 'context') html = '<h2>Context Inspector</h2>' + contextView();
    if (name === 'verification') {
      html = '<h2>Verification Inspector</h2>';
      if (!report) html += empty('暂无任务验收记录');
      else {
        const proof = knownProof || await api('verification', {
          turn: report.turn
        });
        if (token !== panelEpoch) return;
        lastProofRead = Date.now();
        displayedProof = JSON.stringify(proof);
        html += facts([
            ['任务终态', report.status],
            ['结束时验收', report.acceptance.status],
            ['当前证据状态', proof.status],
            ['当前工作区指纹', proof.snapshot || '无法核查']
          ]) + block('固定任务契约', report.acceptance.contract || null) + block('文件与指纹', {
            recorded: proof.recorded,
            files: proof.files
          }) +
          proof.attempts.map((a, i) => block(`第 ${i+1} 次验收 · 步骤 ${a.step} · ${a.passed?'通过':'失败'} · ${a.current?'当前有效':'无当前有效证据'}`, a)).join('') + block('验证证据', proof.evidence) + '<button id="proof-refresh">重新核查工作区</button>';
      }
    }
    if (name === 'memory') {
      const m = await api('memory', {
        layer: memoryLayer,
        offset: memoryOffset
      });
      html = '<h2>Memory Explorer</h2>' + facts([
          ['项目', currentState.memory.project || '记忆关闭']
        ]) + block('本轮检索排名、信号与筛选原因', report?.retrieval_trace || {}) + block('各步注入与省略', (report?.context_steps || []).map(s => ({
          step: s.step,
          views: s.memory_views
        }))) + (report?.memory_evidence || []).map(renderMemoryEvidence).join('') +
        `<label>项目节点层级<select id="layer">${['L0','L1','L2','L3'].map(l=>`<option ${l===memoryLayer?'selected':''}>${l}</option>`).join('')}</select></label>` +
        (m.rows.map(n => `<div class="row">${block(n.node_type+' · '+n.node_id,n)}${n.layer==='L0'?readButton(n.node_id):''}</div>`).join('') || empty('此层暂无记录')) +
        `<button data-offset="${Math.max(0,memoryOffset-25)}" ${memoryOffset?'':'disabled'}>上页</button><button data-offset="${Number(m.next_offset)}" ${m.next_offset===null?'disabled':''}>下页</button>`;
    }
    if (name === 'checkpoints') {
      const list = await api('checkpoints');
      html = '<h2>Checkpoint Management</h2><button id="check-refresh">刷新</button>' + (busy ? '<button id="pause">请求暂停</button>' : '') + (list.map(c => `<article class="row"><h3>${esc(c.id)}</h3>${facts([['生命周期',c.lifecycle],['游标',`${val(c.phase)} · ${val(c.step)}`],['剩余模型槽',val(c.budget?.remaining)]])}${empty(c.reason||'')}${block('额度、调用与工作区变化',c)}${['interrupted','paused'].includes(c.lifecycle) && !busy && (!currentState.session.turns || currentState.session.checkpoint_id===c.id)?`<button data-resume="${esc(c.id)}">恢复</button>`:''}</article>`).join('') || empty('当前工作区暂无持久化任务'));
    }
    if (name === 'evaluation') {
      const d = await api('evaluation');
      html = '<h2>Evaluation Dashboard</h2>';
      if (!d.rows.length) html += empty('未配置结果目录或尚无实验记录');
      else {
        const groups = [...new Set(d.rows.map(r => r.suite))];
        if (!groups.includes(suite)) suite = groups[0];
        html += `<label>实验组<select id="suite">${groups.map(g=>`<option ${g===suite?'selected':''}>${esc(g)}</option>`).join('')}</select></label>` + block('策略聚合', d.summary.filter(g => g.suite === suite)) + d.rows.map((r, i) => r.suite === suite ? `<div class="row"><button class="ghost" data-row="${i}">${esc(r.task)} · ${esc(r.strategy)}</button> ${esc(r.outcome)} · ${r.provider==='scripted'?'离线 Mock':r.provider==='historical_magpie'?'真实模型归档':esc(r.provider)}</div>` : '').join('');
      }
    }
    if (token === panelEpoch) target.innerHTML = html;
  } catch (e) {
    if (token === panelEpoch) target.textContent = e.message;
  }
}
$('inspector-tabs').onclick = e => {
  if (e.target.dataset.panel) showPanel(e.target.dataset.panel);
};
$('inspector').onchange = e => {
  if (e.target.id === 'layer') {
    memoryLayer = e.target.value;
    memoryOffset = 0;
  } else if (e.target.id === 'suite') suite = e.target.value;
  showPanel(panel);
};
$('inspector').onclick = async e => {
  const b = e.target.closest('button');
  if (!b) return;
  const token = panelEpoch;
  try {
    if (b.dataset.ref) {
      const page = await api('observation', {
        ref: b.dataset.ref,
        offset: b.dataset.page || 0
      });
      if (token !== panelEpoch) return;
      const box = document.createElement('div');
      box.innerHTML = `<pre>${esc(page.content)}</pre>${page.next_offset===null?'':`<button data-ref="${esc(page.ref)}" data-page="${Number(page.next_offset)}">下一页</button>`}${page.original_ref?readButton(page.original_ref):''}`;
      b.replaceWith(box);
    }
    if (b.dataset.row !== undefined) {
      const v = await api('evaluation', {
        row: b.dataset.row
      });
      if (token !== panelEpoch) return;
      const box = document.createElement('details');
      box.open = true;
      box.innerHTML = `<summary>${esc(v.row.task)} · ${esc(v.row.strategy)}</summary>${facts([['模型',v.row.model],['执行 / 独立评分',`${v.row.status} / ${val(v.row.scored)}`],['原因',val(v.row.reason)],['模型 / 工具调用',`${val(v.row.model_calls)} / ${val(v.row.tool_calls)}`],['估算输入',val(v.row.estimated_input)],['实际输入 / 输出',`${val(v.row.prompt_tokens)} / ${val(v.row.completion_tokens)}`],['耗时 ms',val(v.row.elapsed_ms)]])}${block('任务版本、配置和原始指标',v.row)}${block('关联原始运行记录',v.raw)}`;
      b.replaceWith(box);
    }
    if (b.dataset.offset !== undefined) {
      memoryOffset = Number(b.dataset.offset);
      showPanel(panel);
    }
    if (b.dataset.resume) await run('resume', {
      checkpoint_id: b.dataset.resume
    });
    if (b.id === 'pause') {
      const d = await api('pause', {}, {});
      $('notice').textContent = d.requested ? '已请求在安全边界暂停' : '当前没有可暂停的持久化任务';
    }
    if (b.id === 'proof-refresh' || b.id === 'check-refresh') await showPanel(panel);
  } catch (err) {
    warn(err);
  }
};
$('workspace-choice').onchange = async () => {
  choices();
  const id = $('session-choice').options[0]?.value;
  if (id) await switchTo(id);
  else await create();
};
async function create() {
  try {
    const r = await api('sessions', {}, {
      workspace: $('workspace-choice').value
    });
    catalog = await api('sessions');
    await switchTo(r.handle);
  } catch (e) {
    warn(e);
  }
}
$('session-choice').onchange = e => switchTo(e.target.value).catch(warn);
$('new-session').onclick = create;
$('filter-events').onchange = paintEvents;
$('contract-kind').onchange = e => {
  $('pytest-fields').hidden = e.target.value !== 'code';
};
$('composer').onsubmit = submit;
$('task').onkeydown = e => {
  if (e.key === 'Enter' && e.ctrlKey) submit(e);
};
$('refresh-diff').onclick = diff;
$('cancel').onclick = () => api('cancel', {}, {}).then(d => {
  $('notice').textContent = d.requested ? '已请求停止' : '当前无运行任务';
}).catch(warn);
$('welcome').onclick = e => {
  if (e.target.dataset.prompt) {
    $('task').value = e.target.dataset.prompt;
    $('task').focus();
  }
};
window.addEventListener('focus', async () => {
  if (!currentState) return;
  try {
    catalog = await api('sessions');
    choices();
  } catch (e) {
    warn(e);
  }
});
running(false);
poll();
