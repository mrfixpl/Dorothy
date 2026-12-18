"""Offline installer, cache integrity, loader and CLI bootstrap regression tests."""
from contextlib import contextmanager
import hashlib
import io
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile
import zlib

from test_dorothy import ROOT
from test_boot_codec import fixture as boot_fixture
from dorothy_lib import zopfli_setup as setup,compression
from dorothy_lib.ui import App,main

TAG='macosx_10_9_universal2'
URL='https://files.pythonhosted.org/packages/fixture/zopfli.whl'


def wheel(extra=None,broken=False):
    data=io.BytesIO()
    with zipfile.ZipFile(data,'w',zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('zopfli/__init__.py',"__version__='0.4.3'\n")
        archive.writestr('zopfli/zlib.py',"import zlib\ndef compress(data,**kwargs):return "+("b'broken'" if broken else "zlib.compress(data,9)")+"\n")
        archive.writestr('zopfli/zopfli.abi3.so',b'synthetic native placeholder; not imported')
        archive.writestr('zopfli-0.4.3.dist-info/METADATA','Name: zopfli\nVersion: 0.4.3\n')
        archive.writestr('zopfli-0.4.3.dist-info/licenses/LICENSE','fixture licence')
        if extra:archive.writestr(*extra)
    return data.getvalue()


class Response(io.BytesIO):
    def geturl(self):return URL


@contextmanager
def fixture_cache(root,data=None):
    data=wheel() if data is None else data
    artifact=dict(filename='fixture.whl',url=URL,sha256=hashlib.sha256(data).hexdigest())
    with patch.dict(os.environ,{'DOROTHY_TOOLS_CACHE':str(root),'DOROTHY_ZOPFLI':'1'}),\
         patch.object(setup,'wheel_tag',return_value=TAG),patch.dict(setup.WHEELS,{TAG:artifact}):
        yield data


@contextmanager
def isolated_backend():
    old={k:v for k,v in sys.modules.items() if k=='zopfli' or k.startswith('zopfli.')}
    paths=list(sys.path);backend=compression._zopfli_compress
    for k in old:sys.modules.pop(k,None)
    compression._zopfli_compress=None
    try:yield
    finally:
        for k in list(sys.modules):
            if k=='zopfli' or k.startswith('zopfli.'):sys.modules.pop(k,None)
        sys.modules.update(old);sys.path[:]=paths;compression._zopfli_compress=backend


def app_root(root):
    shutil.copytree(ROOT/'config',root/'config',ignore=shutil.ignore_patterns('settings.json'))
    source=root/'input/test.boot';source.parent.mkdir(parents=True);source.write_bytes(boot_fixture())
    return source


class ZopfliSetupTests(unittest.TestCase):
    def test_pinned_download_cached_reuse_and_readonly_offline_activation(self):
        with tempfile.TemporaryDirectory() as temp,fixture_cache(Path(temp)/'cache') as data,isolated_backend():
            with patch.object(setup,'urlopen',return_value=Response(data)) as download,patch('subprocess.run',side_effect=AssertionError('No pip or installer')):
                package=setup.install_zopfli();download.assert_called_once_with(URL,timeout=30)
            before={p.relative_to(package).as_posix():p.read_bytes() for p in package.rglob('*') if p.is_file()}
            old_bytecode=sys.dont_write_bytecode
            with patch.object(setup,'urlopen',side_effect=AssertionError('Offline')):
                self.assertEqual(setup.install_zopfli(),package)
                self.assertTrue(compression.load_cached_zopfli())
                self.assertEqual(zlib.decompress(compression.compress_zlib(b'fixture'*100)),b'fixture'*100)
                self.assertEqual(setup.verified_package(),package)
            after={p.relative_to(package).as_posix():p.read_bytes() for p in package.rglob('*') if p.is_file()}
            self.assertEqual(before,after);self.assertEqual(sys.dont_write_bytecode,old_bytecode)
            self.assertFalse(any(package.rglob('*.pyc')))
            self.assertTrue((package/'zopfli-0.4.3.dist-info/licenses/LICENSE').exists())

    def test_checksum_failure_never_publishes_package(self):
        with tempfile.TemporaryDirectory() as temp,fixture_cache(temp),patch.object(setup,'urlopen',return_value=Response(b'bad')):
            with self.assertRaisesRegex(ValueError,'checksum mismatch'):setup.install_zopfli()
            self.assertFalse(setup.cache_path().exists());self.assertEqual(list(Path(temp).iterdir()),[])

    def test_download_size_and_redirect_are_checked(self):
        with tempfile.TemporaryDirectory() as temp,fixture_cache(temp) as data:
            with patch.object(setup,'MAX_DOWNLOAD',3),patch.object(setup,'urlopen',return_value=Response(data)):
                with self.assertRaisesRegex(ValueError,'size/time limit'):setup.install_zopfli()
            response=Response(data);response.geturl=lambda:'http://example.test/unsafe'
            with patch.object(setup,'urlopen',return_value=response):
                with self.assertRaisesRegex(ValueError,'PyPI HTTPS'):setup.install_zopfli()
            self.assertFalse(setup.cache_path().exists())

    def test_unsafe_wheel_members_never_publish(self):
        link=zipfile.ZipInfo('zopfli/link');link.create_system=3;link.external_attr=(stat.S_IFLNK|0o777)<<16
        for extra in (('../escape',b'bad'),('hook.pth',b'import evil'),('zopfli/../evil.py',b'bad'),
                      ('zopfli/ZLIB.py',b'collision'),(link,b'/outside')):
            with self.subTest(extra=extra[0]),tempfile.TemporaryDirectory() as temp,fixture_cache(temp,wheel(extra)) as data,\
                    patch.object(setup,'urlopen',return_value=Response(data)):
                with self.assertRaises(ValueError):setup.install_zopfli()
                self.assertFalse(setup.cache_path().exists())

    def test_tampered_cache_is_rejected_before_import_or_redownload(self):
        for tamper in ('code','archive','extra','symlink'):
            with self.subTest(tamper=tamper),tempfile.TemporaryDirectory() as temp,fixture_cache(temp) as data,isolated_backend():
                with patch.object(setup,'urlopen',return_value=Response(data)):package=setup.install_zopfli()
                if tamper=='code':(package/'zopfli/zlib.py').write_text('raise RuntimeError("never execute")')
                elif tamper=='archive':(package.parent/'archive.whl').write_bytes(b'tampered')
                elif tamper=='extra':(package/'hook.pth').write_text('never execute')
                else:
                    (package/'zopfli/zlib.py').unlink();(package/'zopfli/zlib.py').symlink_to(package/'zopfli/__init__.py')
                with patch.object(setup,'import_cached',side_effect=AssertionError('Unverified import')),patch.object(setup,'urlopen',side_effect=AssertionError('No redownload')):
                    with self.assertRaises(ValueError):compression.load_cached_zopfli()
                    with self.assertRaises(ValueError):setup.install_zopfli()
                self.assertFalse(compression.zopfli_available())

    def test_incomplete_cache_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as temp,fixture_cache(temp),patch.object(setup,'urlopen') as download:
            root=setup.cache_path();root.mkdir();(root/'keep.txt').write_text('keep')
            with self.assertRaisesRegex(ValueError,'Incomplete'):setup.install_zopfli()
            download.assert_not_called();self.assertEqual((root/'keep.txt').read_text(),'keep')

    def test_incompatible_native_or_broken_backend_falls_back(self):
        with tempfile.TemporaryDirectory() as temp,fixture_cache(temp,wheel(broken=True)) as data,isolated_backend():
            with patch.object(setup,'urlopen',return_value=Response(data)):setup.install_zopfli()
            before=list(sys.path)
            with self.assertRaisesRegex(ValueError,'Cannot load cached'):compression.load_cached_zopfli()
            self.assertFalse(compression.zopfli_available());self.assertEqual(sys.path,before)
            self.assertEqual(zlib.decompress(compression.compress_zlib(b'hello')),b'hello')

    def test_platform_selection_supported_and_unsupported_abis(self):
        with patch.object(setup.platform,'python_implementation',return_value='CPython'),patch.object(setup.sysconfig,'get_config_var',return_value=0),patch.object(setup.struct,'calcsize',return_value=8):
            for machine in ('x86_64','arm64'):
                with patch.object(setup.sys,'platform','darwin'),patch.object(setup.platform,'machine',return_value=machine),patch.object(setup.platform,'mac_ver',return_value=('14.0',(),'')):
                    self.assertEqual(setup.wheel_tag(),TAG)
            for machine,libc,expected in [('x86_64',('glibc','2.17'),'manylinux2014_x86_64.manylinux_2_17_x86_64'),('aarch64',('glibc','2.24'),'manylinux_2_24_aarch64.manylinux_2_28_aarch64')]:
                with patch.object(setup.sys,'platform','linux'),patch.object(setup.platform,'machine',return_value=machine),patch.object(setup.platform,'libc_ver',return_value=libc):self.assertEqual(setup.wheel_tag(),expected)
            with patch.object(setup.sys,'platform','linux'),patch.object(setup.platform,'libc_ver',return_value=('musl','1.2')):
                with self.assertRaises(ValueError):setup.wheel_tag()
            with patch.object(setup.sys,'platform','win32'),patch.object(setup.sysconfig,'get_platform',return_value='win-amd64'):
                self.assertEqual(setup.wheel_tag(),'win_amd64')
            with patch.object(setup.sysconfig,'get_config_var',return_value=1):
                with self.assertRaises(ValueError):setup.wheel_tag()
            with patch.object(setup.platform,'python_implementation',return_value='PyPy'):
                with self.assertRaises(ValueError):setup.wheel_tag()

    def test_cli_online_auto_install_then_offline_cached_and_empty(self):
        with tempfile.TemporaryDirectory() as temp,fixture_cache(Path(temp)/'cache') as data,isolated_backend():
            root=Path(temp)/'app';source=app_root(root);original=source.read_bytes();lines=[]
            with patch.object(setup,'urlopen',return_value=Response(data)) as download:
                self.assertTrue(App(root,tell=lines.append).batch('4'));download.assert_called_once()
            self.assertTrue(any('Zopfli installed and verified' in s for s in lines));self.assertTrue(compression.zopfli_available())
            compression._zopfli_compress=None
            with patch.object(setup,'urlopen',side_effect=AssertionError('Offline network access')):
                self.assertTrue(App(root,tell=lambda _:None,auto_tools=False).batch('4'))
                with patch.dict(os.environ,{'DOROTHY_TOOLS_CACHE':str(Path(temp)/'empty')}):
                    compression._zopfli_compress=None
                    self.assertTrue(App(root,tell=lambda _:None,auto_tools=False).batch('4'))
                    self.assertFalse((Path(temp)/'empty').exists())
            self.assertEqual(source.read_bytes(),original)

    def test_online_failure_unsupported_platform_and_fast_mode_retain_zlib(self):
        with tempfile.TemporaryDirectory() as temp,fixture_cache(Path(temp)/'cache'),isolated_backend():
            root=Path(temp)/'app';app_root(root);lines=[]
            with patch.object(setup,'urlopen',side_effect=OSError('no connection')):
                self.assertTrue(App(root,tell=lines.append).batch('4'))
            self.assertTrue(any('no connection' in s for s in lines));self.assertFalse(compression.zopfli_available())
            with patch.object(setup,'wheel_tag',side_effect=ValueError('unsupported CPU')),patch.object(setup,'urlopen',side_effect=AssertionError('No download')):
                self.assertTrue(App(root,tell=lambda _:None).batch('4'))
            with patch.dict(os.environ,{'DOROTHY_ZOPFLI':'0'}),patch.object(setup,'urlopen',side_effect=AssertionError('No download')),patch.object(compression,'load_cached_zopfli',side_effect=AssertionError('Fast mode cache import')):
                self.assertTrue(App(root,tell=lambda _:None).batch('4'))

    def test_integrity_extraction_and_existing_system_backend_never_download(self):
        with tempfile.TemporaryDirectory() as temp,fixture_cache(Path(temp)/'cache'),isolated_backend():
            root=Path(temp)/'app';app_root(root)
            with patch.object(setup,'urlopen',side_effect=AssertionError('No download')),patch.object(compression,'load_cached_zopfli',side_effect=AssertionError('No cache import')):
                app=App(root,tell=lambda _:None)
                for action in ('1','2','3'):self.assertTrue(app.batch(action))
                compression._zopfli_compress=lambda raw,**kw:zlib.compress(raw,9)
                self.assertTrue(app.batch('4'))
            self.assertFalse((Path(temp)/'cache').exists())

    def test_literal_offline_cli_flag_never_installs(self):
        from contextlib import redirect_stdout
        with tempfile.TemporaryDirectory() as temp,fixture_cache(Path(temp)/'cache'),isolated_backend():
            root=Path(temp)/'app';app_root(root)
            with patch.object(sys,'argv',['dorothy.py','--root',str(root),'--task','4','--offline']),patch.object(setup,'urlopen',side_effect=AssertionError('Offline download')),redirect_stdout(io.StringIO()):
                self.assertEqual(main(ROOT),0)
            self.assertFalse(compression.zopfli_available());self.assertFalse((Path(temp)/'cache').exists())

    def test_custom_build_bootstraps_zopfli_and_nontexture_jobs_do_not(self):
        from dorothy_lib import boot
        from dorothy_lib.png_codec import png_bytes
        with tempfile.TemporaryDirectory() as temp,fixture_cache(Path(temp)/'cache') as data,isolated_backend():
            root=Path(temp)/'app';source=app_root(root);app=App(root,tell=lambda _:None)
            record=boot.parse(source.read_bytes())['images'][0]
            target=app.workspace.custom/app.workspace.asset_key(source)/'raw'/record['raw_filename']
            target.parent.mkdir(parents=True);pixels=bytearray(record['pixels']);pixels[1]^=1
            target.write_bytes(png_bytes(record['width'],record['height'],2,bytes(pixels)))
            with patch.object(setup,'urlopen',return_value=Response(data)) as download:
                self.assertTrue(app.batch('5'));download.assert_called_once()
            output=next(app.workspace.output.rglob('*.boot'))
            self.assertEqual(boot.parse(output.read_bytes())['images'][0]['pixels'],bytes(pixels))
            source.unlink();(source.parent/'unrelated.xyz').write_bytes(b'unknown')
            with patch.object(App,'prepare_zopfli',side_effect=AssertionError('No tools for unsupported files')):
                self.assertFalse(app.batch('4'))

    def test_expansion_budget_and_native_import_failure_are_contained(self):
        with tempfile.TemporaryDirectory() as temp,fixture_cache(temp) as data,isolated_backend():
            with patch.object(setup,'MAX_EXPANDED',8),patch.object(setup,'urlopen',return_value=Response(data)):
                with self.assertRaisesRegex(ValueError,'expands beyond'):setup.install_zopfli()
            self.assertFalse(setup.cache_path().exists())
            with patch.object(setup,'urlopen',return_value=Response(data)):setup.install_zopfli()
            paths=list(sys.path)
            with patch.object(setup.importlib,'import_module',side_effect=ImportError('incompatible architecture')):
                with self.assertRaisesRegex(ValueError,'incompatible architecture'):compression.load_cached_zopfli()
            self.assertEqual(sys.path,paths);self.assertFalse(compression.zopfli_available())
