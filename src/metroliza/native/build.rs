use std::fs;

fn main() {
    // Cargo runs this shared build script from the root of each extension crate.
    const VERSION_SOURCE: &str = "../../app/version.py";
    println!("cargo:rerun-if-changed={VERSION_SOURCE}");
    println!("cargo:rerun-if-changed=../build.rs");
    let source = fs::read_to_string(VERSION_SOURCE).expect("read app/version.py");
    let literal = source
        .lines()
        .filter_map(|line| line.split_once('='))
        .find_map(|(name, value)| (name.trim_end() == "RELEASE_VERSION").then(|| value.trim()))
        .expect("app/version.py must define RELEASE_VERSION");
    let quote = literal
        .chars()
        .next()
        .filter(|ch| matches!(ch, '\'' | '"'))
        .expect("RELEASE_VERSION must be a quoted string literal");
    let version = literal
        .strip_prefix(quote)
        .and_then(|value| value.strip_suffix(quote))
        .filter(|value| !value.is_empty())
        .expect("RELEASE_VERSION must be a nonempty string literal");
    println!("cargo:rustc-env=METROLIZA_NATIVE_PRODUCT_VERSION={version}");
}
