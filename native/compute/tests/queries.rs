use meanwhile_compute::query;
use serde_json::{json, Value};

fn graph(ids: &str, arcs: &[(&str, &str, i64)]) -> Value {
    let nodes: Vec<_> = ids
        .chars()
        .map(|c| {
            json!({"id":c.to_string(),"gen":1,"type":"n",
        "attrs":{"conductivity":100}})
        })
        .collect();
    let edges: Vec<_> = arcs.iter().enumerate().map(|(i,(a,b,w))| json!({
        "id":format!("e{i}"),"gen":1,"type":"link","source":{"id":a,"gen":1},"target":{"id":b,"gen":1},
        "attrs":{"weight":w,"propagation_enabled":true}})).collect();
    json!({"scope":{"id":"local","gen":2}, "nodes":nodes, "edges":edges})
}

fn gc01() -> Value {
    let g = graph(
        "ABCDE",
        &[
            ("A", "D", 10),
            ("A", "B", 100),
            ("B", "C", 70),
            ("C", "D", 50),
            ("D", "E", 100),
        ],
    );
    json!({"op":"propagate","graph":g,"seeds":{"A":100},"spec":{
        "seed_mode":"weighted_sources", "edge_filter":{"allowed_types":["link"],"require_propagation_enabled":true},
        "transfer":{"scale":100,"factors":["edge.weight","node.conductivity"],"rounding":"floor","noise_floor":5,"cycle_policy":"simple_path"},
        "frontier":{"max_hops":3,"max_visited_nodes":20,"dominance_rule":"pareto_signal_over_hops"},
        "output":{"aggregation":"max_branch"}}})
}

fn reverse(q: &mut Value) {
    for key in ["nodes", "edges"] {
        q["graph"][key].as_array_mut().unwrap().reverse();
    }
}

#[test]
fn gc01_stronger_late_path_cannot_take_the_short_suffix() {
    let mut q = gc01();
    let expected =
        json!({"complete":true,"truncated":false,"values":{"A":100,"B":100,"C":70,"D":35,"E":10}});
    assert_eq!(query(&q).unwrap(), expected);
    reverse(&mut q);
    assert_eq!(query(&q).unwrap(), expected);
    q["spec"]["frontier"]["max_hops"] = json!(2);
    assert_eq!(query(&q).unwrap()["values"]["D"], 10);
    q["spec"]["frontier"]["max_hops"] = json!(4);
    assert_eq!(query(&q).unwrap()["values"]["E"], 35);
}

#[test]
fn gc02_triangle_and_directions() {
    let mut q = gc01();
    q["graph"] = graph("ABC", &[("A", "B", 100), ("B", "C", 100), ("C", "A", 100)]);
    q["spec"]["frontier"] =
        json!({"max_hops":20,"max_visited_nodes":3,"max_labels":3,"max_edge_scans":6});
    for edge in q["graph"]["edges"].as_array_mut().unwrap() {
        edge["attrs"]["bidirectional"] = json!(true);
    }
    assert_eq!(
        query(&q).unwrap()["values"],
        json!({"A":100,"B":100,"C":100})
    );
    q["graph"] = graph("ABC", &[("B", "A", 80), ("B", "C", 100)]);
    assert_eq!(query(&q).unwrap()["values"], json!({"A":100}));
    q["graph"]["edges"][0]["attrs"]["bidirectional"] = json!(true);
    q["graph"]["nodes"][1]["attrs"]["port"] = json!(true);
    assert_eq!(query(&q).unwrap()["values"], json!({"A":100,"B":80}));
}

#[test]
fn preserve_incomparable_paths_and_separate_sources() {
    let mut q = gc01();
    q["graph"] = graph(
        "ABCDE",
        &[
            ("A", "B", 100),
            ("A", "C", 100),
            ("B", "D", 100),
            ("C", "D", 75),
            ("D", "E", 100),
        ],
    );
    q["seeds"]["B"] = json!(90);
    q["batch_hops"] = json!(2);
    let part = query(&q).unwrap();
    let mut labels: Vec<_> = part["state"]["layers"][2]
        .as_object()
        .unwrap()
        .values()
        .map(|v| v.as_i64().unwrap())
        .collect();
    labels.sort();
    assert_eq!(labels, [75, 90, 100]);
    q["state"] = part["state"].clone();
    assert_eq!(query(&q).unwrap()["values"]["E"], 100);
}

