const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replace(/[&<>"']/g, char => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
}[char]));

function inlineMarkdown(value) {
  return value
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    .replace(/\*([^*]+)\*/g, '<em>$1</em>');
}

function markdown(value) {
  const codeBlocks = [];
  const source = String(value ?? '').replace(/```([\w-]*)\r?\n([\s\S]*?)```/g, (_match, language, code) => {
    const token = `@@CODE_BLOCK_${codeBlocks.length}@@`;
    codeBlocks.push(`<pre class="md-code"><code data-language="${esc(language)}">${esc(code.replace(/\s+$/, ''))}</code></pre>`);
    return `\n${token}\n`;
  });
  const lines = esc(source).split(/\r?\n/);
  const output = [];
  let list = null;
  const closeList = () => {
    if (list) output.push(`</${list}>`);
    list = null;
  };

  for (const line of lines) {
    const trimmed = line.trim();
    if (!trimmed) { closeList(); continue; }
    if (/^@@CODE_BLOCK_\d+@@$/.test(trimmed)) {
      closeList(); output.push(trimmed); continue;
    }
    const heading = trimmed.match(/^(#{1,3})\s+(.+)$/);
    if (heading) {
      closeList();
      const level = heading[1].length + 2;
      output.push(`<h${level}>${inlineMarkdown(heading[2])}</h${level}>`);
      continue;
    }
    const bullet = trimmed.match(/^[-*]\s+(.+)$/);
    const numbered = trimmed.match(/^\d+[.)]\s+(.+)$/);
    if (bullet || numbered) {
      const type = bullet ? 'ul' : 'ol';
      if (list !== type) { closeList(); output.push(`<${type}>`); list = type; }
      output.push(`<li>${inlineMarkdown((bullet || numbered)[1])}</li>`);
      continue;
    }
    closeList();
    if (trimmed.startsWith('&gt; ')) {
      output.push(`<blockquote>${inlineMarkdown(trimmed.slice(5))}</blockquote>`);
    } else {
      output.push(`<p>${inlineMarkdown(trimmed)}</p>`);
    }
  }
  closeList();
  return output.join('').replace(/@@CODE_BLOCK_(\d+)@@/g, (_match, index) => codeBlocks[Number(index)]);
}
let busy = false;
let lastEventId = 0;
let currentState = null;
let selectedTurn = null;

function facts(items) {
  return items.map(([key, value]) =>
    `<div class="fact"><span>${esc(key)}</span><span title="${esc(value)}">${esc(value)}</span></div>`
  ).join('');
}

function render(state) {
  currentState = state;
  $('session').innerHTML = facts([
    ['标识', state.session.id], ['已开始轮次', state.session.turns],
    ['上下文消息', state.session.messages], ['单任务步数上限', state.session.max_steps],
    ['工作区', state.session.workspace]
  ]);
  $('tools').innerHTML = state.tools.map(item => `<span class="tag">${esc(item)}</span>`).join('');
  $('memory').innerHTML = facts([
    ['模式', state.memory.mode], ['项目', state.memory.project || '—'],
    ['数据库', state.memory.database || '—']
  ]);
  $('welcome').classList.toggle('hidden', state.conversation.length > 0);
  $('conversation').innerHTML = state.conversation.length
    ? state.conversation.map(message => `<div class="message ${esc(message.role)}"><div class="role">${message.role === 'user' ? 'You' : 'Agent'}</div><div class="content markdown-body">${markdown(message.content)}</div></div>`).join('')
    : '';
  $('conversation').scrollTop = $('conversation').scrollHeight;


  $('reports').innerHTML = state.reports.length
    ? [...state.reports].reverse().map(report => `<button class="history-item ${selectedTurn === report.turn ? 'active' : ''}" data-turn="${Number(report.turn)}">第 ${Number(report.turn)} 轮 · ${esc(report.status)}<small>${esc(report.task)}</small></button>`).join('')
    : '<div class="empty">暂无任务</div>';
  $('reports').querySelectorAll('.history-item').forEach(button => {
    button.addEventListener('click', () => selectReport(Number(button.dataset.turn)).catch(warn));
  });

}

function renderReport(report) {
  if (!report) {
    $('report').className = 'empty'; $('report').textContent = '完成任务后显示';
    $('calls').innerHTML = '暂无工具调用'; $('memories').innerHTML = '暂无召回记忆';
    $('file-diffs').innerHTML = '暂无文件变更';
    return;
  }
  selectedTurn = report.turn;
  const verificationLabels = {
    verified: '改动已有检查证据', partial: '部分改动已检查',
    failed: '检查失败', unverified: '改动尚未检查', not_required: '无待检查改动'
  };
  const acceptance = {accepted: '已按约定验收', failed: '验收失败', pending: '等待验收', unspecified: '未指定验收条件'};
  const scopes = (report.verification_evidence || []).map(item =>
    `${item.scope}: ${item.files.join(', ')} (${item.command})`).join('\n');
  $('report').className = 'report-grid';
  $('report').innerHTML = `<div class="metric"><small>运行结束时的状态</small><strong class="status-${esc(report.status)}">${esc(report.status)}</strong><small>${esc(acceptance[report.acceptance?.status] || acceptance.unspecified)}</small></div><div class="metric"><small>执行步数</small><strong>${report.steps}</strong></div><div class="metric"><small>改动文件</small><strong>${report.changed_files.length}</strong></div><div class="metric"><small>文件检查状态（不代表任务验收）</small><strong class="${esc(report.verification_status)}">${esc(verificationLabels[report.verification_status] || report.verification_status)}</strong>${scopes ? `<pre>${esc(scopes)}</pre>` : ''}</div>`;
  $('calls').innerHTML = report.tool_executions.length
    ? report.tool_executions.map((item) => `<details><summary>步骤 ${Number(item.step)} · ${esc(item.name)} · ${item.ok ? '成功' : '错误'} · ${Number(item.duration_ms || 0).toFixed(1)} ms</summary><pre>${esc(JSON.stringify({arguments: item.arguments, result: item.result, error: item.error}, null, 2))}</pre></details>`).join('')
    : '<div class="empty">本轮没有工具调用</div>';
  $('memories').innerHTML = report.memory_evidence?.length
    ? report.memory_evidence.map(renderMemoryEvidence).join('')
    : '<div class="empty">本轮没有召回长期记忆</div>';
  $('file-diffs').innerHTML = report.file_diffs.length
    ? report.file_diffs.map(item => `<details><summary>${esc(item.path)} · <span class="diff-count">+${item.additions}</span> / -${item.deletions}</summary><pre>${esc(item.diff)}</pre></details>`).join('')
    : '<div class="empty">本轮没有文件变更</div>';
}

function renderMemoryEvidence(memory) {
  const trace = (memory.trace || []).map((node, index) => {
    const relation = index > 0
      ? `<div class="trace-relation">来源关系 ${esc(node.relation || '')}</div>`
      : '';
    return `${relation}<div class="trace-node"><b>${esc(node.layer)}</b><span>${esc(node.node_type)}</span><p>${esc(node.content)}</p></div>`;
  }).join('');
  const entities = (memory.entities || []).map(entity =>
    `<span class="entity-chip">${esc(entity.type)} · ${esc(entity.name)}</span>`
  ).join('');
  return `<div class="memory-evidence"><div class="memory-head"><strong>${esc(memory.layer)} · ${esc(memory.node_type)}</strong><small>${esc(memory.validity || '历史记录')} · ${esc(memory.evidence_kind || '')} · score ${Number(memory.score || 0).toFixed(3)}</small></div><div class="trace-chain">${trace}</div>${entities ? `<div class="entity-list">${entities}</div>` : ''}</div>`;
}
