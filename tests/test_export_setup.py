"""Offline regression tests for export compression and automatic tool preparation."""
import hashlib
import io
import json
from pathlib import Path
import struct
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zlib

from test_dorothy import ROOT,fixture
from dorothy_lib import tool_setup
from dorothy_lib.images import png_signature,compact_png
from dorothy_lib.png_codec import png_bytes,read_png
from dorothy_lib.workflows import Workspace,extract_file
from dorothy_lib.ui import App


def bundle():
    stream=io.BytesIO()
    with tarfile.open(fileobj=stream,mode='w:bz2') as archive:
        for name in tool_setup.FILES:
            data=b'fixture-'+name.encode()
            info=tarfile.TarInfo(tool_setup.PREFIX+name);info.size=len(data)
            archive.addfile(info,io.BytesIO(data))
        # Unrelated and malicious entries must never be extracted.
        info=tarfile.TarInfo('../../outside');info.size=3
        archive.addfile(info,io.BytesIO(b'bad'))
    return stream.getvalue()


class Response(io.BytesIO):
    def geturl(self):return tool_setup.URL


class ExportSetupTests(unittest.TestCase):
    def test_download_is_pinned_cached_and_extracts_only_known_regular_files(self):
        data=bundle()
        with tempfile.TemporaryDirectory() as temp,patch.dict('os.environ',{'DOROTHY_TOOLS_CACHE':temp}),\
                patch.object(tool_setup.sys,'platform','darwin'),\
                patch.object(tool_setup,'SHA256',hashlib.sha256(data).hexdigest()),\
                patch.object(tool_setup,'urlopen',return_value=Response(data)) as download:
            folder=tool_setup.install_imageoptim()
            self.assertTrue(tool_setup.installed())
            self.assertEqual(tool_setup.install_imageoptim(),folder)
            download.assert_called_once()
            self.assertEqual({p.name for p in folder.iterdir()},set(tool_setup.FILES)|{'receipt.json','SOURCE.txt'})
            self.assertEqual((folder/'jpegtran').read_bytes(),b'fixture-jpegtran')
            (folder/'jpegtran').write_bytes(b'tampered')
            self.assertFalse(tool_setup.installed())

    def test_checksum_failure_publishes_no_tools(self):
        with tempfile.TemporaryDirectory() as temp,patch.dict('os.environ',{'DOROTHY_TOOLS_CACHE':temp}),\
                patch.object(tool_setup.sys,'platform','darwin'),\
                patch.object(tool_setup,'urlopen',return_value=Response(b'bad')):
            with self.assertRaisesRegex(ValueError,'checksum mismatch'):tool_setup.install_imageoptim()
            self.assertFalse(tool_setup.cache_path().exists())

    def test_linux_does_not_download_macos_executables(self):
        with patch.object(tool_setup.sys,'platform','linux'),patch.object(tool_setup,'urlopen') as download:
            with self.assertRaisesRegex(ValueError,'require macOS'):tool_setup.install_imageoptim()
            download.assert_not_called()

    def test_cli_preparation_is_automatic_and_reports_download_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            import shutil
            root=Path(temp);shutil.copytree(ROOT/'config',root/'config')
            lines=[];app=App(root,tell=lines.append)
            tools=dict.fromkeys(('oxipng','optipng','pngcrush','jpegtran','jpegoptim'))
            with patch('dorothy_lib.ui.sys.platform','darwin'),\
                    patch('dorothy_lib.images.optimizer_tools',return_value=tools),\
                    patch('dorothy_lib.tool_setup.install_imageoptim',side_effect=OSError('offline')) as install:
                app.prepare_optimizers()
            install.assert_called_once()
            self.assertTrue(any('offline' in line for line in lines))
            lines.clear()
            with patch('dorothy_lib.tool_setup.install_imageoptim') as install:
                app.auto_tools=False
                source=root/'input/kzb/test.kzb';source.parent.mkdir(parents=True);source.write_bytes(fixture())
                with patch('dorothy_lib.workflows.optimizer_tools',return_value=tools):
                    self.assertTrue(app.batch('2'))
                install.assert_not_called()
            done=next(i for i,line in enumerate(lines) if 'Extracted' in line)
            self.assertEqual(lines[done+1],'')

    def test_plain_png_encoder_preserves_all_sample_layouts(self):
        for channels in (1,2,3,4):
            w,h=64,16
            pixels=bytes(v for y in range(h) for x in range(w) for v in ((x+y)%256,)*channels)
            encoded=png_bytes(w,h,channels,pixels)
            width,height,bpp,decoded=read_png(encoded)
            self.assertEqual((width,height),(w,h))
            expected=pixels if channels!=2 else bytes(v for i in range(0,len(pixels),2) for v in (pixels[i],)*3+(pixels[i+1],))
            self.assertEqual(decoded,expected)
            old_size=len(zlib.compress(b''.join(b'\0'+pixels[y*w*channels:(y+1)*w*channels] for y in range(h))))+57
            self.assertLessEqual(len(encoded),old_size)

    def test_extraction_keeps_embedded_bytes_and_custom_build_optimises_copy(self):
        def chunk(kind,data):
            return struct.pack('>I',len(data))+kind+data+struct.pack('>I',zlib.crc32(kind+data))
        ihdr=struct.pack('>IIBBBBB',4,3,8,6,0,0,0)
        raw=(b'\0'+b'\x11\x22\x33\xff'*4)*3
        large=b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',ihdr)+chunk(b'tEXt',b'note\0keep')+chunk(b'IDAT',zlib.compress(raw,0))+chunk(b'IEND',b'')
        smaller=compact_png(large)
        self.assertLess(len(smaller),len(large));self.assertEqual(png_signature(large,metadata=False),png_signature(smaller,metadata=False))
        from dorothy_lib.rebuild import rebuild
        with tempfile.TemporaryDirectory() as temp:
            ws=Workspace(temp);source=ws.input/'kzb/test.kzb';source.parent.mkdir(parents=True)
            original=rebuild(fixture(),{'Resource Files/Images/00000_demo.png':large})[0];source.write_bytes(original)
            tools=dict.fromkeys(('oxipng','optipng','pngcrush','jpegtran','jpegoptim'))
            with patch('dorothy_lib.workflows.optimizer_tools',side_effect=AssertionError('Extraction must not resolve optimisers')):
                output,_=extract_file(ws,source,True)
            exported=next(output.rglob('*.png')).read_bytes()
            self.assertEqual(exported,large)
            from dorothy_lib.workflows import build_custom
            from dorothy_lib.rebuild import validate
            custom=ws.custom/ws.asset_key(source)/'Resource Files/Images/00000_demo.png'
            custom.parent.mkdir(parents=True);custom.write_bytes(large)
            with patch('dorothy_lib.workflows.optimizer_tools',return_value=tools):
                result,_=build_custom(ws,source)
            data=result.read_bytes();record=validate(data)[0][0]
            packed=data[record['offset']+4:record['offset']+4+record['size']]
            self.assertLess(len(packed),len(large))
            self.assertEqual(png_signature(packed,metadata=False),png_signature(large,metadata=False))
            self.assertEqual(custom.read_bytes(),large)
            self.assertEqual(png_signature(exported),png_signature(large));self.assertEqual(source.read_bytes(),original)

    def test_all_extraction_formats_skip_tool_discovery_and_downloads(self):
        import shutil
        from test_multiformat import canim_fixture,atlas_fixture
        from test_boot_codec import fixture as boot_fixture
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);shutil.copytree(ROOT/'config',root/'config')
            for name,data in [('test.kzb',fixture()),('test.canim',canim_fixture()),
                              ('test.boot',boot_fixture()),('test.atlas',atlas_fixture())]:
                path=root/'input'/name;path.parent.mkdir(exist_ok=True);path.write_bytes(data)
            with patch('dorothy_lib.ui.App.prepare_optimizers',side_effect=AssertionError('No extraction downloads')), \
                    patch('dorothy_lib.workflows.optimizer_tools',side_effect=AssertionError('No extraction optimisation')):
                app=App(root,tell=lambda _:None)
                self.assertTrue(app.batch('2'));self.assertTrue(app.batch('3'))

    def test_new_atlas_folder_preserves_custom_identity_and_orphan_json_validation(self):
        with tempfile.TemporaryDirectory() as temp:
            ws=Workspace(temp)
            for name in ('input/atlas_json/brand/test.ATLAS','input/atlas_json/brand/test.JSON','input/atlas_json/orphan.json'):
                path=Path(temp)/name;path.parent.mkdir(parents=True,exist_ok=True);path.touch()
            source=ws.input/'atlas_json/brand/test.ATLAS'
            self.assertEqual(ws.asset_key(source),Path('atlas/brand/test'))
            self.assertEqual(len(ws.scan()),2)
            self.assertEqual(sum(p.suffix.lower()!='.json' for p in ws.files()),1)


if __name__=='__main__':unittest.main()
