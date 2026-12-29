// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
mod native;
mod wire;
use aetherd::air::Air;
use serde_json::Value;
use std::path::Path;
fn main() {
    let args:Vec<_>=std::env::args().collect(); let root=Path::new(&args[1]);
    let manifest:Vec<Value>=serde_json::from_slice(&std::fs::read(root.join("manifest.json")).unwrap()).unwrap();
    let (first,end):(usize,usize)=(args[2].parse().unwrap(),args[3].parse().unwrap());
    let root=Path::new(&args[4]);
    std::fs::write(root.join("ordinary-catalog.json"),serde_json::to_vec(&wire::catalog()).unwrap()).unwrap();
    let mut a=native::air(500); let mut b=native::air(2300);
    for row in &manifest[first..end] {
        let id=row["id"].as_str().unwrap(); let bw=row["bw"].as_u64().unwrap() as usize;
        let air=if bw==500 {&mut a} else {&mut b};
        let x=air.render(&wire::unpack(&row["frames"]),0.0).unwrap().unwrap().audio;
        wire::pcm(&root.join(format!("{id}.ordinary.f32le")),&x);
        let cal=native::calibrated(x);
        wire::pcm(&root.join(format!("{id}.ordinary-cal.f32le")),&cal);
        if row["seed"]==0 {
            std::fs::write(root.join(format!("{id}.ordinary-rx.json")),serde_json::to_vec(&wire::receive(bw,&cal)).unwrap()).unwrap();
        }
    }
}
