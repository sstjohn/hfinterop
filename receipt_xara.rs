// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
// Selected table export and frame production using the linked peer's own APIs.
use std::{fs, path::Path};
use xara_phy::hf::{self, level::{Bandwidth, Record, Waveform}};

type Phasors = [Vec<num_complex::Complex64>];

pub fn export(out: &Path) {
    let rows: Vec<_> = ["500", "2300", "2750"].iter().map(|s| hf::tables(s.parse().unwrap()).to_vec()).collect();
    let (psk, ofdm) = crate::receipt_phase_values();
    export_values(out, &rows, crate::receipt_white(), psk, ofdm);
}

// A complete independent acquisition key, including its encoded header.
#[cfg(feature = "matrix-hooks")]
pub fn acquisition(out: &Path, files: &[(&str, Vec<u8>)],
                   parse: impl Fn(Bandwidth, &[u8]) -> Vec<xara_phy::dat::RecordTables>) {
    let tables: Vec<_> = ["500", "2300", "2750"].iter().enumerate()
        .map(|(i, s)| parse(s.parse().unwrap(), &files[i].1)).collect();
    let phasor = |v: &u8| num_complex::Complex64::from_polar(1.0,
        2.0 * std::f64::consts::PI * f64::from(*v) / 128.0);
    let (p, o) = crate::acquisition_indices(&files[4].1, &files[3].1);
    let psk: Vec<Vec<num_complex::Complex64>> = p.iter()
        .map(|row| row.iter().map(phasor).collect()).collect();
    let ofdm: Vec<Vec<num_complex::Complex64>> = o.iter()
        .map(|row| row.iter().map(phasor).collect()).collect();
    export_values(out, &tables, crate::receipt_white(), &psk, &ofdm);
    hf::matrix_acquisition(tables, psk, ofdm);
}

fn export_values(out: &Path, tables: &[Vec<xara_phy::dat::RecordTables>], white: &[u8], psk: &Phasors, ofdm: &Phasors) {
    let mut fields = Vec::new();
    for (ibw, hz) in [500, 2300, 2750].into_iter().enumerate() {
        let bw: Bandwidth = hz.to_string().parse().unwrap();
        for rec in bw.levels() {
            let slot = rec.index();
            let t = &tables[ibw][slot];
            let l = bw.level(rec);
            let prefix = format!("{hz}/r{slot:02}/");
            fields.push(format!("\"{prefix}channel\":{:?}", t.chan));
            fields.push(format!("\"{prefix}turbo\":{:?}", t.turbo));
            match l.waveform {
                Waveform::Fsk { symbols, .. } => {
                    let n = symbols as usize - 1;
                    let refs: Vec<usize> = t.other[n..n+24].iter().map(|v| *v as usize - 2).collect();
                    let values: Vec<u16> = refs.iter().map(|r| t.other[n+24+2*r+1]).collect();
                    fields.push(format!("\"{prefix}hops\":{:?}", &t.other[..n]));
                    fields.push(format!("\"{prefix}pilot_indices\":{refs:?}"));
                    fields.push(format!("\"{prefix}pilot_values\":{values:?}"));
                }
                _ => {
                    let rows: Vec<_> = t.other[..(l.nc()*l.markers()) as usize].chunks(l.markers() as usize).collect();
                    fields.push(format!("\"{prefix}markers\":{rows:?}"));
                }
            }
        }
    }
    fields.push(format!("\"whitener\":{:?}", &white[..31376]));
    fs::write(out.join("selected-discrete.json"), format!("{{{}}}", fields.join(","))).unwrap();
    for (name, rows) in [("psk", psk), ("ofdm", ofdm)] {
        let bytes: Vec<u8> = rows.iter().flatten().flat_map(|v| [v.re.to_le_bytes(), v.im.to_le_bytes()].concat()).collect();
        fs::write(out.join(format!("{name}.c128le")), bytes).unwrap();
        fs::write(out.join(format!("{name}.shape")), format!("{} {}", rows.len(), rows[0].len())).unwrap();
    }
}

