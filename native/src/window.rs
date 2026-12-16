//! Counts per group and logical tick. Admission and receipt deduplication are upstream.
use crate::{Error, Result};
use std::collections::BTreeMap;

type Counts = BTreeMap<u64, BTreeMap<u64, u64>>;

pub(crate) struct BucketWindow {
    pub width: u64,
    pub segments: u64,
}

impl BucketWindow {
    fn first(&self, now: u64) -> u64 {
        (now / self.width).saturating_sub(self.segments - 1) * self.width
    }

    pub fn expire(&self, counts: &mut Counts, now: u64) {
        let first = self.first(now);
        counts.retain(|_, ticks| {
            ticks.retain(|at, _| *at >= first);
            !ticks.is_empty()
        });
    }

    pub fn add(&self, counts: &mut Counts, group: u64, at: u64, now: u64) -> Result<()> {
        if at > now {
            return Err(Error::Invalid("future contribution"));
        }
        if at >= self.first(now) {
            let count = counts.entry(group).or_default().entry(at).or_default();
            *count = count
                .checked_add(1)
                .ok_or(Error::Invalid("window overflow"))?;
        }
        Ok(())
    }

    #[cfg(test)]
    fn withdraw(&self, counts: &mut Counts, group: u64, at: u64, now: u64) -> Result<()> {
        if at < self.first(now) {
            return Ok(());
        }
        let ticks = counts.get_mut(&group).ok_or(Error::Missing)?;
        let count = ticks.get_mut(&at).ok_or(Error::Missing)?;
        *count = count.checked_sub(1).ok_or(Error::Missing)?;
        if *count == 0 {
            ticks.remove(&at);
        }
        if ticks.is_empty() {
            counts.remove(&group);
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn meter_threshold_and_active_days() -> Result<()> {
        let window = BucketWindow {
            width: 30,
            segments: 36,
        };
        let mut days = Counts::new();
        let mut accepted = BTreeMap::new();
        let mut batch = crate::contributions::Batch::default();
        for (key, day, reading) in [
            ("low", 0, 5),
            ("a", 0, 15),
            ("b", 1, 12),
            ("c", 2, 11),
            ("d", 2, 13),
            ("c", 2, 11),
        ] {
            let payload = (day, reading);
            if reading > 10 && batch.accept(key, accepted.get(key), &payload)? {
                window.add(&mut days, 9, day, 800)?;
                accepted.insert(key, payload);
            }
        }
        assert_eq!(days[&9][&2], 2);
        assert!(batch.accept("c", accepted.get("c"), &(2, 12)).is_err());
        assert_eq!(days[&9].len(), 3);
        window.withdraw(&mut days, 9, 2, 800)?;
        assert_eq!(days[&9].len(), 3);
        window.expire(&mut days, 1080);
        window.add(&mut days, 9, 0, 1080)?;
        window.withdraw(&mut days, 9, 0, 1080)?;
        assert!(days.is_empty());
        assert!(window.add(&mut days, 9, 1081, 1080).is_err());
        days.entry(9).or_default().insert(1080, u64::MAX);
        assert!(window.add(&mut days, 9, 1080, 1080).is_err());
        Ok(())
    }
}
