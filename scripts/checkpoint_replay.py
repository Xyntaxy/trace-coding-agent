"""Three offline arms, real process exit and fresh interpreter for recovery."""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from trace_agent.acceptance import TaskContract
from trace_agent.llm import ModelFunction, ModelMessage, ModelToolCall
from trace_agent.memory import MemoryService
from trace_agent.session import AgentSession
from trace_agent.tools import ToolRouter, ToolRuntime


TASK = 'Append one entry to ledger.txt and check the result.'
CHECK = 'import json,pathlib; print(json.dumps({"checks":{"one":pathlib.Path("ledger.txt").read_text().splitlines()==["entry"]}}))'


def contract():
    return TaskContract('code', ('ledger.txt',), check_argv=(sys.executable,'-c',CHECK), required_checks=('one',), max_attempts=1)


def worker(root, operation, cut):
    workspace = root/'work'
    def event(kind):
        with (root/'events').open('a') as stream:
            stream.write(kind+'\n')
    def trace(line):
        if cut == 'hold_resume' and '[STEP 2]' in line:
            print('locked',flush=True)
            sys.stdin.readline()
        if cut and line.startswith(cut):
            os._exit(87)
    class Script:
        def complete(self, messages, tools):
            event('model')
            if any(m['role']=='tool' for m in messages):
                return ModelMessage(content='Check the ledger.')
            return ModelMessage(tool_calls=(ModelToolCall('append',ModelFunction('run_command',json.dumps(
                {'command':'echo entry >> ledger.txt'}))),))
    router = ToolRouter(ToolRuntime(workspace))
    execute = router.execute
    def counted(name, args):
        event('tool')
        before = (workspace/'ledger.txt').read_bytes()
        result = execute(name,args)
        if (workspace/'ledger.txt').read_bytes() != before:
            event('mutation')
        if cut == 'after_effect':
            os._exit(87)
        return result
    router.execute = counted
    session = AgentSession(Script(), router, memory=MemoryService(workspace, trace=trace), max_steps=2, trace=trace)
    start = time.perf_counter()
    report = (session.resume('original') if operation=='resume' else session.send(TASK, contract=contract(), checkpoint_id=operation)).report
    return dict(status=report.status, acceptance=report.acceptance['status'],
                valid=any(a['valid'] for a in report.acceptance['attempts']),
                scored=(workspace/'ledger.txt').read_text().splitlines()==['entry'],
                pending=sorted(session.runtime.pending_files), steps=report.steps,
                elapsed_ms=round(1000*(time.perf_counter()-start),2))


def launch(root, operation, cut=''):
    env = dict(os.environ, TRACE_CHECKPOINT_DIR=str(root/'checkpoints'), TRACE_OBSERVATION_DIR=str(root/'observations'))
    return subprocess.run([sys.executable,__file__,'--worker',str(root),operation,cut],env=env,
                          text=True,capture_output=True,timeout=30)


def replay(root):
    results = {}
    for arm in ('normal','restart','resume'):
        trial = root/arm
        workspace = trial/'work'
        workspace.mkdir(parents=True)
        (workspace/'ledger.txt').write_text('')
        if arm != 'normal':
            interrupted = launch(trial,'original','[CHECKPOINT] ready step=1 ')
            if interrupted.returncode != 87:
                raise RuntimeError(interrupted.stderr or 'fault not reached')
        operation = {'normal':'original','restart':'new-task','resume':'resume'}[arm]
        start = time.perf_counter()
        result = launch(trial,operation)
        wall = round(1000*(time.perf_counter()-start),2)
        result.check_returncode()
        row = json.loads(result.stdout)
        events = (trial/'events').read_text().splitlines()
        entries = (workspace/'ledger.txt').read_text().splitlines()
        db_path = next((trial/'checkpoints').glob('*/'+('new-task' if arm=='restart' else 'original')+'.db'))
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(db_path)) as db:
            terminal = json.loads(db.execute('SELECT body FROM head').fetchone()[0])
        row.update(model_calls=events.count('model'), tool_calls=events.count('tool'), entries=len(entries), mutations=events.count('mutation'),
                   process_ms=wall, checkpoint_bytes=sum(p.stat().st_size for p in (trial/'checkpoints').rglob('*.db')),
                   overhead_bytes=sum(p.stat().st_size for p in (trial/'checkpoints').rglob('*') if p.is_file()),
                   remaining=terminal['state']['budget']['remaining'])
        results[arm]=row
    for row in results.values():
        for metric in ('model_calls','tool_calls','mutations'):
            row['extra_'+metric] = row[metric]-results['normal'][metric]
    return results


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--worker', nargs=3, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        result = worker(Path(args.worker[0]),*args.worker[1:])
    else:
        with tempfile.TemporaryDirectory() as directory:
            result = replay(Path(directory))
    print(json.dumps(result, indent=2))
