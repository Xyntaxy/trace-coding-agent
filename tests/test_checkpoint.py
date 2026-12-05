import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from trace_agent.acceptance import TaskContract
from trace_agent.checkpoint import CheckpointError, Journal, Paused
from trace_agent.context import ContextBudget
from trace_agent.memory import MemoryService
from test_context import DONE, call, group, setup, assert_wire

SCRIPT = Path(__file__).resolve().parents[1]/'scripts'/'checkpoint_replay.py'


@pytest.fixture
def work(tmp_path, monkeypatch):
    root = tmp_path/'work'
    root.mkdir()
    monkeypatch.setenv('TRACE_CHECKPOINT_DIR',str(tmp_path/'checkpoints'))
    monkeypatch.setenv('TRACE_OBSERVATION_DIR',str(tmp_path/'pages'))
    return root


def session(work, script, steps=6, mem=True, budget=None):
    s = setup(work, script, budget=budget or ContextBudget(), memory=MemoryService(work,trace=lambda _:None) if mem else None)
    s.max_steps = steps
    return s


def worker(work, op, cut=''):
    return subprocess.run([sys.executable,str(SCRIPT),'--worker',str(work.parent),op,cut],
                          capture_output=True,text=True,timeout=30)


def check(value='2'):
    code = f'import json,pathlib;print(json.dumps({{"checks":{{"value":pathlib.Path("v").read_text()=={value!r}}}}}))'
    return TaskContract('code', ('v',), check_argv=(sys.executable,'-c',code), required_checks=('value',))


@pytest.mark.parametrize('cut', ['[CHECKPOINT] ready step=1 ', '[CHECKPOINT] tools_ready step=1 ',
                                '[CHECKPOINT] accepted step=2 '])
def test_process_exit_and_reopen_at_safe_boundaries(work, cut):
    (work/'ledger.txt').write_text('')
    assert worker(work,'original',cut).returncode==87
    result=worker(work,'resume')
    assert result.returncode==0,result.stderr
    row=json.loads(result.stdout)
    assert row['scored'] and row['valid'] and row['steps']==2
    assert (work.parent/'events').read_text().splitlines().count('tool')==1
    db=Journal(work,'original')
    saved=db.inspect()
    assert saved['phase']=='terminal' and saved['budget']['remaining']==0
    assert saved['memory_task'] and saved['cleanup_eligible']
    assert worker(work,'resume').returncode!=0
    assert db.prune()['removed'] is False and db.path.exists()
    assert db.prune(apply=True)['removed'] and not db.path.exists()
    assert (work/'ledger.txt').read_text().splitlines()==['entry']


@pytest.mark.parametrize('cut,phase', [('after_effect','tool_started'),('[CHECKPOINT] checking','checking')])
def test_inflight_unknown_stays_for_review(work, cut, phase):
    (work/'ledger.txt').write_text('')
    assert worker(work,'original',cut).returncode==87
    j=Journal(work,'original')
    info=j.inspect()
    assert info['status']=='waiting_review' and info['phase']==phase
    assert info['budget']['tools_started']==1
    assert info['budget']['attempts_used']==int(phase=='checking')
    assert worker(work,'resume').returncode!=0
    assert (work/'ledger.txt').read_text().splitlines()==['entry']
    with pytest.raises(CheckpointError,match='terminal'):
        j.prune(True)


def test_two_processes_one_owner_and_project_isolation(work):
    (work/'ledger.txt').write_text('')
    assert worker(work,'original','[CHECKPOINT] ready step=1 ').returncode==87
    j=Journal(work,'original')
    with j.writer():
        assert 'already has a writer' in worker(work,'resume').stderr
    with pytest.raises(CheckpointError,match='not found'):
        Journal(work.parent/'other','original').load()
    assert worker(work,'resume').returncode==0


