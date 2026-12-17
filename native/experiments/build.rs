use std::{env, fs, io, path::Path, process::Command};

fn copy_tree(from: &Path, to: &Path) -> io::Result<()> {
    fs::create_dir_all(to)?;
    for entry in fs::read_dir(from)? {
        let entry = entry?;
        let dest = to.join(entry.file_name());
        if entry.file_type()?.is_dir() {
            copy_tree(&entry.path(), &dest)?;
        } else {
            fs::copy(entry.path(), dest)?;
        }
    }
    Ok(())
}

fn main() -> io::Result<()> {
    let out = env::var_os("OUT_DIR").unwrap();
    let out = Path::new(&out);
    let src = out.join("native/src");
    if src.exists() {
        fs::remove_dir_all(&src)?;
    }
    for path in ["../src", "journal", "recall", "hooks.patch"] {
        println!("cargo:rerun-if-changed={path}");
    }
    copy_tree(Path::new("../src"), &src)?;
    for module in ["journal", "recall"] {
        copy_tree(Path::new(module), &src.join(module))?;
    }
    // Preserve relative include_str! paths used by the legacy crate.
    let schema = "engine/domains/communication_facets.json";
    if Path::new("../..").join(schema).exists() {
        println!("cargo:rerun-if-changed=../../{schema}");
        fs::create_dir_all(out.join("engine/domains"))?;
        fs::copy(Path::new("../..").join(schema), out.join(schema))?;
    }
    // include! accepts items, not an inner crate doc comment.
    let root = src.join("lib.rs");
    fs::write(&root, fs::read_to_string(&root)?.replacen("//!", "//", 1))?;
    let status = Command::new("patch")
        .current_dir(src)
        .args(["-p1", "-F0", "-f", "-i"])
        .arg(env::current_dir()?.join("hooks.patch"))
        .status()?;
    assert!(status.success(), "experimental hooks no longer match v1");
    Ok(())
}
