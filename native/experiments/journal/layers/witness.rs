//! D9: test-only, candidate-local assertions. No wire fields or saved trace.
use super::*;
use crate::journal::{actor, Accepted};
use std::collections::VecDeque;

const REJECT: Error = Error::Invalid("invalid pre-reception evidence");
pub(super) const SUBJECT: &str = "listener";
pub(super) const ROOT: &str = "@scope/actors/listener/1";
pub(super) const SOURCES: [u64; 2] = [0, 1];

#[derive(Clone, Copy, Debug, PartialEq)]
enum Precision {
    Detail,
    Gist,
    Absent,
}

#[derive(Clone)]
struct Claim {
    ordinal: u64,
    seq: u64,
    before: [Precision; 2],
}

#[derive(Clone)]
pub(crate) struct Check {
    save: String,
    node: u64,
    scope: String,
    policy: String,
    sources: [u64; 2],
    claims: VecDeque<Claim>,
}

impl Check {
    pub(super) fn bind(
        self,
        private: &Value,
        state: &Value,
        accepted: &Accepted,
        save: &str,
        node: u64,
    ) -> Result<Self> {
        // Fixed grant, independent of the proposed source list. check_policy
        // also pins the contents of retention/1, not just its name.
        if self.save != save
            || self.node != node
            || self.scope != ROOT
            || actor(state, SUBJECT)? != format!("{ROOT}/")
            || self.sources != SOURCES
            || self.policy != POLICY
            || private[MANIFEST] != crate::journal::matters::FORMAT
            || !(1..=32).contains(&self.claims.len())
        {
            return Err(REJECT);
        }
        check_policy(private)?;
        let end = number(&private[format!("{ROOT}/observations/next")])?;
        let first = end.checked_sub(self.claims.len() as u64).ok_or(REJECT)?;
        let actual = accepted
            .iter()
            .filter_map(|((ordinal, who), seq)| (who == SUBJECT).then_some((*ordinal, *seq)));
        if first <= SOURCES[1]
            || actual.ne(self.claims.iter().map(|c| (c.ordinal, c.seq)))
            || (first..end).ne(self.claims.iter().map(|c| c.seq))
        {
            return Err(REJECT);
        }
        Ok(self)
    }

    pub(super) fn before(&mut self, root: &str, seq: u64, local: &Retained) -> Result<()> {
        if root != ROOT {
            return Ok(());
        }
        let claim = self.claims.pop_front().ok_or(REJECT)?;
        let actual = SOURCES.map(|i| match local.active.get(&i) {
            Some(slot) if slot["detail"] == true => Precision::Detail,
            Some(_) => Precision::Gist,
            None => Precision::Absent,
        });
        if seq != claim.seq || actual != claim.before {
            return Err(REJECT);
        }
        Ok(())
    }

    pub(super) fn finish(self) -> Result<()> {
        if !self.claims.is_empty() {
            return Err(REJECT);
        }
        Ok(())
    }
}

use crate::{Engine, Intent, Outcome, WorldStore};
use Precision::*;

pub(in crate::journal) fn policy() -> Value {
    let elapsed = json!({"op":"delta_since","axis":"elapsed_minutes","anchor":"last_strengthened"});
    let decay = json!({"op":"floor","args":[{"op":"div","args":[elapsed,{"field":"stability"}]}]});
    json!({"ast":{"op":"max","args":[0,{"op":"sub","args":[{"field":"base"},decay]}]},
        "gist":30,"ceiling":5000,"minutes_per_unit":1440,"vivid":70,"details":128,"gists":256,
        "reinforcement":{"bonus":20,"stability_gain":4},"topics":["房租","行李箱","北极熊","甜品","留学"]})
}

fn opening(count: u64, strengths: [u64; 2]) -> Result<Engine> {
    opening_with(count, strengths, |_| {})
}

