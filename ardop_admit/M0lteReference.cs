// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
using System.Text.Json;
using M0LTE.Ardop;

static class M0lteReference {
    static void Main(string[] args) {
        using var input=JsonDocument.Parse(File.ReadAllText(args[0]));
        foreach(var job in input.RootElement.EnumerateArray()) {
            byte ft=job.GetProperty("frame").GetByte();
            byte[] blob=Convert.FromHexString(job.GetProperty("hex").GetString()!);
            var shape=ArdopFrameInfo.Get(ft);
            var encoded=BenchFrames.Encode(ft,blob);
            if(encoded[0]!=ft)throw new Exception("encoder type differs");
            var audio=new ArdopModulator().Modulate(encoded);
            using(var output=new BinaryWriter(File.Create(job.GetProperty("path").GetString()!)))
                foreach(short sample in audio)output.Write(sample);
            Console.WriteLine(JsonSerializer.Serialize(new {frame=ft, samples=audio.Length,
                name=shape.Name, modulation=shape.Modulation.ToString(), carriers=shape.CarrierCount,
                baud=shape.Baud,data_bytes=shape.DataLength,rs_bytes=shape.RsLength}));
        }
    }
}
