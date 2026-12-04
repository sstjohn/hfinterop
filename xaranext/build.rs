// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
use std::{env, fs, path::PathBuf};

fn main() {
    let root = PathBuf::from(env::var("HFMODEM_INTEROP_XARANEXT_SOURCE")
        .expect("setup supplies the verified source root"));
    let log = root.join("crates/xara/src/log.rs");
    let mut modules = format!("#[macro_use]\n#[path = {:?}]\npub mod log;\n", log);
    for (name, source) in [("cli", "cli.rs"), ("keying", "keying.rs"),
                           ("station", "station/mod.rs")] {
        let path = root.join("crates/xara/src").join(source);
        assert!(path.is_file(), "missing upstream module");
        modules += &format!("#[path = {:?}]\npub mod {};\n", path, name);
    }
    fs::write(PathBuf::from(env::var_os("OUT_DIR").unwrap()).join("modules.rs"), modules).unwrap();
    println!("cargo:rerun-if-env-changed=HFMODEM_INTEROP_XARANEXT_SOURCE");
}
