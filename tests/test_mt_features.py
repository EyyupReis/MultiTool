import asyncio
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import wave

from app.engine import validate_options, _perform
from app.media import format_selector, format_sort, catalog_from_metadata, downloader_options, export_audio
from app.identity import EXTENSION_ID
from native_host import serve

class MTFeatures(unittest.TestCase):
    def test_audio_default_and_real_catalog_do_not_invent_resolutions(self):
        opts=validate_options({})
        self.assertEqual(opts['audio_format'],'auto')
        self.assertEqual(format_selector(opts,False),'bestaudio/best')
        catalog=catalog_from_metadata({'title':'Ders','formats':[
            {'format_id':'a','vcodec':'none','acodec':'opus','ext':'webm','abr':128},
            {'format_id':'v','vcodec':'av1','acodec':'none','ext':'mp4','height':2160,'width':3840},
            {'format_id':'bad','has_drm':True,'height':8640,'vcodec':'h264'}]})
        self.assertEqual([x['height'] for x in catalog['video']],[2160])
        self.assertTrue(catalog['has_standalone_audio'])
        self.assertNotIn('url',json.dumps(catalog))
        self.assertIn('res:720',format_sort(validate_options({'video_height':720})))
        self.assertEqual(format_selector(validate_options({'format_id':'all'}),False),'best*[format_id=all]')
        from yt_dlp import YoutubeDL
        with YoutubeDL({'quiet':True}) as ydl:
            selector=ydl.build_format_selector(format_selector(validate_options({'format_id':'audio-id'}),False))
            selected=list(selector({'formats':[{'format_id':'audio-id','url':'https://fixture.invalid/audio','ext':'webm','vcodec':'none','acodec':'opus'}],'has_merged_format':False,'incomplete_formats':False}))
            self.assertEqual(selected[0]['format_id'],'audio-id')

    def test_option_bounds_reject_selector_injection_and_excess_parallelism(self):
        for values in [{'format_id':'a/best'},{'connections':99},{'connections':True},{'video_height':10000},{'audio_format':'oman'}]:
            with self.subTest(values=values),self.assertRaises(ValueError):validate_options(values)
        with patch('app.media.shutil.which',return_value='/usr/bin/aria2c'):
            config=downloader_options(validate_options({'connections':4}),{'url':'https://example.org/a','referer':'','kind':'media'},video=False)
            self.assertEqual(config['concurrent_fragment_downloads'],4)
            self.assertIn('-x4',config['external_downloader_args']['aria2c'])
            self.assertEqual(config['postprocessors'][0]['preferredcodec'],'best')

    def test_inspection_never_loads_model_or_downloads_audio(self):
        catalog={'audio':[],'video':[],'duration':1,'title':'Source','source_note':''}
        with tempfile.TemporaryDirectory() as d,patch('app.engine.resolve_catalog',return_value=catalog),patch('app.engine._download') as download:
            result=_perform({'source_type':'url','url':'https://example.org/x','options':{'action':'inspect'}},Path(d),lambda **kw:None)
            self.assertEqual(result['catalog'],catalog)
            download.assert_not_called()

    def test_actual_auto_audio_remux_preserves_audio_samples(self):
        import shutil,subprocess
        if not shutil.which('ffmpeg'):self.skipTest('FFmpeg needed')
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d);wav=folder/'original.wav';video=folder/'source.mkv'
            data=b''.join(struct.pack('<h',(i%100)*100)for i in range(16000))
            with wave.open(str(wav),'wb')as out:
                out.setnchannels(1);out.setsampwidth(2);out.setframerate(16000);out.writeframes(data)
            subprocess.run(['ffmpeg','-nostdin','-v','error','-y','-f','lavfi','-i','color=size=64x64:rate=1','-i',str(wav),'-t','1','-c:v','ffv1','-c:a','copy',str(video)],check=True)
            exported,note=export_audio(video,folder,'auto')
            with wave.open(str(exported),'rb')as reader:self.assertEqual(reader.readframes(16000),data)
            self.assertIn('kodlanmadan',note)
            opus,note=export_audio(wav,folder,'opus')
            self.assertTrue(opus.stat().st_size>0)
            self.assertIn('kayıplı',note)

    def test_native_host_framing_and_allowed_origin(self):
        def message(body):
            payload=json.dumps(body).encode();return io.BytesIO(struct.pack('<I',len(payload))+payload)
        out=io.BytesIO();calls=[]
        def runner(args,**kwargs):
            calls.append(args);return SimpleNamespace(returncode=0)
        code=serve(message({'command':'launch'}),out,f'chrome-extension://{EXTENSION_ID}/',runner=runner)
        self.assertEqual(code,0);payload=out.getvalue()
        # No token is ever returned: the API trusts the extension origin instead.
        self.assertEqual(json.loads(payload[4:]),{'ok':True})
        self.assertEqual(struct.unpack('<I',payload[:4])[0],len(payload)-4)
        self.assertEqual(calls[-1][2:],['--no-browser'])
        out=io.BytesIO()
        serve(message({'command':'open','view':'downloads'}),out,f'chrome-extension://{EXTENSION_ID}/',runner=runner)
        self.assertEqual(json.loads(out.getvalue()[4:]),{'ok':True})
        self.assertEqual(calls[-1][2:],['--view','downloads'])
        for bad in [{'command':'open','view':'--evil'},{'command':'open','view':'downloads','job':'x'},{'command':'launch','x':1}]:
            out=io.BytesIO();before=len(calls)
            serve(message(bad),out,f'chrome-extension://{EXTENSION_ID}/',runner=runner)
            self.assertFalse(json.loads(out.getvalue()[4:])['ok']);self.assertEqual(len(calls),before)
        with patch('native_host.subprocess.run')as run:
            serve(message({'command':'anything','shell':'evil'}),io.BytesIO(),f'chrome-extension://{EXTENSION_ID}/',runner=run)
            run.assert_not_called()
            self.assertEqual(serve(message({'command':'launch'}),io.BytesIO(),'https://evil.example',runner=run),1)
