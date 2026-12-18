"""Synthetic MHIG skin fixtures: ESOMIF, Skr0/SkrX companions and shared names."""
from pathlib import Path
import shutil
import struct
import tempfile
import unittest
from unittest.mock import patch
import zlib

from test_dorothy import ROOT
from dorothy_lib import mif
from dorothy_lib.png_codec import png_bytes,read_png
from dorothy_lib.ui import App
from dorothy_lib.workflows import Workspace,integrity,extract_file,build_custom,optimise_file
from dorothy_lib.session_archive import archive_session

UID=0xffffff85
ROWS=[(0,'',2,'UI/Color.png'),(1,'',0,'UI/Gray.png'),(2,'',1,'UI/Alpha.png'),(3,'',2,'UI/Alias.png')]
DAY_ROWS=[(0,'d',0,'Day/same.png'),(0,'n',1,'Night/same.png'),(1,'d',2,'UI/Color.png'),
          (1,'n',-1,'UI/Missing.png'),(2,'d',0,'Alias/one.png'),(2,'n',0,'Alias/two.png')]


def fixture():
    images=[(2,2,1,bytes([0,40,120,255])),(2,2,2,bytes([0,0,40,128,120,200,255,255])),
            (2,2,4,bytes([255,0,0,255,0,255,0,128,0,0,255,0,255,255,255,255]))]
    blocks=[struct.pack('<4I',w,h,bpp,len(packed))+packed for w,h,bpp,raw in images for packed in [zlib.compress(raw,0)]]
    offsets=[];pos=10
    for b in blocks:offsets.append(pos);pos+=len(b)
    name=b'Skin: Test';author=b'synthetic fixture'
    footer=struct.pack('<I',len(blocks))+b''.join(struct.pack('<2I',i,o) for i,o in enumerate(offsets))
    footer+=struct.pack('<II',UID,len(name))+name+struct.pack('<I',len(author))+author
    return b'ESOMIF'+struct.pack('<I',pos)+b''.join(blocks)+footer


def vector(values):return struct.pack('<2I',5,len(values))+struct.pack('<'+str(len(values))+'i',*values)


