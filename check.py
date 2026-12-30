"""Offline smoke tests. No network or API key needed."""
import studio as s, tempfile, struct
from unittest.mock import patch
def main():
    with tempfile.TemporaryDirectory() as folder:
        s.ROOT=s.Path(folder)
        cast=s.voices('Мира = https://fish.audio/m/'+'a'*32+'/\nЛев = '+'b'*32)
        calls=[]
        def fake(key,model,ident,words):
            calls.append(ident)
            return s.encode((1,2,24000),struct.pack('<h',123)*24000)
        def run(script):
            return s.render(s.plan(s.parse(script),cast,s.MODELS[0]),cast,'dummy-secret',s.MODELS[0],250,print,s.threading.Event(),fake)
        a=run(s.EXAMPLE);assert len(calls)==3 and calls[0]==calls[2]!=calls[1]
        assert len(s.decode((a/'mix.wav').read_bytes())[1])==3900*48
        assert '00:00:02,900 --> 00:00:03,900' in (a/'subtitles.srt').read_text(encoding='utf-8-sig')
        with s.zipfile.ZipFile(a/'episode.zip') as z:
            assert len(z.namelist())==6 and not z.testzip()
            assert all(b'dummy-secret' not in z.read(x) for x in z.namelist())
        run(s.EXAMPLE);assert len(calls)==3
        run(s.EXAMPLE.replace('окно','дверь'));assert len(calls)==4
        with patch.object(s.request,'build_opener') as opener:
            opener.return_value.open.return_value.__enter__.return_value.read.return_value=b'fake'
            assert s.synth('dummy-secret','s3-pro-free','voice','тест')==b'fake'
            req=opener.return_value.open.call_args.args[0]
            assert req.full_url=='https://api.fish.audio/v1/tts' and req.headers['Model']=='s3-pro-free'
            assert s.json.loads(req.data)['reference_id']=='voice'
        print('OK')
if __name__=='__main__':main()
