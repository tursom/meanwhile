use meanwhile_native::{Engine, Error, Intent, Outcome, WorldStore};
use serde_json::{json, Value};

fn create(id: &str) -> Engine {
    let mut db = Engine::memory();
    db.request(json!({"op":"start","save_id":id,"state":{"step":0,"a":1,"b":[0.0]},"private":{"shared":"baseline"}})).unwrap();
    db
}

fn intent(branch: &str, id: &str) -> Intent {
    serde_json::from_value(
        json!({"branch":branch,"expected":{"head":0,"revision":0},"kind":"play",
        "payload":{"input":"hello"},"request_id":id}),
    )
    .unwrap()
}

fn outcome(text: &str) -> Outcome {
    Outcome {
        journal: None,
        state: json!({"step":1,"a":true,"b":[-0.0],"extra":null}),
        private: json!({"log":["private"]}),
        summary: json!({"step":1}),
        result: json!({"rendered":text}),
    }
}

fn position(db: &mut Engine) -> Value {
    db.request(json!({"op":"info"})).unwrap()["branches"]["main"].clone()
}

#[test]
fn replay_uses_the_original_approved_result_even_after_undo() {
    let mut db = create("save");
    let left = db.begin(intent("main", "1")).unwrap();
    let right = db.begin(intent("main", "1")).unwrap();
    let stale = db.begin(intent("main", "other")).unwrap();
    let first = db.settle(left, outcome("first"), false).unwrap();
    assert_eq!(
        db.settle(right, outcome("second"), false).unwrap(),
        json!({"replayed":true,"result":first["result"]})
    );
    let facts = db.request(json!({"op":"read","node":1})).unwrap();
    assert_eq!(facts["b"][0].to_string(), "-0.0");
    assert_eq!(facts["a"], true);
    assert!(facts.get("extra").unwrap().is_null());
    let hidden = db
        .request(json!({"op":"read","node":1,"section":"private"}))
        .unwrap();
    assert_eq!(hidden, json!({"log":["private"]}));
    db.request(json!({"op":"undo","branch":"main","expected":{"head":1,"revision":1}}))
        .unwrap();
    assert!(matches!(
        db.settle(stale, outcome("bad"), false),
        Err(Error::Conflict(_))
    ));
    assert_eq!(
        db.begin(intent("main", "1")).unwrap().inputs()["result"],
        first["result"]
    );
    let mut altered = intent("main", "1");
    altered.payload = json!({"input":"altered"});
    assert!(matches!(db.begin(altered), Err(Error::Conflict(_))));
    assert_eq!(position(&mut db), json!({"head":0,"revision":2}));
}

#[test]
fn no_publish_on_wrong_world_or_reused_occurrence_number() {
    let mut db = create("save");
    let mut foreign = create("other");
    let candidate = db.begin(intent("main", "r")).unwrap();
    assert!(matches!(
        foreign.settle(candidate, outcome("bad"), false),
        Err(Error::Conflict(_))
    ));
    db.request(json!({"op":"fork","name":"side","node":0}))
        .unwrap();
    let candidate = db.begin(intent("main", "r")).unwrap();
    let side = db.begin(intent("side", "s")).unwrap();
    db.settle(side, outcome("side"), false).unwrap();
    assert!(matches!(
        db.settle(candidate, outcome("bad"), false),
        Err(Error::Conflict(_))
    ));
    let candidate = db.begin(intent("main", "r")).unwrap();
    assert_eq!(candidate.inputs()["next"], 2);
    let preview = db.settle(candidate, outcome("trial"), true).unwrap();
    assert_eq!(preview["published"], false);
    assert_eq!(position(&mut db), json!({"head":0,"revision":0}));
    let candidate = db.begin(intent("main", "r")).unwrap();
    assert_eq!(
        db.settle(candidate, outcome("published"), false).unwrap()["result"]["node"],
        2
    );
}
