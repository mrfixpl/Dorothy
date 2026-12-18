"""Synthetic RSDB fixtures: read-only validation and verified SQLite/logo rebuilds."""
import hashlib
from contextlib import closing
from pathlib import Path
import shutil
import sqlite3
import struct
import tempfile
import unittest
from unittest.mock import patch
import zlib

from test_dorothy import ROOT
from dorothy_lib import rsdb
from dorothy_lib.images import PNG,png_signature,compact_png
from dorothy_lib.workflows import Workspace,integrity,optimise_file,extract_file,build_custom
from dorothy_lib.ui import App
from dorothy_lib.session_archive import archive_session

TOOLS=dict.fromkeys(('oxipng','optipng','pngcrush','jpegtran','jpegoptim'))


def logo(depth=8):
    def chunk(kind,data):return struct.pack('>I',len(data))+kind+data+struct.pack('>I',zlib.crc32(kind+data))
    w,h=64,32
    pixel=b'\x11\x22\x33\xff' if depth==8 else b'\x11\x11\x22\x22\x33\x33\xff\xff'
    rows=(b'\0'+pixel*w)*h
    return PNG+chunk(b'IHDR',struct.pack('>IIBBBBB',w,h,depth,6,0,0,0))+chunk(b'tEXt',b'note\0retain')+chunk(b'IDAT',zlib.compress(rows,0))+chunk(b'IEND',b'')


def fixture(path,gaps=False):
    path.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(path)) as db,db:
        db.executescript('''
            CREATE TABLE StationLogos(logoId INTEGER PRIMARY KEY NOT NULL,country INTEGER,isOnPreset INTEGER,fileName TEXT,stationLogo BLOB);
            CREATE TABLE Stations(stationId INTEGER PRIMARY KEY,logoId INTEGER REFERENCES StationLogos(logoId),name TEXT);
            CREATE TABLE DatabaseVersion(version TEXT,payload BLOB);
            CREATE INDEX station_lookup ON Stations(name);
            PRAGMA user_version=17;
            PRAGMA application_id=1234;
        ''')
        db.executemany('INSERT INTO StationLogos VALUES(?,?,?,?,?)',[
            (1,12,1,'one.png',logo()),(2,34,0,'same.png',logo()),(3,56,1,'16bit.png',logo(16)),
            (4,12,0,'none',None),(5,12,0,'empty',b'')])
        db.execute('INSERT INTO Stations VALUES(1,1,?)',('Radio Żółć',))
        db.execute('INSERT INTO DatabaseVersion(rowid,version,payload) VALUES(?,?,?)',(20 if gaps else 1,'1.2.3',b'opaque metadata'))
    return path


class RsdbTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.path=fixture(self.root/'input/stl.1vw')
        self.original=self.path.read_bytes()

    def test_integrity_validates_images_and_database_without_sidecars_or_source_changes(self):
        before=set(self.path.parent.iterdir());self.path.chmod(0o444)
        info=rsdb.inspect(self.path)
        self.assertEqual(info,dict(logos=5,empty=2,png=3,jpeg=0))
        result=integrity(self.path);self.assertEqual(result['objects'],5);self.assertTrue(result['warnings'])
        self.assertEqual(set(self.path.parent.iterdir()),before);self.assertEqual(self.path.read_bytes(),self.original)

    def test_optimisation_preserves_schema_metadata_alpha_16bit_ids_and_source(self):
        out=self.root/'output/result.1vw';progress=[]
        result,changed,saved=rsdb.optimise_database(self.path,out,TOOLS,lambda *v:progress.append(v))
        self.assertEqual(result,out);self.assertEqual(changed,3);self.assertGreater(saved,0);self.assertEqual(len(progress),5)
        with rsdb.reader(self.path) as source,rsdb.reader(out) as target:
            self.assertEqual(target.execute('PRAGMA integrity_check').fetchall(),[('ok',)])
            self.assertEqual(target.execute('PRAGMA foreign_key_check').fetchall(),[])
            self.assertEqual(source.execute("SELECT type,name,sql FROM sqlite_master ORDER BY name").fetchall(),target.execute("SELECT type,name,sql FROM sqlite_master ORDER BY name").fetchall())
            for table in ('Stations','DatabaseVersion'):
                self.assertEqual(source.execute('SELECT rowid,* FROM '+table).fetchall(),target.execute('SELECT rowid,* FROM '+table).fetchall())
            for key in ('user_version','application_id','page_size'):
                self.assertEqual(source.execute('PRAGMA '+key).fetchall(),target.execute('PRAGMA '+key).fetchall())
            rows=source.execute('SELECT * FROM StationLogos ORDER BY logoId').fetchall()
            new=target.execute('SELECT * FROM StationLogos ORDER BY logoId').fetchall()
            for a,b in zip(rows,new):
                self.assertEqual(a[:-1],b[:-1])
                if a[-1]:self.assertEqual(png_signature(a[-1],metadata=False),png_signature(b[-1],metadata=False));self.assertLess(len(b[-1]),len(a[-1]))
                else:self.assertEqual(a[-1],b[-1])
        self.assertEqual(self.path.read_bytes(),self.original)
        self.assertEqual(sorted(p.name for p in out.parent.iterdir()),['result.1vw'])

    def test_vacuum_fallback_preserves_gapped_implicit_rowids(self):
        source=fixture(self.root/'gaps.sqlite',True);out=self.root/'gaps_optimised.sqlite';notices=[]
        rsdb.optimise_database(source,out,TOOLS,notice=lambda key:notices.append(key))
        self.assertIn('rsdb_rowids_preserved',notices)
        with rsdb.reader(out) as db:self.assertEqual(db.execute('SELECT rowid FROM DatabaseVersion').fetchall(),[(20,)])

    def test_bad_logo_type_crc_and_foreign_key_are_reported(self):
        for blob in ('not a blob',b'bad',logo()[:-5]+b'bad!!'):
            source=fixture(self.root/'bad.sqlite') if not (self.root/'bad.sqlite').exists() else self.root/'bad.sqlite'
            with closing(sqlite3.connect(source)) as db,db:db.execute('UPDATE StationLogos SET stationLogo=? WHERE logoId=1',(blob,))
            with self.subTest(blob=type(blob).__name__),self.assertRaisesRegex(ValueError,'logoId=1'):rsdb.inspect(source)
        with closing(sqlite3.connect(self.path)) as db,db:db.execute('UPDATE Stations SET logoId=999')
        with self.assertRaisesRegex(ValueError,'foreign-key'):rsdb.inspect(self.path)

    def test_encrypted_wrong_schema_sidecars_and_triggers_fail_without_publishing(self):
        encrypted=self.root/'RSDB_LGe.sqlite';encrypted.write_bytes(b'\x91\x82\x73\x64'*100)
        with self.assertRaisesRegex(ValueError,'possibly encrypted'):rsdb.inspect(encrypted)
        with self.assertRaisesRegex(ValueError,'possibly encrypted'):rsdb.optimise_database(encrypted,self.root/'encrypted_result.sqlite',TOOLS)
        self.assertFalse((self.root/'encrypted_result.sqlite').exists())
        sidecar=Path(str(self.path)+'-wal');sidecar.write_bytes(b'do not ignore')
        with self.assertRaisesRegex(ValueError,'sidecar'):rsdb.inspect(self.path)
        self.assertEqual(sidecar.read_bytes(),b'do not ignore');sidecar.unlink()
        wrong=self.root/'wrong.db'
        with closing(sqlite3.connect(wrong)) as db,db:db.execute('CREATE TABLE Other(value)')
        with self.assertRaisesRegex(ValueError,'StationLogos'):rsdb.inspect(wrong)
        with closing(sqlite3.connect(self.path)) as db,db:db.execute('CREATE TRIGGER side_effect AFTER UPDATE ON StationLogos BEGIN UPDATE DatabaseVersion SET version="bad"; END')
        with self.assertRaisesRegex(ValueError,'triggers'):rsdb.optimise_database(self.path,self.root/'trigger.sqlite',TOOLS)
        self.assertFalse((self.root/'trigger.sqlite').exists())

    def test_source_change_and_competing_output_do_not_publish_or_delete_existing_files(self):
        import os
        state=self.path.stat();out=self.root/'changed.sqlite'
        def change(*_):os.utime(self.path,ns=(state.st_atime_ns,state.st_mtime_ns+1000000000))
        with self.assertRaisesRegex(ValueError,'source changed'):rsdb.optimise_database(self.path,out,TOOLS,change)
        self.assertFalse(out.exists())
        race=self.root/'race.sqlite'
        def compete(*_):race.write_bytes(b'competing output')
        with self.assertRaises(FileExistsError):rsdb.optimise_database(self.path,race,TOOLS,compete)
        self.assertEqual(race.read_bytes(),b'competing output')
        self.assertEqual(self.path.read_bytes(),self.original)

    def test_sidecar_appearing_during_processing_aborts_publication(self):
        sidecar=Path(str(self.path)+'-wal');out=self.root/'with_wal.sqlite'
        def change(*_):sidecar.write_bytes(b'concurrent writer')
        with self.assertRaisesRegex(ValueError,'sidecar appeared'):
            rsdb.optimise_database(self.path,out,TOOLS,change)
        self.assertFalse(out.exists());self.assertEqual(sidecar.read_bytes(),b'concurrent writer')

    def test_fast_png_integrity_and_recompression_keep_scanlines_and_strip_metadata(self):
        for depth in (8,16):
            data=logo(depth);candidate=compact_png(data)
            self.assertLess(len(candidate),len(data))
            self.assertEqual(png_signature(candidate,unfilter=False,metadata=False),png_signature(data,unfilter=False,metadata=False))
            self.assertEqual(png_signature(candidate,metadata=False),png_signature(data,metadata=False))

    def test_fast_png_rejects_bad_filters_and_animated_logos(self):
        def chunk(kind,data):return struct.pack('>I',len(data))+kind+data+struct.pack('>I',zlib.crc32(kind+data))
        original=logo()
        rows=(b'\6'+b'\0'*256)+(b'\0'+b'\0'*256)*31
        malformed=original[:33]+chunk(b'IDAT',zlib.compress(rows))+chunk(b'IEND',b'')
        with self.assertRaisesRegex(ValueError,'row filter'):rsdb.validate_logo(malformed)
        animated=original[:33]+chunk(b'acTL',struct.pack('>II',1,0))+original[33:]
        with self.assertRaisesRegex(ValueError,'Animated'):rsdb.validate_logo(animated)


