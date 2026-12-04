"""Image metadata cleaning preserves pixels, alpha, frame data and input files."""
from contextlib import closing
from pathlib import Path
import shutil
import sqlite3
import struct
import tempfile
import unittest
from unittest.mock import patch
import zlib

from test_dorothy import ROOT,fixture
from dorothy_lib.images import (PNG,png_signature,strip_png_metadata,strip_jpeg_metadata,
    jpeg_signature,jpeg_colour_hint,optimise,prepare_custom_texture)
from dorothy_lib.png_codec import png_bytes
from dorothy_lib.rebuild import rebuild,validate
from dorothy_lib.workflows import Workspace,extract_file,build_custom,optimise_file
from dorothy_lib import boot,canim
from test_boot_codec import fixture as boot_fixture
from test_multiformat import canim_fixture,atlas_fixture
from test_rsdb import fixture as rsdb_fixture

TOOLS=dict.fromkeys(('oxipng','optipng','pngcrush','jpegtran','jpegoptim'))


def chunk(kind,data):return struct.pack('>I',len(data))+kind+data+struct.pack('>I',zlib.crc32(kind+data))


def png_with_metadata(palette=False):
    header=struct.pack('>IIBBBBB',2,1,8,3 if palette else 6,0,0,0)
    essential=chunk(b'PLTE',b'\xff\0\0\0\xff\0')+chunk(b'tRNS',b'\0\x80') if palette else b''
    pixels=b'\0\0\1' if palette else b'\0\xff\0\0\x80\0\xff\0\xff'
    metadata=b''.join(chunk(k,b) for k,b in (
        (b'gAMA',struct.pack('>I',45455)),(b'cHRM',bytes(32)),(b'iCCP',b'ICC\0\0'+zlib.compress(b'profile')),
        (b'sRGB',b'\0'),(b'eXIf',b'Exif payload'),(b'tEXt',b'Author\0Private Name'),
        (b'zTXt',b'Comment\0\0'+zlib.compress(b'Private Comment')),
        (b'iTXt',b'XML\0\0\0\0\0XMP'),(b'pHYs',struct.pack('>IIB',300,300,1)),(b'tIME',bytes(7)),
        (b'bKGD',bytes(1 if palette else 6)),(b'vpAg',b'private chunk')))
    return PNG+chunk(b'IHDR',header)+essential+metadata+chunk(b'IDAT',zlib.compress(pixels,0))+chunk(b'IEND',b'')


def marker(kind,data):return b'\xff'+bytes([kind])+struct.pack('>H',len(data)+2)+data


def jpeg_with_metadata():
    jfif=b'JFIF\0\1\1\1\0\x48\0\x48\1\1'+b'\xff\0\0'
    # Marker framing fixture with two scans and stuffed/restart entropy bytes.
    sof=b'\x08\0\1\0\1\x03'+bytes([1,0x11,0,2,0x11,0,3,0x11,0])
    sos=bytes([3,1,0,2,0,3,0,0,63,0])
    return (b'\xff\xd8'+marker(0xe0,jfif)+marker(0xe1,b'Exif\0\0private')+
            marker(0xe2,b'ICC_PROFILE\0private')+marker(0xed,b'Photoshop private')+marker(0xfe,b'comment')+
            marker(0xc0,sof)+marker(0xda,sos)+b'\x11\xff\0\x22\xff\xd0\x33'+
            marker(0xe1,b'http://ns.adobe.com/xap/1.0/\0xmp')+marker(0xda,sos)+b'\x44\xff\xd9')


