//! Pure actor-local accounts and one-hop attention. Authorization, schema
//! binding, canonical input budgets and publication belong to the host.

mod attention;
pub(crate) mod experience;

use serde_json::Value;

type Checked<T> = Result<T, &'static str>;
const INVALID: &str = "invalid cognitive evidence or claim";

fn integer(value: &Value) -> Checked<i64> {
    value.as_i64().ok_or(INVALID)
}

fn amount(value: &Value) -> Checked<i64> {
    value.as_i64().filter(|n| *n >= 0).ok_or(INVALID)
}

fn array(value: &Value) -> Checked<&[Value]> {
    value.as_array().map(Vec::as_slice).ok_or(INVALID)
}

/// `op` selects a pure operation. Projection failures never identify a
/// candidate, an ungranted field or the value read by an expression.
pub fn run(input: &Value) -> Result<Value, String> {
    match input["op"].as_str() {
        Some("retained_projection") => {
            crate::journal::layers::forecast(input).map_err(|_| INVALID.to_owned())
        }
        Some(
            op @ ("encode" | "speech" | "observation" | "retention" | "project" | "strengthen"),
        ) => experience::run(op, input).map_err(str::to_owned),
        Some("share") => attention::share(input).map_err(|_| "invalid weights or capacity".into()),
        Some(op @ ("window" | "receipt_window" | "rank" | "settle")) => attention::run(op, input)
            .map_err(|err| match err {
                attention::CONFLICT => err.into(),
                _ => "invalid or over-budget projection window".into(),
            }),
        _ => Err("unknown cognition operation".into()),
    }
}
