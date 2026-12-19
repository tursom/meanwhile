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
        self.notify("textDocument/didOpen",json!({"textDocument":{"uri":file,"version":1,"languageId":"meanwhile-mw","text":text}}));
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
    for (i, old) in ["predicate", "property", "capability"].iter().enumerate() {
        c.edit(file, i as i32 + 2, &format!("pack demo @1\n{old} 规则"));
        let report = c.check(file);
        assert!(report.contains(old) && report.contains("fn"), "{report}");
    }
    c.edit(
        file,
        5,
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
