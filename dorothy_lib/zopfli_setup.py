"""Private, checksum-pinned binary Zopfli installation without pip or build hooks.

Only published CPython abi3 wheels are supported automatically. Unsupported
platforms/interpreters retain zlib; no source builds or environment changes.
"""
import hashlib
import importlib
import os
from pathlib import Path, PurePosixPath
import platform
import stat
import struct
import sys
import sysconfig
import tempfile
import time
from urllib.parse import urlparse
from urllib.request import urlopen
import zipfile

VERSION = '0.4.3'
MAX_DOWNLOAD = 8*1024*1024
MAX_EXPANDED = 32*1024*1024
# Published PyPI 0.4.3 artifacts; no mutable release metadata is fetched at runtime.
WHEELS = {'macosx_10_9_universal2': {'filename': 'zopfli-0.4.3-cp310-abi3-macosx_10_9_universal2.whl',
                            'sha256': '88f4fbe429aad72bc206275d81fab11a097e0f951a5848d1f51083c37ea73073',
                            'url': 'https://files.pythonhosted.org/packages/a5/5f/b7d81b670daf990e15a0f7551da96c3c0700f69ae6d96b0245d6a19f51f3/zopfli-0.4.3-cp310-abi3-macosx_10_9_universal2.whl'},
 'manylinux2014_x86_64.manylinux_2_17_x86_64': {'filename': 'zopfli-0.4.3-cp310-abi3-manylinux2014_x86_64.manylinux_2_17_x86_64.whl',
                                                'sha256': '769875152d0625c46707bcca57d4b2233fe653482067acd55fbf6ec525cb9bdc',
                                                'url': 'https://files.pythonhosted.org/packages/55/c8/d8d8d731e0b192024567b7198fb77b748821d355f3c8bf0109de27191f43/zopfli-0.4.3-cp310-abi3-manylinux2014_x86_64.manylinux_2_17_x86_64.whl'},
 'manylinux_2_24_aarch64.manylinux_2_28_aarch64': {'filename': 'zopfli-0.4.3-cp310-abi3-manylinux_2_24_aarch64.manylinux_2_28_aarch64.whl',
                                                   'sha256': 'eb0c9c1d40a8cb1d58762d7e57290ccb753e0828c4d01be8acb59aae5d0ca206',
                                                   'url': 'https://files.pythonhosted.org/packages/0e/2b/fbe8ba2ec40f5986b8983a4752f7a32672a80a10ea6e68213324a7055469/zopfli-0.4.3-cp310-abi3-manylinux_2_24_aarch64.manylinux_2_28_aarch64.whl'},
 'win32': {'filename': 'zopfli-0.4.3-cp310-abi3-win32.whl',
           'sha256': '628c3e941752880b3491db8d44163d0aedb221944e22a17187ff7fc549b050f6',
           'url': 'https://files.pythonhosted.org/packages/8d/20/9ca59d14b91f9fbc631793b4b085b309777edadaca496aa518a180817827/zopfli-0.4.3-cp310-abi3-win32.whl'},
 'win_amd64': {'filename': 'zopfli-0.4.3-cp310-abi3-win_amd64.whl',
               'sha256': '921c2c9907f4364963848da5ad194b46d68865e07fdb975d04fd09bc42d47357',
               'url': 'https://files.pythonhosted.org/packages/9d/3a/4ff4fdead77ef30f5832b38a47eb7a1283e98b3c678576b83f8fdfff53eb/zopfli-0.4.3-cp310-abi3-win_amd64.whl'},
 'win_arm64': {'filename': 'zopfli-0.4.3-cp310-abi3-win_arm64.whl',
               'sha256': '7e9703ca6e7ef66c8d05e0826b6f558b680c9db8206f84f05a3ee93430a12e42',
               'url': 'https://files.pythonhosted.org/packages/e6/44/6264f929057236fde72dd6d271f54612b4811ce37288e002f5d5339d696a/zopfli-0.4.3-cp310-abi3-win_arm64.whl'}}


def require(condition, message):
    if not condition:raise ValueError(message)


