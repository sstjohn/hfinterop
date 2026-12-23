// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
// Demand-only driver. The descriptor's staged DLLs supply every native method.
using System.Collections;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using M0LTE.Ardop;
using M0LTE.Ardop.Arq;
using M0LTE.Ardop.Host;

sealed class DemandPump : SynchronizationContext {
    readonly Queue<(SendOrPostCallback,object?)> queue = new();
    public override void Post(SendOrPostCallback cb, object? state) { lock(queue) queue.Enqueue((cb,state)); }
    public void Drain() {
        int count=0;
        while(true) {
            (SendOrPostCallback cb,object? state) item;
            lock(queue) { if(queue.Count==0)return; item=queue.Dequeue(); }
            item.cb(item.state);
            if(++count>100000)throw new Exception("continuation barrier stalled");
        }
    }
}

static class DemandReflection {
    const BindingFlags Fields=BindingFlags.Instance|BindingFlags.NonPublic|BindingFlags.Public;
    public static object Get(object obj,string name) => obj.GetType().GetField(name,Fields)?.GetValue(obj)
        ?? throw new MissingFieldException(obj.GetType().Name,name);
    public static void Set(object obj,string name,object value) =>
        (obj.GetType().GetField(name,Fields) ?? throw new MissingFieldException(obj.GetType().Name,name)).SetValue(obj,value);
    public static string Hash(object value) {
        using var bytes=new MemoryStream(); using var writer=new BinaryWriter(bytes);
        var seen=new Dictionary<object,int>(ReferenceEqualityComparer.Instance);
        Write(value,writer,seen);
        return Convert.ToHexString(SHA256.HashData(bytes.ToArray())).ToLowerInvariant();
    }
    static void Write(object? value,BinaryWriter w,Dictionary<object,int> seen) {
        if(value is null) { w.Write("null");return; }
        Type t=value.GetType();w.Write(t.FullName!);
        if(value is string s) { w.Write(s);return; }
        if(value is float f32) { w.Write(BitConverter.SingleToInt32Bits(f32));return; }
        if(value is double f64) { w.Write(BitConverter.DoubleToInt64Bits(f64));return; }
        if(t.IsPrimitive || t.IsEnum || value is decimal) {
            w.Write(Convert.ToString(value,System.Globalization.CultureInfo.InvariantCulture)!);return;
        }
        if(!t.IsValueType) {
            if(seen.TryGetValue(value,out int id)) { w.Write(id);return; }
            seen.Add(value,seen.Count);w.Write(seen.Count-1);
        }
        if(value is byte[] raw) { w.Write(raw.Length);w.Write(raw);return; }
        if(value is IEnumerable items) {
            int count=0;foreach(object? item in items) { Write(item,w,seen);count++; }w.Write(count);return;
        }
        if(!(t.Namespace?.StartsWith("M0LTE") == true || t.Namespace?.StartsWith("System") == true))
            throw new Exception("unreviewed fingerprint type "+t.FullName);
        for(Type? current=t;current is not null && current!=typeof(object);current=current.BaseType) {
            foreach(var f in current.GetFields(Fields|BindingFlags.DeclaredOnly).OrderBy(f=>f.Name,StringComparer.Ordinal)) {
                // Callback wiring and synchronization plumbing are not native protocol state.
                if(typeof(Delegate).IsAssignableFrom(f.FieldType))continue;
                if(value is ArdopHostTnc && (f.Name is "_sync" or "_clock" or "_stopping" or "_txQueue" or "_txWorker" or "_fecSendTask" or "_noise"))continue;
                w.Write(f.Name);Write(f.GetValue(value),w,seen);
            }
        }
    }
    public static string StaticHash() {
        // Engine has no static state. These are the shared codec/lookup objects.
        // Fingerprint their contents, not just readonly references, around every run.
        var types=new[]{typeof(ArdopFrameCodec),typeof(ArdopFrameType),typeof(ArdopDataLadder),typeof(ArdopHostTnc),
            typeof(ArdopModulator).Assembly.GetType("M0LTE.Ardop.ArdopTxTemplates",true)!};
        return Hash(types.SelectMany(t=>t.GetFields(BindingFlags.Static|BindingFlags.Public|BindingFlags.NonPublic))
            .Where(f=>!f.IsLiteral).OrderBy(f=>f.DeclaringType!.FullName+f.Name,StringComparer.Ordinal)
            .Select(f=>f.GetValue(null)).ToArray());
    }
}

