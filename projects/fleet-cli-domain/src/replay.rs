//! Half-open intervals at the daemon's wire precision. Parsing time zones and
//! displaying a local resume command belong to the adapter.
#[derive(Debug, PartialEq, Eq)]
pub enum InvalidRange {
    EmptyOrReversed,
    Future,
}

#[derive(Debug, PartialEq, Eq)]
pub struct ReplayRange {
    start: i64,
    end: i64,
}

#[derive(Debug, PartialEq, Eq)]
pub struct ReplayWindow {
    pub number: u64,
    pub since_micros: i64,
    pub until_micros: i64,
}

impl ReplayRange {
    pub fn from_micros(start: i64, end: i64, now: i64) -> Result<Self, InvalidRange> {
        if start >= end {
            return Err(InvalidRange::EmptyOrReversed);
        }
        if end > now {
            return Err(InvalidRange::Future);
        }
        Ok(Self { start, end })
    }

    /// An absent limit means one request. Reject a non-positive advertised
    /// width before issuing writes. Never materialize an unbounded plan.
    pub fn windows(
        self,
        maximum_seconds: Option<i64>,
    ) -> Result<(u64, impl Iterator<Item = ReplayWindow>), i64> {
        let length = self.start.abs_diff(self.end);
        let width = match maximum_seconds {
            Some(n) if n <= 0 => return Err(n),
            Some(n) => (n as u64).saturating_mul(1_000_000).min(length),
            None => length,
        };
        let count = length.div_ceil(width);
        let mut start = self.start;
        Ok((
            count,
            (1..=count).map(move |number| {
                let stop = start.saturating_add_unsigned(width).min(self.end);
                let window = ReplayWindow {
                    number,
                    since_micros: start,
                    until_micros: stop,
                };
                start = stop;
                window
            }),
        ))
    }
}

#[test]
fn partitions_crossing_the_epoch_are_contiguous_and_bounded() {
    for length in [1, 999_999, 1_000_000, 1_000_001, 19_000_001] {
        for seconds in [1, 3, 19, i64::MAX] {
            let mut cursor = -500_000;
            let end = cursor + length;
            let range = ReplayRange::from_micros(cursor, end, end).unwrap();
            let (count, windows) = range.windows(Some(seconds)).unwrap();
            let mut seen = 0;
            for w in windows {
                seen += 1;
                assert_eq!(w.since_micros, cursor);
                assert!(
                    (1..=seconds.saturating_mul(1_000_000)).contains(&(w.until_micros - cursor))
                );
                cursor = w.until_micros;
            }
            assert_eq!((seen, cursor), (count, end));
        }
    }
}
