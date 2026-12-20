//! End-to-end tests across a real stdio process; no editor or live workspace.
use lsp_server::{Message, Notification, Request};
use serde_json::{json, Value};
use std::{
    fs,
    io::BufReader,
    path::Path,
    process::{Child, Command, Stdio},
    sync::mpsc::{channel, Receiver},
    thread,
    time::Duration,
};
use url::Url;

struct Client {
    child: Child,
    messages: Receiver<Message>,
    next_id: i32,
    notifications: Vec<Notification>,
}

impl Drop for Client {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn uri(path: &Path) -> String {
    Url::from_file_path(path).unwrap().into()
}

impl Client {
    fn start(root: &Path) -> Self {
        let mut child = Command::new(env!("CARGO_BIN_EXE_mw-lsp"))
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        let mut reader = BufReader::new(child.stdout.take().unwrap());
        let (sender, messages) = channel();
        thread::spawn(move || {
            while let Some(msg) = Message::read(&mut reader).unwrap() {
                if sender.send(msg).is_err() {
                    break;
                }
            }
        });
        let mut client = Self {
            child,
            messages,
            next_id: 0,
            notifications: vec![],
        };
        let result = client.request(
            "initialize",
            json!({"capabilities":{}, "initializationOptions":{
                "folders":[{"uri":uri(root),"packRoots":["packs"],"dependencyFiles":[]}]
            }}),
        );
        assert_eq!(result["capabilities"]["positionEncoding"], "utf-16");
        client.notify("initialized", json!({}));
        client
    }

    fn send(&mut self, msg: impl Into<Message>) {
        msg.into()
            .write(self.child.stdin.as_mut().unwrap())
            .unwrap();
    }

    fn recv(&self) -> Message {
        self.messages
            .recv_timeout(Duration::from_secs(10))
            .expect("no server response")
    }

    fn request(&mut self, method: &str, params: Value) -> Value {
        self.next_id += 1;
        self.send(Request::new(self.next_id.into(), method.into(), params));
        loop {
            match self.recv() {
                Message::Notification(n) => self.notifications.push(n),
                Message::Response(r) => {
                    assert_eq!(r.id, self.next_id.into());
                    assert!(r.error.is_none(), "{:?}", r.error);
                    return r.result.unwrap_or(Value::Null);
                }
                _ => panic!("unexpected server request"),
            }
        }
    }

    fn notify(&mut self, method: &str, params: Value) {
        self.send(Notification::new(method.into(), params));
    }

    fn open(&mut self, file: &str, text: &str) {
        let language = if file.ends_with("/pack.toml") {
            "toml"
        } else {
            "meanwhile-mw"
        };
        self.notify(
            "textDocument/didOpen",
            json!({"textDocument":{"uri":file,"version":1,"languageId":language,"text":text}}),
        );
    }

    fn edit(&mut self, file: &str, version: i32, text: &str) {
        self.notify(
            "textDocument/didChange",
            json!({"textDocument":{"uri":file,"version":version},"contentChanges":[{"text":text}]}),
        );
    }

    fn check(&mut self, file: &str) -> String {
        self.request(
            "workspace/executeCommand",
            json!({"command":"meanwhile.checkCurrent","arguments":[file]}),
        )
        .as_str()
        .unwrap()
        .into()
    }

    fn diagnostics(&self, file: &str) -> &Value {
        &self
            .notifications
            .iter()
            .rev()
            .find(|n| n.method == "textDocument/publishDiagnostics" && n.params["uri"] == file)
            .unwrap()
            .params
    }

    fn feature(&mut self, method: &str, file: &str, prefix: &str) -> Value {
        let line = prefix.matches('\n').count();
        let character = prefix.rsplit('\n').next().unwrap().encode_utf16().count();
        self.request(
            &format!("textDocument/{method}"),
            json!({"textDocument":{"uri":file},"position":{"line":line,"character":character}}),
        )
    }

