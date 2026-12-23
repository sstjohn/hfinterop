// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
using System.Text.Json;

public static class BenchLimits {
    public const int EncodedBytes=67108864;
    public const int ResponseBytes=1048576;
    public static int Items => Capacity+4096;
    public static readonly int Capacity;
    public static readonly string Enforcement;
    static BenchLimits() {
        using var stream=typeof(BenchLimits).Assembly.GetManifestResourceStream("m0lte-capacity.json")
            ?? throw new Exception("missing bench capacity");
        using var doc=JsonDocument.Parse(stream);
        var r=doc.RootElement;
        Capacity=r.GetProperty("bench_capacity").GetInt32();
        Enforcement=r.GetProperty("enforced_by").GetString()!;
        if(r.GetProperty("native_capacity").GetString()!="unbounded" || Capacity<16384 || string.IsNullOrEmpty(Enforcement))
            throw new Exception("invalid M0LTE bench capacity");
    }
}
