"""Readable BOOT listings preserve source order and expose uncertain data."""
import csv
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_dorothy import ROOT
from dorothy_lib.boot_script import pseudocode,read_csv,SENTINEL
from dorothy_lib.boot import extract,parse,rebuild_assets
from test_boot_codec import fixture


def command(op,*args,label=100):
    return dict(label=label,opcode=op,args=list(args)+[SENTINEL]*(6-len(args)))


class BootScriptTests(unittest.TestCase):
    def test_draw_wait_resolution_unknown_and_uninterpreted_arguments(self):
        commands=[command(3,SENTINEL,SENTINEL,800,480),
                  command(4,7,23,0xfffffff6,15,SENTINEL,42),
                  command(6,125),command(7),command(99,1),command(1)]
        text=pseudocode(commands)
        self.assertIn('SET_RESOLUTION(width=800, height=480)',text)
        self.assertIn('DRAW("images/img_07.png", x=-10, y=15)',text)
        self.assertIn('uninterpreted: arg2=23, arg6=42',text)
        self.assertIn('WAIT(seconds=1.25)',text)
        self.assertIn('ANIMATION_BOUNDARY()',text)
        self.assertIn('UNKNOWN_OPCODE(99, arg1=1, arg2=0xFFFFFFFF',text)
        self.assertEqual(len([s for s in text.splitlines() if s.startswith('[')]),len(commands))

    def test_nested_blocks_keep_labels_and_command_order(self):
        cmds=[command(10,19,0,label=2),command(10,19,1,label=2),
              command(5,0,SENTINEL,0,0,label=8),command(11),command(6,1),
              command(12),command(11),command(6,2),command(12),command(1)]
        lines=[s for s in pseudocode(cmds).splitlines() if s.startswith('[')]
        self.assertIn('[0000 label=2] IF ',lines[0])
        self.assertIn('[0001 label=2]     IF ',lines[1])
        self.assertIn(']         DRAW_STICKER(',lines[2])
        self.assertIn(']     ELSE:',lines[3])
        self.assertIn(']     END_IF',lines[5])
        self.assertIn('] ELSE:',lines[6])
        self.assertIn('] END_IF',lines[8])
        self.assertNotIn('WARNING',pseudocode(cmds))

    def test_unbalanced_and_missing_end_are_annotated_not_repaired(self):
        cmds=[command(11),command(12),command(10,19,0),command(11),command(11),command(6,SENTINEL)]
        text=pseudocode(cmds)
        self.assertIn('ELSE without IF',text);self.assertIn('END_IF without IF',text)
        self.assertIn('duplicate ELSE',text);self.assertIn('unclosed IF',text)
        self.assertIn('no END opcode in source',text)
        self.assertIn('WAIT(raw_ticks=0xFFFFFFFF)',text)
        self.assertEqual(len([s for s in text.splitlines() if s.startswith('[')]),len(cmds))

    def test_csv_accepts_new_and_legacy_sentinels_and_ignores_comment_text(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'animation_script.csv'
            path.write_text('label;opcode;arg1;arg2;arg3;arg4;arg5;arg6;comment\n'
                            '001;6;100;0xFFFFFFFF;4294967295;-1;;;untrusted text\n')
            commands=read_csv(path)
            self.assertEqual(commands,[command(6,100,label=1)])
            self.assertIn('WAIT(seconds=1.00)',pseudocode(commands))
            path.write_text('1;6;100;;;;;;legacy comment\n')
            self.assertEqual(read_csv(path),commands)
            for invalid in ('1;6;0;0', '1;6;bad;;;;;', '1;6;4294967296;;;;;', '1;6;-2;;;;;'):
                path.write_text(invalid)
                with self.subTest(invalid=invalid),self.assertRaises(ValueError):read_csv(path)

    def test_full_export_adds_listing_resources_do_not_and_custom_ignores_it(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);source=root/'test.boot';data=fixture();source.write_bytes(data)
            extract(source,root/'full');extract(source,root/'resources',True)
            listing=root/'full/animation_script.pseudo.txt'
            self.assertTrue(listing.is_file())
            self.assertFalse((root/'resources/animation_script.pseudo.txt').exists())
            self.assertEqual(read_csv(root/'full/animation_script.csv'),
                             [{k:c[k] for k in ('label','opcode','args')} for c in parse(data)['commands']])
            mods={p.relative_to(root/'full').as_posix():p.read_bytes() for p in (root/'full').rglob('*') if p.is_file()}
            mods['animation_script.pseudo.txt']=b'edited inspection note'
            rebuilt,changed=rebuild_assets(data,mods)
            self.assertEqual(rebuilt,data);self.assertFalse(changed);self.assertEqual(source.read_bytes(),data)

    def test_standalone_converter_creates_adjacent_file_and_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as temp:
            source=Path(temp)/'animation_script.csv';source.write_text('1;6;25;;;;;;\n')
            original=source.read_bytes()
            cmd=[sys.executable,'-m','dorothy_lib.boot_script',str(source)]
            env=dict(os.environ,PYTHONDONTWRITEBYTECODE='1')
            result=subprocess.run(cmd,cwd=ROOT,env=env,capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            output=source.with_suffix('.pseudo.txt');text=output.read_text()
            self.assertIn('WAIT(seconds=0.25)',text)
            self.assertNotEqual(subprocess.run(cmd,cwd=ROOT,env=env,capture_output=True).returncode,0)
            self.assertEqual(source.read_bytes(),original);self.assertEqual(output.read_text(),text)


if __name__=='__main__':unittest.main()