    fn shutdown(&mut self) {
        self.request("shutdown", Value::Null);
        self.notify("exit", Value::Null);
        assert!(self.child.wait().unwrap().success());
    }
}

#[test]
fn initialize_uses_member_order_not_open_or_snapshot_order() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    fs::write(root.join("pack.toml"), "[package]\nname='rooms'\nversion=1").unwrap();
    let first = root.join("a.mw");
    let middle = root.join("b.mw");
    let last = root.join("c.mw");
    let seed = "component Route on edge {}\nnode entry {}";
    let body = "node hall {}\nedge door from entry to hall { Route {} }";
    fs::write(&first, seed).unwrap();
    fs::write(&middle, body).unwrap();
    fs::write(&last, "node exit {}").unwrap();
    let mut c = Client::start(root);
    let file = uri(&middle);
    c.open(&file, body);
    let status = c.check(&file);
    assert!(status.contains("检查通过"), "{status}");
    let prefix = "node hall {}\nedge door from ";
    let def = c.feature("definition", &file, prefix);
    assert_eq!(def["uri"], uri(&first));
    assert_eq!(def["range"]["start"], json!({"line":1,"character":5}));
    let items = c.feature("completion", &file, prefix);
    let offers = |name: &str| items.as_array().unwrap().iter().any(|i| i["label"] == name);
    assert!(offers("entry") && offers("hall"));
    assert!(!offers("door") && !offers("exit"));
    c.edit(&file, 2, &body.replace("entry", "exit"));
    assert!(c.feature("definition", &file, prefix).is_null());
    assert!(c.check(&file).contains("未通过"));
    c.open(&uri(&first), &seed.replace("entry", "gate"));
    c.edit(&file, 3, &body.replace("entry", "gate"));
    assert_eq!(c.feature("definition", &file, prefix)["uri"], uri(&first));
    assert!(c.check(&file).contains("检查通过"));
    c.shutdown();
}