// A distinct TNC and modulator own the peer. Only encoded PCM crosses to Station.
sealed class DemandPeer {
    public readonly ArdopHostTnc Tnc;
    readonly ArdopModulator modulator;
    public DemandPeer(Func<long> clock) {
        Tnc=new ArdopHostTnc(clock:clock,randomSeed:2);
        modulator=(ArdopModulator)DemandReflection.Get(Tnc,"_modulator");
    }
    public short[] Render(byte type,byte session) {
        byte[] encoded=type is >=0x39 and <=0x3c ? ArdopFrameCodec.EncodeConAck(type,240,session)
            : ArdopFrameType.IsData(type) ? ArdopFrameCodec.EncodeDataFrame(type,new byte[]{3,1,4,1},session)
            : ArdopFrameCodec.EncodeControl(type,session);
        return modulator.Modulate(encoded);
    }
}

sealed class DemandBench {
    static readonly int Capacity=BenchLimits.Capacity;
    readonly DemandPump pump=new();
    readonly ArdopHostTnc station;
    readonly DemandPeer peer;
    ArdopArqEngine Engine => station.Engine;
    readonly Queue<(short[] Audio,TaskCompletionSource Done)> tx=new();
    readonly List<(long At,int Id,TaskCompletionSource Done)> timers=new();
    readonly Queue<ArdopTransmittedFrame> expectedTx=new();
    readonly List<object> events=new();
    readonly List<string> hostOutput=new();
    readonly List<(long Start,long End)> spans=new();
    readonly List<(byte Type,bool Ok)> decoded=new();
    readonly IncrementalHash pcm=IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
    readonly IncrementalHash pulled=IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
    readonly JsonElement spec;
    readonly int bandwidth,block,bound,pattern,mode;
    readonly bool recording,final;
    readonly string entry;
    long now,origin,admitted,initialOrigin,initialAdmitted;
    int pos,timerId,barrier=-1,txCount,reads,actual=-1,maximum,total,seedPending,repeatMark;
    int initialAvailable;
    long[][] retainedRanges=[];
    bool active,refill,retiring;
    string stage="HOST";
    TaskCompletionSource? completion;
    int Prefix => (int)DemandReflection.Get(Engine,"_dataInProcessLength");
    List<byte> Outbound => (List<byte>)DemandReflection.Get(Engine,"_outbound");
    int InFlight => ((ICollection)DemandReflection.Get(Engine,"_txInFlight")).Count;
    public DemandBench(JsonElement spec,int bandwidth,int block,bool recording) {
        this.spec=spec;this.bandwidth=bandwidth;this.block=block;this.recording=recording;
        bound=spec.GetProperty("bound").GetInt32();pattern=spec.GetProperty("pattern").GetInt32();
        mode=Convert.ToInt32(spec.GetProperty("mode").GetString(),16);
        entry=spec.GetProperty("entry").GetString()!;final=spec.GetProperty("window").GetString()=="final";
        if(block<=0 || block>480 || block%4!=0 || bound<=0 || bound>=Capacity)throw new Exception("invalid case/block");
        SynchronizationContext.SetSynchronizationContext(pump);
        station=new ArdopHostTnc(clock:()=>now/48,randomSeed:1);
        peer=new DemandPeer(()=>now/48);
        station.BenchDelay=(ms,ct)=>{var done=new TaskCompletionSource();timers.Add((now+ms*48L,timerId++,done));return done.Task;};
        station.Transmitter=audio=>{
            if(active) { byte[] raw=new byte[audio.Length*2];Buffer.BlockCopy(audio,0,raw,0,raw.Length);pcm.AppendData(raw);txCount++; }
            var done=new TaskCompletionSource();tx.Enqueue((audio,done));return done.Task;
        };
        station.CommandToHost+=line=>{
            hostOutput.Add(line);
            if(line.StartsWith("FAULT"))throw new Exception("native host command: "+line);
            if(recording)Sync();
        };
        station.DataToHost+=(tag,data)=>hostOutput.Add(tag+":"+Convert.ToHexString(data));
        station.FrameDecoded+=frame=>{
            decoded.Add((frame.Type,frame.Ok));
            retiring=frame.Ok && frame.Type>=0xe0 && Engine.State==ArdopProtocolState.Iss && Engine.SubState==ArdopArqSubState.IssData;
            if(active && recording)events.Add(new { @event="rx-frame",stage,barrier,at=now,mode=Id(frame.Type),decoded=frame.Ok });
        };
        if(recording) {
            Engine.TransmitRequested+=ObserveRequest;
            station.FrameTransmitted+=frame=>{
                if(expectedTx.Count==0)throw new Exception("TX completion without observed request");
                var expected=expectedTx.Dequeue();
                if(frame.Type!=expected.Type || !frame.Data.SequenceEqual(expected.Data))throw new Exception("completed TX payload differs from reader-time encoding");
            };
        }
    }
    static string Id(int ft)=>$"0x{ft:x2}";
    static byte[] Payload(long offset,int count,int pattern) {
        var data=new byte[count];
        unchecked { for(int i=0;i<count;i++) {
            ulong z=(ulong)(offset+i)+0x9e3779b97f4a7c15UL*(ulong)(pattern+1);
            z=(z^(z>>30))*0xbf58476d1ce4e5b9UL;z=(z^(z>>27))*0x94d049bb133111ebUL;
            data[i]=(byte)(z^(z>>31));
        }}return data;
    }
    void Sync() {
        long removed=admitted-origin-Engine.OutboundCount;
        if(removed<0)throw new Exception("queue grew outside AcceptHostData");
        if(removed>0) {
            if(active && recording)events.Add(new { @event=retiring?"retire":"discard",stage,barrier,at=now,offset=origin,bytes=removed });
            origin+=removed;
        }
    }
    int Fresh(long start,int length) {
        long old=spans.Sum(s=>s.End-s.Start);
        spans.Add((start,start+length));spans.Sort((a,b)=>a.Start.CompareTo(b.Start));
        for(int i=1;i<spans.Count;) {
            if(spans[i].Start<=spans[i-1].End) {spans[i-1]=(spans[i-1].Start,Math.Max(spans[i-1].End,spans[i].End));spans.RemoveAt(i);}
            else i++;
        }
        return checked((int)(spans.Sum(s=>s.End-s.Start)-old));
    }
    void ObserveRequest(ArdopTxRequest request) {
        Sync();
        // Native Describe reads only the encoded frame; its Data is the actual
        // per-carrier count/payload, independently checked against the queue head.
        var describe=typeof(ArdopHostTnc).GetMethod("Describe",BindingFlags.Static|BindingFlags.NonPublic)!;
        var frame=(ArdopTransmittedFrame)describe.Invoke(null,new object[]{request.EncodedFrame})!;
        expectedTx.Enqueue(frame);
        bool data=ArdopFrameType.IsData(request.Type);
        if(data && !request.IsRepeat) {
            int length=frame.Data.Length;
            if(length<=0 || length!=Prefix || !frame.Data.SequenceEqual(Outbound.Take(length)) ||
                !frame.Data.SequenceEqual(Payload(origin,length,pattern)))throw new Exception("reader payload/queue/pattern differs");
            int fresh=Fresh(origin,length);
            if(active) {
                reads++;actual=request.Type;total+=fresh;
                events.Add(new { @event="read",stage,barrier,at=now,reader="ArdopArqEngine.cs:1240",offset=origin,
                    bytes=length,fresh_bytes=fresh,payload_hex=Convert.ToHexString(frame.Data).ToLowerInvariant(),mode=Id(request.Type),triggered=true });
            }
        }
        if(active)events.Add(new { @event="TX",stage,barrier,at=now,kind=data?"data":"control",mode=Id(request.Type),repeat=request.IsRepeat });
    }
    void Host(string[] commands) {
        stage="HOST";Sync();
        bool usable=Engine.OutboundCount<Capacity;
        int added=seedPending>0 ? seedPending : usable && refill && !final ? bound-Engine.OutboundCount : 0;
        seedPending=0;
        if(added<0)throw new Exception("native queue exceeds bound");
        long free=Capacity-Engine.OutboundCount;
        if(active && recording) {
            if(usable) {maximum=Math.Max(maximum,total);total=0;}
            events.Add(new { @event="HOST",stage,barrier,at=now,usable,native_free=free,added,
                admitted=admitted+added,queue=Engine.OutboundCount+added });
        }
        if(added>0) {
            var bytes=Payload(admitted,added,pattern);int before=Engine.OutboundCount;
            admitted+=added;station.AcceptHostData(bytes);pump.Drain();
            if(Engine.OutboundCount-before!=added)throw new Exception("native admission differs");
        }
        foreach(string command in commands) {retiring=false;station.ProcessCommand(command);pump.Drain();Sync();}
    }
    // The Program.cs barrier, in the same order with a Pump drain after each input.
    // Pull happens before the barrier and completes at most the oldest queued burst.
    void Step(float[] samples,int n,string[]? commands=null) {
        if(n<0 || n>block || n%4!=0 || samples.Length!=n/4)throw new Exception("invalid interval");
        if(n==0 && barrier>=0)throw new Exception("noninitial zero interval");
        if(n>0 && tx.Count>0) {
            var item=tx.Peek();int take=Math.Min(n/4,item.Audio.Length-pos);
            if(active) {byte[] raw=new byte[take*2];Buffer.BlockCopy(item.Audio,pos*2,raw,0,raw.Length);pulled.AppendData(raw);}
            pos+=take;
            if(pos==item.Audio.Length) {tx.Dequeue();pos=0;completion=item.Done;}
        }
        now+=n;barrier++;
        stage="TX-COMPLETE";retiring=false;
        completion?.SetResult();completion=null;pump.Drain();Sync();
        stage="RX";
        if(n>0) {station.ProcessReceive(samples);pump.Drain();Sync();}
        Host(commands??[]);
        stage="TIMERS";retiring=false;
        foreach(var timer in timers.Where(t=>t.At<=now).OrderBy(t=>t.At).ThenBy(t=>t.Id).ToArray()) {
            timers.Remove(timer);timer.Done.SetResult();pump.Drain();Sync();
        }
        stage="POLL";station.Poll();pump.Drain();Sync();
    }
    void Silence(int n=-1,string[]? commands=null) {if(n<0)n=block;Step(new float[n/4],n,commands);}
    void Drain() {
        int guard=0;
        while(tx.Count>0 || completion is not null || timers.Count>0 || InFlight>0) {
            if(++guard>20000)throw new Exception("native drain stalled");
            Silence();
        }
    }
    void Receive(byte type) {
        int before=decoded.Count;
        byte session=Engine.SessionId;
        short[] audio=peer.Render(type,session);
        for(int at=0;at<audio.Length;) {
            int count=Math.Min(block/4,audio.Length-at);
            var samples=new float[count];for(int i=0;i<count;i++)samples[i]=audio[at+i]/32768f;
            Step(samples,count*4);at+=count;
        }
        // Let the native rolling receiver consume its trailing filter/history.
        int settle=0;
        while(decoded.Count==before && settle<12000) {Silence();settle+=block/4;}
        if(decoded.Count!=before+1 || decoded[^1]!=(type,true))throw new Exception($"peer PCM did not decode exactly once: {Id(type)}, state={Engine.State}/{Engine.SubState}");
        Drain();
        if(decoded.Count!=before+1)throw new Exception("unexpected late decode while draining peer frame");
    }
    void SelectMode(int ft) {
        if(!Engine.Gearshift.IsInitialized)throw new Exception("native handshake did not initialize ladder");
        byte[] ladder=ArdopDataLadder.Modes(bandwidth,false).ToArray();int rung=Array.IndexOf(ladder,(byte)(ft&~1));
        if(rung<0)throw new Exception("mode absent from ladder");
        DemandReflection.Set(Engine.Gearshift,"_pointer",rung);
        DemandReflection.Set(Engine.Gearshift,"<CurrentFrameType>k__BackingField",(byte)(ft&~1));
        DemandReflection.Set(Engine,"_lastDataFrameAcked",(byte)(ft^1));
    }
    void Seed() {
        // Setup only: final has exactly one retained frame; ordinary cases refill
        // every usable HOST once their feeder is enabled, including measurement.
        if(final) {
            seedPending=bound;Silence();
        } else {refill=true;Silence();}
    }
    void Start() {
        Sync();initialOrigin=origin;initialAdmitted=admitted;initialAvailable=Engine.OutboundCount;
        retainedRanges=spans.Select(s=>new[]{s.Start,s.End-s.Start}).ToArray();
        active=true;hostOutput.Clear();repeatMark=Engine.Stats.RepeatsSent;
        // Opening HOST is a real point in a new combined barrier. There must be
        // no setup TX/timer continuation left that could read before this HOST.
        Silence();
        if(recording && (events.Count==0 || JsonSerializer.SerializeToElement(events[0]).GetProperty("event").GetString()!="HOST"))throw new Exception("setup crossed opening HOST");
    }
    void Prepare() {
        Silence(0,new[]{"MYCALL W9SSJ","GRIDSQUARE EN50","ARQBW "+bandwidth+"FORCED","ARQCALL W1AW 10"});Drain();
        if(Engine.SubState!=ArdopArqSubState.IssConReq || Engine.SessionId==0xff)throw new Exception("ARQCALL failed");
        Receive((byte)(0x39+Array.IndexOf(new[]{200,500,1000,2000},bandwidth)));
        if(Engine.SubState!=ArdopArqSubState.IssConAck)throw new Exception("ConACK failed");
        if(entry.StartsWith("connect-")) {Seed();Start();return;}
        Receive(0xe0);
        if(!Engine.IsConnected || Engine.State!=ArdopProtocolState.Idle)throw new Exception("native empty connection failed");
        if(entry.StartsWith("turn")) {
            Receive(0x23); // IDLE -> IRS, preserving native session identity.
            if(entry=="turn-manual") {
                Receive(0x48);Silence(commands:new[]{"BREAK"});Receive(0x49);
            } else {Seed();Receive(0x24);}
            if(Engine.State!=ArdopProtocolState.IrsToIss)throw new Exception("native takeover failed");
            if(entry=="turn-manual")Seed();
            SelectMode(mode);
            Start();return;
        }
        int prior=spec.GetProperty("from_mode").ValueKind==JsonValueKind.Null ? mode : Convert.ToInt32(spec.GetProperty("from_mode").GetString(),16);
        SelectMode(prior);Seed();
        if(spec.GetProperty("from_mode").ValueKind!=JsonValueKind.Null) {
            Receive(0xe0);
            if(Engine.State!=ArdopProtocolState.Iss || (byte)DemandReflection.Get(Engine,"_lastDataFrameSent")!=(byte)prior || Prefix!=ArdopDataLadder.FrameCapacity((byte)prior))throw new Exception("retained setup frame differs");
            if(recording && spans.Sum(s=>s.End-s.Start)!=Prefix)throw new Exception("setup reader union differs");
        }
        var gear=Engine.Gearshift;
        int rung=(int)DemandReflection.Get(gear,"_pointer");
        // Component history only. Never assign protocol state, session, queues,
        // retained length or encoded frame. Native RecordAck/Nak makes the shift.
        if(entry is "ack-up" or "nak-up") {
            DemandReflection.Set(gear,"_ackCounter",entry=="ack-up"?1:2);
            DemandReflection.Set(gear,"<AverageQuality>k__BackingField",(int)ArdopDataLadder.ShiftUpThresholds(bandwidth)[rung]);
            ((int[])DemandReflection.Get(gear,"_modeHasWorked"))[rung]=entry=="nak-up"?2:1;
        }
        if(entry=="retry-nak")((int[])DemandReflection.Get(gear,"_modeHasWorked"))[rung]=1;
        if(entry=="idle-id")DemandReflection.Set(Engine,"_lastIdFrameTimeMs",now/48-540001L);
        if(entry=="timeout")DemandReflection.Set(Engine,"_timeoutTripMs",now/48-121000L);
        Start();
    }
    public object Run() {
        Prepare();
        switch(entry) {
            case "connect-break":case "break":Receive(0x23);break;
            case "peer-disc":Receive(0x29);break;
            case "peer-end":Receive(0x2c);break;
            case "purge":Silence(commands:new[]{"PURGEBUFFER"});Drain();break;
            case "abort":Silence(commands:new[]{"ABORT"});WaitFor(()=>Engine.State==ArdopProtocolState.Disc);Drain();break;
            case "disconnect":Silence(commands:new[]{"DISCONNECT"});WaitFor(()=>(bool)DemandReflection.Get(Engine,"_discRepeating"));Drain();Receive(0x2c);break;
            case "timeout":WaitFor(()=>Engine.State==ArdopProtocolState.Disc);Drain();break;
            case "retry-timer":WaitFor(()=>Engine.Stats.RepeatsSent>repeatMark);Drain();break;
            case "retry-nak":Receive(0x00);WaitFor(()=>Engine.Stats.RepeatsSent>repeatMark);Drain();break;
            case "nak-up":Receive(0x1f);break;
            case "nak-down":Receive(0x00);break;
            default:Receive(entry=="ack-up"?(byte)0xff:(byte)0xe0);break;
        }
        Silence(); // Closing usable HOST, after all continuations and playback.
        var worker=(Task)DemandReflection.Get(station,"_txWorker");
        if(worker.IsFaulted)throw new Exception("native TX worker faulted",worker.Exception);
        if(station.BenchStorage!=0)throw new Exception("undrained native TX storage");
        if(txCount==0 && entry is not ("purge" or "abort"))throw new Exception("entry produced no native transmission");
        if(tx.Count!=0 || completion is not null || timers.Count!=0 || InFlight!=0 || (recording && expectedTx.Count!=0))throw new Exception("unclosed native transmission");
        if(entry=="completion" && (Engine.State!=ArdopProtocolState.Idle || Engine.OutboundCount!=0))throw new Exception("completion did not empty into IDLE");
        if(new[]{"abort","peer-disc","peer-end","disconnect","timeout"}.Contains(entry) && Engine.State!=ArdopProtocolState.Disc)throw new Exception("teardown did not enter DISC");
        if(entry=="break" && Engine.State!=ArdopProtocolState.Irs)throw new Exception("BREAK did not enter IRS");
        if(entry=="idle-id" && txCount!=2)throw new Exception("periodic ID did not precede data");
        if((int)DemandReflection.Get(station,"_inputNoiseStdDev")!=0)throw new Exception("unseeded noise must be disabled");
        var fingerprint=new { pcm_hash=Convert.ToHexString(pcm.GetHashAndReset()).ToLowerInvariant(),
            pulled_hash=Convert.ToHexString(pulled.GetHashAndReset()).ToLowerInvariant(),
            state_hash=DemandReflection.Hash(new object[]{station,hostOutput.ToArray(),now,admitted,timerId,pos}),tx_count=txCount };
        if(!recording)return fingerprint;
        if(reads>0 && actual!=mode)throw new Exception("actual data mode differs");
        return new {kit="m0lte",trace_version=2,@case=spec,events,queue_bound=bound,available=initialAvailable,
            queue_origin=initialOrigin,initial_admitted=initialAdmitted,retained_ranges=retainedRanges,
            consumed_original=maximum,triggered_consumed=maximum,native_capacity="unbounded",bench_capacity=Capacity,
            capacity_enforced_by=BenchLimits.Enforcement,native_host_free=Capacity-Engine.OutboundCount,
            actual_mode=Id(reads>0?actual:mode),reads,retained=Prefix,final_state=Engine.State.ToString().ToUpperInvariant(),
            fingerprint.pcm_hash,fingerprint.pulled_hash,fingerprint.state_hash,fingerprint.tx_count,
            final_origin=origin,final_admitted=admitted,final_queue=Engine.OutboundCount};
    }
    void WaitFor(Func<bool> done) {int count=0;while(!done()) {if(++count>30000)throw new Exception("native condition timed out");Silence();}}
    public void Close() {
        // Cancel synchronously before DisposeAsync so CancelAsync cannot leave
        // disposal waiting on a thread-pool cancellation callback outside Pump.
        ((CancellationTokenSource)DemandReflection.Get(station,"_stopping")).Cancel();
        ((CancellationTokenSource)DemandReflection.Get(peer.Tnc,"_stopping")).Cancel();
        completion?.TrySetCanceled();
        foreach(var frame in tx.ToArray())frame.Done.TrySetCanceled();
        foreach(var t in timers.ToArray())t.Done.TrySetCanceled();pump.Drain();
        var first=station.DisposeAsync();var second=peer.Tnc.DisposeAsync();pump.Drain();
        if(!first.IsCompleted || !second.IsCompleted)throw new Exception("TNC disposal escaped Pump");
        first.GetAwaiter().GetResult();second.GetAwaiter().GetResult();pcm.Dispose();pulled.Dispose();
        SynchronizationContext.SetSynchronizationContext(null);
    }
}

static class Demand {
    static void Main(string[] args) {
        if(args.Length!=1)throw new Exception("expected demand manifest path");
        using var manifest=JsonDocument.Parse(File.ReadAllText(args[0]));
        int bandwidth=manifest.RootElement.GetProperty("setting_hz").GetInt32();
        string shared=DemandReflection.StaticHash();
        foreach(var spec in manifest.RootElement.GetProperty("cases").EnumerateArray()) {
            try {
                var runs=new List<object>();
                foreach(var (block,recording) in new[]{(480,true),(480,false),(476,true)}) {
                    var bench=new DemandBench(spec,bandwidth,block,recording);
                    try {runs.Add(bench.Run());} finally {bench.Close();}
                    if(DemandReflection.StaticHash()!=shared)throw new Exception("shared codec/table state changed; process isolation required");
                }
                Console.WriteLine(JsonSerializer.Serialize(runs));Console.Out.Flush();
            } catch(Exception e) {Console.Error.WriteLine(spec.GetRawText()+"\n"+e);Environment.ExitCode=1;return;}
        }
    }
}
