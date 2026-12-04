// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
using System.Text;
using System.Text.Json;
using M0LTE.Ardop.Host;

sealed class Pump : SynchronizationContext {
    readonly Queue<(SendOrPostCallback,object?)> queue=new();
    public override void Post(SendOrPostCallback cb,object? state) { lock(queue) queue.Enqueue((cb,state)); }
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
    const int Capacity=65536;
    static TaskCompletionSource? completion;
    static readonly Pump pump=new();
    static readonly Stream input=Console.OpenStandardInput(),output=Console.OpenStandardOutput();
    static byte[] Exact(int n) { byte[] a=new byte[n];input.ReadExactly(a);return a; }
    static string? Line() { using var m=new MemoryStream();int b;while((b=input.ReadByte())>=0 && b!=10){m.WriteByte((byte)b);if(m.Length>131072)throw new Exception("request too large");}return b<0?null:Encoding.UTF8.GetString(m.ToArray()); }
    static void Main(string[] args) {
        if(args.Length!=0)throw new Exception("no device or configuration arguments accepted");
        SynchronizationContext.SetSynchronizationContext(pump);
        var tnc=new ArdopHostTnc(clock:()=>now/48,randomSeed:1);
        tnc.BenchFrame=ft=>events.Add("TXBEGIN "+ft.ToString("x2"));
        tnc.BenchDelay=(ms,ct)=> {var t=new TaskCompletionSource();timers.Add((now+ms*48L,timerId++,t));return t.Task;};
        tnc.Transmitter=audio=> {var t=new TaskCompletionSource();tx.Enqueue((audio,t));return t.Task;};
        tnc.CommandToHost+=line=>events.Add("CMD "+line);
        tnc.DataToHost+=(tag,data)=>events.Add("DATA "+tag+" "+Convert.ToHexString(data).ToLowerInvariant());
        tnc.FrameTransmitted+=frame=>events.Add("TX "+frame.ToString());
        string? line;
        while((line=Line()) is not null) {
            using var doc=JsonDocument.Parse(line);var r=doc.RootElement;string op=r.GetProperty("op").GetString()!;
            byte[] pcm=[];
            if(op=="barrier") {
                int n=r.GetProperty("n").GetInt32();long end=r.GetProperty("at").GetInt64();
                if(n<0||n>480||n%4!=0||end!=now+n)throw new Exception("invalid interval");
                var raw=Exact(n*8);now=end;
                completion?.SetResult();completion=null;pump.Drain();
                // Native-rate float samples supplied by the Python conversion worker.
                if(n>0){float[] samples=new float[n/4];for(int i=0;i<samples.Length;i++)samples[i]=(float)BitConverter.ToDouble(raw,i*8);tnc.ProcessReceive(samples);pump.Drain();}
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
                    pump.Drain();
                }
                foreach(var timer in timers.Where(t=>t.At<=now).OrderBy(t=>t.At).ThenBy(t=>t.Id).ToArray()) {timers.Remove(timer);timer.Done.SetResult();pump.Drain();}
                tnc.Poll();pump.Drain();
            } else if(op=="pull") {
                int n=r.GetProperty("n").GetInt32();pcm=new byte[n/4*8];
                if(tx.Count>0){var frame=tx.Peek();int take=Math.Min(n/4,frame.Audio.Length-pos);for(int i=0;i<take;i++)BitConverter.GetBytes(frame.Audio[pos+i]/32768.0).CopyTo(pcm,i*8);pos+=take;
                    if(pos==frame.Audio.Length){tx.Dequeue();pos=0;completion=frame.Done;}}
            } else if(op=="fixture") {
                byte ft=r.GetProperty("frame").GetByte();
                var encoded=M0LTE.Ardop.ArdopFrameCodec.EncodeDataFrame(ft,Enumerable.Range(0,8).Select(i=>(byte)i).ToArray(),0x42);
                var samples=new M0LTE.Ardop.ArdopModulator().Modulate(encoded);
                tx.Enqueue((samples,new TaskCompletionSource()));events.Add("FIXTURE "+samples.Length);
            } else if(op=="stop")return;
            else throw new Exception("invalid operation");
            byte[] response=JsonSerializer.SerializeToUtf8Bytes(new {at=now,events=events.ToArray(),clips=0,flow=new {host_pending=0,native_arq=tnc.Engine.OutboundCount,native_free=Capacity-tnc.Engine.OutboundCount,admitted,encoded_storage=tx.Sum(t=>(long)t.Audio.Length*2)+tnc.BenchStorage+tnc.Engine.BenchRetainedBytes},barrier_complete=true,next_boundary=(long?)new long?[]{(now/480+1)*480,tx.Count>0 ? now+(tx.Peek().Audio.Length-pos)*4L : null,timers.Count>0 ? timers.Min(t=>t.At) : null}.Where(t=>t.HasValue).Min()});events.Clear();
            output.Write(BitConverter.GetBytes(response.Length));output.Write(response);output.Write(pcm);output.Flush();
        }
    }
}
