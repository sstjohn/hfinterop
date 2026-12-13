// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
impl Acq {
    pub fn hfinterop_tx_end(&self) -> (u64, Option<u64>) {
        (self.clock, self.last_tx_end)
    }
}