class ImageMetadataTests(unittest.TestCase):
    def test_png_strips_profiles_exif_text_density_private_chunks_keeps_palette_alpha(self):
        for palette in (False,True):
            original=png_with_metadata(palette);clean=strip_png_metadata(original)
            self.assertEqual(png_signature(clean,metadata=False),png_signature(original,metadata=False))
            kinds=[k for k,_ in png_signature(clean)[1]]
            self.assertEqual(kinds,[b'IHDR']+([b'PLTE',b'tRNS'] if palette else [])+[b'IEND'])
            self.assertEqual(strip_png_metadata(clean),clean)
            with tempfile.TemporaryDirectory() as temp:
                result=optimise(original,'png',temp,TOOLS)
                self.assertEqual(png_signature(result,metadata=False),png_signature(original,metadata=False))
                self.assertNotIn(b'tEXt',[k for k,_ in png_signature(result)[1]])

    def test_apng_frame_controls_and_payload_are_not_metadata(self):
        original=png_with_metadata()
        original=original[:33]+chunk(b'acTL',struct.pack('>II',1,0))+chunk(b'fcTL',bytes(26))+original[33:-12]+chunk(b'fdAT',b'\0\0\0\1frame bytes')+original[-12:]
        clean=strip_png_metadata(original)
        before=[(k,v) for k,v in png_signature(original)[1] if k in (b'acTL',b'fcTL',b'fdAT')]
        after=[(k,v) for k,v in png_signature(clean)[1] if k in (b'acTL',b'fcTL',b'fdAT')]
        self.assertEqual(before,after)

    def test_jpeg_strips_exif_icc_xmp_iptc_comments_and_thumbnail_between_scans(self):
        original=jpeg_with_metadata();clean=strip_jpeg_metadata(original)
        self.assertEqual(jpeg_signature(original),jpeg_signature(clean))
        self.assertEqual(jpeg_colour_hint(original),jpeg_colour_hint(clean))
        for token in (b'Exif',b'ICC_PROFILE',b'Photoshop',b'comment',b'ns.adobe.com'):self.assertNotIn(token,clean)
        self.assertIn(b'\x11\xff\0\x22\xff\xd0\x33',clean)
        self.assertIn(b'JFIF\0\1\1\0\0\1\0\1\0\0',clean)
        self.assertEqual(strip_jpeg_metadata(clean),clean)
        with tempfile.TemporaryDirectory() as temp:
            self.assertEqual(optimise(original,'jpeg',temp,TOOLS),clean)
            self.assertEqual(prepare_custom_texture(original,'.jpg',temp,TOOLS),clean)

    def test_adobe_colour_transform_is_kept_without_extra_payload(self):
        original=jpeg_with_metadata();adobe=b'Adobe'+struct.pack('>HHHB',100,0,0,0)
        original=original[:2]+marker(0xee,adobe+b'extra metadata')+original[2:]
        clean=strip_jpeg_metadata(original)
        self.assertIn(marker(0xee,adobe),clean);self.assertNotIn(b'extra metadata',clean)
        self.assertEqual(jpeg_colour_hint(clean),'RGB')

    def test_external_png_metadata_is_removed_but_pixel_changes_are_rejected(self):
        original=png_with_metadata();altered=png_bytes(2,1,4,b'\0\0\0\xff'*2)
        with tempfile.TemporaryDirectory() as temp:
            tools=dict(TOOLS,oxipng='fake-oxipng')
            def run(args,**kwargs):
                Path(args[args.index('--out')+1]).write_bytes(altered)
                from subprocess import CompletedProcess
                return CompletedProcess(args,0,b'',b'')
            with patch('dorothy_lib.images.subprocess.run',side_effect=run):result=optimise(original,'png',temp,tools)
            self.assertEqual(png_signature(result,metadata=False),png_signature(original,metadata=False))
            self.assertNotIn(b'tEXt',[k for k,_ in png_signature(result)[1]])

    def test_jpeg_external_tools_receive_metadata_removal_flags(self):
        from subprocess import CompletedProcess
        original=jpeg_with_metadata()
        with tempfile.TemporaryDirectory() as temp:
            for name in ('jpegtran','jpegoptim'):
                calls=[];tools=dict(TOOLS,**{name:'fake-'+name})
                def run(args,**kwargs):
                    calls.append(args)
                    # Even a backend reintroducing metadata is cleaned again.
                    output=Path(args[args.index('-outfile')+1]) if '-outfile' in args else Path(args[-1])
                    output.write_bytes(original)
                    return CompletedProcess(args,0,b'',b'')
                with patch('dorothy_lib.images.subprocess.run',side_effect=run):result=optimise(original,'jpeg',temp,tools)
                self.assertNotIn(b'Exif',result);self.assertNotIn(b'ICC_PROFILE',result)
                if name=='jpegtran':self.assertEqual(calls[0][1:3],['-copy','none'])
                else:self.assertIn('--strip-all',calls[0])


