"""Synthetic language ZIP fixtures: Unicode edits, offsets, CRC and workspace use."""
import csv
import io
import json
from pathlib import Path
import shutil
import struct
import tempfile
import unittest
from unittest.mock import patch
import warnings
import zipfile

from test_dorothy import ROOT
from dorothy_lib import lang_data
from dorothy_lib.workflows import Workspace,integrity,extract_file,build_custom,optimise_file
from dorothy_lib.ui import App
from dorothy_lib.session_archive import archive_session

MEMBER='resources/HMIExample/strings_pl_PL.data'
SPEECH='resources/HMISpeechExample/strings_en_GB.data'
MARKER=b'0123456789abcdef0123456789abcdef'


def table(labels,flags=None):
    parts=[s.encode('utf-8') for s in labels];offsets=[0]
    for p in parts:offsets.append(offsets[-1]+len(p))
    return struct.pack('>I',len(parts))+struct.pack('>'+str(len(offsets))+'I',*offsets)+b''.join(parts)+(flags if flags is not None else b'')


def fixture(extra=None):
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,'w',compression=zipfile.ZIP_DEFLATED) as z:
        z.comment=b'keep zip comment';z.writestr('resources/','');z.writestr('resources/HMIExample/','')
        z.writestr(lang_data.CHECKSUM,MARKER)
        z.writestr(MEMBER,table(['','Cześć %1','Wiersz 1\nWiersz 2; "cytat"',''],bytes([0,8,4,1])))
        z.writestr(SPEECH,table(['','<say-as>%1</say-as>']))
        z.writestr('metadata.txt',b'untouched')
        if extra:
            with warnings.catch_warnings():
                warnings.simplefilter('ignore',UserWarning);z.writestr(*extra)
    return stream.getvalue()


def csv_data(original,edits=None):
    info=lang_data.parse_data(original);stream=io.StringIO(newline='')
    writer=csv.writer(stream,delimiter=';',lineterminator='\n');writer.writerow(lang_data.FIELDS)
    for i,text in enumerate(info['labels']):writer.writerow([i,info['flags'][i] if info['flags'] else '',(edits or {}).get(i,text)])
    return stream.getvalue().encode('utf-8-sig')


class LanguageTableTests(unittest.TestCase):
    def test_tables_with_and_without_flags_roundtrip_utf8_exactly(self):
        for flags in (None,bytes([0,8,4,1])):
            data=table(['','Zażółć 😀','مرحبا',''],flags)
            info=lang_data.parse_data(data)
            self.assertEqual(lang_data.pack_data(data,info['labels']),data)
            self.assertEqual(lang_data.apply_csv(data,csv_data(data)),(data,[]))
            labels=['','Nowa dłuższa etykieta 😀','変更','']
            result=lang_data.pack_data(data,labels)
            parsed=lang_data.parse_data(result)
            self.assertEqual(parsed['labels'],labels)
            self.assertEqual(parsed['flags'],flags or b'')
            self.assertEqual(parsed['offsets'][-1],len(''.join(labels).encode()))

    def test_malformed_binary_tables_are_rejected(self):
        original=table(['','A','B'],bytes([0,8,4]))
        cases=[b'bad',original[:-1],original+b'bad']
        for offset,value in [(0,10000000),(4,1),(8,9999),(12,3)]:
            data=bytearray(original);struct.pack_into('>I',data,offset,value);cases.append(bytes(data))
        cases.append(table(['A'])[:-1]+b'\xff')
        for data in cases:
            with self.subTest(data=data),self.assertRaises(ValueError):lang_data.parse_data(data)

    def test_csv_validates_ids_flags_placeholders_and_empty_slots(self):
        data=table(['','Hello %1','Quoted; "text"\nsecond'],bytes([0,8,4]))
        result,changed=lang_data.apply_csv(data,csv_data(data,{1:'Witaj %1 😀',2:'Inny\r\nwiersz; "tekst"'}))
        self.assertEqual(changed,[1,2]);self.assertEqual(lang_data.parse_data(result)['labels'][2],'Inny\r\nwiersz; "tekst"')
        bad=[csv_data(data,{1:'missing placeholder'}),csv_data(data,{0:'new unused label'}),
             csv_data(data).replace(b'1;8;',b'1;4;'),csv_data(data).replace(b'2;4;',b'1;4;'),
             b'id;flags;text\n1;8;Hello %1\n',b'id;text\n0;hello\n']
        for value in bad:
            with self.subTest(value=value),self.assertRaises(ValueError):lang_data.apply_csv(data,value)