#[test]
fn manifest_members_navigate_local_and_external_packages_without_merging_outlines() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let lib = root.join("packs/tools/lib");
    fs::create_dir_all(&lib).unwrap();
    fs::write(
        lib.join("pack.toml"),
        "[package]\nname='demo.math'\nversion=2",
    )
    .unwrap();
    fs::write(lib.join("a.mw"), "fn other() -> int { return 0 }").unwrap();
    fs::write(
        lib.join("运算.mw"),
        "// 😺\nfn double(n: int) -> int { return n + n }",
    )
    .unwrap();
    let manifest = uri(&root.join("pack.toml"));
    let header = "[package]\nname='app'\nversion=1\n[dependencies]\n\"demo.math\" = 2";
    let member = uri(&root.join("a.mw"));
    let models = uri(&root.join("模型.mw"));
    let methods = uri(&root.join("methods.mw"));
    let model = "// 😺 中文\r\ncomponent 钱包 on node { 余额: int }";
    let method =
        "fn amount() on 钱包 -> int { return self:钱包.余额 }\nfn 本地(v: int) -> int { return v }";
    let body = "fn 读取(n: node) -> int { return 本地(demo.math::double(n:钱包.amount())) }";
    let mut c = Client::start(root);
    c.open(&manifest, header);
    c.open(&member, body);
    c.open(&models, model);
    c.open(&methods, method);
    let status = c.check(&member);
    assert!(
        status.contains("检查通过") && status.contains("7 个文件"),
        "{status}"
    );
    assert_eq!(c.check(&manifest), status);
    let symbols = c.feature("documentSymbol", &member, "");
    assert_eq!(symbols.as_array().unwrap().len(), 1);
    assert_eq!(symbols[0]["name"], "读取");
    for (name, target, line) in [
        ("钱包", models.clone(), 1),
        ("amount", methods.clone(), 0),
        ("本地", methods.clone(), 1),
        ("double", uri(&lib.join("运算.mw")), 1),
        ("math", uri(&lib.join("pack.toml")), 1),
    ] {
        let def = c.feature("definition", &member, &body[..body.find(name).unwrap()]);
        assert_eq!(def["uri"], target, "{name}: {def}");
        assert_eq!(def["range"]["start"]["line"], line);
    }
    let def = c.feature(
        "definition",
        &manifest,
        &header[..header.find("math").unwrap()],
    );
    assert_eq!(def["uri"], uri(&lib.join("pack.toml")));
    let hover = c.feature("hover", &member, &body[..body.find("本地").unwrap()]);
    assert!(hover["contents"]["value"]
        .as_str()
        .unwrap()
        .contains("app @1"));
    let sig = c.feature(
        "signatureHelp",
        &member,
        &body[..body.find("demo").unwrap()],
    );
    assert_eq!(sig["signatures"][0]["parameters"][0]["label"], "v: int");
    for (i, (suffix, expected, forbidden)) in [
        ("", "fn", "pack"),
        (
            "fn test(n: node) -> int { return n:钱包.",
            "amount",
            "double",
        ),
        ("fn test() -> int { return ", "本地", "other"),
        ("fn test() -> int { return demo.math::", "double", "本地"),
    ]
    .into_iter()
    .enumerate()
    {
        c.edit(&member, i as i32 + 2, suffix);
        let result = c.feature("completion", &member, suffix);
        let labels: Vec<_> = result
            .as_array()
            .unwrap()
            .iter()
            .map(|s| s["label"].as_str().unwrap())
            .collect();
        assert!(
            labels.contains(&expected) && !labels.contains(&forbidden),
            "{suffix}: {labels:?}"
        );
    }
    c.edit(&member, 10, body);
    // A compiler error in a call (not a parser error) must use the caller's
    // coordinates, not the header, callee or current command target.
    let math = uri(&lib.join("运算.mw"));
    c.open(&math, "fn double(n: int, y: int) -> int { return n + y }");
    assert!(c.check(&models).contains("expects 2 arguments"));
    assert_eq!(c.diagnostics(&manifest)["diagnostics"], json!([]));
    let call = &c.diagnostics(&member)["diagnostics"][0];
    assert_eq!(
        call["range"]["start"]["character"],
        body[..body.find("demo").unwrap()].encode_utf16().count()
    );
    c.notify(
        "textDocument/didClose",
        json!({"textDocument":{"uri":math}}),
    );
    c.edit(&manifest, 2, header.split("[dependencies]").next().unwrap());
    assert!(c
        .feature("definition", &member, &body[..body.find("double").unwrap()])
        .is_null());
    c.edit(&manifest, 3, &header.replace("demo.math", "demo.gone"));
    let status = c.check(&models);
    assert!(
        status.contains("未保存") && status.contains("missing dependency"),
        "{status}"
    );
    assert_eq!(c.diagnostics(&manifest)["version"], 3);
    assert_eq!(
        c.diagnostics(&manifest)["diagnostics"][0]["range"]["start"],
        json!({"line":4,"character":0})
    );
    assert_eq!(c.diagnostics(&member)["diagnostics"], json!([]));
    c.edit(&manifest, 4, header);
    assert!(c.check(&manifest).contains("检查通过"));
    assert_eq!(c.diagnostics(&manifest)["diagnostics"], json!([]));
    c.edit(&models, 2, "// 😺\nuse forbidden @1");
    c.edit(&methods, 2, "pack old @1");
    assert!(c.check(&member).contains("未通过"));
    for (uri, line) in [(&models, 1), (&methods, 0)] {
        let diagnostic = &c.diagnostics(uri)["diagnostics"][0];
        assert_eq!(diagnostic["range"]["start"]["line"], line);
        assert!(diagnostic["message"]
            .as_str()
            .unwrap()
            .contains("pack.toml"));
    }
    c.shutdown();
}

