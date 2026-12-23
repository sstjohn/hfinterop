// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
using System.Reflection;
using System.Text;
using System.Text.Json;
using M0LTE.Ardop.Arq;
using M0LTE.Ardop.Host;

sealed class Pump : SynchronizationContext {
    readonly Queue<(SendOrPostCallback,object?)> queue=new();
    public override void Post(SendOrPostCallback cb,object? state) { lock(queue) {
        if(queue.Count>=BenchLimits.Items)throw new Exception("continuation storage bound");
        queue.Enqueue((cb,state));
    } }
    public void Drain() {
        int n=0;
        while(true) {
            (SendOrPostCallback cb,object? state) item;
            lock(queue) { if(queue.Count==0)return;item=queue.Dequeue(); }
            item.cb(item.state);
            if(++n>100000)throw new Exception("continuation barrier stalled");
        }
    }
}
static class Program {
    static long now=0;
    static readonly List<string> events=[];
    static readonly Queue<(short[] Audio,TaskCompletionSource Done)> tx=[];
    static readonly List<(long At,int Id,TaskCompletionSource Done)> timers=[];
    static int pos=0,timerId=0;
    static long admitted=0;
    static int eventBytes=0;
    static readonly int Capacity=BenchLimits.Capacity;
    // Even one-byte fragments need their JSON envelopes in a full HOST batch.
    static readonly int RequestLimit=32*Capacity+4096;
    // The outbound prefix remains queued until ACK; admission alone is not ARQ.
    static readonly FieldInfo inProcess=typeof(ArdopArqEngine).GetField("_dataInProcessLength",BindingFlags.Instance|BindingFlags.NonPublic)
        ?? throw new MissingFieldException("ArdopArqEngine._dataInProcessLength");
    static readonly FieldInfo workerTask=typeof(ArdopHostTnc).GetField("_txWorker",BindingFlags.Instance|BindingFlags.NonPublic)
        ?? throw new MissingFieldException("ArdopHostTnc._txWorker");
    static TaskCompletionSource? completion;
    static readonly Pump pump=new();
    static readonly Stream input=Console.OpenStandardInput(),output=Console.OpenStandardOutput();
    static void Event(string line) {
        if(line.Length>BenchLimits.ResponseBytes)throw new Exception("oversized station response");
        int size=JsonEncodedText.Encode(line).EncodedUtf8Bytes.Length+3;
        if(eventBytes+size>BenchLimits.ResponseBytes)throw new Exception("oversized station response");
        eventBytes+=size;events.Add(line);
    }
    static void Transmit(short[] audio,TaskCompletionSource done) {
        if(tx.Count>=BenchLimits.Items || tx.Sum(t=>(long)t.Audio.Length*2)+audio.LongLength*2>BenchLimits.EncodedBytes)
            throw new Exception("native encoded storage bound");
        tx.Enqueue((audio,done));
    }
    static void Drain(ArdopHostTnc tnc) {
        pump.Drain();
        // An async native fault must terminate the owner before more host input can accumulate.
        var task=(Task)workerTask.GetValue(tnc)!;
        if(task.IsFaulted)throw new Exception("native TX worker faulted",task.Exception);
        if(tnc.BenchStorage>BenchLimits.EncodedBytes)throw new Exception("native encoded storage bound");
    }
    static byte[] Exact(int n) { byte[] a=new byte[n];input.ReadExactly(a);return a; }
    static string? Line() { using var m=new MemoryStream();int b;while((b=input.ReadByte())>=0 && b!=10){m.WriteByte((byte)b);if(m.Length>RequestLimit)throw new Exception("request too large");}return b<0?null:Encoding.UTF8.GetString(m.ToArray()); }
    static void Main(string[] args) {
        if(args.Length!=0)throw new Exception("no device or configuration arguments accepted");
        SynchronizationContext.SetSynchronizationContext(pump);
        var tnc=new ArdopHostTnc(clock:()=>now/48,randomSeed:1);
        tnc.BenchFrame=ft=>Event("TXBEGIN "+ft.ToString("x2"));
        tnc.BenchDelay=(ms,ct)=> {if(timers.Count>=BenchLimits.Items)throw new Exception("timer storage bound");var t=new TaskCompletionSource();timers.Add((now+ms*48L,timerId++,t));return t.Task;};
        tnc.Transmitter=audio=> {var t=new TaskCompletionSource();Transmit(audio,t);return t.Task;};
        tnc.CommandToHost+=line=>Event("CMD "+line);
        tnc.DataToHost+=(tag,data)=>Event("DATA "+tag+" "+Convert.ToHexString(data).ToLowerInvariant());
        // Native record strings contain callsigns; the event key must identify the emitted mode.
        tnc.FrameTransmitted+=frame=>Event("TX "+frame.Type.ToString("x2"));
        string? line;
        while((line=Line()) is not null) {
            using var doc=JsonDocument.Parse(line);var r=doc.RootElement;string op=r.GetProperty("op").GetString()!;
            byte[] pcm=[];
            if(op=="limits") {
                Event("CAPACITY "+Capacity);
            } else if(op=="barrier") {
                int n=r.GetProperty("n").GetInt32();long end=r.GetProperty("at").GetInt64();
                if(n<0||n>480||n%4!=0||end!=now+n)throw new Exception("invalid interval");
                var raw=Exact(n*8);now=end;
                completion?.SetResult();completion=null;Drain(tnc);
                // Native-rate float samples supplied by the Python conversion worker.
                if(n>0){float[] samples=new float[n/4];for(int i=0;i<samples.Length;i++)samples[i]=(float)BitConverter.ToDouble(raw,i*8);tnc.ProcessReceive(samples);Drain(tnc);}
                foreach(var item in r.GetProperty("host").EnumerateArray()) {
                    string kind=item.GetProperty("kind").GetString()!;
                    byte[] bytes=Convert.FromHexString(item.GetProperty("hex").GetString()!);
                    if(kind=="command")tnc.ProcessCommand(Encoding.ASCII.GetString(bytes).TrimEnd('\r'));
                    else if(kind=="data") {
                        if(tnc.Engine.OutboundCount+bytes.Length>Capacity)throw new Exception("native ARQ capacity exceeded");
                        int before=tnc.Engine.OutboundCount;
                        tnc.AcceptHostData(bytes);
                        if(tnc.Engine.OutboundCount-before!=bytes.Length)throw new Exception("native admission differs");
                        admitted+=bytes.Length;
                    }
                    else throw new Exception("invalid host event");
                    Drain(tnc);
                }
                foreach(var timer in timers.Where(t=>t.At<=now).OrderBy(t=>t.At).ThenBy(t=>t.Id).ToArray()) {timers.Remove(timer);timer.Done.SetResult();Drain(tnc);}
                tnc.Poll();Drain(tnc);
            } else if(op=="pull") {
                int n=r.GetProperty("n").GetInt32();
                if(n<=0||n>480||n%4!=0)throw new Exception("invalid pull");
                pcm=new byte[n/4*8];
                if(tx.Count>0){var frame=tx.Peek();int take=Math.Min(n/4,frame.Audio.Length-pos);for(int i=0;i<take;i++)BitConverter.GetBytes(frame.Audio[pos+i]/32768.0).CopyTo(pcm,i*8);pos+=take;
                    if(pos==frame.Audio.Length){tx.Dequeue();pos=0;completion=frame.Done;}}
            } else if(op=="admit-fixture") {
                if(now!=0 || tx.Count!=0 || timers.Count!=0 || completion is not null || admitted!=0)
                    throw new Exception("fixture requires fresh station");
                byte ft=r.GetProperty("frame").GetByte();
                string hex=r.GetProperty("hex").GetString()!;
                var shape=M0LTE.Ardop.ArdopFrameInfo.Get(ft);
                if(hex.Length>2*shape.CarrierCount*shape.DataLength)throw new Exception("fixture payload too large");
                var encoded=BenchFrames.Encode(ft,Convert.FromHexString(hex));
                var play=typeof(ArdopHostTnc).GetMethod("PlayAsync",BindingFlags.Instance|BindingFlags.NonPublic)
                    ?? throw new MissingMethodException("ArdopHostTnc.PlayAsync");
                _=(Task)play.Invoke(tnc,[encoded])!;Drain(tnc);
                if(tx.Count!=1)throw new Exception("fixture did not enter native transmitter");
                Event("FIXTURE "+tx.Peek().Audio.Length);
            } else if(op=="fixture") {
                byte ft=r.GetProperty("frame").GetByte();
                var encoded=M0LTE.Ardop.ArdopFrameCodec.EncodeDataFrame(ft,Enumerable.Range(0,8).Select(i=>(byte)i).ToArray(),0x42);
                var samples=new M0LTE.Ardop.ArdopModulator().Modulate(encoded);
                Transmit(samples,new TaskCompletionSource());Event("FIXTURE "+samples.Length);
            } else if(op=="stop")return;
            else throw new Exception("invalid operation");
            int queued=tnc.Engine.OutboundCount,arq=Math.Clamp((int)inProcess.GetValue(tnc.Engine)!,0,queued);
            byte[] response=JsonSerializer.SerializeToUtf8Bytes(new {at=now,events=events.ToArray(),clips=0,flow=new {host_pending=queued-arq,native_arq=arq,native_free=Capacity-queued,admitted,encoded_storage=tx.Sum(t=>(long)t.Audio.Length*2)+tnc.BenchStorage+tnc.Engine.BenchRetainedBytes},barrier_complete=true,next_boundary=(long?)new long?[]{(now/480+1)*480,tx.Count>0 ? now+(tx.Peek().Audio.Length-pos)*4L : null,timers.Count>0 ? timers.Min(t=>t.At) : null}.Where(t=>t.HasValue).Min()});events.Clear();
            eventBytes=0;
            if(response.Length>BenchLimits.ResponseBytes)throw new Exception("oversized station response");
            output.Write(BitConverter.GetBytes(response.Length));output.Write(response);output.Write(pcm);output.Flush();
        }
    }
}
