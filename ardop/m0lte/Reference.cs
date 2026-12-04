// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
// Independent reference against the unmodified native host/parser/worker.
// Wall waits only await native work; the injected protocol clock is held still.
using System.Reflection;
using System.Text.Json;
using M0LTE.Ardop;
using M0LTE.Ardop.Host;

static class Reference {
    static long now;
    static readonly object gate=new();
    static readonly List<object> events=[];
    static readonly Queue<long> requests=[];
    static short[]? playing;
    static TaskCompletionSource? done;
    static int position,started,expected,completed;
    static void Write(string path,short[] data) {using var w=new BinaryWriter(File.Create(path));foreach(short s in data)w.Write(s);}
    static void Wait(Func<bool> predicate) {if(!SpinWait.SpinUntil(predicate,TimeSpan.FromSeconds(10)))throw new Exception("native asynchronous reference stalled");}
    static void Main(string[] args) {
        string root=args[0],role=args[1];
        var tnc=new ArdopHostTnc(clock:()=>Interlocked.Read(ref now)/48,randomSeed:1);
        object sync=typeof(ArdopHostTnc).GetField("_sync",BindingFlags.Instance|BindingFlags.NonPublic)!.GetValue(tnc)!;
        tnc.CommandToHost+=s=>{lock(gate)events.Add(new {at=now,message="CMD "+s});};
        tnc.DataToHost+=(tag,data)=>{lock(gate)events.Add(new {at=now,message="DATA "+tag+" "+Convert.ToHexString(data).ToLowerInvariant()});};
        tnc.Engine.TransmitRequested+=r=>{lock(gate){requests.Enqueue(r.NotBeforeMs*48);expected++;}};
        tnc.Transmitter=pcm=>{lock(gate){playing=pcm;position=0;done=new TaskCompletionSource();started++;return done.Task;}};
        void Drain() {
            long due;lock(gate)due=requests.Count>0?requests.Peek():long.MaxValue;
            if(due<=now) {
                Wait(()=>{lock(gate)return started>completed;});
                lock(gate)requests.Dequeue();
            }
        }
        foreach(string c in new[]{role=="listener"?"MYCALL N0BBB":"MYCALL N0AAA","PROTOCOLMODE ARQ","LISTEN TRUE","ARQBW 500FORCED","ARQTIMEOUT 120","ARQBW 123FORCED","BOGUS"})tnc.ProcessCommand(c);
        if(role=="caller")tnc.ProcessCommand("ARQCALL N0BBB 2");
        tnc.Poll();Drain();
        short[] output=new short[12000*45];byte[] input=role=="listener"?File.ReadAllBytes(Path.Combine(root,"control-native.pcm16le")):new byte[output.Length*2];
        for(int sample=0;sample<output.Length;) {
            int n=Math.Min(120-sample%120,output.Length-sample);
            lock(gate) {
                if(playing is not null)n=Math.Min(n,playing.Length-position);
                if(requests.Count>0 && requests.Peek()>now)n=Math.Min(n,(int)((requests.Peek()-now)/4));
                if(n<=0)throw new Exception("invalid native step");
                if(playing is not null){Array.Copy(playing,position,output,sample,n);position+=n;}
            }
            sample+=n;now=sample*4L;
            TaskCompletionSource? completion=null;
            lock(gate)if(playing is not null && position==playing.Length){playing=null;completion=done;done=null;}
            if(completion is not null) {
                completion.SetResult();
                // Native completion finishes in its own worker. Synchronize with
                // the native engine's public in-flight semantics under its lock.
                Wait(()=>{lock(sync){var q=tnc.Engine.GetType().GetField("_txInFlight",BindingFlags.Instance|BindingFlags.NonPublic)!.GetValue(tnc.Engine)!;return (int)q.GetType().GetProperty("Count")!.GetValue(q)! == 0;}});
                completed++;
            }
            float[] heard=new float[n];for(int i=0;i<n;i++)heard[i]=BitConverter.ToInt16(input,(sample-n+i)*2)/32768f;
            tnc.ProcessReceive(heard);Drain();tnc.Poll();Drain();
        }
        Write(Path.Combine(root,role=="caller"?"control-native.pcm16le":"turnaround-native.pcm16le"),output);
        lock(gate)File.WriteAllText(Path.Combine(root,role=="caller"?"control-native.json":"turnaround-native.json"),JsonSerializer.Serialize(events));
        if(role=="caller")foreach(byte ft in new byte[]{0x48,0x42,0x40,0x44,0x46,0x4c,0x4a,0x50,0x52,0x54,0x60,0x62,0x64,0x70,0x72,0x74}) {
            byte[] data=Enumerable.Range(0,8).Select(i=>(byte)i).ToArray();
            Write(Path.Combine(root,$"{ft:x2}-native.pcm16le"),new ArdopModulator().Modulate(ArdopFrameCodec.EncodeDataFrame(ft,data,0x42)));
        }
    }
}