class LanguageArchiveTests(unittest.TestCase):
    def test_full_export_noop_and_edited_crc_preserve_firmware_marker_and_other_members(self):
        original=fixture();info=lang_data.inspect(original)
        self.assertEqual(info['table_count'],2);self.assertEqual(info['label_count'],6)
        self.assertEqual(info['nonempty_labels'],3)
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);source=root/'lang_data.zip';source.write_bytes(original)
            full=root/'full';lang_data.extract(source,full)
            mods={p.relative_to(full).as_posix():p.read_bytes() for p in full.rglob('*') if p.is_file()}
            self.assertEqual(lang_data.rebuild(original,mods),(original,[]))
            member=lang_data.load_archive(original)[1][MEMBER]
            key='labels/'+str(Path(MEMBER).with_suffix('.csv'))
            mods[key]=csv_data(member,{1:'Nowy dłuższy tekst %1 😀'})
            result,changed=lang_data.rebuild(original,mods)
            self.assertEqual(changed,[(MEMBER,1)])
            old_entries,old,_,_=lang_data.load_archive(original)
            entries,updated,_,comment=lang_data.load_archive(result)
            self.assertEqual(comment,b'keep zip comment');self.assertEqual(updated[lang_data.CHECKSUM],MARKER)
            self.assertEqual([i.filename for i in entries],[i.filename for i in old_entries])
            self.assertEqual(lang_data.parse_data(updated[MEMBER])['labels'][1],'Nowy dłuższy tekst %1 😀')
            for name in old:
                if name!=MEMBER:self.assertEqual(updated[name],old[name])
            with zipfile.ZipFile(io.BytesIO(result)) as z:
                self.assertIsNone(z.testzip())
                self.assertNotEqual(z.getinfo(MEMBER).CRC,next(i.CRC for i in old_entries if i.filename==MEMBER))

    def test_resources_export_is_only_csv_and_manifest_and_original_binary_is_readonly(self):
        original=fixture()
        with tempfile.TemporaryDirectory() as temp:
            source=Path(temp)/'lang_data.zip';source.write_bytes(original)
            target=Path(temp)/'resources';lang_data.extract(source,target,True)
            self.assertTrue(list(target.rglob('*.csv')));self.assertFalse((target/'original').exists())
        with self.assertRaisesRegex(ValueError,'read-only'):
            lang_data.rebuild(original,{'original/'+lang_data.CHECKSUM:b'edited'})
        with self.assertRaisesRegex(ValueError,'Unknown'):
            lang_data.rebuild(original,{'labels/unknown.csv':b'bad'})

    def test_zip_crc_marker_path_and_duplicate_failures(self):
        bad=bytearray(fixture());bad[0:4]=b'bad!'
        # Corrupt central CRC of a stored member so zipfile must reject it.
        stream=io.BytesIO()
        with zipfile.ZipFile(stream,'w',compression=zipfile.ZIP_STORED) as z:
            z.writestr(lang_data.CHECKSUM,MARKER);z.writestr(MEMBER,table(['A']))
        data=bytearray(stream.getvalue());pos=data.find(b'PK\x01\x02');data[pos+16]^=1
        for value in (bytes(data),b'notzip',fixture(('../escape',b'x')),fixture((lang_data.CHECKSUM,b'bad'))):
            with self.subTest(value=value[:20]),self.assertRaises(ValueError):lang_data.inspect(value)
        invalid=io.BytesIO()
        with zipfile.ZipFile(invalid,'w') as z:z.writestr(MEMBER,table(['A']))
        with self.assertRaisesRegex(ValueError,'marker'):lang_data.inspect(invalid.getvalue())


class LanguageWorkflowTests(unittest.TestCase):
    def test_unified_actions_counts_readonly_inputs_and_archive_cleanup(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);shutil.copytree(ROOT/'config',root/'config');ws=Workspace(root)
            source=ws.input/'lang_data/lang_data.zip';source.parent.mkdir(parents=True);original=fixture();source.write_bytes(original)
            self.assertEqual(ws.counts()['lang_data'],1);self.assertEqual(ws.asset_key(source),Path('lang_data/lang_data'))
            self.assertEqual(integrity(source)['objects'],6)
            lines=[];app=App(root,tell=lines.append,auto_tools=False);app.show()
            self.assertTrue(any('LANG ZIP: 1' in line for line in lines))
            self.assertTrue(app.batch('1'));self.assertFalse(ws.output.exists())
            resources,n=extract_file(ws,source,True);self.assertEqual(n,6)
            shutil.copytree(resources,ws.custom/ws.asset_key(source))
            output,count=build_custom(ws,source);self.assertEqual(output.read_bytes(),original);self.assertEqual(count,0)
            optimised,count,saved=optimise_file(ws,source);self.assertEqual(optimised.read_bytes(),original);self.assertEqual(saved,0)
            self.assertEqual(source.read_bytes(),original)
            archive=archive_session(ws)
            with zipfile.ZipFile(archive['path']) as z:self.assertEqual(z.read('input/lang_data/lang_data.zip'),original)
            self.assertTrue((ws.input/'lang_data').is_dir());self.assertEqual(ws.files(),[])

    def test_invalid_language_zip_is_reported_per_job(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);shutil.copytree(ROOT/'config',root/'config');ws=Workspace(root)
            ws.input.mkdir();(ws.input/'good.zip').write_bytes(fixture());(ws.input/'bad.zip').write_bytes(b'bad')
            lines=[];self.assertFalse(App(root,tell=lines.append,auto_tools=False).batch('1'))
            self.assertTrue(any('OK: good.zip' in l for l in lines));self.assertTrue(any('FAILED: bad.zip' in l for l in lines))


if __name__=='__main__':unittest.main()