#[test]
fn gc08_python_checkpoint_vector_and_invalidation() {
    let mut q = gc01();
    q["revision"] = json!({"tick":15,"deps":4,"grants":3});
    let whole = query(&q).unwrap();
    q["batch_hops"] = json!(1);
    let first = query(&q).unwrap();
    assert!(first.get("values").is_none());
    assert_eq!(first["complete"], false);
    assert_eq!(first["truncated"], false);
    // Fixed from engine/runtime/propagation.py on the same request.
    assert_eq!(
        first["state"]["counters"],
        json!({"edge_scans":2,"steps":7})
    );
    assert_eq!(
        first["state"]["binding"],
        "sha256:2cd0425ca77bd75aa31ca4c8eb3b03bc2ebadb19eb55c65118072f65dcdf472c"
    );
    assert_eq!(
        first["state"]["digest"],
        "sha256:822d506509d14b57e109e338fd825250979160182b9c8a2cb70577b1706d4126"
    );
    reverse(&mut q);
    assert_eq!(query(&q).unwrap(), first);
    q["state"] = first["state"].clone();
    for path in [
        "/revision/grants",
        "/graph/scope/gen",
        "/graph/edges/0/gen",
        "/spec/frontier/max_hops",
        "/seeds/A",
        "/state/counters/steps",
    ] {
        let mut changed = q.clone();
        *changed.pointer_mut(path).unwrap() = json!(8);
        assert!(query(&changed).unwrap_err().contains("checkpoint"));
    }
    let second = query(&q).unwrap();
    assert!(second.get("values").is_none());
    q["state"] = second["state"].clone();
    assert_eq!(query(&q).unwrap(), whole);
}

#[test]
fn gc08_budget_precedence_truncation_and_resume() {
    for key in [
        "max_visited_nodes",
        "max_frontier_size",
        "max_labels",
        "max_edge_scans",
    ] {
        let mut q = gc01();
        q["spec"]["output"]["top_k"] = json!(1);
        q["spec"]["frontier"][key] = json!(1);
        assert_eq!(query(&q).unwrap_err(), key);
        q["diagnostic"] = json!(true);
        assert_eq!(
            query(&q).unwrap(),
            json!({"complete":false,"truncated":true})
        );
    }
    for (key, bound) in [("max_steps", 8), ("max_edge_scans", 3), ("max_labels", 4)] {
        let mut q = gc01();
        q["batch_hops"] = json!(1);
        q["spec"]["frontier"][key] = json!(bound);
        q["state"] = query(&q).unwrap()["state"].clone();
        assert!(query(&q).unwrap_err().contains(key));
    }
    let mut q = gc01();
    q["graph"] = graph("ABC", &[("A", "B", 10), ("A", "C", 40), ("A", "B", 90)]);
    q["diagnostic"] = json!(true);
    q["spec"]["frontier"]["max_steps"] = json!(8);
    q["spec"]["frontier"]["max_frontier_size"] = json!(1);
    for _ in 0..2 {
        assert!(query(&q).unwrap_err().contains("max_steps"));
        reverse(&mut q);
    }
    q["graph"]["edges"][1]["attrs"]["propagation_enabled"] = json!(false);
    assert_eq!(query(&q).unwrap()["values"], json!({"A":100,"B":90}));
    q["spec"]["frontier"]["max_bytes"] = json!(1);
    assert!(query(&q).is_err());
}