pub fn produce(out: &Path) {
    let mut tables: Vec<_> = ["500", "2300", "2750"].iter().map(|s| hf::tables(s.parse().unwrap()).to_vec()).collect();
    let mut white = crate::receipt_white().to_vec();
    let (p, o) = crate::receipt_phase_values();
    let (mut psk, mut ofdm) = (p.to_vec(), o.to_vec());
    let literal = out.join("literal");
    if literal.is_dir() {
        for (ibw, hz) in [500,2300,2750].into_iter().enumerate() {
            for (slot, t) in tables[ibw].iter_mut().enumerate() {
                for (field, values) in [("channel", &mut t.chan), ("turbo", &mut t.turbo)] {
                    let path = literal.join(format!("{hz}-{slot}-{field}.u32le"));
                    if path.exists() { *values = fs::read(path).unwrap().chunks_exact(4).map(|b| u32::from_le_bytes(b.try_into().unwrap())).collect(); }
                }
                let path = literal.join(format!("{hz}-{slot}-other.u16le"));
                if path.exists() { t.other = fs::read(path).unwrap().chunks_exact(2).map(|b| u16::from_le_bytes(b.try_into().unwrap())).collect(); }
            }
        }
        white = fs::read(literal.join("white.u8")).unwrap();
        for (name, rows) in [("psk", &mut psk), ("ofdm", &mut ofdm)] {
            let bytes = fs::read(literal.join(format!("{name}.c128le"))).unwrap();
            assert_eq!(bytes.len(), rows.len()*rows[0].len()*16);
            for (v, b) in rows.iter_mut().flatten().zip(bytes.chunks_exact(16)) {
                v.re = f64::from_le_bytes(b[..8].try_into().unwrap());
                v.im = f64::from_le_bytes(b[8..].try_into().unwrap());
            }
        }
    }
    export_values(out, &tables, &white, &psk, &ofdm); // Actual selected inputs, before modulation.
    let mut schedule = Vec::new();
    for _ in 0..4 { for lv in 1..=3 { schedule.push((500, lv)); } }
    let repeats: usize = std::env::var("HFINTEROP_FRAMES_PER_LEVEL").unwrap_or("1".into()).parse().unwrap();
    for (bw, top) in [(500,13), (2300,16), (2750,17)] {
        for lv in 1..=top { for _ in 0..repeats { schedule.push((bw,lv)); } }
    }
    let mut rnd = xara_phy::rnd::VbRnd::new();
    let mut bytes = Vec::new();
    let mut frames = Vec::new();
    for (index, (hz, lv)) in schedule.into_iter().enumerate() {
        let bw: Bandwidth = hz.to_string().parse().unwrap();
        let rec = Record::new(lv).unwrap();
        let l = bw.level(rec);
        let payload: Vec<u8> = vec![72, 70, (index >> 8) as u8, index as u8, lv as u8];
        let frame = hf::frame::build_frame(l.frame_bytes() as usize, &payload,
            hf::frame::Control {reply:0, compressed:false, hint:0}, None, 0);
        frames.push(format!("{{\"bw\":{hz},\"level\":{lv},\"frame\":{:?}}}", frame));
        let t = &tables[[500,2300,2750].iter().position(|v| *v == hz).unwrap()][rec.index()];
        let mut bits = xara_phy::fec::frame_bits(&frame, l.k as usize);
        xara_phy::fec::whiten(&mut bits, &white);
        let coded = xara_phy::fec::interleave(&xara_phy::fec::turbo_encode(&bits, &t.turbo, l.puncture_period(), l.n() as usize), &t.chan);
        let txs = [coded];
        let rand = &mut |n| rnd.draw(n);
        let pcm = match l.waveform {
            Waveform::Fsk { .. } => hf::fsk::modulate(l, &t.other, &txs, rand),
            Waveform::Psk { .. } => hf::psk::modulate(l, &t.other, &psk, &txs, rand),
            Waveform::Ofdm { .. } => hf::ofdm::modulate(l, &t.other, &ofdm, &txs, rand),
        };
        let rms = (pcm.iter().map(|v| v*v).sum::<f64>() / pcm.len() as f64).sqrt();
        bytes.extend(vec![0u8; 48000*8]);
        bytes.extend(pcm.iter().flat_map(|v| (v * 0.12 / rms).to_le_bytes()));
    }
    bytes.extend(vec![0u8; 48000*8]);
    fs::write(out.join("audio.f64le"), bytes).unwrap();
    fs::write(out.join("frames.json"), format!("[{}]", frames.join(","))).unwrap();
}

// File encoding only; all table values come from the peer's native generator.
pub fn serialize(tables: &[xara_phy::dat::RecordTables]) -> Vec<u8> {
    let mut out = Vec::new();
    for t in tables {
        for p in [&t.turbo, &t.chan] {
            for v in p {
                let bytes = v.to_be_bytes();
                out.extend_from_slice(&bytes[if p.len() > 65536 {1} else {2}..]);
            }
        }
        out.extend(t.other.iter().flat_map(|v| v.to_be_bytes()));
    }
    let crc = xara_phy::crc::crc16_genibus(&out[..out.len()-1]);
    out.extend(crc.to_be_bytes());
    out
}

pub fn variant(files: &mut [(&str, Vec<u8>)], donor: &[(&str, Vec<u8>)], family: &str,
               parse: impl Fn(Bandwidth, &[u8]) -> Vec<xara_phy::dat::RecordTables>) {
    if family == "none" { return; }
    assert!(family != "whitener", "whitening-only station selection is not applicable");
    for (i, (name, bytes)) in files.iter_mut().enumerate() {
        let other = &donor.iter().find(|(n,_)| n == name).unwrap().1;
        if (*name == "Mod1.dat" && family == "ofdm") || (*name == "Mod2.dat" && family == "psk") {
            *bytes = other.clone();
        } else if i < 3 && ["channel", "turbo", "hops", "pilot-values", "markers"].contains(&family) {
            let bw: Bandwidth = ["500", "2300", "2750"][i].parse().unwrap();
            let mut rows = parse(bw, bytes);
            let d = parse(bw, other);
            for (slot, (t, dt)) in rows.iter_mut().zip(d).enumerate() {
                // Includes only scheduled data records, never CQ/control records.
                if slot >= bw.top_level().get() { continue; }
                let fsk = slot < if i == 0 {3} else {4};
                match family {
                    "channel" => t.chan = dt.chan,
                    "turbo" => t.turbo = dt.turbo,
                    "hops" if fsk => {
                        let n = (t.other.len()-24)/3;
                        t.other[..n].copy_from_slice(&dt.other[..n]);
                    },
                    "pilot-values" if fsk => {
                        let n = (t.other.len()-24)/3;
                        t.other[n+24..].copy_from_slice(&dt.other[n+24..]);
                    },
                    "markers" if !fsk => t.other = dt.other,
                    _ => (),
                }
            }
            *bytes = serialize(&rows);
        }
    }
}