pub(super) fn opening_with(
    count: u64,
    strengths: [u64; 2],
    install: impl FnOnce(&mut Value),
) -> Result<Engine> {
    opening_on(Engine::memory(), count, strengths, install)
}

pub(super) fn opening_on(
    mut db: Engine,
    count: u64,
    strengths: [u64; 2],
    install: impl FnOnce(&mut Value),
) -> Result<Engine> {
    let mut private = json!({"$serial":0});
    private[MANIFEST] = crate::journal::matters::FORMAT.into();
    private[POLICY] = policy();
    private[format!("{ROOT}/observations/next")] = count.into();
    private[format!("{ROOT}/recognition/topic/1")] = json!({"房租":0});
    for seq in 0..count {
        let base = strengths.get(seq as usize).copied().unwrap_or(100);
        private[format!("{ROOT}/observations/rows/{seq:020}")] = json!({
            "subject":SUBJECT,"seq":seq,"turn":0,"minute":0,"base":base,"last_strengthened":0,
            "stability":8,"precision":"self","role":"core.Participated","event":format!("spoken_{seq}"),
            "summary":"private words","cues":{"topic/1":[0]}
        });
    }
    install(&mut private);
    db.request(json!({"op":"start","save_id":"trial","private":private,"state":{
        "step":0,"story_id":"test","world_id":"test","schema_version":1,"world":{"elapsed_minutes":0},
        "tracking":{"turn":0},"graph":{"events":{}},"pending":[],"characters":{"listener":{},"other":{}},
        "generations":{"character:listener":1,"character:other":1}
    }}))?;
    Ok(db)
}

fn check(first: u64, samples: &[[Precision; 2]]) -> Check {
    Check {
        save: "trial".into(),
        node: 1,
        scope: ROOT.into(),
        policy: POLICY.into(),
        sources: SOURCES,
        claims: samples
            .iter()
            .enumerate()
            .map(|(i, before)| Claim {
                ordinal: i as u64,
                seq: first + i as u64,
                before: *before,
            })
            .collect(),
    }
}

pub(super) fn intent(minutes: u64) -> Result<Intent> {
    Ok(serde_json::from_value(
        json!({"kind":"play","branch":"main","expected":{"head":0,"revision":0},
        "request_id":"trial1","payload":{"minutes":minutes}}),
    )?)
}

pub(super) fn settle(
    db: &mut Engine,
    minutes: u64,
    proof: impl Into<Option<Check>>,
    preview: bool,
    edit: impl FnOnce(&mut Value),
) -> Result<Value> {
    settle_at(db, intent(minutes)?, proof, preview, edit)
}

pub(super) fn settle_at(
    db: &mut Engine,
    request: Intent,
    proof: impl Into<Option<Check>>,
    preview: bool,
    edit: impl FnOnce(&mut Value),
) -> Result<Value> {
    let minutes = number(&request.payload["minutes"])?;
    let mut candidate = db.begin(request)?;
    candidate.precision_check = proof.into();
    let mut input = candidate.inputs();
    let mut data = json!({"state":input["state"].take(),"private":input["private"].take()});
    let after = &mut data["state"];
    let step = number(&after["step"])? + 1;
    let now = number(&after["world"]["elapsed_minutes"])? + minutes;
    after["step"] = step.into();
    after["tracking"]["turn"] = step.into();
    after["world"]["elapsed_minutes"] = now.into();
    after["turn"] = json!({"minutes":minutes,"outcomes":[
        {"id":"a","at":minutes,"type":"speech.LocalSpokenV1"},
        {"id":"b","at":minutes,"type":"speech.LocalSpokenV1"}]});
    let heard = json!({"minute":now,"generation":1,"precision":"clear","words":"request"});
    data["journal"] = json!({"channel":[100,8],"visual_version":3,"events":[],"deliveries":[
        {"source":{"action":"a"},"audience":{"listener":heard,"other":heard}},
        {"source":{"action":"b"},"audience":{"listener":heard}}]});
    data["summary"] = json!({"step":step,"minutes":minutes});
    data["result"] = json!({"rendered":"done"});
    edit(&mut data);
    let outcome: Outcome = serde_json::from_value(data)?;
    db.settle(candidate, outcome, preview)
}

