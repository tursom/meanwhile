//! One transaction over a private, already admitted graph. The host supplies
//! model and domain primitives, never a list of operators or a continuation.

pub mod edits;
#[cfg(feature = "python")]
mod python;
#[cfg(test)]
mod tests;

#[cfg(feature = "python")]
pub fn register(m: &pyo3::Bound<'_, pyo3::types::PyModule>) -> pyo3::PyResult<()> {
    python::register(m)
}

#[derive(Debug, PartialEq)]
pub struct Reject(pub String);

fn require(ok: bool, message: &str) -> Result<(), Reject> {
    if ok {
        Ok(())
    } else {
        Err(Reject(message.into()))
    }
}

pub struct Input {
    pub simulation: bool,
    pub pulse: bool,
    pub evolution: bool,
    pub interrupted_draft: bool,
    pub count_turn: bool,
    pub local: bool,
}

pub struct Interruption {
    pub from: u64,
    pub until: u64,
    pub reason: String,
}

impl Interruption {
    /// The planner has already materialized the prefix on its own draft.
    fn replacement(self, planned: bool) -> Result<Option<(u64, String)>, Reject> {
        if planned {
            return Ok(None);
        }
        let minutes = self
            .until
            .checked_sub(self.from)
            .ok_or_else(|| Reject("中断时间早于起点".into()))?;
        Ok(Some((minutes, self.reason)))
    }
}

pub struct Clock {
    pub elapsed: u64,
    pub minutes: u64,
    pub day: u64,
    pub weekday: Option<String>,
    pub clock: Option<String>,
    pub start_clock: Option<String>,
}

#[derive(serde::Deserialize)]
pub struct ClockPatch {
    pub elapsed_minutes: u64,
    pub day: u64,
    pub clock: Option<String>,
    pub weekday: Option<String>,
    #[serde(skip)]
    pub clear_occasion: bool,
}

impl Clock {
    fn tick(&self) -> Result<ClockPatch, Reject> {
        require(
            self.start_clock.is_none() || self.clock.is_none(),
            "start_clock 只用于首次确定步前时刻 HH:MM",
        )?;
        // Both values have already passed the host's strict HH:MM contract.
        let clock = self
            .start_clock
            .as_ref()
            .or(self.clock.as_ref())
            .map(|s| {
                s.split(':')
                    .map(str::parse::<u8>)
                    .collect::<Result<Vec<_>, _>>()
            })
            .transpose()
            .map_err(|_| Reject("无效时钟".into()))?;
        let raw = crate::time::run(&serde_json::json!({"op":"tick", "minutes": self.minutes,
            "elapsed_minutes": self.elapsed, "day": self.day, "weekday": self.weekday,
            "clock": clock}))
        .map_err(Reject)?;
        let mut patch: ClockPatch =
            serde_json::from_value(raw).map_err(|e| Reject(e.to_string()))?;
        patch.clear_occasion = patch.day != self.day;
        Ok(patch)
    }
}

pub struct RuleWrite {
    pub owner: String,
    pub field: String,
    pub computed: bool,
    pub replaced: bool,
    pub edited: bool,
}

impl RuleWrite {
    fn check(self) -> Result<(), Reject> {
        if self.computed || self.replaced || self.edited {
            return Err(Reject(format!(
                "{}.{} 已由规则包结算，不能重复修改",
                self.owner, self.field
            )));
        }
        Ok(())
    }
}

pub struct EditScope {
    pub actions: bool,
    pub definitions: bool,
    pub weekday: Option<String>,
    pub weekday_known: bool,
}

/// Stock is compared against different snapshots at the three barriers.
#[derive(Clone, Copy)]
pub enum Balance {
    Previous,
    Working,
    Collected,
}

/// The private workspace and the validated candidate are distinct: the
/// collector may only inspect the latter, never repair an invalid draft.
pub trait Host: edits::Document {
    type Output;
    type Placement;
    type Writes;