#[test]
fn single_round_threshold_filters_and_large_scale() {
    let mut q = gc01();
    q["seeds"]["A"] = json!(6);
    q["graph"] = graph(
        "ABCDE",
        &[
            ("A", "B", 99),
            ("A", "C", 80),
            ("A", "D", 100),
            ("B", "E", 100),
        ],
    );
    q["graph"]["nodes"][1]["attrs"] = json!({"conductivity":90,"port":true});
    q["graph"]["edges"][2]["attrs"] = json!({"weight":100});
    assert_eq!(query(&q).unwrap()["values"], json!({"A":6,"B":5}));
    q["graph"]["edges"][0]["type"] = json!("other");
    assert_eq!(query(&q).unwrap()["values"], json!({"A":6}));
    let m = i64::MAX;
    q["seeds"]["A"] = json!(m);
    q["graph"] = graph("AB", &[("A", "B", m - 1), ("B", "B", m)]);
    q["graph"]["nodes"][1]["attrs"]["conductivity"] = json!(m - 1);
    q["spec"]["transfer"] = json!({"scale":m,"cycle_policy":"damped_visit","revisit_decay":m-1});
    assert_eq!(query(&q).unwrap()["values"]["B"], m - 2);
}

#[test]
fn top_k_coalesces_ties_without_ids() {
    let mut q = gc01();
    q["spec"]["output"] = json!({"top_k":3,"features":["color"],"priority_field":"priority","include_remaining":true});
    for n in q["graph"]["nodes"].as_array_mut().unwrap() {
        n["attrs"]["color"] = json!("red");
        n["attrs"]["priority"] = json!(i64::MIN);
    }
    assert_eq!(
        query(&q).unwrap()["top_k"],
        json!({"remaining":2,"selected":[
        {"score":100,"priority":i64::MIN,"features":["red"],"count":2},
        {"score":70,"priority":i64::MIN,"features":["red"],"count":1}]})
    );
    q["spec"]["output"]["top_k"] = json!(1);
    q["graph"]["nodes"][1]["attrs"]["priority"] = json!(1);
    assert_eq!(query(&q).unwrap()["top_k"]["selected"][0]["priority"], 1);
}

fn local() -> Value {
    let mut g = graph(
        "ABCD",
        &[
            ("A", "B", 3),
            ("A", "B", 5),
            ("B", "A", 7),
            ("A", "A", 11),
            ("C", "D", 13),
        ],
    );
    for (i, n) in g["nodes"].as_array_mut().unwrap().iter_mut().enumerate() {
        n["attrs"] = json!({"enabled":true,"energy":i+1});
    }
    json!({"op":"neighbors","graph":g,"expected_scope":{"id":"local","gen":2},"node":{"id":"A","gen":1}})
}

#[test]
fn multigraph_matches_direct_scan_in_all_directions() {
    let mut q = local();
    for dir in ["out", "in", "both"] {
        q["spec"] = json!({"direction":dir});
        let mut ids = Vec::new();
        let mut total = 0;
        for edge in q["graph"]["edges"].as_array().unwrap() {
            let other = if dir != "in" && edge["source"] == q["node"] {
                &edge["target"]
            } else if dir != "out" && edge["target"] == q["node"] {
                &edge["source"]
            } else {
                continue;
            };
            let n = q["graph"]["nodes"]
                .as_array()
                .unwrap()
                .iter()
                .find(|n| n["id"] == other["id"])
                .unwrap();
            total +=
                n["attrs"]["energy"].as_i64().unwrap() * edge["attrs"]["weight"].as_i64().unwrap();
            ids.push(edge["id"].clone());
        }
        ids.sort_by(|a, b| a.as_str().cmp(&b.as_str()));
        let result = query(&q).unwrap();
        let rows = result["neighbors"].as_array().unwrap();
        assert_eq!(
            rows.iter()
                .map(|r| r["edge"]["id"].clone())
                .collect::<Vec<_>>(),
            ids
        );
        assert_eq!(result["edge_scans"], ids.len());
        reverse(&mut q);
        assert_eq!(query(&q).unwrap(), result);
        let mut a = q.clone();
        a["op"] = json!("aggregate");
        a["spec"]["reducer"] = json!("weighted_sum");
        a["spec"]["field"] = json!("energy");
        a["spec"]["neighbor_flag"] = json!("enabled");
        assert_eq!(query(&a).unwrap()["value"], total);
    }
}

