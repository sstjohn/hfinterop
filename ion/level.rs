// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
pub fn calibrated(mut pcm: Vec<f32>) -> Vec<f32> {
    let active = pcm.iter().filter(|&&x| x != 0.0).count();
    assert!(active > 0 && pcm.iter().all(|x| x.is_finite()));
    let power = pcm.iter().map(|&x| (x as f64).powi(2)).sum::<f64>() / active as f64;
    let gain = 0.12 / power.sqrt();
    for x in &mut pcm {
        *x = (*x as f64 * gain) as f32;
        assert!(x.abs() < 1.0);
    }
    pcm
}