#[test]
fn member_edits_and_disk_rename_route_and_clear_closed_file_diagnostics() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let dep = root.join("packs/g/lib");
    fs::create_dir_all(&dep).unwrap();
    let manifest = uri(&dep.join("pack.toml"));
    let header = "[package]\nname='lib'\nversion=1";
    fs::write(dep.join("pack.toml"), header).unwrap();
    let model = "fn f(x: int) -> int { return x }";
    fs::write(dep.join("模型.mw"), model).unwrap();
    let member = uri(&dep.join("模型.mw"));
    let main = uri(&root.join("main.mw"));
    let body = "pack main @1\nuse lib @1\nfn test() -> int { return lib::f(1) }";
    let mut c = Client::start(root);
    c.open(&main, body);
    assert!(c.check(&main).contains("检查通过"));
    let def = c.feature("definition", &main, "pack main @1\nuse li");
    assert_eq!(def["uri"], manifest);
    c.open(&manifest, header);
    c.edit(&manifest, 2, &header.replace("version=1", "version=2"));
    assert!(c.check(&main).contains("version mismatch"));
    c.notify(
        "textDocument/didClose",
        json!({"textDocument":{"uri":manifest}}),
    );
    c.open(&member, model);
    c.edit(&member, 2, &model.replace("x: int", "x: int, y: int"));
    assert!(c.check(&main).contains("expects 2 arguments"));
    c.notify(
        "textDocument/didClose",
        json!({"textDocument":{"uri":member}}),
    );
    assert!(c.check(&main).contains("检查通过"));

    let bad = uri(&dep.join("b.mw"));
    let renamed = uri(&dep.join("末尾.mw"));
    let prefix = "component 消息 on node { 标题: str = '🦀' } ";
    fs::write(dep.join("b.mw"), format!("// test\r\n{prefix}~")).unwrap();
    c.notify(
        "workspace/didChangeWatchedFiles",
        json!({"changes":[{"uri":bad,"type":1}]}),
    );
    assert!(c.check(&main).contains("未通过"));
    assert_eq!(
        c.diagnostics(&bad)["diagnostics"][0]["range"]["start"],
        json!({"line":1,"character":prefix.encode_utf16().count()})
    );
    fs::rename(dep.join("b.mw"), dep.join("末尾.mw")).unwrap();
    c.notify(
        "workspace/didChangeWatchedFiles",
        json!({"changes":[{"uri":bad,"type":3},{"uri":renamed,"type":1}]}),
    );
    assert!(c.check(&main).contains("未通过"));
    assert_eq!(c.diagnostics(&bad)["diagnostics"], json!([]));
    assert_eq!(
        c.diagnostics(&renamed)["diagnostics"][0]["range"]["start"]["line"],
        1
    );
    fs::remove_file(dep.join("末尾.mw")).unwrap();
    c.notify(
        "workspace/didChangeWatchedFiles",
        json!({"changes":[{"uri":renamed,"type":3}]}),
    );
    assert!(c.check(&main).contains("检查通过"));
    assert_eq!(c.diagnostics(&renamed)["diagnostics"], json!([]));
    c.shutdown();
}

#[test]
fn guide_diagnostics_navigation_and_utf16_highlighting() {
    let dir = tempfile::tempdir().unwrap();
    let mut c = Client::start(dir.path());
    let file = "untitled:Guide.mw";
    let source = "pack demo @1\r\nguide { title: '🙂' entry: [列表] components: {Card: {}}\r\n\
        note when ready(): 'ok' }\n\
        component Card on node { title: str }\n\
        fn ready() -> bool { return true }\n\
        view 列表() { guide { hide_empty: true } project { n: 1 } }\n\
        query Q() { guide { when: ready() } project { n: 1 } }\n\
        action A() requires write { guide { confirm: true } check true }";
    c.open(file, source);
    let status = c.check(file);
    assert!(status.contains("检查通过"), "{status}");
    assert_eq!(c.diagnostics(file)["diagnostics"], json!([]));
    let prefix = &source[..source.find("列表").unwrap()];
    let def = c.feature("definition", file, prefix);
    assert_eq!(def["range"]["start"], json!({"line":5,"character":5}));
    let tokens = c.request(
        "textDocument/semanticTokens/full",
        json!({"textDocument":{"uri":file}}),
    );
    let data = tokens["data"].as_array().unwrap();
    let column = prefix.rsplit('\n').next().unwrap().encode_utf16().count();
    let card_delta = "列表] components: {".encode_utf16().count();
    let (spans, rest) = data.as_chunks::<5>();
    assert!(rest.is_empty());
    assert_eq!(spans[0], [1, 0, 5, 0, 0]); // guide
    assert_eq!(spans[1], [0, column, 2, 2, 0]); // 列表
    assert_eq!(spans[2], [0, card_delta, 4, 1, 0]); // Card
    assert_eq!(spans[3], [1, 10, 5, 2, 0]); // ready
    c.edit(
        file,
        2,
        &source.replace("confirm: true", "hide_empty: true"),
    );
    assert!(c.check(file).contains("未通过"));
    assert_eq!(
        c.diagnostics(file)["diagnostics"][0]["range"]["start"]["line"],
        7
    );
    c.shutdown();
}

