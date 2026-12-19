use super::*;
use meanwhile_blueprint::mw::Document;
use serde_json::json;
use std::fs;
use tempfile::tempdir;

fn file(root: &Path, name: &str, text: &str) -> String {
    let path = root.join(name);
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(&path, text).unwrap();
    uri::from_path(&path)
}

fn open(ws: &mut Workspace, files: &[(&str, &str)]) {
    ws.refresh(
        &files
            .iter()
            .map(|(k, v)| (k.to_string(), v.to_string()))
            .collect(),
    );
}

fn workspace(root: &Path) -> Workspace {
    Workspace::new(&json!([{"uri":uri::from_path(root)}]))
}

fn passes(ws: &Workspace, uri: &str) {
    assert_eq!(ws.check(uri), vec![]);
}

#[test]
fn exact_mixed_diamond_in_source_order_and_only_declared_edges() {
    let dir = tempdir().unwrap();
    let root = dir.path();
    let current = uri::from_path(&root.join("draft.mw"));
    let a = file(
        root,
        "custom/group/not_a/blueprint.mw",
        "pack demo.a @1 use base @2",
    );
    let b = file(root, "custom/group/b/blueprint.yaml", "format: meanwhile.blueprint/2\npack: {id: b, version: 1}\nrequires: [{id: base, version: 2}]");
    let base = file(
        root,
        "辅助.json",
        r#"{"format":"meanwhile.blueprint/2","pack":{"id":"base","version":2}}"#,
    );
    file(
        root,
        "older.yml",
        "format: meanwhile.blueprint/2\npack: {id: base, version: 1}",
    );
    file(
        root,
        "custom/g/unused/blueprint.mw",
        "pack unused @1 use unknown @1 action bad(",
    );
    file(root, "custom/g/d/extra/blueprint.mw", "pack base @2");
    let mut ws = Workspace::new(&json!([{
        "uri":uri::from_path(root), "packRoots":["custom", "./custom"],
        "dependencyFiles":["辅助.json", "older.yml", "custom/group/not_a/blueprint.mw"]
    }]));
    let text = "pack current @1 use demo.a @1 use b @1";
    open(&mut ws, &[(&current, text)]);
    passes(&ws, &current);
    assert_eq!(
        ws.visible(&current).iter().map(|x| x.0).collect::<Vec<_>>(),
        [current.as_str(), &a, &base, &b]
    );
    assert_eq!(
        ws.packages(&current),
        [
            ("b".into(), 1),
            ("base".into(), 1),
            ("base".into(), 2),
            ("demo.a".into(), 1),
            ("unused".into(), 1)
        ]
    );

    open(
        &mut ws,
        &[
            (&current, text),
            (&base, r#"{"pack":{"id":"base","version":2}}"#),
        ],
    );
    let errors = ws.check(&current);
    assert_eq!(errors[0].0, base);
    assert_eq!((errors[0].1, errors[0].2), (0, 0));
    assert!(errors[0].3.contains("file-level"));
    assert_eq!(errors[1].0, current);
    assert_eq!(errors[1].1, text.find("demo.a").unwrap());
    open(&mut ws, &[(&current, text)]);
    passes(&ws, &current);
}

#[test]
fn original_documents_match_compiler_and_route_errors_to_the_root_import() {
    let dir = tempdir().unwrap();
    let root = dir.path();
    let base = "pack demo.base @1 fn positive(value:int) -> bool { return value > 0 }";
    let mid = "pack mid @1 use demo.base @1\nfn ok() -> bool { return demo.base::positive(1) }";
    let text = "// 😺 中文\r\npack top @1\r\nuse mid @1";
    let dep = file(root, "packs/g/base/blueprint.mw", base);
    let caller = file(root, "packs/g/caller/blueprint.mw", mid);
    let current = uri::from_path(&root.join("current.mw"));
    let mut ws = workspace(root);
    open(&mut ws, &[(&current, text)]);
    passes(&ws, &current);
    let edited = base.replace("value:int", "value:int, extra:int");
    open(&mut ws, &[(&current, text), (&dep, &edited)]);
    let docs = [&edited, mid, text].map(|s| Document::from_source(s, "mw").unwrap());
    let (index, error) = meanwhile_compiler::compile_mw(&docs).unwrap_err();
    assert_eq!(index, 1);
    let issues = ws.check(&current);
    assert_eq!(
        issues[0],
        (
            caller.clone(),
            error.span.start,
            error.span.end,
            error.message
        )
    );
    assert!(issues[0].3.contains("expects 2 arguments"));
    assert_eq!(issues[1].0, current);
    assert_eq!(&text[issues[1].1..issues[1].2], "mid");
    assert!(issues[1].3.contains(&caller));
    open(&mut ws, &[(&current, text)]);
    passes(&ws, &current);
}

#[test]
fn unfinished_bodies_preserve_only_real_imports_and_never_pass() {
    let dir = tempdir().unwrap();
    let root = dir.path();
    let mut ws = workspace(root);
    let current = uri::from_path(&root.join("draft.mw"));
    let dep = uri::from_path(&root.join("packs/new/pkg/blueprint.mw"));
    let other = file(root, "packs/new/other/blueprint.mw", "pack fake @1");
    let broken = "pack demo.y @1 fn p() -> str { return 'use fake @1";
    let text = "pack x @1 // use fake @1\nuse demo . y @ 1\nuse missing @2\n action A(";
    open(&mut ws, &[(&current, text), (&dep, broken)]);
    assert_eq!(ws.visible(&current), [(&*current, text), (&*dep, broken)]);
    assert!(!ws.check(&current).is_empty());
    let valid = "pack x @1 use demo.y @1";
    open(&mut ws, &[(&current, valid), (&dep, broken)]);
    let issues = ws.check(&current);
    assert_eq!(issues[0].0, dep);
    assert_eq!(issues[0].1, broken.find('\'').unwrap());
    assert_eq!(issues[1].1, valid.find("demo.y").unwrap());
    assert!(!issues[1].3.contains(&other));
    open(&mut ws, &[(&current, valid)]);
    assert!(ws.check(&current)[0].3.contains("missing dependency"));
}

#[test]
fn refresh_rebuilds_missing_renamed_and_deleted_edges_without_stale_headers() {
    let dir = tempdir().unwrap();
    let root = dir.path();
    let mut ws = workspace(root);
    let current = uri::from_path(&root.join("draft.mw"));
    let text = "pack x @1 use y @1";
    let buffers = BTreeMap::from([(current.clone(), text.into())]);
    ws.refresh(&buffers);
    assert!(ws.check(&current)[0].3.contains("y@1"));
    let dep = file(root, "packs/g/a/blueprint.mw", "pack y @1");
    assert_eq!(ws.visible(&current).len(), 1); // same snapshot
    ws.refresh(&buffers);
    passes(&ws, &current);
    let path = uri::to_path(&dep).unwrap();
    fs::write(&path, "pack z @1").unwrap();
    ws.refresh(&buffers);
    assert_eq!(ws.packages(&current), [("z".into(), 1)]);
    assert!(ws.check(&current)[0].3.contains("missing dependency"));
    open(&mut ws, &[(&current, text), (&dep, "pack y @1")]);
    passes(&ws, &current);
    fs::remove_file(path).unwrap();
    ws.refresh(&buffers);
    assert!(ws.packages(&current).is_empty());
}

#[test]
fn duplicate_candidates_and_dual_sources_do_not_poison_unrelated_checks() {
    let dir = tempdir().unwrap();
    let root = dir.path();
    let current = uri::from_path(&root.join("draft.mw"));
    let one = file(root, "packs/g/one/blueprint.mw", "pack duplicate @1");
    let two = file(root, "packs/g/two/blueprint.mw", "pack duplicate @1");
    let invalid = file(root, "packs/g/invalid/blueprint.mw", "");
    fs::write(uri::to_path(&invalid).unwrap(), [0xff]).unwrap();
    let mw = file(root, "packs/g/both/blueprint.mw", "pack dual @1");
    let yaml = uri::from_path(&root.join("packs/g/both/blueprint.yaml"));
    let mut ws = workspace(root);
    open(
        &mut ws,
        &[
            (&current, "pack top @1 use duplicate @1"),
            (&yaml, "broken yaml"),
        ],
    );
    let message = &ws.check(&current)[0].3;
    assert!(message.contains("ambiguous") && message.contains(&one) && message.contains(&two));
    assert_eq!(ws.visible(&current).len(), 1);
    assert!(ws.packages(&current).is_empty());
    assert!(ws.check(&invalid)[0].3.contains("UTF-8"));
    assert!(ws.check(&mw)[0].3.contains("cannot contain both"));
    open(
        &mut ws,
        &[
            (&current, "pack top @1 use dual @1"),
            (&yaml, "pack: {id: dual, version: 1}"),
        ],
    );
    assert!(ws.check(&current)[0].3.contains("cannot contain both"));
    open(
        &mut ws,
        &[(&current, "pack top @1"), (&yaml, "broken yaml")],
    );
    passes(&ws, &current);
}

#[test]
fn cycles_mismatches_and_missing_transitive_imports_report_the_chain() {
    let dir = tempdir().unwrap();
    let root = dir.path();
    let current = uri::from_path(&root.join("draft.mw"));
    let a = file(root, "packs/g/a/blueprint.mw", "pack a @1 use root @1");
    let text = "pack root @1 use a @1";
    let mut ws = workspace(root);
    for (dep, message) in [
        ("root @1", "cyclic dependency"),
        ("root @2", "version conflict"),
        ("gone @1", "missing dependency"),
    ] {
        open(
            &mut ws,
            &[(&current, text), (&a, &format!("pack a @1 use {dep}"))],
        );
        let issues = ws.check(&current);
        assert_eq!(issues[0].0, a);
        assert!(issues[0].3.contains(message) && issues[0].3.contains("root@1 -> a@1 ->"));
        assert_eq!(issues[1].0, current);
        assert_eq!(issues[1].1, text.find("a @1").unwrap());
    }
}

#[test]
fn nested_and_standalone_buffers_do_not_leak_candidates() {
    let dir = tempdir().unwrap();
    let root = dir.path();
    let inner = root.join("inner");
    let dep = file(root, "inner/packs/g/b/blueprint.mw", "pack child @1");
    file(root, "packs/g/b/blueprint.mw", "pack parent @1");
    let top = uri::from_path(&root.join("main.mw"));
    let nested = uri::from_path(&inner.join("main.mw"));
    let unlisted = uri::from_path(&root.join("not_a_dependency.mw"));
    let mut ws = Workspace::new(&json!([
        {"uri":uri::from_path(root), "packRoots":["packs", "inner/packs"], "dependencyFiles":[dep]},
        {"uri":uri::from_path(&inner), "dependencyFiles":["../packs/g/b/blueprint.mw"]}
    ]));
    let text = "pack x @1 use child @1";
    open(
        &mut ws,
        &[(&top, text), (&nested, text), (&unlisted, "pack child @1")],
    );
    assert_eq!(ws.packages(&top), [("parent".into(), 1)]);
    assert_eq!(ws.packages(&nested), [("child".into(), 1)]);
    assert_eq!(ws.visible(&top).len(), 1);
    passes(&ws, &nested);
    let mut standalone = Workspace::default();
    open(&mut standalone, &[(&top, text), (&dep, "pack child @1")]);
    assert_eq!(standalone.visible(&top), [(&*top, text)]);
    assert!(standalone.check(&top)[0].3.contains("dependencyFiles"));
}

#[cfg(unix)]
#[test]
fn escaping_symlinks_are_not_read_or_indexed_even_with_overlays() {
    use std::os::unix::fs::symlink;
    let dir = tempdir().unwrap();
    let root = dir.path().join("inside");
    let outside = dir.path().join("outside");
    file(&outside, "g/a/blueprint.mw", "pack outside @1");
    fs::create_dir_all(root.join("packs/g")).unwrap();
    symlink(&outside, root.join("linked")).unwrap();
    symlink(outside.join("g/a"), root.join("packs/g/a")).unwrap();
    let mut ws = Workspace::new(
        &json!([{"uri":uri::from_path(&root), "packRoots":["linked", "packs"],
        "dependencyFiles":["linked/g/a/blueprint.mw", "../outside/g/a/blueprint.mw"]}]),
    );
    let current = uri::from_path(&root.join("main.mw"));
    let link = uri::from_path(&root.join("linked/g/a/blueprint.mw"));
    open(
        &mut ws,
        &[
            (&current, "pack x @1 use outside @1"),
            (&link, "pack outside @1"),
        ],
    );
    assert!(ws.packages(&current).is_empty());
    assert!(ws.check(&current)[0].3.contains("missing dependency"));
}

#[test]
fn a_partial_catalog_is_never_a_success() {
    let dir = tempdir().unwrap();
    let root = dir.path();
    let current = uri::from_path(&root.join("main.mw"));
    let mut ws = workspace(root);
    file(root, "packs/g/a/blueprint.mw", "pack a @1");
    let big = uri::from_path(&root.join("packs/g/large/blueprint.mw"));
    let text = "pack x @1 use a @1";
    open(
        &mut ws,
        &[(&current, text), (&big, &" ".repeat((1 << 20) + 1))],
    );
    assert!(ws.check(&current)[0].3.contains("incomplete package index"));
    assert!(ws.packages(&current).is_empty());
    assert_eq!(ws.visible(&current).len(), 1);
    open(&mut ws, &[(&current, text)]);
    passes(&ws, &current);
}

#[test]
fn limit_deep_dependency_chains_even_if_all_inputs_are_valid() {
    let dir = tempdir().unwrap();
    let root = dir.path();
    let mut ws = workspace(root);
    let current = uri::from_path(&root.join("main.mw"));
    let mut buffers = BTreeMap::from([(current.clone(), "pack top @1 use p0 @1".to_owned())]);
    for i in 0..65 {
        let path = root.join(format!("packs/g/p{i}/blueprint.mw"));
        let mut source = format!("pack p{i} @1");
        if i < 64 {
            source.push_str(&format!(" use p{} @1", i + 1));
        }
        buffers.insert(uri::from_path(&path), source);
    }
    ws.refresh(&buffers);
    assert!(ws.check(&current)[0].3.contains("traversal limit"));
}

#[test]
fn bound_the_whole_folder_not_just_individual_files() {
    let dir = tempdir().unwrap();
    let root = dir.path();
    let mut ws = workspace(root);
    let current = uri::from_path(&root.join("main.mw"));
    let large = "]".repeat(MAX_FILE);
    for i in 0..5 {
        file(root, &format!("packs/g/{i}/blueprint.yaml"), &large);
    }
    open(&mut ws, &[(&current, "pack x @1")]);
    assert!(ws.check(&current)[0].3.contains("total source byte limit"));
}

#[test]
fn count_unsaved_files_against_the_discovery_limit() {
    let dir = tempdir().unwrap();
    let root = dir.path();
    let current = uri::from_path(&root.join("main.mw"));
    let mut ws = workspace(root);
    let mut buffers = BTreeMap::from([(current.clone(), "pack x @1".to_owned())]);
    for i in 0..1025 {
        let uri = uri::from_path(&root.join(format!("packs/g/{i}/blueprint.mw")));
        buffers.insert(uri, format!("pack p{i} @1"));
    }
    ws.refresh(&buffers);
    assert!(ws.check(&current)[0].3.contains("file count limit"));
}