def test_crash_inside_sql_update_leaves_previous_complete_revision(work):
    (work/'ledger.txt').write_text('')
    assert worker(work,'original','[CHECKPOINT] ready step=1 ').returncode==87
    before=Journal(work,'original').load()
    code="""import os,sys
from pathlib import Path
from trace_agent.checkpoint import Journal
j=Journal(Path(sys.argv[1]),'original')
with j.writer():
    j.load()
    original=j._replace
    def die(db,table,text):
        original(db,table,text)
        os._exit(88)
    j._replace=die
    j.save('blocked',1,{'reason':'test'})"""
    assert subprocess.run([sys.executable,'-c',code,str(work)],timeout=20).returncode==88
    assert Journal(work,'original').load()==before
    assert worker(work,'resume').returncode==0


def test_tampered_contract_body_and_schema_version(work, monkeypatch):
    s=session(work,[DONE]);s.trace=lambda msg:s.request_pause() if msg.startswith('[CHECKPOINT] ready') else None
    with pytest.raises(Paused): s.send('inspect',contract=TaskContract('read_only'),checkpoint_id='r')
    j=Journal(work,'r')
    with monkeypatch.context() as m:
        m.setattr('trace_agent.checkpoint.FORMAT',2)
        with pytest.raises(CheckpointError,match='version'): j.load()
    with sqlite3.connect(j.path) as db:
        db.execute("UPDATE head SET body=replace(body,'read_only','code')")
    with pytest.raises(CheckpointError,match='checksum'): session(work,[]).resume('r')


def test_pause_after_failure_then_continue_with_original_budget_and_contract(work):
    (work/'v').write_text('0')
    put=lambda v: group(call('write'+v,'write_file',path='v',content=v))
    s=session(work,[put('1'),DONE],steps=4)
    s.trace=lambda msg:s.request_pause() if msg.startswith('[CHECKPOINT] ready step=2') else None
    with pytest.raises(Paused): s.send('repair v',contract=check(),checkpoint_id='r')
    j=Journal(work,'r'); state=j.load()['state']
    assert j.inspect()['status']=='paused' and state['budget']['attempts_used']==1
    assert state['budget']['remaining']==2 and state['runtime']['pending_files']==['v']
    reopened=session(work,[put('2'),DONE],steps=90)
    result=reopened.resume('r').report
    assert result.status=='completed' and result.steps==4 and result.turn==1
    assert [a['passed'] for a in result.acceptance['attempts']]==[False,True]
    assert len(result.tool_executions)==2 and len(result.model_usage)==4
    for (messages,tools), manifest in zip(reopened.client.calls,result.context_steps[2:],strict=True):
        assert_wire(messages,tools,manifest)
    assert j.load()['state']['budget']['remaining']==0


def test_external_edit_invalidates_accepted_evidence_before_resume(work):
    (work/'ledger.txt').write_text('')
    assert worker(work,'original','[CHECKPOINT] accepted').returncode==87
    (work/'ledger.txt').write_text('different')
    result=worker(work,'resume')
    assert result.returncode==0,result.stderr
    row=json.loads(result.stdout)
    assert row['status']=='acceptance_failed' and not row['valid'] and row['pending']==['ledger.txt']
    assert (work.parent/'events').read_text().splitlines().count('model')==2


def test_model_slot_lost_and_budget_stops_without_extra_request(work):
    (work/'ledger.txt').write_text('')
    assert worker(work,'original','[CHECKPOINT] model_started step=2').returncode==87
    result=worker(work,'resume'); assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)['status']=='step_limit'
    assert Journal(work,'original').inspect()['budget']['remaining']==0
    assert (work.parent/'events').read_text().splitlines().count('model')==1


@pytest.mark.parametrize('corrupt',['archive','memory'])
def test_missing_archive_or_l0_ref_refuses_before_provider(work, corrupt):
    (work/'long').write_text('x'*15000)
    s=session(work,[group(call('read','read_file',path='long'))]); s.trace=lambda msg:s.request_pause() if msg.startswith('[CHECKPOINT] ready step=1') else None
    with pytest.raises(Paused):s.send('read',checkpoint_id='r')
    j=Journal(work,'r'); state=j.load()['state']
    assert any(kind=='l0' for kind,_ in state['messages']) and 'x'*100 not in j.path.read_bytes().decode(errors='ignore')
    if corrupt=='archive':
        (s.observations.root/state['observation_refs'][0]).unlink()
    else:
        with sqlite3.connect(s.memory.store.path) as db:
            db.execute("UPDATE nodes SET content='changed' WHERE node_type='tool_result'")
    target=session(work,[])
    with pytest.raises(CheckpointError):target.resume('r')
    assert not target.client.calls


