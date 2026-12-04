// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
// The upstream keygen uses xara::cli and xara::keying. Link those unchanged
// modules and the station API without linking the device-facing application.
include!(concat!(env!("OUT_DIR"), "/modules.rs"));
pub const DEFAULT_ADDR: &str = "127.0.0.1";