#[test]
fn before_each_trim_in_the_real_candidate() -> Result<()> {
    let mut db = opening(128, [100, 100])?;
    let proof = check(128, &[[Detail, Detail], [Gist, Detail]]);
    let preview = settle(&mut db, 0, proof.clone(), true, |_| {})?;
    assert_eq!(db.request(json!({"op":"info"}))?["next"], 1);
    let done = settle(&mut db, 0, proof, false, |_| {})?;
    assert_eq!(preview["result"], done["result"]);
    assert_eq!(db.begin(intent(0)?)?.inputs()["result"], done["result"]);
    let rows = db.request(json!({"op":"read","node":1,"section":"private"}))?;
    let local = &rows[format!("{ROOT}/retained/1")];
    for seq in ["0", "1"] {
        assert_eq!(local["active"][seq]["detail"], false);
    }
    Ok(())
}

#[test]
fn successful_check_is_not_a_world_write() -> Result<()> {
    let mut checked = opening(128, [100, 80])?;
    let mut plain = opening(128, [100, 80])?;
    let proof = check(128, &[[Detail, Detail], [Detail, Gist]]);
    assert_eq!(
        settle(&mut checked, 0, proof, false, |_| {})?,
        settle(&mut plain, 0, None, false, |_| {})?
    );
    for request in [
        json!({"op":"read","node":1,"section":"record"}),
        json!({"op":"receipt","request_id":"trial1"}),
    ] {
        assert_eq!(checked.request(request.clone())?, plain.request(request)?);
    }
    Ok(())
}

#[test]
fn weaker_later_source_can_lose_first() -> Result<()> {
    let mut db = opening(128, [100, 80])?;
    let proof = check(128, &[[Detail, Detail], [Detail, Gist]]);
    settle(&mut db, 0, proof, false, |_| {})?;
    Ok(())
}

#[test]
fn decay_precedes_the_first_receipt() -> Result<()> {
    for (day, precision) in [(247, Detail), (248, Gist), (567, Gist), (568, Absent)] {
        let mut db = opening(2, [100, 100])?;
        settle(
            &mut db,
            day * 1440,
            check(2, &[[precision; 2]; 2]),
            false,
            |_| {},
        )?;
    }
    Ok(())
}

fn rehearse_second(data: &mut Value) {
    let key = format!("{ROOT}/observations/rows/{:020}", 1);
    data["state"]["turn"]["graph"]["recall"][SUBJECT] = json!("spoken_1");
    data["private"][&key] = crate::cognition::run(&json!({
        "op":"strengthen", "record":data["private"][&key], "turn":1,
        "minute":data["state"]["world"]["elapsed_minutes"], "policy":policy()
    }))
    .unwrap();
}

#[test]
fn rehearsal_changes_competition_but_is_not_a_third_reception() -> Result<()> {
    let mut db = opening(128, [100, 80])?;
    // Without rehearsal the later, weaker source would be the first to lose detail.
    settle(
        &mut db,
        0,
        check(128, &[[Detail, Detail], [Gist, Detail]]),
        false,
        rehearse_second,
    )?;
    let rows = db.request(json!({"op":"read","node":1,"section":"private"}))?;
    assert_eq!(rows[format!("{ROOT}/observations/next")], 130);
    assert_eq!(
        rows[format!("{ROOT}/retained/1")]["active"]["1"]["stability"],
        12
    );
    Ok(())
}

