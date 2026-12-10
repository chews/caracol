//! Records the reviewed rullama-framework commit (the `rev` of rullama-engine
//! in Cargo.toml) and sets the dylib's install name.

// Keep equal to the `rev` in Cargo.toml and RULLAMA_COMMIT in deps.conf.
const ENGINE_COMMIT: &str = "30458c1cd77e7252407f8aba03e7b0c8094d843d";

fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    println!("cargo:rustc-env=CARACOL_ENGINE_COMMIT={ENGINE_COMMIT}");
    // Otherwise the install name is the absolute path in the target folder.
    println!("cargo:rustc-cdylib-link-arg=-Wl,-install_name,@rpath/libcaracol_llm.dylib");
}
