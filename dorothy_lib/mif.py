"""MHIG ESOMIF image buffers and Skr0/SkrX resource/mapping companions."""
from .compression import compress_zlib

import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import struct
import zlib

from .png_codec import png_bytes,read_png

LIMIT=256*1024*1024
MAX_IMAGES=50000
COMPANIONS={'mapping.txt','images.res','imageidmap.res'}
REFERENCE_FILES={'manifest.json','header.bin','footer.bin'}


def require(condition,message):
    if not condition:raise ValueError(message)


def safe_name(name):
    path=PurePosixPath(name)
    require(name and path.parts and not path.is_absolute() and str(path)==name and
            not any(p in ('.','..') for p in path.parts) and '\\' not in name and ':' not in name
            and not any(ord(c)<32 for c in name),'Unsafe MIF mapping filename: '+name)
    return path


def is_companion(path):
    path=Path(path)
    return path.name.lower() in COMPANIONS and any(p.suffix.lower()=='.mif' for p in path.parent.iterdir())


def companion_paths(path):
    path=Path(path)
    entries=list(path.parent.iterdir())
    found={}
    for p in entries:
        key=p.name.lower()
        if key not in COMPANIONS:continue
        require(key not in found,'Duplicate MIF companion name: '+p.name)
        require(p.is_file() and not p.is_symlink(),'MIF companion must be a regular, non-symlink file: '+p.name)
        require(p.stat().st_size<=16*1024*1024,'MIF companion exceeds size limit')
        found[key]=p
    require(not found or sum(p.suffix.lower()=='.mif' for p in entries)==1,
            'MIF companions are ambiguous: keep one .mif per folder')
    return found


def parse(data):
    require(14<=len(data)<=LIMIT and data[:6]==b'ESOMIF','Missing/oversized ESOMIF container')
    footer=struct.unpack_from('<I',data,6)[0]
    require(10<=footer<=len(data)-4,'MIF footer offset outside file')
    count=struct.unpack_from('<I',data,footer)[0]
    require(count<=MAX_IMAGES and footer+4+8*count+12<=len(data),'MIF offset table outside file')
    images=[];pos=10;total=0
    for i in range(count):
        uid,offset=struct.unpack_from('<2I',data,footer+4+8*i)
        require(uid==i and offset==pos,f'MIF image {i}: invalid id/offset table')
        require(pos+16<=footer,f'MIF image {i}: truncated header')
        w,h,bpp,size=struct.unpack_from('<4I',data,pos)
        require(w>0 and h>0 and bpp in (1,2,4),f'MIF image {i}: unsupported dimensions/channel layout')
        expected=w*h*bpp;total+=expected
        require(total<=LIMIT,'MIF decoded images exceed 256 MiB budget')
        end=pos+16+size
        require(size>0 and end<=footer,f'MIF image {i}: stream outside image area')
        decoder=zlib.decompressobj()
        try:pixels=decoder.decompress(data[pos+16:end],expected+1)
        except zlib.error as exc:raise ValueError(f'MIF image {i}: invalid zlib/checksum') from exc
        require(decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail and len(pixels)==expected,
                f'MIF image {i}: invalid decoded length/zlib end')
        images.append(dict(id=i,offset=pos,width=w,height=h,bpp=bpp,compressed_bytes=size,
                           decoded_bytes=expected,pixels=pixels,pixels_sha256=hashlib.sha256(pixels).hexdigest()))
        pos=end
    require(pos==footer,'MIF image area has unindexed bytes')
    pos=footer+4+8*count;uid=struct.unpack_from('<I',data,pos)[0];pos+=4;meta=[]
    for _ in range(2):
        require(pos+4<=len(data),'Truncated MIF footer string length')
        size=struct.unpack_from('<I',data,pos)[0];pos+=4
        require(pos+size<=len(data),'Truncated MIF footer string')
        meta.append(data[pos:pos+size]);pos+=size
    require(pos==len(data),'Unknown data after MIF footer')
    return dict(image_count=count,footer_offset=footer,uid=uid,decoded_image_bytes=total,images=images,
                skin_name=meta[0].decode('utf-8',errors='replace'),author=meta[1].decode('utf-8',errors='replace'))