    fn settled(&self, phase: &'static str) -> Result<(), Self::Error>;
    fn pulse(&self) -> Result<(), Self::Error>;
    fn evolve(&mut self) -> Result<Option<Interruption>, Self::Error>;
    fn truncate(&mut self, minutes: u64, reason: String) -> Result<(), Self::Error>;
    fn receipt(&self, count_turn: bool) -> Result<(), Self::Error>;
    fn clock(&self) -> Result<Clock, Self::Error>;
    fn expire(&self, deadline: u64) -> Result<(), Self::Error>;
    fn rules(&self, minutes: u64) -> Result<(), Self::Error>;
    fn graph_effects(&self, minutes: u64) -> Result<Vec<RuleWrite>, Self::Error>;
    fn apply_clock(&self, patch: ClockPatch) -> Result<(), Self::Error>;

    fn open_actions(&self) -> Result<(), Self::Error>;
    fn balanced(&self, against: Balance) -> Result<bool, Self::Error>;
    fn due(&self) -> Result<Self::Writes, Self::Error>;
    fn actions(&self, timed: Self::Writes) -> Result<(), Self::Error>;
    fn remember_identities(&self) -> Result<(), Self::Error>;
    fn edit_scope(&self) -> Result<EditScope, Self::Error>;
    fn placement(&self, after_actions: bool) -> Result<Self::Placement, Self::Error>;
    fn declare(&self) -> Result<(), Self::Error>;
    fn target(&self) -> &Self::Value;
    fn manual_edits(&self) -> Result<edits::Fields<Self::Value>, Self::Error>;
    fn scenes(&self, baseline: Self::Placement) -> Result<(), Self::Error>;
    fn poses(&self) -> Result<(), Self::Error>;
    fn graph_edits(&self) -> Result<(), Self::Error>;
    fn remove_orphans(&self) -> Result<(), Self::Error>;
    fn components(&self) -> Result<(), Self::Error>;

    fn timed_components(&self, minutes: u64) -> Result<Self::Writes, Self::Error>;
    fn resources(&self, timed: Self::Writes) -> Result<Vec<String>, Self::Error>;
    fn reconcile(&self) -> Result<(), Self::Error>;
    fn composition(&self) -> Result<(), Self::Error>;
    fn has_rewrite(&self, key: &'static str) -> Result<bool, Self::Error>;
    fn constraints(&self) -> Result<(), Self::Error>;
    fn generations(&self) -> Result<(), Self::Error>;
    fn bind_timers(&self) -> Result<(), Self::Error>;
    fn widgets(&self) -> Result<(), Self::Error>;
    fn project(&self) -> Result<(), Self::Error>;
    fn has_author(&self) -> Result<bool, Self::Error>;
    fn has_status_edits(&self) -> Result<bool, Self::Error>;
    fn statuses(&self) -> Result<(), Self::Error>;
    fn render(&self) -> Result<(), Self::Error>;
    fn waiting(&self) -> Result<bool, Self::Error>;
    fn requested_arrivals(&self) -> Result<bool, Self::Error>;
    fn arrive(&self) -> Result<(), Self::Error>;

    fn validate(&mut self, local: bool, with_writes: bool) -> Result<(), Self::Error>;
    fn update_lifetimes(&self) -> Result<(), Self::Error>;
    fn index(&self) -> Result<Self::Output, Self::Error>;
    fn collect(&mut self) -> Result<bool, Self::Error>;
    fn finish(self, result: Self::Output) -> Result<Self::Output, Self::Error>;
}

fn endpoint<H: Host>(host: &mut H, input: &Input) -> Result<(), H::Error> {
    if input.evolution {
        if let Some(stop) = host.evolve()? {
            if let Some((minutes, reason)) = stop.replacement(input.interrupted_draft)? {
                host.truncate(minutes, reason)?;
            }
        }
    }
    host.receipt(input.count_turn)?;
    host.settled("endpoint")
}

fn elapsed<H: Host>(host: &H) -> Result<u64, H::Error> {
    let clock = host.clock()?;
    let minutes = clock.minutes;
    let deadline = clock
        .elapsed
        .checked_add(minutes)
        .ok_or_else(|| Reject("时间超出范围".into()))?;
    host.expire(deadline)?;
    host.rules(minutes)?;
    for write in host.graph_effects(minutes)? {
        write.check()?;
    }
    host.apply_clock(clock.tick()?)?;
    host.settled("elapsed")?;
    Ok(minutes)
}

fn apply_edits<H: Host>(host: &H) -> Result<(), H::Error> {
    let scope = host.edit_scope()?;
    let baseline = host.placement(scope.actions)?;
    if let Some(day) = scope.weekday {
        require(
            !scope.weekday_known
                && matches!(day.as_str(), "一" | "二" | "三" | "四" | "五" | "六" | "日"),
            "星期仅可初始化一次",
        )?;
    }
    if scope.definitions {
        host.declare()?;
    }
    edits::apply(host, host.target(), host.manual_edits()?)?;
    host.scenes(baseline)?;
    host.poses()?;
    host.graph_edits()?;
    host.remove_orphans()?;
    host.components()?;
    host.settled("apply_edits")
}

pub fn execute<H: Host>(mut host: H, input: Input) -> Result<H::Output, H::Error> {
    require(!input.simulation, "模拟变更须通过时间线提交或预演")?;
    if input.pulse {
        require(input.evolution, "本世界未配置独立演化域")?;
        host.pulse()?;
        host.settled("pulse")?;
        host.render()?;
        host.settled("render")?;
        host.validate(false, false)?;
        let result = host.index()?;
        return host.finish(result);
    }

    endpoint(&mut host, &input)?;
    let minutes = elapsed(&host)?;
    host.open_actions()?;
    require(
        host.balanced(Balance::Previous)?,
        "规则和期限不能改写受管存量",
    )?;
    let due = host.due()?;
    host.actions(due)?;
    host.remember_identities()?;
    host.settled("dispatch")?;
    apply_edits(&host)?;

    let timed = host.timed_components(minutes)?;
    let actors = host.resources(timed)?;
    if actors.iter().any(|actor| actor.starts_with("character:")) {
        // Refresh derived flags without charging the interval twice.
        host.reconcile()?;
    }
    host.settled("resources")?;
    host.composition()?;
    if host.has_rewrite("constraints")? {
        host.constraints()?;
    }
    host.generations()?;
    host.bind_timers()?;
    host.settled("bind")?;
    host.widgets()?;
    if host.has_rewrite("projections")? {
        host.project()?;
    }
    host.settled("project")?;
    if host.has_author()? {
        host.statuses()?;
    } else {
        require(!host.has_status_edits()?, "本线没有可编辑的创世状态")?;
    }
    require(
        host.balanced(Balance::Working)?,
        "受管存量只能通过守恒转移变更",
    )?;
    host.settled("statuses")?;
    host.render()?;
    host.settled("render")?;
    if host.waiting()? || host.requested_arrivals()? {
        host.arrive()?;
    }
    host.settled("arrivals")?;

    host.validate(input.local, true)?;
    host.update_lifetimes()?;
    let mut result = host.index()?;
    let removed = host.collect()?;
    require(host.balanced(Balance::Collected)?, "回收不能丢失受管存量")?;
    if removed {
        // Validate the swept graph, not the draft. Never renew writes twice.
        host.validate(input.local, false)?;
        result = host.index()?;
    }
    host.finish(result)
}
