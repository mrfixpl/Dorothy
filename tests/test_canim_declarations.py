"""Synthetic ANIM1 variants with opaque preludes of different word-aligned sizes."""
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import zlib

from test_dorothy import ROOT
from dorothy_lib import canim
from dorothy_lib.workflows import Workspace,integrity,extract_file,build_custom,optimise_file


def fixture(prefix_bytes=104,reverse=False,decoy=False,duplicate_table=False):
    assert prefix_bytes%4==0
    specs=[(0,3,b'\x10\x20\x30'*2),(1,4,b'\x40\x50\x60\x80'*2),(2,4,b'\x70\x80\x90\xff'*2)]
    pixels=bytearray();records=[]
    for uid,bpp,data in specs:
        records.append(struct.pack('<8I',0x15 if uid==2 else 0x11,uid,2,1,bpp,len(pixels),0xcc,uid+6));pixels.extend(data)
    if reverse:records.reverse()
    prefix=bytearray(struct.pack('<I',0xa1)*(prefix_bytes//4))
    if decoy:
        assert len(prefix)>=32
        # Plausible first record, but no complete table/coverage: not an image table.
        prefix[:32]=struct.pack('<8I',0x11,99,2,1,3,0,0xcc,1)
    table=b''.join(records)
    tail=struct.pack('<6I',0xc9,0x11,0xe6,0xc9,0x15,0xe6)
    commands=bytes(prefix)+table+(table if duplicate_table else b'')+tail
    raw=canim.MAGIC+struct.pack('<4I',800,480,len(commands),37)+commands+struct.pack('<2I',3,len(pixels))+pixels
    return zlib.compress(raw,1)


class CanimDeclarationTests(unittest.TestCase):
    def test_prelude_discovery_0_104_120_and_other_lengths(self):
        for size in (0,4,104,120,148,512):
            with self.subTest(prefix=size):
                original=fixture(size);info,raw=canim.inspect(original)
                self.assertEqual(info['image_declarations_offset'],24+size)
                self.assertEqual(info['image_declarations_prefix_bytes'],size)
                self.assertEqual([r['declaration_offset'] for r in info['images']],[24+size+32*i for i in range(3)])
                self.assertEqual([r['bpp'] for r in info['images']],[3,4,4])
                self.assertEqual(canim.rebuild(original,{})[0],original)

    def test_decoy_operands_are_ignored_and_ambiguous_tables_rejected(self):
        info,_=canim.inspect(fixture(decoy=True));self.assertEqual(info['image_declarations_offset'],128)
        with self.assertRaisesRegex(ValueError,'Ambiguous CANIM'):canim.inspect(fixture(duplicate_table=True))

    def test_partial_invalid_and_out_of_bounds_tables_remain_rejected(self):
        original=fixture();info,raw=canim.inspect(original);table=info['image_declarations_offset']
        # Binding, pixel format, duplicate UID, pixel offset/gap, impossible count.
        for offset,value in ((table+24,0xcd),(table+16,2),(table+32+4,0),(table+20,1),
                             (table+32+20,0xffffffff),(info['pixel_base']-8,0xffffffff)):
            with self.subTest(offset=offset,value=value):
                broken=bytearray(raw);struct.pack_into('<I',broken,offset,value)
                with self.assertRaises(ValueError):canim.parse_raw(bytes(broken))
        with self.assertRaises(ValueError):canim.parse_raw(raw[:-1])

    def test_exported_png_noop_roundtrip_with_all_preludes(self):
        for size in (0,104,120):
            original=fixture(size);info,raw=canim.inspect(original)
            replacements={r['filename']:canim.png_bytes(r['width'],r['height'],r['bpp'],raw[r['offset']:r['offset']+r['size']]) for r in info['images']}
            output,changes=canim.rebuild(original,replacements)
            self.assertEqual(output,original);self.assertEqual(changes,[])

    def test_custom_rgb_to_rgba_preserves_prelude_program_and_bindings(self):
        for reverse in (False,True):
            original=fixture(104,reverse=reverse);info,raw=canim.inspect(original)
            pixels=b'\xff\x20\x30\x80'*2
            packed,changes=canim.rebuild(original,{'img_0.png':canim.png_bytes(2,1,4,pixels)})
            updated,new=canim.inspect(packed)
            self.assertEqual([c['id'] for c in changes],[0]);self.assertEqual(updated['image_declarations_offset'],128)
            self.assertEqual(new[:128],raw[:128])
            table_end=128+32*3;command_end=info['pixel_base']-8
            self.assertEqual(new[table_end:command_end],raw[table_end:command_end])
            for record in info['images']:
                offset=record['declaration_offset']
                self.assertEqual(new[offset:offset+16],raw[offset:offset+16])
                self.assertEqual(new[offset+24:offset+32],raw[offset+24:offset+32])
            for record in updated['images']:
                old=next(r for r in info['images'] if r['id']==record['id'])
                expected=pixels if record['id']==0 else raw[old['offset']:old['offset']+old['size']]
                self.assertEqual(new[record['offset']:record['offset']+record['size']],expected)

    def test_all_workflows_with_seat_style_prelude(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace=Workspace(temp);source=workspace.input/'canim/seat.canim';source.parent.mkdir(parents=True)
            original=fixture();source.write_bytes(original)
            self.assertEqual(integrity(source)['objects'],3)
            resources,count=extract_file(workspace,source,True);self.assertEqual(count,3)
            full,_=extract_file(workspace,source,False)
            self.assertFalse((resources/'commands.bin').exists());self.assertEqual((full/'container.anim').read_bytes(),zlib.decompress(original))
            mods=workspace.custom/workspace.asset_key(source);mods.mkdir(parents=True)
            for png in resources.glob('*.png'):(mods/png.name).write_bytes(png.read_bytes())
            output,count=build_custom(workspace,source);self.assertEqual(count,0);self.assertEqual(output.read_bytes(),original)
            with patch('dorothy_lib.workflows.optimizer_tools',side_effect=AssertionError('Native CANIM needs no external image tools')):
                output,_,_=optimise_file(workspace,source)
            self.assertEqual(zlib.decompress(output.read_bytes()),zlib.decompress(original))
            self.assertLessEqual(output.stat().st_size,len(original));self.assertEqual(source.read_bytes(),original)