#[test]
fn dependency_edits_recheck_the_unchanged_root_and_close_restores_disk() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path().join("含 空格 🦀");
    let path = root.join("packs/demo/library/blueprint.mw");
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    let dep = "pack demo.library @1\nfn 持有(物品: node) -> bool { return 物品 == 物品 }";
    fs::write(&path, dep).unwrap();
    let main = uri(&root.join("main.mw"));
    let library = uri(&path);
    let mut c = Client::start(&root);
    let source="pack demo.app @1\nuse demo.library @1\nfn 验证(a: node) -> bool { return demo.library::持有(a) }";
    c.open(&main, source);
    assert!(c.check(&main).contains("检查通过"));
    c.open(&library, dep);
    c.edit(&library, 2, &dep.replace("物品", "对象"));
    assert!(c.check(&main).contains("检查通过"));
    c.edit(
        &library,
        3,
        &dep.replace("物品: node", "物品: node, 人: node"),
    );
    let report = c.check(&main);
    assert!(
        report.contains("未保存") && report.contains("expects 2 arguments"),
        "{report}"
    );
    let published = c.diagnostics(&main);
    assert_eq!(published["version"], 1);
    assert_eq!(published["diagnostics"][0]["range"]["start"]["line"], 2);
    c.notify(
        "textDocument/didClose",
        json!({"textDocument":{"uri":library}}),
    );
    assert!(c.check(&main).contains("检查通过"));
    assert_eq!(c.diagnostics(&main)["diagnostics"], json!([]));
    fs::remove_file(path).unwrap();
    c.notify(
        "workspace/didChangeWatchedFiles",
        json!({"changes":[{"uri":library,"type":3}]}),
    );
    assert!(c.check(&main).contains("未通过"));
    c.shutdown();
}

#[test]
fn migration_diagnostics_and_chinese_navigation() {
    let dir = tempfile::tempdir().unwrap();
    let mut c = Client::start(dir.path());
    let file = "untitled:Migration.mw";
    let prefix = "pack demo @1\r\nfn 判断(条件: bool) -> bool { return ";
    c.open(file, &format!("{prefix}choose(条件, true, false) }}"));
    let report = c.check(file);
    assert!(
        report.contains("choose") && report.contains("match"),
        "{report}"
    );
    assert_eq!(
        c.diagnostics(file)["diagnostics"][0]["range"]["start"],
        json!({"line":1,"character":prefix.lines().nth(1).unwrap().encode_utf16().count()})
    );
    let cases = [
        ("predicate 规则", "predicate", "fn"),
        ("property 规则", "property", "fn"),
        ("capability 规则", "capability", "fn"),
        ("graph Seed {}", "graph", "node"),
        (
            "action A() requires write { create node as n id 'n' }",
            "create",
            "node",
        ),
    ];
    for (i, (source, old, replacement)) in cases.into_iter().enumerate() {
        c.edit(file, i as i32 + 2, &format!("pack demo @1\n{source}"));
        let report = c.check(file);
        assert!(
            report.contains(old) && report.contains(replacement),
            "{report}"
        );
    }
    c.edit(
        file,
        cases.len() as i32 + 2,
        &format!("{prefix}match {{ 条件 => true, _ => false }} }}"),
    );
    assert!(c.check(file).contains("检查通过"));
    assert_eq!(c.diagnostics(file)["diagnostics"], json!([]));
    let location = c.feature("definition", file, &format!("{prefix}match {{ 条"));
    assert_eq!(location["range"]["start"], json!({"line":1,"character":6}));
    c.shutdown();
}

