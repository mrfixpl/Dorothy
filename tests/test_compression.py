"""Backend verification, optional dependency handling and native container integration."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zlib

from test_dorothy import ROOT
from test_mif import fixture as mif_fixture
from test_boot_codec import fixture as boot_fixture
from test_multiformat import canim_fixture
from dorothy_lib import compression, mif, boot, canim
from dorothy_lib.images import compact_png,png_signature
from dorothy_lib.png_codec import png_bytes
from dorothy_lib.workflows import Workspace,optimise_file


class CompressionTests(unittest.TestCase):
    def test_stdlib_fallback_no_growth_and_exact_stream(self):
        raw=bytes(range(256))*10
        for original in (None,zlib.compress(raw,0),zlib.compress(raw,9)):
            with patch.object(compression,'_zopfli_compress',None):
                packed=compression.compress_zlib(raw,original)
            self.assertEqual(zlib.decompress(packed),raw)
            if original is not None:self.assertLessEqual(len(packed),len(original))

    def test_disabled_backend_is_never_called(self):
        with patch.dict(os.environ,{'DOROTHY_ZOPFLI':'0'}),patch.object(compression,'_zopfli_compress') as backend:
            compression.compress_zlib(b'hello'*10)
            backend.assert_not_called()

    def test_invalid_or_trailing_backend_stream_aborts(self):
        raw=b'hello'*10
        for invalid in (b'invalid',zlib.compress(b'other'),zlib.compress(raw)+b'trailing',zlib.compress(raw)[:-1]):
            with self.subTest(invalid=invalid),patch.dict(os.environ,{'DOROTHY_ZOPFLI':'1'}),patch.object(compression,'_zopfli_compress',return_value=invalid):
                with self.assertRaises(ValueError):compression.compress_zlib(raw)
        with patch.dict(os.environ,{'DOROTHY_ZOPFLI':'1'}),patch.object(compression,'_zopfli_compress',side_effect=RuntimeError('backend failed')):
            with self.assertRaisesRegex(ValueError,'Zopfli compression failed'):compression.compress_zlib(raw)

    def test_original_wins_ties_or_larger_backend_and_iteration_budget(self):
        for raw,iterations in ((b'abc'*10,15),(b'\0'*(1024*1024),5)):
            with patch.dict(os.environ,{'DOROTHY_ZOPFLI':'0'}):best=compression.compress_zlib(raw)
            with patch.dict(os.environ,{'DOROTHY_ZOPFLI':'1'}),patch.object(compression,'_zopfli_compress',return_value=zlib.compress(raw,0)) as backend:
                self.assertEqual(compression.compress_zlib(raw,best),best)
                backend.assert_called_once_with(raw,numiterations=iterations,blocksplitting=1,blocksplittingmax=15)

    @unittest.skipUnless(compression.zopfli_available(),'Optional Python zopfli not installed')
    def test_real_zopfli_no_larger_than_original_backend(self):
        for raw in (b'',b'abc'*100,bytes(range(256))*40):
            with patch.dict(os.environ,{'DOROTHY_ZOPFLI':'0'}):baseline=compression.compress_zlib(raw)
            with patch.dict(os.environ,{'DOROTHY_ZOPFLI':'1'}):packed=compression.compress_zlib(raw)
            self.assertLessEqual(len(packed),len(baseline));compression.verify_stream(packed,raw)

    def test_native_mif_and_png_use_shared_backend_extraction_does_not(self):
        original=mif_fixture();info=mif.parse(original)
        with patch('dorothy_lib.mif.compress_zlib',wraps=compression.compress_zlib) as backend:
            packed,_=mif.assemble(original,info,optimise=True)
            self.assertEqual(backend.call_count,3)
        checked=mif.parse(packed)
        self.assertEqual([r['pixels'] for r in info['images']],[r['pixels'] for r in checked['images']])
        self.assertEqual(info['uid'],checked['uid'])
        png=png_bytes(10,10,4,b'\0\xff\0\x80'*100)
        with patch('dorothy_lib.images.compress_zlib',wraps=compression.compress_zlib) as backend:
            small=compact_png(png);backend.assert_called_once()
        self.assertEqual(png_signature(small),png_signature(png));self.assertLessEqual(len(small),len(png))
        with tempfile.TemporaryDirectory() as temp:
            source=Path(temp)/'images.mif';source.write_bytes(original)
            with patch('dorothy_lib.mif.compress_zlib',side_effect=AssertionError('extract must not optimise')):
                mif.extract(source,Path(temp)/'export',True)
            self.assertEqual(source.read_bytes(),original)

    def test_boot_and_canim_native_buffers_and_program_remain_identical(self):
        data=boot_fixture();before=boot.parse(data)
        with patch('dorothy_lib.boot.compress_zlib',wraps=compression.compress_zlib) as backend:
            packed,_=boot.optimise_container(data)
            self.assertEqual(backend.call_count,2)
        after=boot.parse(packed)
        self.assertEqual(data[:before['mifa_offset']],packed[:after['mifa_offset']])
        self.assertEqual([r['pixels'] for r in before['images']],[r['pixels'] for r in after['images']])
        data=canim_fixture()
        with tempfile.TemporaryDirectory() as temp:
            ws=Workspace(temp);ws.input.mkdir();source=ws.input/'test.canim';source.write_bytes(data)
            with patch('dorothy_lib.workflows.compress_zlib',wraps=compression.compress_zlib) as backend:
                output,_,_=optimise_file(ws,source);backend.assert_called_once()
            self.assertEqual(canim.inspect(data)[1],canim.inspect(output.read_bytes())[1])
            info,raw=canim.inspect(data);record=info['images'][0]
            png=png_bytes(record['width'],record['height'],1,b'\xff'*(record['width']*record['height']))
            with patch('dorothy_lib.canim.compress_zlib',wraps=compression.compress_zlib) as backend:
                custom,_=canim.rebuild(data,{record['filename']:png});backend.assert_called_once()
            self.assertEqual(canim.inspect(custom)[0]['image_count'],info['image_count'])

    def test_cli_reports_active_missing_and_disabled_backends(self):
        import shutil
        from dorothy_lib.ui import App
        for available,enabled,key in ((False,False,'zopfli_missing'),(True,False,'zopfli_disabled'),(True,True,'zopfli_ready')):
            with tempfile.TemporaryDirectory() as temp:
                root=Path(temp);shutil.copytree(ROOT/'config',root/'config',ignore=shutil.ignore_patterns('settings.json'))
                (root/'input').mkdir();(root/'input/test.canim').write_bytes(canim_fixture())
                lines=[];app=App(root,tell=lines.append,auto_tools=False)
                with patch.dict(os.environ,{'DOROTHY_ZOPFLI':'0' if key=='zopfli_disabled' else '1'}),patch('dorothy_lib.compression.zopfli_available',return_value=available),patch('dorothy_lib.compression.zopfli_enabled',return_value=enabled),patch.object(compression,'_zopfli_compress',side_effect=lambda raw,**kw:zlib.compress(raw,9)):
                    self.assertTrue(app.batch('4'))
                self.assertIn(app.t(key),lines)
