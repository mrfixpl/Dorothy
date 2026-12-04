"""Read-only RSDB inspection and verified logo optimisation in a separate SQLite copy."""
from collections import OrderedDict
from contextlib import contextmanager, closing
import hashlib
from pathlib import Path
import shutil
import sqlite3
import struct
import tempfile

from .images import PNG, png_signature, jpeg_signature, optimise

EXTENSIONS={'.sqlite','.sqlite3','.db','.1vw'}
MAX_LOGO=32*1024*1024
CACHE_BYTES=32*1024*1024


def require(condition,message):
    if not condition:raise ValueError(message)


def quote(name):return '"'+name.replace('"','""')+'"'


def stamp(path):
    s=path.stat();return s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns


def has_sqlite_header(path):
    try:
        with Path(path).open('rb') as stream:return stream.read(16)==b'SQLite format 3\0'
    except OSError:return False


@contextmanager
def reader(path):
    path=Path(path).resolve()
    for suffix in ('-wal','-shm','-journal'):
        require(not Path(str(path)+suffix).exists(),
                'RSDB must be a standalone, checkpointed database; SQLite sidecar present: '+suffix)
    before=stamp(path)
    with path.open('rb') as stream:header=stream.read(16)
    require(header==b'SQLite format 3\0',
            'Unsupported RSDB: no SQLite header; possibly encrypted (MQB3/LGe). Decryption requires a known format and key.')
    try:
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro&immutable=1',uri=True)) as db:
            db.execute('PRAGMA query_only=ON');db.execute('PRAGMA trusted_schema=OFF')
            yield db
    except sqlite3.Error as exc:raise ValueError('RSDB SQLite error: '+str(exc)) from exc
    finally:
        require(stamp(path)==before,'RSDB source changed during processing')
        require(not any(Path(str(path)+suffix).exists() for suffix in ('-wal','-shm','-journal')),
                'RSDB SQLite sidecar appeared during processing')


def schema(db):
    row=db.execute("SELECT type,sql FROM sqlite_master WHERE name='StationLogos'").fetchone()
    require(row is not None and row[0]=='table','RSDB requires a StationLogos table')
    columns=db.execute('PRAGMA table_info(StationLogos)').fetchall()
    names=[c[1] for c in columns]
    require('stationLogo' in names and 'logoId' in names,'RSDB requires logoId and stationLogo columns')
    pk=[c for c in columns if c[5]]
    require(len(pk)==1 and pk[0][1]=='logoId' and pk[0][2].upper()=='INTEGER',
            'Unsupported StationLogos identity: expected INTEGER PRIMARY KEY logoId')


def check_database(db):
    schema(db)
    bad=db.execute("SELECT logoId FROM StationLogos WHERE stationLogo IS NOT NULL AND typeof(stationLogo)!='blob' LIMIT 1").fetchone()
    require(bad is None,f'RSDB logoId={bad[0] if bad else "?"}: stationLogo must be BLOB or NULL')
    require(db.execute('SELECT logoId FROM StationLogos WHERE length(stationLogo)>? LIMIT 1',(MAX_LOGO,)).fetchone() is None,'RSDB logo exceeds 32 MiB limit')
    errors=[r[0] for r in db.execute('PRAGMA integrity_check')]
    require(errors==['ok'],'RSDB integrity_check: '+'; '.join(errors[:5]))
    require(db.execute('PRAGMA foreign_key_check').fetchone() is None,'RSDB foreign-key integrity check failed')


def logo_kind(blob):
    require(isinstance(blob,bytes),'StationLogos.stationLogo must be BLOB or NULL')
    require(len(blob)<=MAX_LOGO,'RSDB logo exceeds 32 MiB limit')
    if blob.startswith(PNG):return 'png'
    if blob.startswith(b'\xff\xd8'):return 'jpeg'
    raise ValueError('Unsupported or invalid stationLogo image signature')


def validate_logo(blob):
    kind=logo_kind(blob)
    if kind=='png':
        signature=png_signature(blob,unfilter=False)
        require(not any(kind in (b'acTL',b'fcTL',b'fdAT') for kind,_ in signature[1]),'Animated PNG logos are not supported')
    else:jpeg_signature(blob)
    return kind


def inspect(path):
    logos=empty=png=jpeg=0
    with reader(path) as db:
        check_database(db)
        seen=set()
        for uid,blob in db.execute('SELECT logoId,stationLogo FROM StationLogos ORDER BY logoId'):
            logos+=1
            if blob is None or blob==b'':empty+=1;continue
            digest=hashlib.sha256(blob).digest() if isinstance(blob,bytes) else None
            if digest not in seen:
                try:kind=validate_logo(blob)
                except ValueError as exc:raise ValueError(f'RSDB logoId={uid}: {exc}') from exc
                seen.add(digest)
            else:kind=logo_kind(blob)
            png+=kind=='png';jpeg+=kind=='jpeg'
    return dict(logos=logos,empty=empty,png=png,jpeg=jpeg)


def cell(value,override=None):
    if override is not None:return b'b'+struct.pack('>Q',override[0])+override[1]
    if value is None:return b'n'
    if isinstance(value,bytes):return b'b'+struct.pack('>Q',len(value))+hashlib.sha256(value).digest()
    if isinstance(value,int):return b'i'+str(value).encode()
    if isinstance(value,float):return b'f'+struct.pack('>d',value)
    return b't'+value.encode('utf-8')


