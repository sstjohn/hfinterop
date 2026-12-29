// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
//! Independent native Station driver, following its in-tree audio-clock harness.
use aetherd::{Station, StationConfig, NullPtt};
use serde_json::json;
fn main() {
    let args:Vec<_>=std::env::args().collect();let bw:usize=args[1].parse().unwrap();
    let n:usize=args[2].parse().unwrap();assert!(n==519 || n==16391);
    let config=|call:&str| StationConfig {
        callsign:call.into(),params:aetherd::station::params_for(bw).unwrap(),
        key_lead_s:0.0,key_tail_s:0.0,playback_lead_s:0.0,turnaround_s:0.0,
        compress:false,..Default::default()
    };
    let mut a=Station::new(config("N0CALL"),NullPtt::default(),1);
    let mut b=Station::new(config("N1CALL"),NullPtt::default(),2);
    let data=std::fs::read(&args[3]).unwrap();assert_eq!(data.len(),n);
    let mut offered=0;let mut got=Vec::new();let mut connected=false;let mut closing=false;let mut ended=None;
    let mut txa=vec![0.0;480];let mut txb=txa.clone();
    let mut isolation_events=0;
    for index in 0..180000u64 {
        let start=index*480;a.device_played(start);b.device_played(start);
        if index==100 {a.connect("N1CALL").unwrap();}
        if a.connected() && b.connected() {
            connected=true;
            while offered<n && a.queued_bytes()<16384 {
                let count=(n-offered).min(256).min(16384-a.queued_bytes());
                a.send(&data[offered..offered+count]);offered+=count;
            }
        }
        if got==data && a.queued_bytes()==0 && !closing {a.disconnect();closing=true;}
        let na=a.playback(&mut txa).unwrap();let nb=b.playback(&mut txb).unwrap();
        a.device_drains_at(start+na as u64);b.device_drains_at(start+nb as u64);
        a.capture(&txb).unwrap();b.capture(&txa).unwrap();
        assert!(a.take_received().is_empty());got.extend(b.take_received());
        assert!(data.starts_with(&got));
        for events in [a.take_events(),b.take_events()] {isolation_events+=events.len();}
        if closing && !a.connected() && !b.connected() && a.quiescent() && b.quiescent() {
            ended.get_or_insert(start+480);
        }
        if ended.is_some_and(|end| start+480>=end+240000) {
            assert!(connected && got==data && offered==n);
            println!("{}",json!({"bandwidth_hz":bw,"bytes":got.len(),"payload":data,"connected":connected,
                "closed":true,"tail_samples":240000,"events":isolation_events,
                "clock":"native Station audio clock; PTT Instant residual retained"}));return;
        }
    }
    panic!("native Station session incomplete");
}
