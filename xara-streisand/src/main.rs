#[path = "../../receipt_xara.rs"]
mod receipt;
// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
include!(concat!(env!("OUT_DIR"), "/station_path.rs"));

use std::io::{self, BufRead, Read, Write};
use station::{Modem, Options, Report};
use xara_arq::host::HostEvent;
use xara_phy::hf::level::Bandwidth;
use xara_testkit::hex;

fn main() {
    let rargs: Vec<String> = std::env::args().collect();
    if rargs.get(1).map(String::as_str) == Some("matrix-station") {
        // bw, calls, D-name, C-name, family, donor, export directory, requested level
        let out = std::path::Path::new(&rargs[9]);
        select_components(&rargs[5], &rargs[6], &rargs[7], &rargs[8], out);
        receipt::export(out);
        let acquisition = out.join("acquisition");
        std::fs::create_dir(&acquisition).unwrap();
        std::fs::copy(out.join("control-offset.txt"), acquisition.join("control-offset.txt")).unwrap();
        if rargs[6] == "builtin" { receipt::export(&acquisition); } else {
            use xara_phy::dat::parse_hf_dat;
            receipt::acquisition(&acquisition, &xara_phy::keying::hf(&rargs[6]).files,
                |bw, bytes| parse_hf_dat(bw, bytes, true).unwrap());
        }
        serve(rargs[2].parse().unwrap(), &rargs[3], &rargs[4], true, "OFF");
        return;
    }

    if rargs.get(1).map(String::as_str) == Some("receipt") {
        let name = &rargs[2];
        let out = std::path::Path::new(&rargs[3]);
        if name != "builtin" {
            let key = xara_phy::keying::hf(name);
            let directory = out.join("selected-keying");
            xara_phy::keying::write(&directory, name, &key).unwrap();
            std::fs::write(out.join("control-offset.txt"), key.info.seed_offset.to_string()).unwrap();
            xara_phy::hf::use_2027_tables(&directory).unwrap();
        }
        receipt::produce(out);
        return;
    }

    let args: Vec<String> = std::env::args().collect();
    assert_eq!(args.len(), 7);
    assert_eq!(args[1], "station");
    assert!(["500", "2300", "2750"].contains(&args[2].as_str()));
    // This adapter always selects the legacy HF profile, independent of date.
    assert!(!xara_phy::hf::uses_2027_tables());
    serve(args[2].parse().unwrap(), &args[3], &args[4], args[5] == "true", &args[6]);
}

