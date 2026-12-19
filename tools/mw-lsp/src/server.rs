//! Snapshot-based scheduling. Validation never blocks interactive requests.
//! A single generation covers the complete overlay and the package directory:
//! changing *any* input invalidates in-flight results, including dependency errors.
use crate::{features, workspace::Workspace};
use crossbeam_channel::{after, never, select_biased, unbounded, Receiver, Sender};
use lsp_server::{Connection, ErrorCode, Message, Notification, Request, RequestId, Response};
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
    thread,
    time::{Duration, Instant},
};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

#[derive(Clone, Default)]
pub struct Snapshot {
    pub buffers: BTreeMap<String, String>,
    pub roots: BTreeSet<String>,
    pub dirty: BTreeSet<String>,
    versions: BTreeMap<String, i64>,
    generation: u64,
}

impl Snapshot {
    fn update(&mut self, note: Notification) -> bool {
        let mut params = note.params;
        let doc = &params["textDocument"];
        let uri = doc["uri"].as_str().unwrap_or_default().to_owned();
        let version = doc["version"].as_i64().unwrap_or(0);
        match note.method.as_str() {
            "textDocument/didOpen" if !uri.is_empty() => {
                let mw = doc["languageId"] == "meanwhile-mw"
                    || uri.ends_with(".mw")
                    || crate::uri::to_path(&uri).is_some_and(|p| p.ends_with("pack.toml"));
                let Value::String(source) = params["textDocument"]["text"].take() else {
                    return false;
                };
                if mw {
                    self.roots.insert(uri.clone());
                }
                self.versions.insert(uri.clone(), version);
                self.buffers.insert(uri, source);
            }
            "textDocument/didChange" => {
                let Some(old) = self.versions.get_mut(&uri) else {
                    return false;
                };
                if version <= *old {
                    return false;
                }
                let Some(change) = params["contentChanges"]
                    .as_array_mut()
                    .and_then(|v| v.last_mut())
                else {
                    return false;
                };
                if !change["range"].is_null() {
                    return false;
                } // negotiated Full sync
                let Value::String(source) = change["text"].take() else {
                    return false;
                };
                *old = version;
                self.dirty.insert(uri.clone());
                self.buffers.insert(uri, source);
            }
            "textDocument/didSave" => {
                self.dirty.remove(&uri);
            }
            "textDocument/didClose" => {
                self.roots.remove(&uri);
                self.versions.remove(&uri);
                self.dirty.remove(&uri);
                self.buffers.remove(&uri);
            }
            "workspace/didChangeWatchedFiles" => {}
            _ => return false,
        }
        self.generation += 1;
        true
    }
}

struct Work {
    data: Arc<Snapshot>,
    request: Option<Request>,
    cancelled: Arc<AtomicBool>,
}

enum Answer {
    Checked(u64, features::Report),
    Requested(Response),
}

// Separate channels keep hover/completion independent of full compiles. A worker
// owns its workspace cache; only immutable buffer snapshots cross threads.
fn worker(folders: Value, done: Sender<Answer>) -> Sender<Work> {
    let (tx, rx) = unbounded::<Work>();
    thread::Builder::new()
        .stack_size(8 << 20)
        .spawn(move || {
            let mut workspace = Workspace::new(&folders);
            let mut loaded = None;
            for Work {
                data,
                request,
                cancelled,
            } in rx
            {
                if cancelled.load(Ordering::Relaxed) {
                    continue;
                }
                let generation = data.generation;
                if loaded != Some(generation) || request.is_none() {
                    workspace.refresh(&data.buffers);
                    loaded = Some(generation);
                }
                let answer = match request {
                    Some(req) => Answer::Requested(features::request(req, &workspace, &data)),
                    None => Answer::Checked(
                        generation,
                        features::validate(&workspace, &data, &cancelled),
                    ),
                };
                if !cancelled.load(Ordering::Relaxed) && done.send(answer).is_err() {
                    break;
                }
            }
        })
        .expect("start analysis worker");
    tx
}

#[derive(Default)]
struct Session {
    data: Arc<Snapshot>,
    pending: BTreeMap<RequestId, Arc<AtomicBool>>,
    checks: BTreeMap<RequestId, String>,
    published: BTreeSet<String>,
    checking: Option<Arc<AtomicBool>>,
}

fn notify(conn: &Connection, method: &str, params: Value) -> Result<()> {
    conn.sender
        .send(Notification::new(method.into(), params).into())?;
    Ok(())
}

impl Session {
    fn publish(&mut self, conn: &Connection, uri: &str, diagnostics: &[Value]) -> Result<()> {
        let mut p = json!({"uri":uri, "diagnostics":diagnostics});
        if let Some(version) = self.data.versions.get(uri) {
            p["version"] = json!(version);
        }
        notify(conn, "textDocument/publishDiagnostics", p)?;
        if !diagnostics.is_empty() {
            self.published.insert(uri.to_owned());
        }
        Ok(())
    }