def test_credential_in_task_or_provider_message_never_enters_checkpoint(work,monkeypatch):
    key='private-credential-for-fixture'
    monkeypatch.setenv('OPENAI_API_KEY',key)
    s=session(work,[],mem=False)
    with pytest.raises(CheckpointError,match='sensitive'): s.send(key,checkpoint_id='one')
    assert not Journal(work,'one').path.exists()
    s=session(work,[group(call('write','write_file',path='v',content=key))],mem=False)
    with pytest.raises(CheckpointError,match='sensitive'): s.send('repair',checkpoint_id='two')
    j=Journal(work,'two'); assert j.inspect()['phase']=='blocked' and key.encode() not in j.path.read_bytes()
    assert not (work/'v').exists()


def test_terminal_budget_and_execution_errors(work):
    s=session(work,[RuntimeError('provider unavailable')],mem=False)
    assert s.send('inspect',checkpoint_id='model').report.status=='model_error'
    assert Journal(work,'model').inspect()['status']=='model_error'
    s=session(work,[DONE],budget=ContextBudget(512,128,64))
    assert s.send('large'*1000,checkpoint_id='context').report.status=='context_budget_exceeded'
    assert Journal(work,'context').inspect()['budget']['remaining']==s.max_steps
    s=session(work,[DONE]);s.trace=lambda msg:s.request_cancel() if msg.startswith('[CHECKPOINT] ready') else None
    assert s.send('stop',checkpoint_id='cancel').cancelled
    assert Journal(work,'cancel').inspect()['status']=='cancelled'


def test_pending_group_reconciled_without_duplicate_effect_and_cancelled_unknown(work):
    class Stop(BaseException):
        pass
    s=session(work,[group(call('one','write_file',path='a',content='a'),call('two','write_file',path='b',content='b'))])
    def cut(msg):
        if msg.startswith('[CHECKPOINT] tools_ready') and (work/'a').exists():
            raise Stop()
    s.trace=cut
    with pytest.raises(Stop): s.send('write files',checkpoint_id='group')
    (work/'a').write_text('external')
    fresh=session(work,[DONE],steps=1)
    fresh.trace=lambda msg:fresh.request_cancel() if msg.startswith('[STEP') else None
    fresh.resume('group')
    assert not (work/'b').exists()
    assert [x['tool_call_id'] for x in fresh.messages if x['role']=='tool']==['one','two']
    assert 'Skipped before execution' in next(x['content'] for x in fresh.messages if x.get('tool_call_id')=='two')
    assert 'a' in fresh.runtime.pending_files
    (work/'ledger.txt').write_text('')
    assert worker(work,'original','after_effect').returncode==87
    j=Journal(work,'original'); info=j.inspect()
    assert 'ledger.txt' in info['changed_since_checkpoint'] and info['call']['name']=='run_command'
    closed=j.cancel(); assert closed['status']=='cancelled'
    with sqlite3.connect(work/'.trace-agent/memory.db') as db:
        assert db.execute('SELECT status FROM tasks WHERE task_id=?',(closed['memory_task'],)).fetchone()==('cancelled',)
    assert (work/'ledger.txt').read_text().splitlines()==['entry']


def test_bad_protocol_and_tool_timeout_have_distinct_records(work):
    s=session(work,[group(call('dup','list_files'),call('dup','list_files'))])
    r=s.send('inspect',checkpoint_id='bad').report
    assert r.status=='context_protocol_error' and not r.tool_executions
    s=session(work,[group(call('wait','run_command',command=f'"{sys.executable}" -c "import time;time.sleep(1)"')),DONE])
    s.router.runtime.command_timeout=0.1
    r=s.send('inspect',checkpoint_id='timeout').report
    assert r.tool_executions[0].result['timed_out']
    j=Journal(work,'timeout')
    assert j.load()['state']['tool_results'][0]['timed_out'] and j.inspect()['lifecycle']=='unverified'


