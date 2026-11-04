"""Preserve an existing native dataset and compile only future additions. No models run here."""
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys


def prepare(source,destination,user_id):
    source=Path(source).resolve();out=Path(destination).resolve()
    if out.exists() or out==source or out.is_relative_to(source):raise ValueError('a new independent destination is required')
    with closing(sqlite3.connect((source/'aml_source.sqlite').as_uri()+'?mode=ro',uri=True)) as db:
        users=db.execute('SELECT DISTINCT user_id FROM messages').fetchall()
        if users!=[(user_id,)]:raise ValueError('source must contain only the selected user')
        if db.execute("SELECT COUNT(*) FROM windows WHERE status!='done'").fetchone()[0]:raise ValueError('source has unfinished windows')
        rows=db.execute('SELECT seq,record_id,fingerprint FROM messages ORDER BY seq').fetchall()
    out.mkdir(parents=True)
    for path in source.rglob('*.sqlite'):
        if not path.resolve().is_relative_to(source):raise ValueError('source path escaped dataset')
        target=out/path.relative_to(source);target.parent.mkdir(parents=True,exist_ok=True)
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as src,closing(sqlite3.connect(target)) as dst:src.backup(dst)
    from mr_mem_aml.source_store import AmlSourceStore
    store=AmlSourceStore(out/'aml_source.sqlite')
    try:
        baseline='atlas-preserved-history:'+hashlib.sha256(json.dumps(rows).encode()).hexdigest()[:24]
        store.put_window(baseline,user_id,rows[0][0],rows[-1][0],dict(prompt_version='atlas-preserved-import',blocks=[],kept=len(rows),
            kind='preserved_history_baseline',model_calls=0,reason='Existing history and projections retained; only later source sequence numbers are eligible for compilation.'))
        store.set_window_done(baseline)
        if store.pending_size(user_id)!=(0,0):raise ValueError('historical messages must not be pending')
    finally:store.close()
    config=dict(data_dir=str(out),compiler=dict(type='command',argv=[sys.executable,'-B',str(Path(__file__).resolve().parent/'codex_completion.py'),'--state-dir',str(out/'incremental-codex-cache')],timeout=900,attempts=1),
        raw_base=True,compile_before_search=False,background_compile=dict(search_wait=0,idle_tail=30),path_a_engine='tree',placement='moves',step1='topic',layer2='stretches',scene='chat',
        compile_window=dict(soft=40000,hard=80000,measure='chars',max_messages=200,max_chars_per_user=10000000),
        line_read=dict(raw_k=30,sb_k=30,sbs=16,raw_fill=0,hit_anchors=True),embedding=None,hyde='off',decision=None)
    (out/'runtime.incremental.json').write_text(json.dumps(config,indent=2),encoding='utf8')
    report=dict(mode='preserved_history_incremental_only',preserved_source_count=len(rows),history_high_watermark=rows[-1][0],baseline_id=baseline,historical_model_calls=0,user_id=user_id)
    (out/'incremental-baseline.json').write_text(json.dumps(report,indent=2),encoding='utf8')
    return report


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--source',type=Path,required=True);p.add_argument('--out',type=Path,required=True);p.add_argument('--user-id',required=True)
    a=p.parse_args();print(json.dumps(prepare(a.source,a.out,a.user_id)))
