// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
using M0LTE.Ardop;

public static class BenchFrames {
    public static byte[] Encode(byte type,byte[] data) {
        if(ArdopFrameType.IsData(type))return ArdopFrameCodec.EncodeDataFrame(type,data,0x42);
        if(data.Length!=0)throw new Exception("control payload must be empty");
        if(!ArdopStationId.TryParse("N0AAA",out var caller) || !ArdopStationId.TryParse("N0BBB",out var target))
            throw new Exception("fixture station identity differs");
        return type switch {
            <=0x1f => ArdopFrameCodec.EncodeDataNak(38+2*type,0x42),
            >=0xe0 => ArdopFrameCodec.EncodeDataAck(38+2*(type-0xe0),0x42),
            ArdopFrameType.IdFrame => ArdopFrameCodec.EncodeIdFrame(caller,"AA00"),
            >=ArdopFrameType.ConReqMin and <=ArdopFrameType.ConReqMax => ArdopFrameCodec.EncodeConReq(type,caller,target),
            >=ArdopFrameType.ConAck200 and <=ArdopFrameType.ConAck2000 => ArdopFrameCodec.EncodeConAck(type,240,0x42),
            ArdopFrameType.Ping => ArdopFrameCodec.EncodePing(caller,target),
            ArdopFrameType.PingAck => ArdopFrameCodec.EncodePingAck(10,80),
            ArdopFrameType.Break or ArdopFrameType.Idle or ArdopFrameType.Disc or ArdopFrameType.End
                or ArdopFrameType.ConRejBusy or ArdopFrameType.ConRejBw => ArdopFrameCodec.EncodeControl(type,0x42),
            _ => throw new Exception("unsupported fixture type")
        };
    }
}
