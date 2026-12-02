"""MHI2/MHI2Q language tables: lossless CSV editing and reference ZIP rebuilding.

checksum_lang_data.md5 is retained as a firmware compatibility marker. It is not
replaced with the digest of translated resources. ZIP CRC-32 is regenerated.
"""
from collections import Counter
import copy
import csv
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import stat
import struct
import zipfile

MAX_TOTAL=256*1024*1024
MAX_MEMBER=16*1024*1024
MAX_ENTRIES=20000
MEMBER=re.compile(r'resources/[^/]+/strings_[a-z]{2}_[A-Z]{2}\.data\Z')
CHECKSUM='checksum_lang_data.md5'
FIELDS=['id','flags','text']
PLACEHOLDER=re.compile(r'(?<!%)%(?:[1-9][0-9]*|[nsdf])')


def require(condition,message):
    if not condition:raise ValueError(message)


def parse_data(data):
    require(8<=len(data)<=MAX_MEMBER,'Language table: invalid size')
    count=struct.unpack_from('>I',data)[0]
    base=8+4*count
    require(base<=len(data),'Language offset table outside member')
    offsets=struct.unpack_from('>'+str(count+1)+'I',data,4)
    require(offsets[0]==0 and all(a<=b for a,b in zip(offsets,offsets[1:])),
            'Language offsets must start at zero and be monotonic')
    end=base+offsets[-1]
    require(end<=len(data),'Language string buffer outside member')
    flags=data[end:]
    require(len(flags) in (0,count),'Unsupported language flag-table length')
    try:labels=[data[base+a:base+b].decode('utf-8') for a,b in zip(offsets,offsets[1:])]
    except UnicodeError as exc:raise ValueError('Language text is not valid UTF-8') from exc
    return dict(count=count,offsets=offsets,labels=labels,flags=flags)


def pack_data(original,labels):
    info=parse_data(original)
    require(len(labels)==info['count'],'Language label count changed')
    if labels==info['labels']:return original
    parts=[text.encode('utf-8') for text in labels]
    offsets=[0]
    for part in parts:offsets.append(offsets[-1]+len(part))
    require(8+4*info['count']+offsets[-1]+len(info['flags'])<=MAX_MEMBER,'Language table exceeds size limit')
    result=struct.pack('>I',info['count'])+struct.pack('>'+str(len(offsets))+'I',*offsets)+b''.join(parts)+info['flags']
    require(parse_data(result)['labels']==labels,'Rebuilt language table verification failed')
    return result


def load_archive(data):
    require(len(data)<=MAX_TOTAL,'Language archive exceeds size limit')
    entries=[];payloads={};seen=set();total=0
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            require(len(archive.infolist())<=MAX_ENTRIES,'Too many language archive members')
            for entry in archive.infolist():
                name=entry.filename;path=PurePosixPath(name)
                require(name and path.parts and not path.is_absolute() and '\\' not in name and ':' not in name
                        and '..' not in path.parts and str(path)==name.rstrip('/'), 'Unsafe ZIP member path: '+name)
                require(name.casefold() not in seen,'Duplicate ZIP member: '+name);seen.add(name.casefold())
                require(not stat.S_ISLNK(entry.external_attr>>16),'Symlink ZIP member: '+name)
                require(not entry.flag_bits&1,'Encrypted ZIP members are not supported')
                require(entry.compress_type in (zipfile.ZIP_STORED,zipfile.ZIP_DEFLATED),'Unsupported ZIP compression method')
                total+=entry.file_size
                require(entry.file_size<=MAX_MEMBER and total<=MAX_TOTAL,'Decoded language archive exceeds size limit')
                payload=archive.read(entry)  # checks ZIP CRC-32
                require(not entry.is_dir() or not payload,'Nonempty ZIP directory')
                payloads[name]=payload;entries.append(entry)
            comment=archive.comment
    except (zipfile.BadZipFile,RuntimeError,NotImplementedError) as exc:
        raise ValueError('Invalid language ZIP/CRC: '+str(exc)) from exc
    require(CHECKSUM in payloads and re.fullmatch(rb'[0-9a-fA-F]{32}(?:\r?\n)?',payloads[CHECKSUM]) is not None,
            'Missing or invalid checksum_lang_data.md5 firmware marker')
    tables=[name for name in payloads if MEMBER.fullmatch(name)]
    require(tables,'No recognised resources/<module>/strings_ll_CC.data tables')
    for name in payloads:
        require(not name.endswith('.data') or MEMBER.fullmatch(name),'Unsupported language table path: '+name)
    return entries,payloads,tables,comment