def parse_res(data,count,uid):
    require(len(data)>=20,'Truncated MIF resource header')
    profile=struct.unpack_from('<3I',data);magic=data[12:16];resource_uid=struct.unpack_from('<I',data,16)[0]
    require((profile,magic) in (((3,5,2),b'Skr0'),((5,5,2),b'SkrX')),'Unsupported MIF resource profile')
    require(resource_uid==uid,'MIF/RES UID mismatch')
    arrays=[];types=[];pos=20
    while pos<len(data):
        require(pos+8<=len(data),'Truncated RES vector header')
        kind,n=struct.unpack_from('<2I',data,pos);pos+=8
        require(n<=1000000,'Oversized RES vector')
        if kind==5:
            require(pos+4*n<=len(data),'RES integer vector outside file')
            values=struct.unpack_from('<'+str(n)+'i',data,pos);pos+=4*n
        elif kind==1:
            values=[]
            for _ in range(n):
                require(pos+8<=len(data),'Truncated RES string header')
                marker,size=struct.unpack_from('<2I',data,pos);pos+=8
                require(marker==0 and pos+size*2<=len(data),'Invalid RES UTF-16 string')
                try:name=data[pos:pos+size*2].decode('utf-16le')
                except UnicodeError as exc:raise ValueError('Invalid RES UTF-16 text') from exc
                safe_name(name);values.append(name);pos+=size*2
        else:raise ValueError('Unsupported RES vector type: '+str(kind))
        arrays.append(values);types.append(kind)
    require(len(arrays)==profile[0]-1,'RES vector count mismatch')
    if magic==b'Skr0':
        require(types==[1,5] and len(arrays[0])==len(arrays[1]),'Invalid Skr0 name/id vectors')
        refs=list(arrays[1]);names=list(arrays[0]);variants=False
    else:
        require(types==[5,5,5,5] and len(arrays[0])%4==0 and len(arrays[1])%6==0
                and len(arrays[2])%2==0,'Invalid SkrX vector layout')
        refs=list(arrays[1][::3]);names=None;variants=True
        pairs=list(zip(arrays[2][::2],arrays[2][1::2]));states=arrays[3]
        require(all(a>=0 and n>=0 and a+n<=len(states) for a,n in pairs),'SkrX state ranges outside vector')
        require(all(0<=v<len(refs)//2 for v in states),'SkrX codeGen reference outside vector')
    require(all(-1<=v<count for v in refs),'RES image reference outside MIF')
    return dict(profile=magic.decode(),uid=resource_uid,refs=refs,names=names,variants=variants,
                vector_lengths=[len(a) for a in arrays])


def parse_mapping(data,count,uid):
    try:text=data.decode('utf-8-sig')
    except UnicodeError as exc:raise ValueError('MIF mapping.txt must be UTF-8') from exc
    uids=re.findall(r'^UID=(-?\d{1,10})\s*$',text,re.M)
    require(len(uids)==1 and -0x80000000<=int(uids[0])<=0xffffffff and int(uids[0])&0xffffffff==uid,'MIF/mapping.txt UID mismatch')
    parts=re.split(r'^-{3,}\s*$',text,flags=re.M)
    require(len(parts)==4 and parts[0].strip()=='Mapping table:','Unsupported MIF mapping.txt layout')
    rows=[];seen=set()
    for line in parts[-1].splitlines():
        if not line.strip():continue
        match=re.fullmatch(r'\s*(\d+)([dn]?)\s*=\s*(-?\d+)\s*=\s*(.+?)\s*',line)
        require(match is not None,'Malformed MIF mapping row: '+line[:120])
        code,variant,index,name=int(match[1]),match[2],int(match[3]),match[4]
        require(-1<=index<count,'mapping.txt image reference outside MIF')
        require((code,variant) not in seen,'Duplicate MIF codeGen/variant mapping');seen.add((code,variant))
        safe_name(name);rows.append(dict(codegen_id=code,variant=variant,id=index,name=name))
    return rows


def load(path):
    path=Path(path);require(path.is_file() and not path.is_symlink(),'MIF input must be a regular file')
    require(path.stat().st_size<=LIMIT,'MIF input exceeds size limit')
    data=path.read_bytes();info=parse(data);paths=companion_paths(path);payloads={k:p.read_bytes() for k,p in paths.items()}
    rows=parse_mapping(payloads['mapping.txt'],info['image_count'],info['uid']) if 'mapping.txt' in payloads else None
    res=[]
    for name in ('images.res','imageidmap.res'):
        if name not in payloads:continue
        parsed=parse_res(payloads[name],info['image_count'],info['uid']);res.append(dict(name=name,**parsed))
        if rows is not None:
            require(len(rows)==len(parsed['refs']),'MIF mapping/RES reference-count mismatch')
            seen=set()
            for row in rows:
                variant=row['variant']
                require(variant in ('d','n') if parsed['variants'] else variant=='','MIF mapping/RES day/night layout mismatch')
                index=row['codegen_id']*2+(variant=='n') if parsed['variants'] else row['codegen_id']
                require(0<=index<len(parsed['refs']) and index not in seen,'MIF codeGen id outside RES table');seen.add(index)
                require(parsed['refs'][index]==row['id'],'MIF mapping/RES image-id mismatch')
                if parsed['names'] is not None:require(parsed['names'][index]==row['name'],'MIF mapping/RES filename mismatch')
    if rows is None:
        selected=next((r for r in res if r['names'] is not None),res[0] if res else None)
        rows=[] if selected is None else [dict(codegen_id=i//2 if selected['variants'] else i,
                   variant=('n' if i%2 else 'd') if selected['variants'] else '',id=v,
                   name=selected['names'][i] if selected['names'] else f'img_{v:05d}.png') for i,v in enumerate(selected['refs'])]
    names={}
    for row in rows:
        if row['id']>=0:names.setdefault(row['id'],row['name'])
    exported_names=set()
    for r in info['images']:
        name=names.get(r['id'],f'img_{r["id"]:05d}.png')
        r['extracted_path']='images/'+str(safe_name(name).with_suffix('.png'))
        key=r['extracted_path'].casefold()
        require(key not in exported_names,'Conflicting MIF mapped output path: '+r['extracted_path'])
        exported_names.add(key)
    warnings=[]
    if 'mapping.txt' not in payloads:warnings.append('No mapping.txt; RES names or numeric image ids used')
    if not res:warnings.append('No image RES companion; only MIF and available text mapping were checked')
    info.update(mapping=rows,companions=list(paths),resource_profiles=[dict(name=r['name'],profile=r['profile'],vector_lengths=r['vector_lengths']) for r in res],warnings=warnings)
    return data,info,payloads


def extract(path,output,resources_only=False):
    data,info,companions=load(path);output=Path(output);output.mkdir(parents=True,exist_ok=False)
    for r in info['images']:
        target=output/r['extracted_path'];target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes(png_bytes(r['width'],r['height'],r['bpp'],r['pixels']))
        if not resources_only:
            target=output/'records'/f'img_{r["id"]:05d}.bin';target.parent.mkdir(exist_ok=True)
            target.write_bytes(data[r['offset']:r['offset']+16+r['compressed_bytes']])
    for name,payload in companions.items():(output/name).write_bytes(payload)
    if not resources_only:
        (output/'header.bin').write_bytes(data[:10]);(output/'footer.bin').write_bytes(data[info['footer_offset']:])
    manifest={k:v for k,v in info.items() if k!='images'}
    manifest.update(source=Path(path).name,source_sha256=hashlib.sha256(data).hexdigest(),
                    images=[{k:v for k,v in r.items() if k!='pixels'} for r in info['images']])
    (output/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    return info


def native_png(data,record):
    w,h,channels,pixels=read_png(data)
    require((w,h)==(record['width'],record['height']),'MIF texture dimensions must match original')
    if channels==1 and record['bpp']==1:return pixels
    if channels==1:rgba=bytes(v for g in pixels for v in (g,g,g,255))
    elif channels==3:rgba=bytes(v for i in range(0,len(pixels),3) for v in (*pixels[i:i+3],255))
    else:rgba=pixels
    if record['bpp']==4:return rgba
    require(all(rgba[i]==rgba[i+1]==rgba[i+2] for i in range(0,len(rgba),4)),
            'MIF grayscale/LA texture must remain grayscale; native channel promotion is unsupported')
    if record['bpp']==2:return bytes(v for i in range(0,len(rgba),4) for v in (rgba[i],rgba[i+3]))
    require(all(rgba[i]==255 for i in range(3,len(rgba),4)),'MIF grayscale texture has no alpha channel')
    return rgba[::4]


def assemble(original,info,replacements=None,optimise=False,progress=None):
    replacements=replacements or {};blocks=[];offsets=[];pos=10;changed=[]
    require(not set(replacements)-set(range(info['image_count'])),'Unknown MIF image id')
    for i,r in enumerate(info['images'],1):
        if progress and (info['image_count']<=100 or i in (1,info['image_count']) or i%max(1,info['image_count']//100)==0):progress(i,info['image_count'],r['extracted_path'])
        native=replacements.get(r['id'],r['pixels']);require(len(native)==r['decoded_bytes'],'MIF native buffer length changed')
        old=original[r['offset']+16:r['offset']+16+r['compressed_bytes']]
        packed=old if native==r['pixels'] else zlib.compress(native,9)
        if optimise or native!=r['pixels']:
            packed=compress_zlib(native,packed)
        if packed!=old:changed.append(r['id'])
        offsets.append(pos);block=struct.pack('<4I',r['width'],r['height'],r['bpp'],len(packed))+packed
        blocks.append(block);pos+=len(block)
    tail=original[info['footer_offset']+4+8*info['image_count']:]
    footer=struct.pack('<I',info['image_count'])+b''.join(struct.pack('<2I',i,o) for i,o in enumerate(offsets))+tail
    result=b'ESOMIF'+struct.pack('<I',pos)+b''.join(blocks)+footer
    checked=parse(result)
    require(result[checked['footer_offset']+4+8*info['image_count']:]==tail,'MIF footer identity changed')
    for before,after in zip(info['images'],checked['images']):
        require(after['pixels']==replacements.get(before['id'],before['pixels']),'MIF rebuilt pixel verification failed')
    return result,changed


def rebuild(path,modifications):
    original,info,companions=load(path);known={r['extracted_path']:r for r in info['images']};changes={}
    for name,data in modifications.items():
        if name in REFERENCE_FILES:
            if name=='header.bin':require(data==original[:10],'MIF header export is read-only')
            if name=='footer.bin':require(data==original[info['footer_offset']:],'MIF footer export is read-only')
            continue
        if name in companions:require(data==companions[name],'MIF RES/mapping companions are read-only');continue
        if name.startswith('records/'):
            matches=[r for r in info['images'] if name==f'records/img_{r["id"]:05d}.bin']
            require(len(matches)==1,'Unknown MIF record replacement')
            r=matches[0];require(data==original[r['offset']:r['offset']+16+r['compressed_bytes']],'Edit MIF PNGs instead of compressed records');continue
        require(name in known,'Unknown MIF replacement path: '+name)
        r=known[name];changes[r['id']]=native_png(data,r)
    result,changed=assemble(original,info,changes)
    return result,changed,companions