def test_second_process_cannot_enter_while_resumer_is_executing(work):
    (work/'ledger.txt').write_text('')
    assert worker(work,'original','[CHECKPOINT] ready step=1 ').returncode==87
    command = [sys.executable,str(SCRIPT),'--worker',str(work.parent),'resume','hold_resume']
    with subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True) as process:
        try:
            assert process.stdout.readline().strip()=='locked'
            assert 'already has a writer' in worker(work,'resume').stderr
        finally:
            output, _ = process.communicate('\n',timeout=10)
    assert process.returncode == 0 and json.loads(output)['scored']



def test_terminal_commit_fault_rolls_back_memory_and_preserves_accepted_cursor(work,monkeypatch):
    j=Journal(work,'r')
    s=session(work,[DONE]); real=Journal._replace
    def fail(self,db,table,text):
        real(self,db,table,text)
        if table=='journal.head' and json.loads(text)['phase']=='terminal':
            raise sqlite3.OperationalError('injected commit failure')
    with monkeypatch.context() as m:
        m.setattr(Journal,'_replace',fail)
        with pytest.raises(sqlite3.OperationalError):s.send('inspect',contract=TaskContract('read_only'),checkpoint_id='r')
    prior=j.load(); assert prior['phase']=='accepted'
    task_id=prior['state']['memory']['task']
    assert all(n.node_type!='final_answer' for n in s.memory.store.task_nodes(task_id,'L0'))
    fresh=session(work,[]); report=fresh.resume('r').report
    assert report.acceptance['status']=='accepted' and len(fresh.client.calls)==0
    assert sum(n.node_type=='final_answer' for n in s.memory.store.task_nodes(task_id,'L0'))==1


def test_cli_inspect_and_web_report_share_terminal_state(work,monkeypatch,capsys):
    from trace_agent.cli import main
    from trace_agent.ui import AgentWebApp
    app=AgentWebApp(session(work,[DONE],mem=False))
    state=app.send('inspect',checkpoint_id='inspect')
    monkeypatch.delenv('OPENAI_API_KEY',raising=False)
    monkeypatch.setattr(sys,'argv',['trace-agent','--workspace',str(work),'--inspect-checkpoint','inspect'])
    main(); saved=json.loads(capsys.readouterr().out)
    assert state['session']['checkpoint_id']==saved['id']
    assert state['report']['status']==saved['status']=='completed'
    assert saved['lifecycle']=='unverified'


def test_capacity_stop_preserves_prior_safe_cursor(work, monkeypatch):
    s=session(work,[group(call('write','write_file',path='v',content='v'))])
    def limit(line):
        if line.startswith('[CHECKPOINT] ready step=0'):
            s._journal.max_bytes=8
    s.trace=limit
    with pytest.raises(CheckpointError,match='capacity'):s.send('repair',checkpoint_id='cap')
    j=Journal(work,'cap'); data=j.load()
    assert data['phase']=='blocked' and data['state']['memory']['events'] and not (work/'v').exists()
    assert not s.client.calls and j.cancel()['status']=='cancelled'


def test_multi_call_budget_preserved_after_pause(work, monkeypatch):
    monkeypatch.setenv('TRACE_CHECKPOINT_MAX_TOOL_CALLS','1')
    s=session(work,[group(call('one','list_files'))])
    s.trace=lambda msg:s.request_pause() if msg.startswith('[CHECKPOINT] ready step=1') else None
    with pytest.raises(Paused):s.send('inspect',checkpoint_id='onecall')
    monkeypatch.setenv('TRACE_CHECKPOINT_MAX_TOOL_CALLS','10')
    fresh=session(work,[group(call('two','write_file',path='v',content='v'))])
    result=fresh.resume('onecall')
    assert result.stopped_by_limit and result.report.status=='tool_limit' and not (work/'v').exists()
    info=Journal(work,'onecall').inspect()
    assert info['lifecycle']=='budget_exhausted' and info['budget']['tool_limit']==info['budget']['tools_started']==1