#[test]
fn empty_filtered_dependencies_locality_and_budget() {
    let mut q = local();
    q["op"] = json!("aggregate");
    q["spec"] = json!({"reducer":"exists","neighbor_flag":"enabled"});
    q["graph"]["nodes"][1]["attrs"]["enabled"] = json!(false);
    q["graph"]["edges"][3]["attrs"]["valid"] = json!(false);
    let first = query(&q).unwrap();
    assert_eq!(first["value"], false);
    assert_eq!(first["dependencies"]["edges"].as_array().unwrap().len(), 3);
    assert_eq!(first["dependencies"]["nodes"].as_array().unwrap().len(), 2);
    q["graph"]["edges"].as_array_mut().unwrap().pop();
    q["graph"]["nodes"].as_array_mut().unwrap().pop();
    assert_eq!(query(&q).unwrap(), first);
    q["spec"]["max_edge_scans"] = json!(2);
    assert_eq!(query(&q).unwrap_err(), "max_edge_scans");
    q["diagnostic"] = json!(true);
    assert_eq!(
        query(&q).unwrap(),
        json!({"complete":false,"truncated":true})
    );
    q["graph"]["edges"] = json!([]);
    q["spec"]["reducer"] = json!("count");
    let empty = query(&q).unwrap();
    assert_eq!(empty["value"], 0);
    assert_eq!(empty["dependencies"]["node"], q["node"]);
    assert_eq!(empty["dependencies"]["direction"], "out");
}

#[test]
fn weighted_sum_exact_cancellation_and_checked_overflow() {
    let mut q = local();
    q["op"] = json!("aggregate");
    q["spec"] = json!({"reducer":"weighted_sum","field":"energy"});
    q["graph"]["nodes"][1]["attrs"]["energy"] = json!(i64::MAX);
    q["graph"]["edges"][0]["attrs"]["weight"] = json!(i64::MAX);
    assert!(query(&q).unwrap_err().contains("overflow"));
    q["graph"]["edges"][1]["attrs"]["weight"] = json!(-i64::MAX);
    assert_eq!(query(&q).unwrap()["value"], 11);
    q["spec"]["reducer"] = json!("sum");
    q["spec"]["allowed_types"] = json!([]);
    assert_eq!(query(&q).unwrap()["value"], 0);
}

#[test]
fn generations_are_view_local_and_checked_even_on_disabled_edges() {
    let mut q = local();
    q["graph"]["edges"][0]["attrs"]["enabled"] = json!(false);
    for path in [
        "/graph/scope/gen",
        "/node/gen",
        "/graph/edges/0/source/gen",
        "/graph/edges/0/target/gen",
        "/graph/nodes/1/gen",
    ] {
        let mut changed = q.clone();
        *changed.pointer_mut(path).unwrap() = json!(9);
        assert!(query(&changed).is_err());
    }
    for kind in ["nodes", "edges"] {
        let mut changed = q.clone();
        let mut duplicate = changed["graph"][kind][0].clone();
        duplicate["gen"] = json!(5);
        changed["graph"][kind]
            .as_array_mut()
            .unwrap()
            .push(duplicate);
        assert!(query(&changed).is_err());
    }
    let before = query(&q).unwrap();
    q["graph"]["edges"][1]["gen"] = json!(2);
    q["graph"]["nodes"][1]["gen"] = json!(2);
    for i in [0, 1] {
        q["graph"]["edges"][i]["target"]["gen"] = json!(2);
    }
    q["graph"]["edges"][2]["source"]["gen"] = json!(2);
    let after = query(&q).unwrap();
    assert_eq!(before["neighbors"][0]["node"]["gen"], 1);
    assert_eq!(after["neighbors"][0]["node"]["gen"], 2);
    assert_eq!(after["neighbors"][0]["edge"]["gen"], 2);
}