class MetadataWorkflowTests(unittest.TestCase):
    def test_kzb_extract_keeps_metadata_but_optimise_and_custom_remove_it(self):
        with tempfile.TemporaryDirectory() as temp:
            ws=Workspace(temp);source=ws.input/'kzb/test.kzb';source.parent.mkdir(parents=True)
            image=png_with_metadata();original=rebuild(fixture(),{'Resource Files/Images/00000_demo.png':image})[0];source.write_bytes(original)
            for resources in (False,True):
                output,_=extract_file(ws,source,resources)
                self.assertEqual(next(output.rglob('*.png')).read_bytes(),image)
            custom=ws.custom/ws.asset_key(source)/'Resource Files/Images/00000_demo.png';custom.parent.mkdir(parents=True);custom.write_bytes(image)
            with patch('dorothy_lib.workflows.optimizer_tools',return_value=TOOLS):
                built,_=build_custom(ws,source);optimized,_,_=optimise_file(ws,source)
            for output in (built,optimized):
                data=output.read_bytes();r=validate(data)[0][0];png=data[r['offset']+4:r['offset']+4+r['size']]
                self.assertEqual(png_signature(png,metadata=False),png_signature(image,metadata=False))
                self.assertNotIn(b'eXIf',[k for k,_ in png_signature(png)[1]])
            self.assertEqual(custom.read_bytes(),image);self.assertEqual(source.read_bytes(),original)

    def test_canimm_boot_and_atlas_optimisation_preserve_native_pixels_and_commands(self):
        with tempfile.TemporaryDirectory() as temp:
            ws=Workspace(temp)
            for name,data in [('test.canim',canim_fixture()),('test.boot',boot_fixture()),('test.atlas',atlas_fixture())]:
                p=ws.input/name;p.parent.mkdir(exist_ok=True);p.write_bytes(data)
                with patch('dorothy_lib.workflows.optimizer_tools',return_value=TOOLS):out,_,_=optimise_file(ws,p)
                if p.suffix=='.canim':self.assertEqual(canim.inspect(data)[1],canim.inspect(out.read_bytes())[1])
                elif p.suffix=='.boot':
                    self.assertEqual([r['pixels'] for r in boot.parse(data)['images']],[r['pixels'] for r in boot.parse(out.read_bytes())['images']])
                    self.assertEqual(boot.parse(data)['commands'],boot.parse(out.read_bytes())['commands'])
                else:self.assertEqual(out.read_bytes(),data)
                self.assertEqual(p.read_bytes(),data)

    def test_native_custom_builds_ignore_profiles_in_supplied_pngs(self):
        from dorothy_lib import atlas
        pairs=[(canim_fixture(),'img_0.png',png_bytes(3,2,3,b'\xff\0\0'*6),canim.rebuild),
               (boot_fixture(),'images/img_00.png',png_bytes(4,2,3,b'\0\0\xff'*8),boot.rebuild_assets)]
        for original,name,clean,builder in pairs:
            profiled=clean[:33]+chunk(b'iCCP',b'ICC\0\0'+zlib.compress(b'private profile'))+chunk(b'eXIf',b'private EXIF')+clean[33:]
            self.assertEqual(builder(original,{name:clean})[0],builder(original,{name:profiled})[0])
        with tempfile.TemporaryDirectory() as temp:
            source=Path(temp)/'test.atlas';source.write_bytes(atlas_fixture())
            info,_,_=atlas.load(source);name=info['entries'][0]['extracted_path']
            clean=png_bytes(2,1,4,b'\xff\0\0\x80'*2)
            profiled=clean[:33]+chunk(b'tEXt',b'Author\0private')+clean[33:]
            self.assertEqual(atlas.rebuild(source,{name:clean})[0],atlas.rebuild(source,{name:profiled})[0])

    def test_rsdb_keeps_cleaned_images_when_page_allocation_grows_database(self):
        from dorothy_lib import rsdb
        with tempfile.TemporaryDirectory() as temp:
            source=Path(temp)/'source.sqlite';output=Path(temp)/'cleaned.sqlite'
            image=PNG+chunk(b'IHDR',struct.pack('>IIBBBBB',1,188,8,0,0,0,0))+chunk(b'tEXt',b'Author\0private name')+chunk(b'IDAT',zlib.compress(bytes([0,20])*188,0))+chunk(b'IEND',b'')
            with closing(sqlite3.connect(source)) as db,db:
                db.executescript('PRAGMA page_size=512;CREATE TABLE StationLogos(logoId INTEGER PRIMARY KEY,stationLogo BLOB);CREATE TABLE DatabaseVersion(version TEXT);')
                db.executemany('INSERT INTO StationLogos VALUES(?,?)',[(i,image) for i in range(1,11)])
                db.execute("INSERT INTO DatabaseVersion(rowid,version) VALUES(20,'keep rowid')")
            original=source.read_bytes();notices=[]
            _,changed,saved=rsdb.optimise_database(source,output,TOOLS,notice=notices.append)
            self.assertEqual(changed,10);self.assertLess(saved,0);self.assertIn('rsdb_larger_cleaned_copy',notices)
            with rsdb.reader(output) as db:
                self.assertEqual(db.execute('SELECT rowid FROM DatabaseVersion').fetchone(),(20,))
                for (blob,) in db.execute('SELECT stationLogo FROM StationLogos'):
                    self.assertNotIn(b'tEXt',[k for k,_ in png_signature(blob)[1]])
                    self.assertEqual(png_signature(blob,metadata=False),png_signature(image,metadata=False))
            self.assertEqual(source.read_bytes(),original)

    def test_rsdb_strips_only_logo_image_metadata_not_database_metadata(self):
        with tempfile.TemporaryDirectory() as temp:
            ws=Workspace(temp);source=rsdb_fixture(ws.input/'rsdb/stl.1vw')
            image=png_with_metadata()
            with closing(sqlite3.connect(source)) as db,db:db.execute('UPDATE StationLogos SET stationLogo=? WHERE logoId=1',(image,))
            original=source.read_bytes()
            with patch('dorothy_lib.workflows.optimizer_tools',return_value=TOOLS):out,_,_=optimise_file(ws,source)
            with closing(sqlite3.connect(out)) as db:
                blob=db.execute('SELECT stationLogo FROM StationLogos WHERE logoId=1').fetchone()[0]
                self.assertEqual(db.execute('SELECT version,payload FROM DatabaseVersion').fetchone(),('1.2.3',b'opaque metadata'))
                self.assertEqual(png_signature(blob,metadata=False),png_signature(image,metadata=False))
                self.assertNotIn(b'tEXt',[k for k,_ in png_signature(blob)[1]])
            self.assertEqual(source.read_bytes(),original)


if __name__=='__main__':unittest.main()