    fn cancel(&mut self, conn: &Connection, id: RequestId, code: ErrorCode) -> Result<()> {
        if let Some(token) = self.pending.remove(&id) {
            token.store(true, Ordering::Relaxed);
        } else if self.checks.remove(&id).is_none() {
            return Ok(());
        }
        conn.sender
            .send(Response::new_err(id, code as i32, "request superseded".into()).into())?;
        Ok(())
    }

    fn invalidate(&mut self, conn: &Connection) -> Result<()> {
        if let Some(token) = self.checking.take() {
            token.store(true, Ordering::Relaxed);
        }
        for id in self
            .pending
            .keys()
            .chain(self.checks.keys())
            .cloned()
            .collect::<Vec<_>>()
        {
            self.cancel(conn, id, ErrorCode::ContentModified)?;
        }
        for uri in std::mem::take(&mut self.published) {
            self.publish(conn, &uri, &[])?;
        }
        for uri in &self.data.roots {
            notify(
                conn,
                "meanwhile/status",
                json!({"uri":uri,"state":"checking","message":"正在检查蓝图…"}),
            )?;
        }
        Ok(())
    }

    fn finish(&mut self, conn: &Connection, mut report: features::Report) -> Result<()> {
        self.checking = None;
        for uri in std::mem::take(&mut self.published)
            .iter()
            .chain(&self.data.roots)
        {
            report.diagnostics.entry(uri.clone()).or_default();
        }
        for (uri, diagnostics) in report.diagnostics {
            self.publish(conn, &uri, &diagnostics)?;
        }
        for (uri, (state, message)) in &report.status {
            notify(
                conn,
                "meanwhile/status",
                json!({"uri":uri,"state":state,"message":message}),
            )?;
        }
        for (id, uri) in std::mem::take(&mut self.checks) {
            let (_, message) = &report.status[&uri];
            conn.sender.send(Response::new_ok(id, message).into())?;
        }
        Ok(())
    }
}

pub fn run(conn: &Connection, folders: Value) -> Result<()> {
    let (done, answers) = unbounded();
    let validation = worker(folders.clone(), done.clone());
    let interactive = worker(folders, done);
    let mut session = Session::default();
    let mut timer: Receiver<Instant> = never();
    loop {
        select_biased! {
            recv(conn.receiver) -> msg => match msg {
                Err(_) => break,
                Ok(Message::Request(req)) => {
                    if conn.handle_shutdown(&req)? { break; }
                    if req.method == "workspace/executeCommand" {
                        let uri = req.params["arguments"][0].as_str().unwrap_or_default();
                        if req.params["command"] != "meanwhile.checkCurrent" || !session.data.roots.contains(uri) {
                            conn.sender.send(Response::new_err(req.id, ErrorCode::InvalidParams as i32, "expected an open MW or pack.toml document URI".into()).into())?;
                        } else {
                            session.checks.insert(req.id, uri.to_owned());
                            if session.checking.is_none() { timer = after(Duration::ZERO); }
                        }
                    } else {
                        let cancelled = Arc::default();
                        session.pending.insert(req.id.clone(), Arc::clone(&cancelled));
                        interactive.send(Work {data:session.data.clone(), request:Some(req), cancelled})?;
                    }
                }
                Ok(Message::Notification(note)) if note.method == "$/cancelRequest" => {
                    if let Ok(id) = serde_json::from_value(note.params["id"].clone()) {
                        session.cancel(conn, id, ErrorCode::RequestCanceled)?;
                    }
                }
                Ok(Message::Notification(note)) if note.method == "exit" => break,
                Ok(Message::Notification(note)) => {
                    let debounce = note.method == "textDocument/didChange";
                    if Arc::make_mut(&mut session.data).update(note) {
                        session.invalidate(conn)?;
                        timer = if session.data.roots.is_empty() { never() }
                            else { after(Duration::from_millis(if debounce {150} else {0})) };
                    }
                }
                _ => {}
            },
            recv(timer) -> _ => {
                timer = never();
                let cancelled = Arc::default();
                session.checking = Some(Arc::clone(&cancelled));
                validation.send(Work {data:session.data.clone(), request:None, cancelled})?;
            },
            recv(answers) -> answer => match answer? {
                Answer::Requested(response) => {
                    if session.pending.remove(&response.id).is_some() { conn.sender.send(response.into())?; }
                }
                Answer::Checked(generation, report) if generation == session.data.generation => session.finish(conn, report)?,
                _ => {}
            }
        }
    }
    Ok(())
}
