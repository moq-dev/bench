fn main() {
    println!("cargo:rerun-if-changed=codecs.c");
    println!("cargo:rerun-if-changed=Cargo.lock");
    let lock = std::fs::read_to_string("Cargo.lock").unwrap();
    for name in ["str0m", "neteq", "ropus"] {
        let package = format!("name = \"{name}\"\nversion = \"");
        let mut versions = lock.split("[[package]]").filter_map(|p| {
            p.trim()
                .strip_prefix(&package)?
                .split_once('"')
                .map(|v| v.0)
        });
        let version = versions.next().unwrap();
        println!("cargo:rustc-env={}_VERSION={version}", name.to_uppercase());
        assert!(versions.next().is_none());
    }
    let mut build = cc::Build::new();
    println!(
        "cargo:rustc-link-search=native={}",
        std::env::var("OUT_DIR").unwrap()
    );
    println!("cargo:rustc-link-lib=static=codecs");
    for lib in ["x264", "libavcodec", "libavutil", "opus"] {
        let info = pkg_config::probe_library(lib).unwrap();
        build.includes(info.include_paths);
    }
    build
        .cargo_metadata(false)
        .file("codecs.c")
        .compile("codecs");
}