def res_fixture(day=False):
    if day:
        refs=[v for _,_,uid,_ in DAY_ROWS for v in (uid,0,2)]
        return struct.pack('<3I4sI',5,5,2,b'SkrX',UID)+vector([0,0,0,0])+vector(refs)+vector([0,3])+vector([0,1,2])
    names=[name for _,_,_,name in ROWS]
    strings=struct.pack('<2I',1,len(names))+b''.join(struct.pack('<2I',0,len(name.encode('utf-16le'))//2)+name.encode('utf-16le') for name in names)
    return struct.pack('<3I4sI',3,5,2,b'Skr0',UID)+strings+vector([uid for _,_,uid,_ in ROWS])


def mapping(rows=ROWS):
    head='Mapping table:\n-----\nUID=-123\nSkinName=Test\n-----\nUsage example:\n12d = 1345 = folder/file.png\n-----\n'
    return (head+'\n'.join(f'{code}{variant} = {uid} = {name}' for code,variant,uid,name in rows)+'\n').encode()


def write_fixture(root,day=False):
    root.mkdir(parents=True,exist_ok=True);p=root/'images.mif';p.write_bytes(fixture())
    (root/('images.res' if day else 'imageidmap.res')).write_bytes(res_fixture(day))
    (root/'mapping.txt').write_bytes(mapping(DAY_ROWS if day else ROWS))
    return p


class MifCodecTests(unittest.TestCase):
    def test_parse_all_native_modes_and_exact_noop(self):
        data=fixture();info=mif.parse(data)
        self.assertEqual(info['uid'],UID);self.assertEqual([r['bpp'] for r in info['images']],[1,2,4])
        self.assertEqual(mif.assemble(data,info)[0],data)
        self.assertEqual(info['skin_name'],'Skin: Test')

    def test_companions_names_shared_aliases_and_missing_variant(self):
        with tempfile.TemporaryDirectory() as temp:
            for day in (False,True):
                path=write_fixture(Path(temp)/str(day),day)
                data,info,companions=mif.load(path)
                self.assertEqual(info['image_count'],3)
                if day:
                    self.assertEqual(len(info['mapping']),6)
                    self.assertEqual(info['mapping'][3]['id'],-1)
                    self.assertEqual(info['images'][0]['extracted_path'],'images/Day/same.png')
                else:
                    self.assertEqual(len(info['mapping']),4) # sample Usage line is not a real mapping
                    self.assertEqual(info['images'][2]['extracted_path'],'images/UI/Color.png')
                self.assertEqual(mif.assemble(data,info)[0],data)

    def test_export_and_full_partition_reconstruct_original_and_rebuild_noop(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);source=write_fixture(root/'input')
            full=root/'full';info=mif.extract(source,full)
            pieces=(full/'header.bin').read_bytes()+b''.join(p.read_bytes() for p in sorted((full/'records').glob('*.bin')))+(full/'footer.bin').read_bytes()
            self.assertEqual(pieces,source.read_bytes())
            for r in info['images']:
                self.assertEqual(mif.native_png((full/r['extracted_path']).read_bytes(),r),r['pixels'])
            mods={p.relative_to(full).as_posix():p.read_bytes() for p in full.rglob('*') if p.is_file()}
            result,changed,companions=mif.rebuild(source,mods)
            self.assertFalse(changed);self.assertEqual(result,source.read_bytes())
            resources=root/'resources';mif.extract(source,resources,True)
            self.assertFalse((resources/'records').exists());self.assertEqual(len(list((resources/'images').rglob('*.png'))),3)

    def test_mapping_paths_are_direct_and_collisions_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            source=write_fixture(Path(temp))
            target=Path(temp)/'export'
            mif.extract(source,target,True)
            self.assertTrue((target/'images/UI/Color.png').is_file())
            self.assertFalse((target/'images/00002').exists())
            (source.parent/'imageidmap.res').unlink()
            rows=[(0,'',0,'UI/Same.png'),(1,'',1,'ui/same.png')]
            (source.parent/'mapping.txt').write_bytes(mapping(rows))
            with self.assertRaisesRegex(ValueError,'Conflicting MIF mapped output path'):
                mif.load(source)

    def test_custom_change_updates_offsets_preserves_footer_and_all_shared_references(self):
        with tempfile.TemporaryDirectory() as temp:
            source=write_fixture(Path(temp),True);original,info,companions=mif.load(source)
            record=info['images'][2];image=png_bytes(2,2,4,b'\0\xff\0\x80'*4)
            result,changed,new_companions=mif.rebuild(source,{record['extracted_path']:image})
            after=mif.parse(result);self.assertEqual(changed,[2]);self.assertEqual(new_companions,companions)
            self.assertEqual(after['images'][2]['pixels'],b'\0\xff\0\x80'*4)
            for i in (0,1):self.assertEqual(after['images'][i]['pixels'],info['images'][i]['pixels'])
            self.assertEqual(result[after['footer_offset']+4+24:],original[info['footer_offset']+4+24:])
            self.assertEqual(source.read_bytes(),original)

    def test_dimensions_channels_unknown_paths_and_metadata_edits_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            source=write_fixture(Path(temp));_,info,companions=mif.load(source)
            gray=info['images'][0]
            for mods in ({gray['extracted_path']:png_bytes(1,1,1,b'\0')},
                         {gray['extracted_path']:png_bytes(2,2,3,b'\xff\0\0'*4)},
                         {'unknown.png':b'bad'},{'mapping.txt':b'edited'},
                         {'records/img_00000.bin':b'changed'},{'header.bin':b'edited'}):
                with self.subTest(paths=list(mods)),self.assertRaises(ValueError):mif.rebuild(source,mods)

    def test_invalid_mif_lengths_offsets_checksums_and_channels(self):
        data=fixture();info=mif.parse(data)
        for offset,value in ((6,0),(info['footer_offset'],50000),(info['footer_offset']+8,11),(18,3),(22,999999)):
            broken=bytearray(data);struct.pack_into('<I',broken,offset,value)
            with self.subTest(offset=offset),self.assertRaises(ValueError):mif.parse(bytes(broken))
        broken=bytearray(data);r=info['images'][0];broken[r['offset']+16+r['compressed_bytes']-1]^=1
        with self.assertRaises(ValueError):mif.parse(bytes(broken))
        broken=bytearray(data);struct.pack_into('<2I',broken,10,20000,20000)
        with self.assertRaisesRegex(ValueError,'budget'):mif.parse(bytes(broken))

    def test_uid_reference_and_path_corruption_in_companions(self):
        with tempfile.TemporaryDirectory() as temp:
            source=write_fixture(Path(temp));r=source.parent/'imageidmap.res';good=r.read_bytes()
            broken=bytearray(good);struct.pack_into('<I',broken,16,1);r.write_bytes(broken)
            with self.assertRaisesRegex(ValueError,'UID'):mif.load(source)
            r.write_bytes(good);txt=source.parent/'mapping.txt';raw=txt.read_bytes()
            for value in (raw.replace(b'UID=-123',b'UID=1'),raw.replace(b'0 = 2',b'0 = 1'),raw.replace(b'UI/Color.png',b'../escape.png')):
                txt.write_bytes(value)
                with self.assertRaises(ValueError):mif.load(source)
            txt.write_bytes(raw);r.write_bytes(good[:-1])
            with self.assertRaises(ValueError):mif.load(source)

    def test_missing_companion_fallback_and_ambiguous_folder(self):
        with tempfile.TemporaryDirectory() as temp:
            source=write_fixture(Path(temp));(source.parent/'mapping.txt').unlink()
            _,info,_=mif.load(source);self.assertTrue(info['warnings']);self.assertIn('Color.png',info['images'][2]['extracted_path'])
            (source.parent/'imageidmap.res').unlink();_,info,_=mif.load(source)
            self.assertEqual(info['images'][0]['extracted_path'],'images/img_00000.png')
            (source.parent/'mapping.txt').write_bytes(mapping());(source.parent/'second.mif').write_bytes(fixture())
            with self.assertRaisesRegex(ValueError,'ambiguous'):mif.load(source)

    def test_optimisation_is_lossless_and_never_larger(self):
        with tempfile.TemporaryDirectory() as temp:
            source=write_fixture(Path(temp));data,info,_=mif.load(source)
            result,changed=mif.assemble(data,info,optimise=True)
            self.assertLess(len(result),len(data));self.assertTrue(changed)
            self.assertEqual([r['pixels'] for r in mif.parse(result)['images']],[r['pixels'] for r in info['images']])


class MifWorkflowTests(unittest.TestCase):
    def test_unified_actions_counters_companions_and_archive(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);shutil.copytree(ROOT/'config',root/'config');ws=Workspace(root)
            source=write_fixture(ws.input/'mif/MHIG/skin1',True);original=source.read_bytes()
            self.assertEqual(ws.scan(),[source]);self.assertEqual(ws.input_file_count(),1)
            self.assertEqual(ws.counts()['mif'],1);self.assertEqual(ws.counts()['other'],0)
            lines=[];app=App(root,tell=lines.append,auto_tools=False);app.show()
            self.assertTrue(any('MIF: 1' in line for line in lines));self.assertTrue(app.batch('1'))
            self.assertFalse(ws.output.exists())
            full,_=extract_file(ws,source,False);shutil.copytree(full,ws.custom/ws.asset_key(source))
            built,count=build_custom(ws,source);self.assertEqual(count,0);self.assertEqual(built.read_bytes(),original)
            with patch('dorothy_lib.workflows.optimizer_tools',side_effect=AssertionError('MIF has native zlib streams')):
                optimized,count,saved=optimise_file(ws,source)
            self.assertGreater(saved,0);self.assertTrue((optimized.parent/'images.res').is_file())
            self.assertEqual((built.parent/'mapping.txt').read_bytes(),(source.parent/'mapping.txt').read_bytes())
            self.assertEqual(source.read_bytes(),original)
            result=archive_session(ws)
            import zipfile
            with zipfile.ZipFile(result['path']) as z:
                self.assertEqual(z.read('input/mif/MHIG/skin1/images.mif'),original)
                self.assertIn('input/mif/MHIG/skin1/images.res',z.namelist())
            self.assertTrue((ws.input/'mif').is_dir());self.assertEqual(ws.scan(),[])

    def test_orphan_companions_and_other_skin_files_are_not_silently_ignored(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);shutil.copytree(ROOT/'config',root/'config');ws=Workspace(root);ws.input.mkdir()
            (ws.input/'mapping.txt').write_bytes(mapping());(ws.input/'unknown.res').write_bytes(b'unrelated')
            self.assertEqual(len(ws.scan()),2)
            with self.assertRaisesRegex(ValueError,'mif_orphan_companion'):integrity(ws.input/'mapping.txt')
            self.assertFalse(App(root,tell=lambda _:None,auto_tools=False).batch('1'))


if __name__=='__main__':unittest.main()
