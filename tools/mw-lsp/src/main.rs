#![forbid(unsafe_code)]
//! MW language server. Standard output belongs exclusively to JSON-RPC.
mod analysis;
mod features;
mod position;
mod server;
mod uri;
mod workspace;

use lsp_server::Connection;
use serde_json::{json, Value};

fn folders(params: &Value) -> Value {
    let options = &params["initializationOptions"]["folders"];
    if options.is_array() {
        return options.clone();
    }
    if let Some(roots) = params["workspaceFolders"].as_array() {
        return json!(roots);
    }
    match params["rootUri"].as_str() {
        Some(uri) => json!([{"uri":uri, "packRoots":["packs"], "dependencyFiles":[]}]),
        None => json!([]),
    }
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    const VERSION: &str = env!("CARGO_PKG_VERSION");
    if std::env::args().nth(1).as_deref() == Some("--version") {
        println!("mw-lsp {VERSION}");
        return Ok(());
    }
    let (connection, io) = Connection::stdio();
    let (id, params) = connection.initialize_start()?;
    connection.initialize_finish(
        id,
        json!({
            "serverInfo":{"name":"mw-lsp", "version":VERSION},
            "capabilities": {
                "positionEncoding":"utf-16",
                "textDocumentSync":{"openClose":true, "change":1, "save":{"includeText":false}},
                "documentSymbolProvider":true,
                "semanticTokensProvider":{
                    "legend":{"tokenTypes":analysis::TOKEN_TYPES,"tokenModifiers":[]},
                    "full":true
                },
                "definitionProvider":true,
                "hoverProvider":true,
                "completionProvider":{"triggerCharacters":[".", ":", "@"]},
                "signatureHelpProvider":{"triggerCharacters":["(", ","]},
                "executeCommandProvider":{"commands":["meanwhile.checkCurrent"]}
            }
        }),
    )?;
    server::run(&connection, folders(&params))?;
    drop(connection);
    io.join()?;
    Ok(())
}