def wheel_tag():
    require(platform.python_implementation()=='CPython' and sys.version_info[0]==3 and sys.version_info>=(3,10)
            and not sysconfig.get_config_var('Py_GIL_DISABLED'),
            'Automatic Zopfli needs CPython 3.10+ with the standard GIL ABI')
    machine=platform.machine().lower();bits=struct.calcsize('P')*8
    if sys.platform=='darwin' and bits==64 and machine in ('x86_64','amd64','arm64','aarch64'):
        minimum=(11,0) if machine in ('arm64','aarch64') else (10,9)
        version=tuple(int(n) for n in platform.mac_ver()[0].split('.')[:2])
        require(version>=minimum,'macOS version is too old for the Zopfli wheel')
        return 'macosx_10_9_universal2'
    if sys.platform=='win32':
        tag=sysconfig.get_platform().replace('-','_')
        require(tag in ('win32','win_amd64','win_arm64'),'Unsupported Windows Zopfli architecture')
        return tag
    if sys.platform=='linux' and bits==64:
        libc,version=platform.libc_ver()
        require(libc=='glibc','Automatic Zopfli currently requires glibc on Linux')
        version=tuple(int(n) for n in version.split('.')[:2])
        if machine in ('x86_64','amd64') and version>=(2,17):
            return 'manylinux2014_x86_64.manylinux_2_17_x86_64'
        if machine in ('aarch64','arm64') and version>=(2,24):
            return 'manylinux_2_24_aarch64.manylinux_2_28_aarch64'
    raise ValueError('No pinned Zopfli wheel for this platform; using zlib')


def cache_path():
    base=os.environ.get('DOROTHY_TOOLS_CACHE')
    if not base:
        if sys.platform=='darwin':base=Path.home()/'Library/Caches/Dorothy'
        elif sys.platform=='win32':base=Path(os.environ.get('LOCALAPPDATA',Path.home()/'AppData/Local'))/'Dorothy/Cache'
        else:base=Path(os.environ.get('XDG_CACHE_HOME',Path.home()/'.cache'))/'Dorothy'
    return Path(base)/('zopfli-'+VERSION+'-cp310-abi3-'+wheel_tag())


def wheel_members(archive):
    """Validate paths/types/budgets before reading any installable wheel payload."""
    members=[];seen=set();total=0
    require(len(archive.infolist())<=200,'Too many files in Zopfli wheel')
    allowed={'zopfli','zopfli-'+VERSION+'.dist-info','zopfli.libs'}
    for member in archive.infolist():
        name=member.filename.rstrip('/') if member.is_dir() else member.filename
        path=PurePosixPath(name)
        require(name and path.parts and not path.is_absolute() and str(path)==name
                and all(part not in ('.','..') for part in path.parts)
                and '\\' not in name and ':' not in name and not any(ord(c)<32 for c in name),
                'Unsafe Zopfli wheel path')
        require(path.parts[0] in allowed,'Unexpected Zopfli wheel payload')
        require(member.compress_type in (zipfile.ZIP_STORED,zipfile.ZIP_DEFLATED),'Unsupported Zopfli wheel compression')
        mode=stat.S_IFMT(member.external_attr>>16)
        require(mode in (0,stat.S_IFREG,stat.S_IFDIR) and not member.flag_bits&1,
                'Zopfli wheel must contain regular, unencrypted files')
        if member.is_dir():continue
        require(mode!=stat.S_IFDIR and name.casefold() not in seen,'Duplicate/nonregular Zopfli wheel file')
        seen.add(name.casefold());total+=member.file_size
        require(0<=member.file_size<=MAX_DOWNLOAD and total<=MAX_EXPANDED,'Zopfli wheel expands beyond size limit')
        members.append(member)
    names={m.filename for m in members}
    require({'zopfli/__init__.py','zopfli/zlib.py'}.issubset(names),'Incomplete Zopfli wheel')
    require(any(n.startswith('zopfli/zopfli.') and n.endswith(('.so','.pyd')) for n in names),
            'Zopfli wheel has no native extension')
    return members


