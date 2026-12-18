#!/usr/bin/env python3
"""Compare Dorothy's original zlib-only compression with Zopfli on local inputs.

Uses no external image tools in either run, for an isolated backend comparison.
All outputs/reports are new files; input and companion files remain read-only.
"""
import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import sys
import time
from unittest.mock import patch
import zlib

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from dorothy_lib.compression import zopfli_available,load_cached_zopfli
from dorothy_lib.workflows import Workspace,optimise_file,integrity
from dorothy_lib import mif,rsdb


def digest(path):
    value=hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''):value.update(block)
    return value.hexdigest()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input-root',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True,help='New report/workspace directory outside input root')
    parser.add_argument('--rsdb-logo-limit',type=int,default=0,help='Benchmark only first N nonempty logo rows in RSDB (0: all); entire database still rebuilt/verified')
    parser.add_argument('files',nargs='+',help='Paths relative to input root; keep original companions together')
    args=parser.parse_args();source=args.input_root.resolve();target=args.output.resolve()
    if args.rsdb_logo_limit<0:parser.error('RSDB logo limit must be nonnegative')
    if not zopfli_available():
        try:load_cached_zopfli()
        except (OSError,ValueError) as exc:parser.error(str(exc))
    if not zopfli_available():parser.error('Run Dorothy option 4 online once to install Zopfli, or install requirements.txt manually')
    if target.is_relative_to(source):parser.error('Output must be outside input root')
    paths=[]
    for name in args.files:
        path=(source/name).resolve()
        if not path.is_relative_to(source) or not path.is_file():parser.error('Invalid input: '+name)
        paths.append(path)
    target.mkdir(parents=True,exist_ok=False)
    report={'python':platform.python_version(),'platform':platform.platform(),'zlib':zlib.ZLIB_RUNTIME_VERSION,
            'zopfli':importlib.metadata.version('zopfli'),'iterations':'15 below 1 MiB; 5 otherwise',
            'external_image_tools':False,'files':[]}
    previous=os.environ.get('DOROTHY_ZOPFLI')
    try:
        for path in paths:
            relative=path.relative_to(source).as_posix()
            row={'source':relative,'original_bytes':path.stat().st_size,'source_sha256':digest(path),'runs':{}}
            companions=mif.companion_paths(path) if path.suffix.lower()=='.mif' else {}
            if path.suffix.lower()=='.atlas' and path.with_suffix('.json').exists():companions={'json':path.with_suffix('.json')}
            stamps={str(p):digest(p) for p in companions.values()}
            selected=None
            if path.suffix.lower() in rsdb.EXTENSIONS and args.rsdb_logo_limit:
                with rsdb.reader(path) as db:
                    rsdb.schema(db)
                    sample=db.execute('SELECT logoId,stationLogo FROM StationLogos WHERE length(stationLogo)>0 ORDER BY logoId LIMIT ?',
                                      (args.rsdb_logo_limit,)).fetchall()
                selected={hashlib.sha256(blob).digest() for _,blob in sample}
                row['scope']={'rsdb_logo_limit':args.rsdb_logo_limit,'selected_logo_ids':[uid for uid,_ in sample],
                              'unique_selected_blobs':len(selected),
                              'note':'Only selected blob hashes optimised; other logos unchanged. Entire SQLite copy verified.'}
            for backend in ('zlib','zopfli'):
                os.environ['DOROTHY_ZOPFLI']='0' if backend=='zlib' else '1'
                workspace=Workspace(target/backend);workspace.input=source
                start=time.perf_counter();last_progress=[start]
                print(relative,backend,'starting',flush=True)
                def progress(index,total,name):
                    now=time.perf_counter()
                    if now-last_progress[0]>=30:
                        print(relative,backend,f'{index}/{total}',name,flush=True);last_progress[0]=now
                measured={}
                original_optimise=rsdb.optimise
                def sampled_optimise(data,*a,**kw):
                    key=hashlib.sha256(data).digest()
                    if selected is not None and key not in selected:return data
                    result=original_optimise(data,*a,**kw)
                    measured[key]=(len(data),len(result))
                    return result
                try:
                    with patch('dorothy_lib.workflows.optimizer_tools',return_value={}),patch('dorothy_lib.rsdb.optimise',side_effect=sampled_optimise):
                        output,changed,saved=optimise_file(workspace,path,progress=progress)
                    integrity(output)
                    run={'output':str(output.relative_to(target)),'bytes':output.stat().st_size,
                         'seconds':round(time.perf_counter()-start,3),'changed_textures':changed,
                         'saved_bytes':saved,'sha256':digest(output)}
                    if path.suffix.lower()=='.atlas':
                        run['exported_png_bytes']=sum(p.stat().st_size for p in (output.parent/'exported/images').rglob('*.png'))
                    if selected is not None:
                        run.update(sample_unique_logos=len(measured),sample_original_bytes=sum(v[0] for v in measured.values()),
                                   sample_optimised_bytes=sum(v[1] for v in measured.values()))
                    row['runs'][backend]=run
                    print(relative,backend,run['bytes'],run['seconds'],'s',flush=True)
                except (OSError,ValueError) as exc:
                    row['runs'][backend]={'error':str(exc),'seconds':round(time.perf_counter()-start,3)}
                    print(relative,backend,'ERROR',str(exc),flush=True)
            row['source_unchanged']=digest(path)==row['source_sha256']
            row['companions_unchanged']=all(digest(Path(p))==value for p,value in stamps.items())
            if not row['source_unchanged'] or not row['companions_unchanged']:raise ValueError('Input changed during benchmark')
            if all('bytes' in row['runs'].get(k,{}) for k in ('zlib','zopfli')):
                a,b=(row['runs'][k]['bytes'] for k in ('zlib','zopfli'))
                row.update(additional_saved_bytes=a-b,additional_percent=round(100*(a-b)/a,4))
                if b>a:raise ValueError('Zopfli output exceeded baseline size')
            report['files'].append(row)
            (target/'report.json').write_text(json.dumps(report,indent=2)+'\n')
    finally:
        if previous is None:os.environ.pop('DOROTHY_ZOPFLI',None)
        else:os.environ['DOROTHY_ZOPFLI']=previous
    return int(any('error' in run for row in report['files'] for run in row['runs'].values()))


if __name__=='__main__':raise SystemExit(main())
