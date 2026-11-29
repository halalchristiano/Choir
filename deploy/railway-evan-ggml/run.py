import base64,hashlib,json,os,subprocess,wave
from pathlib import Path
import numpy as np
candidates=[]
thread_counts=tuple(int(t) for t in os.environ.get('EVAN_NATIVE_THREAD_SWEEP','1,2,4,8').split(','))
if not thread_counts or any(t not in (1,2,4,8) for t in thread_counts):
    raise ValueError('Thread sweep must contain only 1, 2, 4 or 8')
for threads in thread_counts:
    env=dict(os.environ,EVAN_NATIVE_THREADS=str(threads))
    rows=[]
    process=subprocess.Popen(['/engine/build/evan-native-benchmark'],env=env,stdout=subprocess.PIPE,text=True)
    for line in process.stdout:
        print(line,end='',flush=True)
        try: row=json.loads(line)
        except ValueError:continue
        if row.get('stage')=='native_completed':rows.append(row)
    if process.wait(timeout=600)!=0 or len(rows)!=2:raise RuntimeError('Native benchmark failed')
    paths=[]
    for index in range(2):
        raw=Path(f'/voice/native/sample-{index}.f32');a=np.fromfile(raw,dtype='<f4')
        if not np.isfinite(a).all() or np.sqrt(np.mean(a.astype(float)**2))<.002:raise RuntimeError('Invalid native audio')
        pcm=np.rint(np.clip(a*.85,-1,1)*32767).astype('<i2').tobytes()
        out=raw.with_name(f'sample-{threads}-{index}.wav')
        with wave.open(str(out),'wb') as w:
            w.setnchannels(1);w.setsampwidth(2);w.setframerate(24000);w.writeframes(pcm)
        print(json.dumps(dict(stage='native_audio_verified',threads=threads,case=index,sha256=hashlib.sha256(out.read_bytes()).hexdigest(),review_status='unreviewed')),flush=True)
        paths.append(out)
    candidates.append((sum(r['generation_seconds'] for r in rows)/sum(r['audio_seconds'] for r in rows),threads,paths))
score,threads,paths=min(candidates,key=lambda c:c[0])
for index,path in enumerate(paths):
    with wave.open(str(path),'rb') as w:pcm=w.readframes(w.getnframes())
    encoded=base64.b64encode(pcm).decode()
    for n,start in enumerate(range(0,len(encoded),16000)):
        print(json.dumps(dict(stage='native_sample_pcm',threads=threads,case=index,index=n,sample_rate=24000,data=encoded[start:start+16000])),flush=True)
print(json.dumps(dict(stage='native_probe_complete',best_threads=threads,weighted_real_time_factor=score)),flush=True)