def verified_package():
    """Read-only validation against the pinned archive, never network access."""
    root=cache_path()
    if not root.exists() and not root.is_symlink():return None
    require(root.is_dir() and not root.is_symlink(),'Invalid Zopfli cache directory')
    packed=root/'archive.whl';payload=root/'package'
    require(packed.is_file() and not packed.is_symlink() and packed.stat().st_size<=MAX_DOWNLOAD,
            'Incomplete Zopfli cache: remove '+str(root)+' and retry online')
    require(hashlib.sha256(packed.read_bytes()).hexdigest()==WHEELS[wheel_tag()]['sha256'],
            'Zopfli cached archive checksum mismatch: remove '+str(root)+' and retry online')
    require(payload.is_dir() and not payload.is_symlink(),'Missing Zopfli cache package')
    try:
        with zipfile.ZipFile(packed) as archive:
            members=wheel_members(archive);expected=set()
            for member in members:
                relative=Path(*PurePosixPath(member.filename).parts);expected.add(relative.as_posix())
                target=payload/relative
                require(all(not payload.joinpath(*relative.parts[:i]).is_symlink() for i in range(1,len(relative.parts)+1)),
                        'Symbolic Zopfli cache paths are not supported')
                require(target.is_file() and target.stat().st_size==member.file_size,
                        'Incomplete Zopfli cached file: '+member.filename)
                require(hashlib.sha256(target.read_bytes()).digest()==hashlib.sha256(archive.read(member)).digest(),
                        'Modified Zopfli cached file: '+member.filename)
        actual=set();directories={str(parent) for name in expected for parent in PurePosixPath(name).parents if str(parent)!='.'}
        for p in payload.rglob('*'):
            require(not p.is_symlink(),'Symbolic Zopfli cache entry')
            if p.is_file():actual.add(p.relative_to(payload).as_posix())
            else:require(p.is_dir() and p.relative_to(payload).as_posix() in directories,'Unexpected/nonregular Zopfli cache directory')
        require(actual==expected,'Unexpected files in Zopfli cache')
    except (zipfile.BadZipFile,RuntimeError) as exc:raise ValueError('Invalid Zopfli cached wheel') from exc
    return payload


def install_zopfli():
    cached=verified_package()
    if cached is not None:return cached
    artifact=WHEELS[wheel_tag()];destination=cache_path()
    destination.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.zopfli-download-',dir=destination.parent) as temp:
        temp=Path(temp);packed=temp/'archive.whl';digest=hashlib.sha256();size=0;started=time.monotonic()
        with urlopen(artifact['url'],timeout=30) as response,packed.open('wb') as stream:
            final=urlparse(response.geturl())
            require(final.scheme=='https' and final.hostname=='files.pythonhosted.org','Zopfli download must use PyPI HTTPS')
            while block:=response.read(128*1024):
                size+=len(block)
                require(size<=MAX_DOWNLOAD and time.monotonic()-started<=60,'Zopfli download exceeds size/time limit')
                digest.update(block);stream.write(block)
        require(digest.hexdigest()==artifact['sha256'],'Zopfli download checksum mismatch')
        payload=temp/'package';payload.mkdir()
        try:
            with zipfile.ZipFile(packed) as archive:
                for member in wheel_members(archive):
                    target=payload.joinpath(*PurePosixPath(member.filename).parts)
                    target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(archive.read(member))
        except (zipfile.BadZipFile,RuntimeError) as exc:raise ValueError('Invalid Zopfli downloaded wheel') from exc
        (temp/'SOURCE.txt').write_text('py-zopfli '+VERSION+'\n'+artifact['url']+'\nSHA-256: '+artifact['sha256']+
                                      '\nSource/licence: https://github.com/fonttools/py-zopfli (Apache-2.0)\n')
        # Publish only a fully validated archive/tree. Never replace an existing cache.
        require(not destination.exists() and not destination.is_symlink(),'Zopfli cache appeared during download; retry')
        temp.rename(destination)
    return verified_package()


def import_cached(package):
    """Load only the verified package; never execute .pth files or installer hooks."""
    previous={k:v for k,v in sys.modules.items() if k=='zopfli' or k.startswith('zopfli.')}
    for name in previous:sys.modules.pop(name,None)
    path=str(package);sys.path.insert(0,path);old_bytecode=sys.dont_write_bytecode
    sys.dont_write_bytecode=True
    try:
        importlib.invalidate_caches()
        module=importlib.import_module('zopfli.zlib')
        require(Path(module.__file__).resolve().is_relative_to(package.resolve()),'Zopfli loaded from unexpected location')
        sample=b'Dorothy Zopfli cache smoke test'
        packed=module.compress(sample,numiterations=1);decoder=__import__('zlib').decompressobj()
        require(decoder.decompress(packed,len(sample)+1)==sample and decoder.eof and not decoder.unused_data
                and not decoder.unconsumed_tail,'Cached Zopfli smoke test failed')
        # Keep process-only path for normal package metadata discovery; no site/.pth processing.
        return module.compress
    except Exception as exc:
        for name in list(sys.modules):
            if name=='zopfli' or name.startswith('zopfli.'):sys.modules.pop(name,None)
        sys.modules.update(previous);sys.path.remove(path)
        raise ValueError('Cannot load cached Zopfli: '+str(exc)) from exc
    finally:sys.dont_write_bytecode=old_bytecode
