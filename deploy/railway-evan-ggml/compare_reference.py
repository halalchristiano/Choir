"""Paired cold-generation CPU timings, with every completed take archived."""
import hashlib,json,os,subprocess,time,wave
from pathlib import Path
import numpy as np
from evan_cache import identity
from evan_shared_cache import GatewayObjects,SharedPassageCache

objects=GatewayObjects(os.environ['EVAN_SHARED_CACHE_URL'],os.environ['EVAN_SHARED_CACHE_TOKEN'])
cache=SharedPassageCache('/voice/shared-cache',objects)
cache.recover()
texts=['Welcome to the listening studio.',os.environ['EVAN_NATIVE_LONG_TEXT']]
reference={};code_reference={};timings=[]
source={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in
        (Path('/native/patch_engine.py'),Path('/native/patch_stateful.py'),Path('/native/stateful_decoder.cpp'),Path('/native/benchmark.cpp'))}
models={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in Path('/voice/native').glob('*.gguf')}
models['speaker.f32']=hashlib.sha256(Path('/voice/native/speaker.f32').read_bytes()).hexdigest()
for repetition in range(2):
    for mode in ('reference','baseline','stateful'):
        env=dict(os.environ,EVAN_NATIVE_THREADS='8',EVAN_DECODER_STATEFUL=str(int(mode=='stateful')),EVAN_DECODER_CONV_CONTEXT='12',
                 QWEN3_TTS_STREAM_CONTEXT_FRAMES='48',
                 QWEN3_TTS_STREAM_CHUNK_FRAMES='180' if mode=='reference' else os.environ['QWEN3_TTS_STREAM_CHUNK_FRAMES'])
        process=subprocess.Popen(['timeout','--kill-after=5s','120','/engine/build/evan-native-benchmark'],env=env,stdout=subprocess.PIPE,text=True)
        rows=[]
        for line in process.stdout:
            try:row=json.loads(line)
            except ValueError:continue
            row.update(mode=mode,repetition=repetition)
            print(json.dumps(row),flush=True)
            if row.get('stage')=='native_completed':rows.append(row)
        if process.wait()!=0 or len(rows)!=2:raise RuntimeError('Native generation failed')
        timings.extend(rows)
        for i,text in enumerate(texts):
            a=np.fromfile(f'/voice/native/sample-{i}.f32',dtype='<f4')
            codes_hash=hashlib.sha256(Path(f'/voice/native/sample-{i}.codes').read_bytes()).hexdigest()
            if mode=='reference':code_reference[i]=codes_hash
            elif code_reference[i]!=codes_hash:raise RuntimeError('Decoder variants received different speech codes')
            if not np.isfinite(a).all() or np.sqrt(np.mean(a.astype(float)**2))<.002:
                raise RuntimeError('Invalid audio')
            pcm=np.rint(np.clip(a*.85,-1,1)*32767).astype('<i2').tobytes()
            profile=dict(engine='native-ggml-stateful-v1',source=source,models=models,
                decoder=mode,threads=8,chunk_frames=int(env['QWEN3_TTS_STREAM_CHUNK_FRAMES']),codes_sha256=codes_hash,
                context_frames=48,conv_context_frames=12,seed=20261129,preceding_texts=texts[:i],temperature=.7,top_k=50,top_p=1)
            key=identity(text,profile)
            stored=cache.put(key,pcm,text=text,profile=profile,take=0,sample_rate=24000,metrics=rows[i])
            # New worker root forces a genuine shared-storage retrieval.
            start=time.monotonic()
            restored=SharedPassageCache(f'/voice/readback-{mode}-{repetition}-{i}',objects).get(key)
            if not restored or restored[0]['audio_sha256']!=stored[0]['audio_sha256']:
                raise RuntimeError('Shared cache verification failed')
            print(json.dumps(dict(stage='shared_cache_verified',key=key,mode=mode,case=i,
                repetition=repetition,read_seconds=time.monotonic()-start,
                audio_sha256=stored[0]['audio_sha256'],review_status='unreviewed')),flush=True)
            if mode=='reference':reference[i]=a.copy()
            else:
                b=reference[i]
                if a.shape!=b.shape:raise RuntimeError('Decoder changed audio length')
                error=np.mean((a.astype(float)-b)**2);power=np.mean(b.astype(float)**2)
                snr=10*np.log10(power/max(error,1e-30));peak=float(np.max(np.abs(a-b)))
                print(json.dumps(dict(stage='full_decode_parity',mode=mode,case=i,repetition=repetition,codes_sha256=codes_hash,
                    snr_db=float(snr),peak_error=peak)),flush=True)
                if mode=='stateful' and (snr<40 or peak>.02):raise RuntimeError('Stateful full-reference quality gate failed')
summary={mode:float(np.median([r['real_time_factor'] for r in timings if r['mode']==mode and r['case']==1]))
         for mode in ('baseline','stateful')}
print(json.dumps(dict(stage='paired_probe_complete',long_passage_median_rtf=summary,
    speedup={mode:summary['baseline']/summary[mode] for mode in ('stateful',)})),flush=True)
