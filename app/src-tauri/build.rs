fn main() {
    // Developer builds bake their default VM target (see engine.rs, BAKED_DEV_TARGET).
    println!("cargo:rerun-if-env-changed=GROUNDER_VOICE_DEV_TARGET");
    tauri_build::build()
}
