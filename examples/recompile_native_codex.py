from contextlib import closing
import argparse,json,sqlite3,sys,time
from pathlib import Path
from datetime import datetime,UTC
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from mr_mem_aml.config import RuntimeConfig
from mr_mem_aml.runtime import MemoryRuntime
from mr_mem_aml.server import RuntimeHost
p=argparse.ArgumentParser();p.add_argument('--source',type=Path,required=True);p.add_argument('--out',type=Path,required=True);p.add_argument('--user-id',required=True);p.add_argument('--prepare-only',action='store_true')
a=p.parse_args();out=a.out.resolve();source=a.source.resolve()
if out==source or out.is_relative_to(source):raise ValueError('destination must be independent of the source')
out.mkdir(parents=True,exist_ok=True)
source_db=source/'aml_source.sqlite';target=out/'aml_source.sqlite'
if not target.exists():
    with closing(sqlite3.connect(source_db.as_uri()+'?mode=ro',uri=True)) as src,closing(sqlite3.connect(target)) as dst:src.backup(dst)
    with closing(sqlite3.connect(target)) as db:
        if db.execute('SELECT COUNT(*) FROM windows').fetchone()[0]:raise ValueError('source already has compile windows; refusing ambiguous migration')
        if db.execute('SELECT DISTINCT user_id FROM messages').fetchall()!=[(a.user_id,)]:raise ValueError('source must contain only the explicitly selected user')
with closing(sqlite3.connect(source_db.as_uri()+'?mode=ro',uri=True)) as original,closing(sqlite3.connect(target)) as rebuilt:
    fields='record_id,session_id,content,occurred_at,fingerprint,seq,time_given'
    if original.execute('SELECT '+fields+' FROM messages ORDER BY seq').fetchall()!=rebuilt.execute('SELECT '+fields+' FROM messages ORDER BY seq').fetchall():raise ValueError('destination source differs; refusing resume')
cache=out/'codex-cache'
command=[sys.executable,'-B',str(Path(__file__).resolve().parent/'codex_completion.py'),'--state-dir',str(cache)]
cfg=RuntimeConfig(data_dir=out,compiler=dict(type='command',argv=command,timeout=900,attempts=1),
    raw_base=True,compile_before_search=False,path_a_engine='tree',placement='moves',step1='topic',layer2='stretches',scene='chat',
    compile_window=dict(soft=40000,hard=80000,measure='chars',max_messages=200,max_chars_per_user=10000000),
    line_read=dict(raw_k=30,sb_k=30,sbs=16,code_diff=True,projection='relay',reach=3,extend=32,assistant='told',raw_fill=0,thread_k=60,thread_sbs=0,marks=False,raw_of_sb='hits',hit_anchors=True,thread_span=True,forget_scope=True),
    embedding=None,hyde='off',decision=None,skip_rejected_compiles=False,keep_raw_on_compile_failure=False)
config=dict(data_dir=str(out),compiler=cfg.compiler,raw_base=True,compile_before_search=False,path_a_engine='tree',placement='moves',step1='topic',layer2='stretches',scene='chat',compile_window=cfg.compile_window,line_read=cfg.line_read,embedding=None,hyde='off',decision=None)
(out/'runtime.codex.json').write_text(json.dumps(config,indent=2),encoding='utf8')
report_path=out/'recompile-progress.json'
host=RuntimeHost(lambda:MemoryRuntime(cfg));runtime=host.runtime
started=time.monotonic()
def report(status,error=None):
    def snapshot():
        with closing(sqlite3.connect(target)) as db:
            count=db.execute('SELECT COUNT(*) FROM messages WHERE user_id=?',(a.user_id,)).fetchone()[0]
            done=db.execute("SELECT COALESCE(MAX(last_seq),0),COUNT(*) FROM windows WHERE user_id=? AND status='done'",(a.user_id,)).fetchone()
        with closing(sqlite3.connect(out/'memory.sqlite')) as db:blocks=db.execute('SELECT COUNT(*) FROM canonical_memory').fetchone()[0]
        return dict(status=status,model='gpt-6.1-terra',effort='medium',total_sources=count,last_completed_seq=done[0],completed_windows=done[1],canonical_memories=blocks,cli_responses_cached=len(list(cache.glob('*.json'))) if cache.exists() else 0,elapsed_seconds=round(time.monotonic()-started,1),updated_at=datetime.now(UTC).isoformat(),error=error)
    data=host.call(snapshot);staging=report_path.with_suffix('.tmp');staging.write_text(json.dumps(data,indent=2),encoding='utf8');staging.replace(report_path);print(json.dumps(data),flush=True)
try:
    report('prepared' if a.prepare_only else 'running')
    if a.prepare_only:sys.exit(0)
    while True:
        job=host.call(runtime._window_job,a.user_id,final=True)
        if job is None:break
        compiled=runtime.compile_job(job)
        host._finish(job,compiled)
        report('running')
    with closing(sqlite3.connect(source_db.as_uri()+'?mode=ro',uri=True)) as original,closing(sqlite3.connect(target)) as rebuilt:
        fields='record_id,session_id,content,occurred_at,fingerprint,seq,time_given'
        if original.execute('SELECT '+fields+' FROM messages ORDER BY seq').fetchall()!=rebuilt.execute('SELECT '+fields+' FROM messages ORDER BY seq').fetchall():raise ValueError('source preservation failed')
    report('complete')
except Exception as error:
    report('failed',type(error).__name__)
    raise
finally:host.close()