#[test]
fn invalid_data_never_becomes_an_empty_diagnostic() {
    for (path, bad) in [
        ("/spec/frontier/max_hops", json!(0)),
        ("/spec/output/aggregation", json!("sum")),
        ("/spec/transfer/cycle_policy", json!("damped_visit")),
        ("/spec/transfer/scale", json!(true)),
        ("/graph/edges/0/attrs/weight", json!(101)),
        ("/graph/edges/0/attrs/weight", json!(true)),
        (
            "/graph/edges/0/attrs",
            json!({"weight":1,"precision":10,"enabled":true}),
        ),
        (
            "/graph/edges/0/attrs",
            json!({"weight":1,"propagation_enabled":true,"enabled":true}),
        ),
        (
            "/graph/edges/0/target",
            json!({"id":"D","gen":1,"scope":"other"}),
        ),
        ("/seeds", json!({"missing":1})),
        ("/seeds/A", json!(1.0)),
        ("/seeds/A", json!(u64::MAX)),
    ] {
        let mut q = gc01();
        q["diagnostic"] = json!(true);
        *q.pointer_mut(path).unwrap() = bad;
        assert!(query(&q).is_err(), "{path}");
    }
    for (key, value) in [("complete", false), ("truncated", true)] {
        let mut q = local();
        q["graph"][key] = json!(value);
        assert!(query(&q).is_err());
    }
    let mut q = local();
    q["spec"] = json!({"direction":"any"});
    assert!(query(&q).is_err());
}

#[test]
fn graph_and_private_state_have_separate_input_budgets() {
    let mut q = gc01();
    q["batch_hops"] = json!(1);
    let padding = (1 << 20) - q.to_string().len() - 100;
    q["graph"]["metadata"] = json!("x".repeat(padding));
    q["state"] = query(&q).unwrap()["state"].clone();
    assert!(q.to_string().len() > 1 << 20);
    q.as_object_mut().unwrap().remove("batch_hops");
    assert_eq!(query(&q).unwrap(), query(&gc01()).unwrap());
}

#[test]
fn exhaustive_small_walks_match_frontier_and_resume() {
    // Independent reference: retain every bounded walk, including revisits and parallel arcs.
    let mut seed = 137u32;
    let mut draw = |n| {
        seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
        (seed % n) as usize
    };
    let ids = ["A", "B", "C", "D", "E"];
    for case in 0..60 {
        let mut q = gc01();
        let arcs: Vec<_> = (0..13)
            .map(|_| (draw(5), draw(5), draw(101) as i64))
            .collect();
        let rows: Vec<_> = arcs.iter().map(|&(a, b, w)| (ids[a], ids[b], w)).collect();
        q["graph"] = graph("ABCDE", &rows);
        let cond = ids.map(|_| 50 + draw(51) as i64);
        for (i, c) in cond.iter().enumerate() {
            q["graph"]["nodes"][i]["attrs"]["conductivity"] = json!(c);
        }
        let decay = draw(100) as i64;
        let floor = draw(6) as i64;
        let c = draw(101) as i64;
        q["seeds"]["C"] = json!(c);
        q["spec"]["frontier"]["max_hops"] = json!(5);
        q["spec"]["transfer"]["noise_floor"] = json!(floor);
        if case % 2 == 1 {
            q["spec"]["transfer"]["cycle_policy"] = json!("damped_visit");
            q["spec"]["transfer"]["revisit_decay"] = json!(decay);
        }
        let mut best = json!({});
        let mut walks = vec![(vec![0usize], 100i64), (vec![2], c)];
        while let Some((path, signal)) = walks.pop() {
            if signal < floor {
                continue;
            }
            let node = *path.last().unwrap();
            let id = ids[node];
            best[id] = json!(signal.max(best[id].as_i64().unwrap_or(0)));
            if path.len() > 5 {
                continue;
            }
            for &(a, b, w) in &arcs {
                if a != node || (case % 2 == 0 && path.contains(&b)) {
                    continue;
                }
                let d = if path.contains(&b) { decay } else { 100 };
                let mut p = path.clone();
                p.push(b);
                walks.push((p, signal * w * cond[b] * d / 1_000_000));
            }
        }
        let whole = query(&q).unwrap();
        assert_eq!(whole["values"], best, "case {case}");
        reverse(&mut q);
        q["batch_hops"] = json!(1);
        let mut part = query(&q).unwrap();
        for _ in 1..5 {
            if part["complete"] == true {
                break;
            }
            q["state"] = part["state"].take();
            part = query(&q).unwrap();
        }
        assert_eq!(part, whole, "case {case}");
    }
}
