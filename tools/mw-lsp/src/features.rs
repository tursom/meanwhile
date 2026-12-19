//! LSP adapters for compiler diagnostics and editor-only queries.
use crate::{analysis, position, server::Snapshot, workspace::Workspace};
use lsp_server::{ErrorCode, Request, Response};
use meanwhile_blueprint::mw::{self, TokenKind};
use serde_json::{json, Value};
use std::{
    collections::BTreeMap,
    sync::atomic::{AtomicBool, Ordering},
};

#[derive(Default)]
pub struct Report {
    pub diagnostics: BTreeMap<String, Vec<Value>>,
    pub status: BTreeMap<String, (&'static str, String)>,
}

pub fn validate(workspace: &Workspace, data: &Snapshot, cancelled: &AtomicBool) -> Report {
    let mut result = Report::default();
    for root in &data.roots {
        if cancelled.load(Ordering::Relaxed) {
            break;
        }
        let source = &data.buffers[root];
        let syntax = mw::syntax_diagnostics(source);
        // Parser recovery can report more than the strict compiler's first
        // error. Never lower or compile a partially recovered document.
        let issues = if syntax.is_empty() {
            workspace.check(root)
        } else {
            syntax
                .into_iter()
                .map(|d| (root.clone(), d.span.start, d.span.end, d.message))
                .collect()
        };
        let inputs = workspace.visible(root);
        let unsaved = inputs.iter().any(|(uri, _)| data.dirty.contains(*uri));
        let context = format!(
            "{} 个文件{}",
            inputs.len().max(1),
            if unsaved { "，含未保存编辑" } else { "" }
        );
        let status = if issues.is_empty() {
            ("ok", format!("检查通过（{context}）"))
        } else {
            ("error", format!("检查未通过（{context}）：{}", issues[0].3))
        };
        result.status.insert(root.clone(), status);
        let mut lines = BTreeMap::new();
        for (uri, start, end, message) in issues {
            let index = lines.entry(uri.clone()).or_insert_with(|| {
                let text = data
                    .buffers
                    .get(&uri)
                    .map(String::as_str)
                    .or_else(|| {
                        inputs
                            .iter()
                            .find(|(file, _)| *file == uri)
                            .map(|(_, text)| *text)
                    })
                    .unwrap_or("");
                position::Lines::new(text)
            });
            let diagnostic = json!({
                "range":index.range(start,end), "severity":1,
                "source":"mw", "message":message
            });
            let group = result.diagnostics.entry(uri).or_default();
            if !group.contains(&diagnostic) {
                group.push(diagnostic);
            }
        }
    }
    result
}

pub fn request(req: Request, workspace: &Workspace, data: &Snapshot) -> Response {
    let method = req.method.as_str();
    if !matches!(
        method,
        "textDocument/documentSymbol"
            | "textDocument/semanticTokens/full"
            | "textDocument/definition"
            | "textDocument/hover"
            | "textDocument/completion"
            | "textDocument/signatureHelp"
    ) {
        return Response::new_err(req.id, ErrorCode::MethodNotFound as i32, req.method);
    }
    let uri = req.params["textDocument"]["uri"]
        .as_str()
        .unwrap_or_default();
    let Some(source) = data.buffers.get(uri).filter(|_| data.roots.contains(uri)) else {
        return Response::new_ok(req.id, Value::Null);
    };
    let offset = if matches!(
        method,
        "textDocument/documentSymbol" | "textDocument/semanticTokens/full"
    ) {
        0
    } else {
        let Some(offset) = position::offset(source, &req.params["position"]) else {
            return Response::new_err(
                req.id,
                ErrorCode::InvalidParams as i32,
                "invalid UTF-16 position".into(),
            );
        };
        offset
    };
    if method == "textDocument/completion" {
        if let Some((start, end)) = import_range(source, offset) {
            let range = position::range(source, start, end);
            let items: Vec<_> = workspace
                .packages(uri)
                .into_iter()
                .map(|(id, version)| {
                    let name = format!("{id} @{version}");
                    json!({"label":name, "kind":9, "textEdit":{"range":range, "newText":name}})
                })
                .collect();
            return Response::new_ok(req.id, items);
        }
    }
    let files = workspace.visible(uri);
    if files.first().map(|(id, _)| *id) != Some(uri) {
        return Response::new_ok(req.id, Value::Null);
    }
    Response::new_ok(req.id, analysis::request(method, source, offset, &files))
}

// Offer package names only in a `use` header. `textEdit` replaces the whole
// dotted prefix, rather than leaving `std.std.inventory` in the buffer.
fn import_range(source: &str, offset: usize) -> Option<(usize, usize)> {
    let prefix = &source[..offset];
    let line = prefix.rsplit('\n').next()?.trim_start();
    if !line.strip_prefix("use")?.starts_with(char::is_whitespace) {
        return None;
    }
    let syntax = mw::analyze_source(prefix);
    let item = syntax.items.last()?;
    let keyword = syntax.tokens.get(item.tokens.start)?;
    if keyword.text != "use"
        || keyword.span.start != prefix.len() - line.len()
        || syntax.comments.last().is_some_and(|c| c.span.end == offset)
        || syntax.tokens.last()?.span.start != offset
    {
        return None;
    }
    let mut start = offset;
    for token in &syntax.tokens[item.tokens.start + 1..syntax.tokens.len() - 1] {
        if !matches!(
            token.kind,
            TokenKind::Identifier | TokenKind::Integer | TokenKind::Float
        ) && !matches!(token.text, "." | "@")
        {
            return None;
        }
        start = start.min(token.span.start);
    }
    // Editing the middle of an existing import must not duplicate its suffix
    // or version. Keep any trailing comment and other declarations intact.
    let rest = source[offset..].split(['\r', '\n']).next()?;
    let name =
        rest.trim_start_matches(|c: char| c.is_ascii_alphanumeric() || matches!(c, '.' | '_'));
    let tail = if let Some(version) = name.trim_start().strip_prefix('@') {
        version
            .trim_start()
            .trim_start_matches(|c: char| c.is_ascii_digit())
    } else {
        name
    };
    Some((start, offset + rest.len() - tail.len()))
}

#[test]
fn replace_whole_import_but_not_the_comment() {
    let source = "pack demo @1\nuse std.inventory @1 // explanation";
    let (start, end) = import_range(source, source.find("inventory").unwrap()).unwrap();
    assert_eq!(&source[start..end], "std.inventory @1");
    assert!(import_range(source, source.len()).is_none());
}
