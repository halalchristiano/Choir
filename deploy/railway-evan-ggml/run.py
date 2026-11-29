import base64,hashlib,json,subprocess,wave
from pathlib import Path
import numpy as np
subprocess.run(['/engine/build/evan-native-benchmark'],check=True,timeout=1500)
for index in range(2):
    raw=Path(f'/voice/native/sample-{index}.f32')
    a=np.fromfile(raw,dtype='<f4')
    if not np.isfinite(a).all() or np.sqrt(np.mean(a.astype(float)**2))<.002:raise RuntimeError('Invalid native audio')
    pcm=np.rint(np.clip(a*.85,-1,1)*32767).astype('<i2').tobytes()
    out=raw.with_suffix('.wav')
    with wave.open(str(out),'wb') as w:
        w.setnchannels(1);w.setsampwidth(2);w.setframerate(24000);w.writeframes(pcm)
    print(json.dumps(dict(stage='native_audio_verified',case=index,sha256=hashlib.sha256(out.read_bytes()).hexdigest(),review_status='unreviewed')),flush=True)
    encoded=base64.b64encode(pcm).decode()
    for n,start in enumerate(range(0,len(encoded),16000)):
        print(json.dumps(dict(stage='native_sample_pcm',case=index,index=n,sample_rate=24000,data=encoded[start:start+16000])),flush=True)
print(json.dumps(dict(stage='native_probe_complete')),flush=True)