#[test]
fn unicode_positions_debounce_and_reopen() {
    let dir = tempfile::tempdir().unwrap();
    let mut c = Client::start(dir.path());
    let file = "untitled:Test.mw";
    let prefix = "pack demo.app @1\r\ncomponent 消息 on node { 标题: str = '你好🦀' } ";
    c.open(file, prefix);
    c.edit(file, 2, &format!("{prefix}!"));
    c.edit(file, 3, &format!("{prefix}~"));
    // Automatic check: no manual command and no save.
    loop {
        if let Message::Notification(n) = c.recv() {
            let ready = n.method == "textDocument/publishDiagnostics"
                && n.params["version"] == 3
                && n.params["diagnostics"][0].is_object();
            c.notifications.push(n);
            if ready {
                break;
            }
        }
    }
    let error = &c.diagnostics(file)["diagnostics"][0];
    assert_eq!(
        error["range"]["start"],
        json!({"line":1,"character":prefix.lines().nth(1).unwrap().encode_utf16().count()})
    );
    assert!(error["message"].as_str().unwrap().contains('~'));
    c.notify(
        "textDocument/didClose",
        json!({"textDocument":{"uri":file}}),
    );
    c.open(file, prefix);
    assert!(c.check(file).contains("检查通过"));
    assert_eq!(c.diagnostics(file)["version"], 1);
    assert_eq!(c.diagnostics(file)["diagnostics"], json!([]));
    c.shutdown();
}

#[test]
fn authoring_flow_with_real_inventory() {
    let dir = tempfile::tempdir().unwrap();
    let dep = dir.path().join("packs/rpg/inventory/blueprint.mw");
    fs::create_dir_all(dep.parent().unwrap()).unwrap();
    let inventory = include_str!("../../../packs/rpg/inventory/blueprint.mw");
    fs::write(&dep, inventory).unwrap();
    let mut c = Client::start(dir.path());
    let file = uri(&dir.path().join("main.mw"));
    let mut source = "pack demo.app @1\nuse std.".to_owned();
    c.open(&file, &source);
    let imports = c.feature("completion", &file, &source);
    assert_eq!(imports[0]["textEdit"]["newText"], "std.inventory @1");
    source.push_str(
        "inventory @1\nfn test(item: node) -> bool { return item:std.inventory::Placement.",
    );
    c.edit(&file, 2, &source);
    let fields = c.feature("completion", &file, &source);
    for field in ["worn", "at", "relation"] {
        assert!(fields.to_string().contains(field), "{fields}");
    }
    source.push_str("worn }");
    c.edit(&file, 3, &source);
    let prefix = &source[..source.len() - 3];
    let definition = c.feature("definition", &file, prefix);
    let location = if definition.is_array() {
        &definition[0]
    } else {
        &definition
    };
    assert_eq!(location["uri"], uri(&dep), "{location}");
    let line = location["range"]["start"]["line"].as_u64().unwrap() as usize;
    assert!(inventory.lines().nth(line).unwrap().contains("worn: bool"));
    assert!(c
        .feature("hover", &file, prefix)
        .to_string()
        .contains("bool"));
    assert!(c
        .feature("documentSymbol", &file, prefix)
        .to_string()
        .contains("test"));
    source.truncate(source.len() - 2);
    source.push_str(" and std.inventory::owns(item, ");
    c.edit(&file, 4, &source);
    let signature = c.feature("signatureHelp", &file, &source);
    assert!(signature["signatures"][0]["label"]
        .as_str()
        .unwrap()
        .contains("item: node"));
    c.shutdown();
}
