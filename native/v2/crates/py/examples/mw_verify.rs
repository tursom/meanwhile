//! Private JSON bridge for tools/mw_verify.py. No extension or ABI changes.
#![forbid(unsafe_code)]

#[path = "../../runtime/tests/slice/verification/mod.rs"]
mod verification;

use serde::Deserialize;
use serde_json::json;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    spec: verification::Spec,
    fault: Option<String>,
}

fn main() {
    let result = serde_json::from_reader::<_, Request>(std::io::stdin().lock())
        .map_err(|e| e.to_string())
        .and_then(|req| verification::run(&req.spec, req.fault.as_deref()));
    let output = match result {
        Ok(report) => json!(report),
        Err(reason) => json!({"status": "INCONCLUSIVE", "invalid": true, "reason": reason}),
    };
    println!("{output}");
}
