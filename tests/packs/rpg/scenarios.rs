use super::*;
use serde_yaml::Value as Yaml;

fn resource(package: &Yaml, id: &str) -> Yaml {
    package["resources"]
        .as_sequence()
        .unwrap()
        .iter()
        .find(|r| r["id"] == id)
        .unwrap()["data"]
        .clone()
}

fn old_town(optional: &[&str]) {
    let mut docs = BTreeMap::new();
    for name in STANDARD.iter().chain(CORE).chain(optional) {
        load(name, &mut docs);
    }
    assert_eq!(docs.len(), STANDARD.len() + CORE.len() + optional.len());
    let facets = &docs["cognition"].scope_facets;
    assert!(!facets["memory"].privileged);
    let binding = &facets["EpistemicBindingTable"];
    assert!(binding.privileged);
    let package: Yaml = serde_yaml::from_str(include_str!(
        "../../../content/saint_petersburg/package.yaml"
    ))
    .unwrap();
    let story = resource(&package, "saint_petersburg.Story");
    let layout = resource(&package, "saint_petersburg.Map");
    let start = &story["starts"][story["default_start"].as_str().unwrap()];
    let scope = ScopeId(story["slug"].as_str().unwrap().into());
    assert_eq!(scope.0, "old-town");
    let mut scene: Scene = serde_yaml::from_str(include_str!("old-town.yaml")).unwrap();
    for actor in start["characters"].as_mapping().unwrap().keys() {
        let actor = actor.as_str().unwrap();
        assert!(story["cast"][actor].is_string());
        scene.nodes.push(actor.into());
        let position = format!("@{}", start["scene"].as_str().unwrap());
        scene.components.insert(
            actor.into(),
            Components::from([(
                "std.inventory.Carrier".into(),
                Fields::from([("scene".into(), Literal::Text(position))]),
            )]),
        );
        for item in start["characters"][actor]["inventory"]
            .as_sequence()
            .unwrap()
        {
            let id = item.as_str().unwrap();
            let label = start["items"][id]["name"].as_str().unwrap();
            scene.nodes.push(id.into());
            scene.components.insert(
                id.into(),
                Components::from([
                    (
                        "std.inventory.Item".into(),
                        Fields::from([("name".into(), Literal::Text(label.into()))]),
                    ),
                    (
                        "std.inventory.Placement".into(),
                        Fields::from([
                            ("at".into(), Literal::Text(format!("@{actor}"))),
                            ("relation".into(), Literal::Text("carried".into())),
                            ("worn".into(), Literal::Bool(false)),
                        ]),
                    ),
                ]),
            );
        }
    }
    let front = &layout["passages"]["front"];
    assert_eq!(start["scene"], front["a"]);
    let a = front["a"].as_str().unwrap();
    let b = front["b"].as_str().unwrap();
    for room in [a, b] {
        scene.nodes.push(room.into());
        let data = &layout["scenes"][room];
        let fields = Fields::from([
            (
                "name".into(),
                Literal::Text(data["name"].as_str().unwrap().into()),
            ),
            (
                "privacy".into(),
                Literal::Text(
                    data["environment"]["privacy"]
                        .as_str()
                        .unwrap_or("shared")
                        .into(),
                ),
            ),
        ]);
        scene.components.insert(
            room.into(),
            Components::from([("std.spatial.Scene".into(), fields)]),
        );
    }
    scene.edges.push(Link {
        id: "front".into(),
        src: a.into(),
        dst: b.into(),
        components: Components::from([
            (
                "std.spatial.Passage".into(),
                Fields::from([("open".into(), Literal::Bool(front["door"] == "open"))]),
            ),
            (
                "std.spatial.Route".into(),
                Fields::from([
                    ("a".into(), Literal::Text(format!("@{a}"))),
                    ("b".into(), Literal::Text(format!("@{b}"))),
                    ("bidirectional".into(), Literal::Bool(true)),
                ]),
            ),
        ]),
    });
    // A trusted initializer can mount the correspondence without granting the
    // subject a graph edge through which to discover the stranger's identity.
    let row = fields(
        &scope,
        Fields::from([
            ("objective".into(), Literal::Text("@tursom".into())),
            ("objective_generation".into(), Literal::Int(1)),
            ("subjective".into(), Literal::Text("@stranger".into())),
            ("subjective_generation".into(), Literal::Int(1)),
        ]),
    );
    assert!(row.keys().eq(binding.fields.keys()));
    let key = "privileged_facets/std.cognition.EpistemicBindingTable/anna/1";
    let audit = PatchOp::PutAudit {
        key: key.into(),
        value: Value::Map(row.clone()),
    };
    let mut world = World::new(docs.into_values().collect(), vec![]);
    let steps = world.seed(&scope, scene, vec![audit]);
    world.run(&scope, steps);
    let snapshot = world.snapshot();
    assert_eq!(snapshot.read_audit(key).unwrap(), Some(Value::Map(row)));
    assert!(snapshot
        .read_node(&scope, &NodeId("stranger".into()))
        .unwrap()
        .unwrap()
        .components
        .is_empty());
    assert_eq!(snapshot.read_inbox(&scope, 0, 20).unwrap().len(), 4);
}