def fingerprint(db,overrides=None):
    """Logical schema/data digest, including accessible rowids and unchanged BLOBs."""
    overrides=overrides or {}
    objects=db.execute("SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name").fetchall()
    metadata={key:db.execute('PRAGMA '+key).fetchone()[0]
              for key in ('user_version','application_id','encoding','page_size','auto_vacuum')}
    result={}
    for typ,name,table,sql in objects:
        if typ!='table':continue
        require(not sql or 'CREATE VIRTUAL TABLE' not in sql.upper(),'Virtual RSDB tables are not supported')
        columns=db.execute('PRAGMA table_info('+quote(name)+')').fetchall()
        names=[c[1] for c in columns]
        alias=next((a for a in ('rowid','_rowid_','oid') if a not in {n.casefold() for n in names}),None)
        with_rowid=False
        if alias:
            try:db.execute('SELECT '+alias+' FROM '+quote(name)+' LIMIT 0');with_rowid=True
            except sqlite3.OperationalError:pass
        if with_rowid:
            query='SELECT '+alias+',* FROM '+quote(name)+' ORDER BY '+alias
            selected=['@rowid']+names
        else:
            keys=[c[1] for c in sorted(columns,key=lambda c:c[5]) if c[5]]
            require(keys,'Cannot verify RSDB table identity: '+name)
            query='SELECT * FROM '+quote(name)+' ORDER BY '+','.join(map(quote,keys));selected=names
        digest=hashlib.sha256();count=0
        cursor=db.execute(query)
        require(len(cursor.description)==len(selected),'Unsupported generated/hidden RSDB table columns: '+name)
        for row in cursor:
            count+=1
            uid=row[selected.index('logoId')] if name=='StationLogos' else None
            for column,value in zip(selected,row):
                replacement=overrides.get(uid) if name=='StationLogos' and column=='stationLogo' else None
                encoded=cell(value,replacement)
                digest.update(struct.pack('>Q',len(encoded)));digest.update(encoded)
        result[name]=(count,digest.hexdigest())
    return objects,metadata,result


def optimise_database(path,output,tools,progress=None,notice=None):
    """Publish only after data, schema, SQLite and image checks; input is immutable."""
    path=Path(path);output=Path(output)
    require(not output.exists() and not output.is_symlink(),'RSDB output already exists')
    output.parent.mkdir(parents=True,exist_ok=True)
    original_size=path.stat().st_size
    changed=0;overrides={};cache=OrderedDict();cache_size=0
    try:
        with tempfile.TemporaryDirectory(dir=output.parent,prefix='.rsdb-') as temp:
            with reader(path) as source:
                check_database(source)
                require(not source.execute("SELECT 1 FROM sqlite_master WHERE type='trigger'").fetchone(),
                        'RSDB optimisation does not execute database triggers')
                temp=Path(temp);working=temp/'working.sqlite'
                with closing(sqlite3.connect(working)) as target:
                    source.backup(target)
                    target.execute('PRAGMA journal_mode=DELETE');target.execute('PRAGMA trusted_schema=OFF')
                    total=source.execute('SELECT count(*) FROM StationLogos').fetchone()[0]
                    for index,(uid,blob) in enumerate(source.execute('SELECT logoId,stationLogo FROM StationLogos ORDER BY logoId'),1):
                        if progress and (total<=100 or index in (1,total) or index%max(1,total//100)==0):
                            progress(index,total,f'logoId={uid}')
                        if blob is None or blob==b'':continue
                        key=hashlib.sha256(blob).digest() if isinstance(blob,bytes) else None
                        if key in cache:
                            candidate=cache[key] or blob;cache.move_to_end(key)
                        else:
                            try:kind=validate_logo(blob);candidate=optimise(blob,kind,temp/'texture',tools)
                            except ValueError as exc:raise ValueError(f'RSDB logoId={uid}: {exc}') from exc
                            require(len(candidate)<=len(blob),'Logo optimiser increased payload size')
                            cache[key]=candidate if candidate!=blob else None
                            cache_size+=len(cache[key]) if cache[key] is not None else 0
                            while cache_size>CACHE_BYTES or len(cache)>2048:
                                _,value=cache.popitem(last=False);cache_size-=len(value) if value is not None else 0
                        if candidate!=blob:
                            target.execute('UPDATE StationLogos SET stationLogo=? WHERE logoId=?',(sqlite3.Binary(candidate),uid))
                            overrides[uid]=(len(candidate),hashlib.sha256(candidate).digest());changed+=1
                    target.commit()
                    expected=fingerprint(source,overrides)
                    check_database(target)
                    require(fingerprint(target)==expected,'RSDB logical data changed outside intended logo replacements')
                # VACUUM may change implicit rowids. Prefer a compacted copy only if
                # all logical data, rowids and schema still match the reference.
                compact=temp/'compact.sqlite';shutil.copyfile(working,compact)
                with closing(sqlite3.connect(compact)) as vacuumed:
                    vacuumed.execute('VACUUM');check_database(vacuumed)
                    compact_valid=fingerprint(vacuumed)==expected
                chosen=compact if compact_valid and compact.stat().st_size<=working.stat().st_size else working
                if not compact_valid and notice:notice('rsdb_rowids_preserved')
                if chosen.stat().st_size>path.stat().st_size:
                    if changed:
                        # Metadata removal is mandatory even if SQLite page
                        # allocation prevents a smaller physical database.
                        if notice:notice('rsdb_larger_cleaned_copy')
                    else:
                        chosen=temp/'unchanged.sqlite';shutil.copyfile(path,chosen)
                        if notice:notice('rsdb_original_retained')
            # Exclusive final creation: never overwrite existing output files.
            created=False
            try:
                with chosen.open('rb') as src, output.open('xb') as dst:
                    created=True;shutil.copyfileobj(src,dst)
            except BaseException:
                if created:output.unlink(missing_ok=True)
                raise
    except sqlite3.Error as exc:raise ValueError('RSDB SQLite error: '+str(exc)) from exc
    return output,changed,original_size-output.stat().st_size