class RsdbWorkflowTests(unittest.TestCase):
    def test_scan_menu_actions_and_archive_include_rsdb_family(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);shutil.copytree(ROOT/'config',root/'config');ws=Workspace(root)
            source=fixture(ws.input/'rsdb/model/STL.1VW');original=source.read_bytes()
            self.assertEqual(ws.counts()['rsdb'],1);self.assertEqual(ws.asset_key(source),Path('rsdb/model/STL'))
            lines=[];app=App(root,tell=lines.append,auto_tools=False);app.show()
            self.assertTrue(any('RSDB: 1' in line for line in lines));self.assertTrue(app.batch('1'))
            self.assertFalse(ws.output.exists())
            for resources in (False,True):
                with self.assertRaisesRegex(ValueError,'rsdb_action_unsupported'):extract_file(ws,source,resources)
            with self.assertRaisesRegex(ValueError,'rsdb_action_unsupported'):build_custom(ws,source)
            with patch('dorothy_lib.workflows.optimizer_tools',return_value=TOOLS):self.assertTrue(app.batch('4'))
            self.assertTrue(any('%' in line for line in lines));self.assertEqual(source.read_bytes(),original)
            archive=archive_session(ws)
            import zipfile
            with zipfile.ZipFile(archive['path']) as z:self.assertEqual(z.read('input/rsdb/model/STL.1VW'),original)
            self.assertTrue((ws.input/'rsdb').is_dir());self.assertEqual(ws.files(),[])

    def test_encrypted_only_batch_does_not_download_image_optimisers(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);shutil.copytree(ROOT/'config',root/'config');ws=Workspace(root)
            ws.input.mkdir();(ws.input/'encrypted.sqlite').write_bytes(b'ciphertext')
            with patch.object(App,'prepare_optimizers',side_effect=AssertionError('No tools for encrypted RSDB')),patch.object(App,'prepare_zopfli',side_effect=AssertionError('No Zopfli for encrypted RSDB')):
                self.assertFalse(App(root,tell=lambda _:None).batch('4'))

    def test_encrypted_input_does_not_prevent_other_jobs(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);shutil.copytree(ROOT/'config',root/'config');ws=Workspace(root)
            fixture(ws.input/'rsdb/good.sqlite');(ws.input/'rsdb/encrypted.sqlite').write_bytes(b'not SQLite')
            lines=[];self.assertFalse(App(root,tell=lines.append,auto_tools=False).batch('1'))
            self.assertTrue(any('OK: rsdb/good.sqlite' in l for l in lines))
            self.assertTrue(any('possibly encrypted' in l for l in lines))


if __name__=='__main__':unittest.main()
