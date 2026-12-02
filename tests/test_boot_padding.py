"""Regression for startup_15's zero-filled tails inside decoded image streams."""
from pathlib import Path
import shutil
import struct
import tempfile
import unittest
from unittest.mock import patch
import zlib

from test_dorothy import ROOT
from test_boot_codec import fixture
from dorothy_lib import boot
from dorothy_lib.png_codec import png_bytes,read_png
from dorothy_lib.workflows import Workspace,extract_file,build_custom,integrity
from dorothy_lib.ui import App


def padded_fixture(tail=None):
    original=fixture();info=boot.parse(original);blocks=[]
    for r in info['images']:
        extra=(bytes(r['width']*r['height']) if tail is None else tail) if r['id']==0 else b''
        raw=r['pixels']+extra
        blocks.append(struct.pack('<2I',r['width'],r['height'])+zlib.compress(raw,0))
    offsets=[];offset=info['table_end']
    for block in blocks:offsets.append(offset);offset+=len(block)
    trailer=bytes.fromhex(info['trailer_hex'])
    size=4+4*len(blocks)+sum(map(len,blocks))+len(trailer)
    return original[:info['mifa_offset']+4]+struct.pack('<2I',size,len(blocks))+struct.pack('<2I',*offsets)+b''.join(blocks)+trailer


def stored_buffers(data):
    return [zlib.decompress(data[r['compressed_offset']:r['compressed_offset']+r['compressed_bytes']])
            for r in boot.parse(data)['images']]


class BootPaddingTests(unittest.TestCase):
    def test_detects_mixed_layouts_and_preserves_noop_container(self):
        data=padded_fixture();info=boot.parse(data)
        self.assertEqual([r['decoded_padding_bytes'] for r in info['images']],[8,0])
        self.assertEqual([r['stored_decoded_bytes'] for r in info['images']],[24,8])
        self.assertEqual(info['decoded_image_bytes'],24)
        self.assertEqual(info['stored_decoded_image_bytes'],32)
        self.assertTrue(any('decoded padding' in warning for warning in info['warnings']))
        self.assertEqual(boot.rebuild(data,{})[0],data)

    def test_rejects_nonzero_or_arbitrary_decoded_tails(self):
        for extra in (bytes(7),bytes(9),bytes(16),b'\1'+bytes(7)):
            with self.subTest(extra=extra),self.assertRaises(ValueError):
                boot.parse(padded_fixture(extra))
        data=bytearray(padded_fixture());r=boot.parse(data)['images'][0]
        data[r['compressed_offset']+r['compressed_bytes']-1]^=1
        with self.assertRaises(ValueError):boot.parse(bytes(data))

    def test_decoded_budget_counts_padding_and_does_not_inflate_unboundedly(self):
        data=padded_fixture()
        with patch.object(boot,'LIMIT',31):
            with self.assertRaisesRegex(ValueError,'budget'):boot.parse(data)
        with patch.object(boot,'LIMIT',32):
            self.assertEqual(boot.parse(data)['stored_decoded_image_bytes'],32)

    def test_optimisation_preserves_entire_decoded_buffers_not_only_visible_pixels(self):
        data=padded_fixture();result,changed=boot.optimise_container(data)
        self.assertLessEqual(len(result),len(data));self.assertGreater(changed,0)
        self.assertEqual(stored_buffers(result),stored_buffers(data))
        before,after=boot.parse(data),boot.parse(result)
        self.assertEqual(before['commands'],after['commands'])
        self.assertEqual(before['trailer_hex'],after['trailer_hex'])

    def test_custom_rgb_and_native_edits_preserve_tail_and_unchanged_streams(self):
        data=padded_fixture();info=boot.parse(data)
        for name,image in [('images/img_00.png',png_bytes(4,2,3,b'\0\0\xff'*8)),
                           ('raw/img_00.mib',png_bytes(4,2,2,bytes([128,30,128,40])*4))]:
            with self.subTest(name=name):
                result,changed=boot.rebuild_assets(data,{name:image});after=boot.parse(result)
                self.assertEqual(changed,[0]);self.assertEqual(after['images'][0]['decoded_padding_bytes'],8)
                self.assertEqual(stored_buffers(result)[0][-8:],bytes(8))
                old,new=info['images'][1],after['images'][1]
                self.assertEqual(data[old['offset']:old['compressed_offset']+old['compressed_bytes']],
                                 result[new['offset']:new['compressed_offset']+new['compressed_bytes']])

    def test_integrity_resources_full_export_and_custom_roundtrip(self):
        with tempfile.TemporaryDirectory() as temp:
            ws=Workspace(temp);shutil.copytree(ROOT/'config',ws.root/'config')
            source=ws.input/'boot/startup_15.boot';source.parent.mkdir(parents=True)
            data=padded_fixture();source.write_bytes(data)
            self.assertEqual(integrity(source)['objects'],2)
            self.assertTrue(App(ws.root,tell=lambda _:None,auto_tools=False).batch('1'))
            self.assertFalse(ws.output.exists())
            with patch('dorothy_lib.workflows.optimizer_tools',side_effect=AssertionError('No extraction optimisers')):
                resources,count=extract_file(ws,source,True)
                full,count=extract_file(ws,source,False)
            self.assertEqual(count,2)
            for r in boot.parse(data)['images']:
                w,h,bpp,rgb=read_png((resources/'images'/r['filename']).read_bytes())
                self.assertEqual(rgb,boot.decode_rgb(w,h,r['pixels']))
            shutil.copytree(full,ws.custom/ws.asset_key(source))
            rebuilt,changed=build_custom(ws,source)
            self.assertEqual(changed,0);self.assertEqual(rebuilt.read_bytes(),data)
            self.assertEqual(source.read_bytes(),data)


if __name__=='__main__':unittest.main()