#[cfg(feature = "optional-packs")]
#[test]
fn s1_s2_old_town() {
    old_town(&["intimacy", "building"]);
}

#[test]
fn s4_without_intimacy_or_building() {
    old_town(&[]);
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Chime {
    dream: Scene,
    real: Scene,
    after_waking: Vec<Step>,
}

#[test]
fn s3_chime_receiver_clock_and_bridge_allowlist() {
    let package: Yaml =
        serde_yaml::from_str(include_str!("../../../content/chime/package.yaml")).unwrap();
    let world = resource(&package, "chime.World");
    let domains = &world["domains"];
    let spec = &domains["bridges"]["chime.Radio"];
    let dream = ScopeId(spec["from"].as_str().unwrap().into());
    let real = ScopeId(spec["to"].as_str().unwrap().into());
    let bridge = BridgeSpec {
        id: "chime.Radio".into(),
        from_scope: dream.clone(),
        to_scope: real.clone(),
        channel: spec["emit"].as_str().unwrap().into(),
        allowed_fields: ["message".into(), "delay".into()].into(),
    };
    let mut docs = BTreeMap::new();
    load("time_stepped", &mut docs);
    let mut w = World::new(
        vec![
            docs.remove("time_stepped").unwrap(),
            BlueprintDoc::from_yaml(include_str!("chime.yaml")).unwrap(),
        ],
        vec![bridge],
    );
    let mut fixture: Chime = serde_yaml::from_str(include_str!("chime-vectors.yaml")).unwrap();
    let nodes = &domains["graph"]["nodes"];
    let data = Fields::from([
        (
            "fuel".into(),
            Literal::Int(nodes["lamp"]["properties"]["fuel"].as_i64().unwrap()),
        ),
        (
            "bells".into(),
            Literal::Int(nodes["mind"]["properties"]["bells"].as_i64().unwrap()),
        ),
        (
            "delay".into(),
            Literal::Int(spec["delay"].as_i64().unwrap()),
        ),
        (
            "message".into(),
            Literal::Text(spec["message"].as_str().unwrap().into()),
        ),
    ]);
    fixture
        .dream
        .components
        .get_mut("clock")
        .unwrap()
        .insert("chime.Dream".into(), data);
    let ring = w.seed(&dream, fixture.dream, vec![]);
    let listen = w.seed(&real, fixture.real, vec![]);
    let call: Call = serde_yaml::from_str("{action: chime.Ring, args: {dream: '@clock'}}").unwrap();
    let mut denied = w.request(vec![call.command(&dream)]);
    denied.token.scope_grants.remove(&real);
    assert_eq!(w.apply(denied).unwrap_err().code, ErrorCode::Unauthorized);
    assert!(w.snapshot().read_inbox(&real, 0, 1).unwrap().is_empty());
    w.run(&dream, ring);
    let inbox = w.snapshot().read_inbox(&real, 0, 10).unwrap();
    assert_eq!(inbox.len(), 1);
    assert_eq!(inbox[0].channel, "chime.Chime");
    let Value::Map(mut args) = inbox[0].payload.clone() else {
        panic!()
    };
    assert_eq!(args.len(), 2);
    assert!(!args.contains_key("private_count"));
    // The receiving side consumes exactly the whitelisted bridge payload.
    args.extend(fields(
        &real,
        serde_yaml::from_str("{clock: '@clock', item: '@radio'}").unwrap(),
    ));
    let mut req = w.request(vec![CommandCall {
        scope: real.clone(),
        action: "std.time_stepped.Arm".into(),
        args,
    }]);
    req.batch.request_id = inbox[0].delivery_id.clone();
    assert!(matches!(
        w.apply(req.clone()).unwrap(),
        ApplyOutcome::Committed {
            replayed: false,
            ..
        }
    ));
    assert!(matches!(
        w.apply(req).unwrap(),
        ApplyOutcome::Committed { replayed: true, .. }
    ));
    w.run(&real, listen);
    w.run(&dream, fixture.after_waking);
}
