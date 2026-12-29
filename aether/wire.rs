// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
use aether_link::{TxFrame, Container};
use aetherd::air::{Air, Listening};
use serde_json::{Value, json};
use std::{io::Write, path::Path};

pub fn pack(frames: &[TxFrame]) -> Value {
    json!(frames.iter().map(|f| json!({"control":f.container==Container::Control,"mode":f.mode,
        "rv":f.rv,"floor":f.floor,"follows":f.follows,"payload":f.payload})).collect::<Vec<_>>())
}
pub fn unpack(value: &Value) -> Vec<TxFrame> {
    value.as_array().unwrap().iter().map(|v| TxFrame {level_qdb:0,relay:false,
        container:if v["control"].as_bool().unwrap() {Container::Control} else {Container::Data},
        mode:v["mode"].as_u64().unwrap() as usize,rv:v["rv"].as_u64().unwrap() as u8,
        floor:v["floor"].as_bool().unwrap(),follows:v["follows"].as_u64().unwrap() as u8,
        payload:v["payload"].as_array().unwrap().iter().map(|b| b.as_u64().unwrap() as u8).collect(),
    }).collect()
}
pub fn pcm(path: &Path, x: &[f32]) {
    let mut f=std::io::BufWriter::new(std::fs::File::create(path).unwrap());
    for v in x {f.write_all(&v.to_le_bytes()).unwrap();}
}
pub fn receive(bw: usize, x: &[f32]) -> Value {
    let mut air=crate::native::air(bw); let mut rows=Vec::new();
    let mut all=x.to_vec(); all.resize(all.len()+240000,0.0);
    let mut count=0;
    for block in all.chunks(480) {
        count+=block.len(); air.take_block(block,Listening::Hearing {sense:true},count as f64/48000.0);
        let heard=air.listen_next();
        for frame in heard.frames {
            rows.push(json!({"sample":count,"control":frame.control,"floor":frame.floor,"rung":frame.rung,
                "rv":frame.rv,"start":frame.start_s,"length":frame.length_s,"payload":frame.payload}));
        }
    }
    json!(rows)
}

pub fn catalog() -> Value {
    json!([500,2300].iter().map(|&bw| {
        let a=crate::native::air(bw); let call=crate::native::engine("N0CALL",&a,1);
        json!({"bw":bw,"controls":[a.timing().control_frame_s_for(false),a.timing().control_frame_s_for(true)],
            "connect":[call.robust_mode(false),call.robust_mode(true)],
            "tail":aether_phy::BasebandToAudio::new(aetherd::station::params_for(bw).unwrap()).tail_samples(),
            "resample":aetherd::station::params_for(bw).unwrap().resample_factor(),
            "rungs":a.ladder().iter().map(|r| json!({"bytes":r.payload_bytes,"seconds":r.duration_s})).collect::<Vec<_>>()})
    }).collect::<Vec<_>>())
}
