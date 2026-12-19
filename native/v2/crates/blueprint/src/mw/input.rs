//! Input and output formats for authoring tools. Unlike `BlueprintDoc`, these
//! representations distinguish an omitted key from an explicit empty section.
use super::{parse, Diagnostic, Document, Span};
use serde::Deserialize;
use serde_json::Value;

impl Document {
    pub fn from_source(source: &str, format: &str) -> Result<Self, Diagnostic> {
        let doc: Value = match format {
            "mw" => return parse(source),
            "json" => serde_json::from_str(source).map_err(|e| Span::START.error(e.to_string()))?,
            "yaml" | "yml" => {
                crate::BlueprintDoc::deserialize_raw(serde_yaml::Deserializer::from_str(source))
                    .map_err(|e| Span::START.error(e.to_string()))?
            }
            _ => return Err(Span::START.error(format!("unknown source format: {format}"))),
        };
        if !doc["pack"]["id"].is_string() {
            return Err(Span::START.error("expected a blueprint document with pack.id"));
        }
        Ok(Self {
            doc,
            locations: Default::default(),
            external_calls: vec![],
            validation_actions: Default::default(),
        })
    }

    /// One SDK input is either a source buffer or an already lowered document
    /// (e.g. a dependency supplied by a programmatic blueprint builder).
    pub fn from_authoring_json(line: &str) -> Result<Self, Diagnostic> {
        #[derive(Deserialize)]
        #[serde(untagged)]
        enum Input {
            Buffer { source: String, format: String },
            Lowered(Document),
        }
        match serde_json::from_str(line).map_err(|e| Span::START.error(e.to_string()))? {
            Input::Buffer { source, format } => Self::from_source(&source, &format),
            Input::Lowered(doc) => Ok(doc),
        }
    }

    pub fn authoring_json(&self) -> String {
        serde_json::to_string(self).expect("serializable authoring metadata")
    }
}

impl Diagnostic {
    pub fn json(&self) -> String {
        serde_json::to_string(self).expect("serializable diagnostic")
    }
}

#[test]
fn yaml_nonfinite_default_is_not_silently_exported_as_null() {
    let source = "pack: {id: p, version: 1}\ncomponents:\n  C: {fields: {n: {type: 'optional(float)', default: .nan}}}";
    assert!(Document::from_source(source, "yaml").is_err());
    let doc = Document::from_source(&source.replace(".nan", "1.25"), "yaml").unwrap();
    assert_eq!(doc.doc["components"]["C"]["fields"]["n"]["default"], 1.25);
}
