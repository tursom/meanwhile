#![forbid(unsafe_code)]

use meanwhile_model::*;
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

mod ast;
mod enums;
mod math;
pub mod mw;
pub mod package;
mod plan;
mod summary;
mod wire;
pub use ast::*;
pub use math::*;
pub use plan::*;
pub use summary::compiled_summary;

/// The authoring lexer and the blueprint expression compiler must agree on
/// symbol boundaries. Use unified Han (not compatibility forms or marks) so
/// an accepted identifier has a single spelling, without a Unicode runtime.
pub fn identifier_start(c: char) -> bool {
    matches!(c, 'A'..='Z' | 'a'..='z' | '_' | '\u{3400}'..='\u{4dbf}' | '\u{4e00}'..='\u{9fff}' | '\u{20000}'..='\u{2a6df}')
}

pub fn identifier_continue(c: char) -> bool {
    identifier_start(c) || c.is_ascii_digit()
}

pub fn is_identifier(s: &str) -> bool {
    let mut chars = s.chars();
    chars.next().is_some_and(identifier_start) && chars.all(identifier_continue)
}
