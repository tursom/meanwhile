//! Read bundled test fixtures with the public, in-process MW APIs. No installed
//! mwc binary, generated JSON or Python environment is required for these tests.
use meanwhile_blueprint::{mw, package, BlueprintDoc};
use std::{fs, path::Path};

pub fn load(dir: &Path) -> BlueprintDoc {
    let manifest = dir.join("pack.toml");
    let doc = if manifest.exists() {
        assert!(!dir.join("blueprint.yaml").exists());
        let header = package::parse_header(&fs::read_to_string(&manifest).unwrap())
            .unwrap_or_else(|e| panic!("{}:{e}", manifest.display()));
        let members: Vec<_> = fs::read_dir(dir)
            .unwrap()
            .map(Result::unwrap)
            .filter(|entry| entry.path().extension().is_some_and(|s| s == "mw"))
            .map(|entry| {
                assert!(entry.file_type().unwrap().is_file());
                (
                    entry.file_name().into_string().unwrap(),
                    fs::read_to_string(entry.path()).unwrap(),
                )
            })
            .collect();
        let inputs: Vec<_> = members
            .iter()
            .map(|(n, s)| (n.as_str(), s.as_str()))
            .collect();
        mw::parse_package(&header, &inputs)
    } else {
        mw::parse(&fs::read_to_string(dir.join("blueprint.mw")).unwrap())
    };
    doc.unwrap_or_else(|e| panic!("{}:{e}", dir.display()))
        .blueprint()
        .unwrap()
}
