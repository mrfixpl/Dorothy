"""Download a checksum-pinned official ImageOptim bundle; no GUI or system install."""
import hashlib
from functools import lru_cache
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile
from urllib.request import urlopen

URL = 'https://imageoptim.com/ImageOptim.tbz2'
VERSION = '1.9.3'
SHA256 = '2979a58349e39f37dd9e58c2484f7d8c5c1f1ab0bfba95ecd341f24828cd5a01'
PREFIX = 'ImageOptim.app/Contents/Frameworks/ImageOptimGPL.framework/Versions/A/Resources/'
FILES = ('oxipng', 'pngcrush', 'jpegtran', 'jpegoptim', 'libimageoptimjpeg.dylib', 'liblibpng.dylib')
MAX_DOWNLOAD = 32 * 1024 * 1024


def cache_path():
    base = os.environ.get('DOROTHY_TOOLS_CACHE')
    return (Path(base) if base else Path.home()/'Library/Caches/Dorothy') / ('imageoptim-'+VERSION)


def installed():
    root = cache_path()
    try:
        hashes = json.loads((root/'receipt.json').read_text())
        return all((root/name).is_file() and os.access(root/name, os.X_OK)
                   and hashlib.sha256((root/name).read_bytes()).hexdigest() == hashes[name] for name in FILES)
    except (OSError, ValueError, KeyError, TypeError):
        return False


@lru_cache(maxsize=4)
def _verified_cache(root, stamps):
    return Path(root) if installed() else None


def verified_cache():
    root=cache_path()
    try:
        stamps=tuple((p.stat().st_mtime_ns,p.stat().st_size) for p in (root/'receipt.json',*(root/name for name in FILES)))
    except OSError:
        return None
    return _verified_cache(str(root),stamps)


def install_imageoptim():
    if sys.platform != 'darwin':
        raise ValueError('ImageOptim binaries require macOS. Install oxipng and jpegtran/jpegoptim using your package manager.')
    if installed():
        return cache_path()
    destination = cache_path()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.download-', dir=destination.parent) as temp:
        temp = Path(temp)
        archive = temp/'ImageOptim.tbz2'
        digest = hashlib.sha256()
        size = 0
        with urlopen(URL, timeout=30) as response, archive.open('wb') as stream:
            if not response.geturl().startswith('https://'):
                raise ValueError('ImageOptim download must use HTTPS')
            while block := response.read(128*1024):
                size += len(block)
                if size > MAX_DOWNLOAD:
                    raise ValueError('ImageOptim download exceeds size limit')
                digest.update(block); stream.write(block)
        if digest.hexdigest() != SHA256:
            raise ValueError('ImageOptim checksum mismatch. The official download may have changed; update Dorothy or install tools manually.')
        extracted = temp/'tools'; extracted.mkdir()
        hashes = {}
        with tarfile.open(archive, 'r:bz2') as bundle:
            for name in FILES:
                member = bundle.getmember(PREFIX+name)
                if not member.isfile() or not 0 < member.size <= MAX_DOWNLOAD:
                    raise ValueError('Unexpected ImageOptim tool entry: '+name)
                with bundle.extractfile(member) as source:
                    data = source.read()
                (extracted/name).write_bytes(data)
                (extracted/name).chmod(0o755)
                hashes[name] = hashlib.sha256(data).hexdigest()
        (extracted/'receipt.json').write_text(json.dumps(hashes, indent=2))
        (extracted/'SOURCE.txt').write_text(f'ImageOptim {VERSION}\n{URL}\nSHA-256: {SHA256}\nSource and licences: https://github.com/ImageOptim/ImageOptim\n')
        if destination.exists():
            raise ValueError('Incomplete tool cache. Remove '+str(destination)+' and retry.')
        extracted.rename(destination)
    return destination