// Requests are lines plus f64le PCM for STEP; replies are u32le-length events
// followed by equal-length PCM. Progress comes only from input samples.
fn serve(bw: Bandwidth, call: &str, remote: &str, registered: bool, comp: &str) {
    let mut cfg = xara_arq::hf::session::Config::new(bw, call);
    cfg.host.registered = registered;
    let args: Vec<String> = std::env::args().collect();
    if args.get(1).map(String::as_str) == Some("matrix-station") {
        let level: usize = args[10].parse().unwrap();
        if level > 0 { cfg.offer_level = xara_phy::hf::level::Record::new(level); }
    }
    cfg.host.compression = match comp {
        "OFF" => xara_arq::compression::Compression::Off,
        "TEXT" => xara_arq::compression::Compression::Text,
        "FILES" => xara_arq::compression::Compression::Files,
        _ => panic!("bad compression"),
    };
    let mut s = station::hf::Station::new(cfg, Options::default());
    let mut admitted: usize = 0;
    let mut input = io::stdin().lock();
    let mut out = io::stdout().lock();
    loop {
        let mut line = String::new();
        if input.read_line(&mut line).unwrap() == 0 { break; }
        let mut p = line.split_whitespace();
        let mut pcm = Vec::new();
        let mut acknowledgement = String::new();
        let mut verb = p.next().unwrap();
        if verb == "HOST" {
            let at: i64 = p.next().unwrap().parse().unwrap();
            let sequence = p.next().unwrap();
            s.sweep_complete(at);
            acknowledgement = format!("HOST-ACK {at} {sequence}\n");
            verb = p.next().unwrap();
        }
        match verb {
            "STAGE" => {
                let at: i64 = p.next().unwrap().parse().unwrap();
                let stage = p.next().unwrap();
                let n: usize = p.next().unwrap().parse().unwrap();
                assert!(n <= 480);
                let mut bytes = vec![0; n * 8];
                input.read_exact(&mut bytes).unwrap();
                let x: Vec<f64> = bytes.chunks_exact(8).map(|v| f64::from_le_bytes(v.try_into().unwrap())).collect();
                match stage {
                    "COMPLETE" => s.sweep_complete(at),
                    "TX-COMPLETE" => s.sweep_tx_complete(),
                    "RX" => s.sweep_rx(&x),
                    "TIMERS" => s.sweep_timers(),
                    _ => panic!("bad stage"),
                }
                acknowledgement = format!("STAGE-ACK {at} {stage}\n");
            }
            "BARRIER" => {
                let at = p.next().unwrap();
                let next = s.sweep_next().map(|d| d.to_string()).unwrap_or("none".into());
                acknowledgement = format!("BARRIER-ACK {at} {next}\n");
            }
            "TX" => {
                let _at: i64 = p.next().unwrap().parse().unwrap();
                let n: usize = p.next().unwrap().parse().unwrap();
                assert!(n > 0 && n <= 480);
                pcm = s.sweep_tx(n).iter().flat_map(|v| v.to_le_bytes()).collect();
            }
            "STEP" => {
                let n: usize = p.next().unwrap().parse().unwrap();
                assert!(n > 0 && n <= 4800);
                let mut b = vec![0; n * 8];
                input.read_exact(&mut b).unwrap();
                let x: Vec<f64> = b.chunks_exact(8).map(|v| f64::from_le_bytes(v.try_into().unwrap())).collect();
                let mut y = vec![0.0; n];
                s.process(&x, &mut y);
                pcm = y.iter().flat_map(|v| v.to_le_bytes()).collect();
            }
            "CONNECT" => { assert!(s.connect(call, remote, &[])); }
            "FLOW" => {
                let at: i64 = p.next().unwrap().parse().unwrap();
                let (now, pending, arq, free, encoded) = s.sweep_flow();
                assert_eq!(at, now, "stale flow request");
                acknowledgement = format!("FLOW {now} {pending} {arq} {free} {admitted} {encoded}\n");
            }
            "SEND" => {
                let data = hex::decode(p.next().unwrap()).unwrap();
                let (_, pending, arq, free, _) = s.sweep_flow();
                assert!(data.len() <= free, "native storage allowance exceeded");
                s.send(&data);
                let (_, after, held, _, _) = s.sweep_flow();
                assert_eq!(after + held, pending + arq + data.len(), "native admission differs");
                admitted += data.len();
            }
            "DISCONNECT" => s.disconnect(),
            "ABORT" => s.abort(),
            "PAYLOAD" => {
                let level: usize = args[10].parse().unwrap();
                // This adapter is single threaded; no concurrent environment readers.
                unsafe { std::env::set_var("HFINTEROP_MATRIX_LEVEL", level.to_string()); }
                s.matrix_payload();
            }
            "PING" => {},
            _ => panic!("bad command"),
        }
        let mut events = format!("{acknowledgement}STATE:idle={}\n", s.idle());
        while let Some(e) = s.pop() {
            events += &match e {
                Report::Host(HostEvent::Data(d)) => format!("DATA:{}\n", hex::encode(&d)),
                other => format!("{other:?}\n"),
            };
        }
        out.write_all(&(events.len() as u32).to_le_bytes()).unwrap();
        out.write_all(events.as_bytes()).unwrap();
        out.write_all(&pcm).unwrap();
        out.flush().unwrap();
    }
}

fn receipt_white() -> &'static [u8] { xara_phy::hf::whitening(xara_phy::hf::level::Bandwidth::Hz500) }
fn receipt_phase_values() -> (&'static [Vec<num_complex::Complex64>], &'static [Vec<num_complex::Complex64>]) {
    (xara_phy::hf::psk_phasors(xara_phy::hf::level::Bandwidth::Hz500), xara_phy::hf::ofdm_phasors(xara_phy::hf::level::Bandwidth::Hz500))
}

fn select_components(data: &str, control: &str, family: &str, donor: &str, out: &std::path::Path) {
    use xara_phy::{keying, hf, dat::parse_hf_dat};
    if data == "builtin" {
        assert_eq!(control, "builtin"); assert_eq!(family, "none");
        std::fs::write(out.join("control-offset.txt"), "0").unwrap(); return;
    }
    let mut d = keying::hf(data);
    d.info.seed_offset = if control == "builtin" {0} else {keying::hf(control).info.seed_offset};
    receipt::variant(&mut d.files, &keying::hf(donor).files, family, |bw, bytes| parse_hf_dat(bw, bytes, true).unwrap());
    let directory = out.join("selected-keying");
    keying::write(&directory, data, &d).unwrap();
    std::fs::write(out.join("control-offset.txt"), d.info.seed_offset.to_string()).unwrap();
    hf::use_2027_tables(&directory).unwrap();
}

fn acquisition_indices(psk: &[u8], ofdm: &[u8]) -> (Vec<Vec<u8>>, Vec<Vec<u8>>) {
    use xara_phy::seq;
    let psk = seq::psk_layout(psk.iter().copied()).iter().map(|r| r.to_vec()).collect();
    let ofdm = seq::ofdm_layout(ofdm.iter().copied()).iter().map(|r| r.to_vec()).collect();
    (psk, ofdm)
}