#[test]
fn rehearsing_a_gist_does_not_restore_detail() -> Result<()> {
    let mut db = opening(2, [100, 100])?;
    settle(
        &mut db,
        248 * 1440,
        check(2, &[[Gist, Gist]; 2]),
        false,
        rehearse_second,
    )?;
    let rows = db.request(json!({"op":"read","node":1,"section":"private"}))?;
    let slot = &rows[format!("{ROOT}/retained/1")]["active"]["1"];
    assert_eq!(slot["base"], 89);
    assert_eq!(slot["detail"], false);
    Ok(())
}

fn rejected(db: &mut Engine, proof: Check, edit: fn(&mut Value)) -> Result<()> {
    let before = db.request(json!({"op":"info"}))?;
    for preview in [true, false] {
        let result = settle(db, 0, proof.clone(), preview, edit);
        assert!(
            matches!(
                result,
                Err(Error::Invalid("invalid pre-reception evidence"))
            ),
            "{result:?}"
        );
        assert_eq!(db.request(json!({"op":"info"}))?, before);
        assert_eq!(db.begin(intent(0)?)?.inputs()["replayed"], false);
    }
    Ok(())
}

#[test]
fn wrong_intermediate_claim_rejected_before_publication() -> Result<()> {
    let mut db = opening(128, [100, 100])?;
    // D8 counterexample: the host predicted both details survived until receipt 130.
    rejected(&mut db, check(128, &[[Detail, Detail]; 2]), |_| {})?;
    let correct = check(128, &[[Detail, Detail], [Gist, Detail]]);
    settle(&mut db, 0, correct, false, |_| {})?;
    Ok(())
}

#[test]
fn wrong_scope_version_or_source_rejected_even_when_precision_matches() -> Result<()> {
    let mut db = opening(3, [100, 100])?;
    let proof = check(3, &[[Detail, Detail]; 2]);
    for change in [
        (|c: &mut Check| c.save = "other".into()) as fn(&mut Check),
        |c| c.node += 1,
        |c| c.scope = "@scope/actors/listener/2".into(),
        |c| c.scope = "@scope/actors/other/1".into(),
        |c| c.policy = "@scope/retention/2".into(),
        |c| c.sources = [0, 2],
        |c| c.sources.swap(0, 1),
    ] {
        let mut bad = proof.clone();
        change(&mut bad);
        rejected(&mut db, bad, |_| {})?;
    }
    Ok(())
}

#[test]
fn coverage_and_order_follow_real_accepted_receipts() -> Result<()> {
    let mut db = opening(2, [100, 100])?;
    let proof = check(2, &[[Detail, Detail]; 2]);
    for n in [0, 1, 3, 33] {
        rejected(&mut db, check(2, &vec![[Detail, Detail]; n]), |_| {})?;
    }
    let mut reversed = proof.clone();
    reversed.claims.swap(0, 1);
    rejected(&mut db, reversed, |_| {})?;
    let mut duplicate = proof.clone();
    duplicate.claims[1] = duplicate.claims[0].clone();
    rejected(&mut db, duplicate, |_| {})?;
    rejected(&mut db, proof.clone(), |data| {
        data["journal"]["deliveries"]
            .as_array_mut()
            .unwrap()
            .reverse();
    })?;
    rejected(&mut db, proof, |data| {
        data["journal"]["deliveries"][0]["audience"]
            .as_object_mut()
            .unwrap()
            .remove(SUBJECT);
    })?;
    Ok(())
}

#[test]
fn repeated_delivery_and_other_listener_do_not_consume_claims() -> Result<()> {
    let mut db = opening(2, [100, 100])?;
    settle(
        &mut db,
        0,
        check(2, &[[Detail, Detail]; 2]),
        false,
        |data| {
            let batch = data["journal"]["deliveries"].as_array_mut().unwrap();
            batch.push(batch[0].clone());
        },
    )?;
    let rows = db.request(json!({"op":"read","node":1,"section":"private"}))?;
    assert_eq!(rows[format!("{ROOT}/observations/next")], 4);
    assert_eq!(rows["@scope/actors/other/1/observations/next"], 1);
    Ok(())
}