def inspect(data):
    entries,payloads,tables,comment=load_archive(data)
    records=[];labels=nonempty=0
    for name in tables:
        info=parse_data(payloads[name]);labels+=info['count'];nonempty+=sum(bool(s) for s in info['labels'])
        records.append(dict(path=name,slots=info['count'],has_flags=bool(info['flags']),
                            csv_path='labels/'+str(PurePosixPath(name).with_suffix('.csv'))))
    return dict(format='mhi2_lang_data',table_count=len(tables),label_count=labels,nonempty_labels=nonempty,
                firmware_marker=payloads[CHECKSUM].decode().strip(),checksum_policy='Preserve firmware marker; validate/regenerate ZIP CRC-32',
                records=records)


def extract(path,output,resources_only=False):
    original=Path(path).read_bytes();info=inspect(original)
    entries,payloads,tables,comment=load_archive(original)
    output=Path(output);output.mkdir(parents=True,exist_ok=False)
    for record in info['records']:
        table=parse_data(payloads[record['path']]);target=output/record['csv_path'];target.parent.mkdir(parents=True,exist_ok=True)
        with target.open('w',encoding='utf-8-sig',newline='') as stream:
            writer=csv.writer(stream,delimiter=';',lineterminator='\n');writer.writerow(FIELDS)
            for i,text in enumerate(table['labels']):
                writer.writerow([i,table['flags'][i] if table['flags'] else '',text])
    if not resources_only:
        for entry in entries:
            target=output/'original'/entry.filename
            if entry.is_dir():target.mkdir(parents=True,exist_ok=True)
            else:target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(payloads[entry.filename])
    manifest=dict(source=Path(path).name,source_sha256=hashlib.sha256(original).hexdigest(),**info)
    (output/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    return info


def apply_csv(original,data):
    info=parse_data(original)
    try:
        reader=csv.DictReader(io.StringIO(data.decode('utf-8-sig'),newline=''),delimiter=';')
        require(reader.fieldnames==FIELDS,'CSV must have id;flags;text columns')
        labels=list(info['labels']);seen=set();changed=[]
        for row in reader:
            require(set(row)==set(FIELDS) and all(v is not None for v in row.values()),'Malformed language CSV row')
            try:index=int(row['id'])
            except ValueError as exc:raise ValueError('Invalid language CSV id') from exc
            require(0<=index<info['count'] and index not in seen,'Unknown/duplicate language CSV id: '+row['id']);seen.add(index)
            expected=str(info['flags'][index]) if info['flags'] else ''
            require(row['flags']==expected,'Language flags are reference metadata; do not edit them')
            text=row['text'];old=info['labels'][index]
            if text!=old:
                require(bool(old),'Populating originally empty label slots is not supported')
                require(Counter(PLACEHOLDER.findall(old))==Counter(PLACEHOLDER.findall(text)),
                        f'Label {index}: preserve runtime placeholders such as %1')
                labels[index]=text;changed.append(index)
        require(len(seen)==info['count'],'Missing label rows; retain all CSV ids')
    except (UnicodeError,csv.Error) as exc:raise ValueError('Invalid UTF-8 label CSV: '+str(exc)) from exc
    return pack_data(original,labels),changed


def rebuild(original,modifications):
    info=inspect(original);entries,payloads,tables,comment=load_archive(original)
    known={r['csv_path']:r['path'] for r in info['records']};replaced={};changes=[]
    for name,data in modifications.items():
        if name=='manifest.json':continue
        if name.startswith('original/'):
            member=name[len('original/'):]
            require(member in payloads and data==payloads[member],'Original ZIP members are read-only; edit labels/ CSV instead: '+name)
            continue
        require(name in known,'Unknown language custom asset: '+name)
        member=known[name];result,ids=apply_csv(payloads[member],data)
        if ids:replaced[member]=result;changes.extend((member,i) for i in ids)
    if not changes:return original,changes
    output=io.BytesIO()
    with zipfile.ZipFile(output,'w') as archive:
        archive.comment=comment
        for entry in entries:
            archive.writestr(copy.copy(entry),replaced.get(entry.filename,payloads[entry.filename]),compresslevel=9)
    result=output.getvalue();inspect(result)
    _,verified,_,_=load_archive(result)
    for name,data in payloads.items():
        require(verified[name]==replaced.get(name,data),'Rebuilt ZIP member verification failed: '+name)
    require(verified[CHECKSUM]==payloads[CHECKSUM],'Firmware compatibility marker changed')
    return result,changes
