//! Validate before discovery, then partition lazily using the server's limit.
use crate::Failure;
use chrono::{DateTime, Local, NaiveDate, NaiveDateTime, SecondsFormat, TimeZone, Utc};
use fleet_cli_domain::replay::{InvalidRange, ReplayRange};

fn parse(value: &str, zone: &impl TimeZone) -> Option<DateTime<Utc>> {
    let utc = if let Ok(t) = DateTime::parse_from_rfc3339(value) {
        t.to_utc()
    } else {
        let local = NaiveDateTime::parse_from_str(value, "%Y-%m-%dT%H:%M:%S")
            .or_else(|_| NaiveDateTime::parse_from_str(value, "%Y-%m-%d %H:%M:%S"))
            .ok()
            .or_else(|| {
                NaiveDate::parse_from_str(value, "%Y-%m-%d")
                    .ok()?
                    .and_hms_opt(0, 0, 0)
            })?;
        zone.from_local_datetime(&local).earliest()?.to_utc()
    };
    // Compare at wire precision; a sub-microsecond interval could otherwise
    // produce a zero-width request.
    DateTime::from_timestamp_micros(utc.timestamp_micros())
}

pub fn instant(value: &str) -> Result<DateTime<Utc>, Failure> {
    parse(value, &Local)
        .ok_or_else(|| Failure::usage(format!("invalid time {}", crate::quote(value))))
}

pub fn iso(t: DateTime<Utc>) -> String {
    let precision = if t.timestamp_subsec_micros() == 0 {
        SecondsFormat::Secs
    } else {
        SecondsFormat::Micros
    };
    t.to_rfc3339_opts(precision, false)
}

pub struct Range<Z> {
    range: ReplayRange,
    zone: Z,
}

pub struct Window {
    pub label: String,
    pub since: String,
    pub until: String,
    pub resume: String,
}

impl<Z: TimeZone> Range<Z> {
    pub fn new(
        since: &str,
        until: &str,
        zone: Z,
        now: impl FnOnce() -> DateTime<Utc>,
        invalid: impl Fn(&str) -> Failure,
    ) -> Result<Self, Failure> {
        let start = parse(since, &zone).ok_or_else(|| invalid(since))?;
        let end = parse(until, &zone).ok_or_else(|| invalid(until))?;
        let range = ReplayRange::from_micros(
            start.timestamp_micros(),
            end.timestamp_micros(),
            now().timestamp_micros(),
        )
        .map_err(|err| {
            Failure::local(match err {
                InvalidRange::EmptyOrReversed => "until must be after since",
                InvalidRange::Future => "until must not be in the future",
            })
        })?;
        Ok(Self { range, zone })
    }

    pub fn windows(
        self,
        maximum: Option<i64>,
    ) -> Result<(u64, impl Iterator<Item = Window>), Failure> {
        let (count, plan) = self.range.windows(maximum).map_err(|n| {
            Failure::local(format!(
                "the server reports a replay window of {n}s; it must be at least 1s"
            ))
        })?;
        Ok((
            count,
            plan.map(move |part| {
                // Every boundary lies between the two representable input instants.
                let start =
                    DateTime::from_timestamp_micros(part.since_micros).expect("bounded start");
                let stop =
                    DateTime::from_timestamp_micros(part.until_micros).expect("bounded stop");
                Window {
                    label: format!("window {} of {count}", part.number),
                    since: iso(start),
                    until: iso(stop),
                    resume: start
                        .with_timezone(&self.zone)
                        .naive_local()
                        .format("%Y-%m-%dT%H:%M:%S")
                        .to_string(),
                }
            }),
        ))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use chrono::FixedOffset;

    fn range(end: &str) -> Result<Range<FixedOffset>, Failure> {
        Range::new(
            "2025-01-01",
            end,
            FixedOffset::east_opt(3600).unwrap(),
            || "2025-01-01T00:00:00Z".parse().unwrap(),
            |s| Failure::usage(s.to_string()),
        )
    }

    #[test]
    fn fractional_tail_and_local_resume() {
        let (count, mut windows) = range("2025-01-01T00:01:00.000001+01:00")
            .unwrap()
            .windows(Some(60))
            .unwrap();
        assert_eq!(count, 2);
        let first = windows.next().unwrap();
        let last = windows.next().unwrap();
        assert_eq!(first.since, "2024-12-31T23:00:00+00:00");
        assert_eq!(first.until, last.since);
        assert_eq!(last.until, "2024-12-31T23:01:00.000001+00:00");
        assert_eq!(last.resume, "2025-01-01T00:01:00");
        assert_eq!(last.label, "window 2 of 2");
        assert!(windows.next().is_none());
    }

    #[test]
    fn bounds_and_limits() {
        assert!(range("2025-01-01").is_err());
        assert!(range("2025-01-01 01:00:01").is_err());
        let valid = || range("2025-01-01 01:00:00").unwrap();
        assert!(valid().windows(Some(0)).is_err());
        assert_eq!(valid().windows(None).unwrap().0, 1);
        assert_eq!(valid().windows(Some(i64::MAX)).unwrap().0, 1);
        assert_eq!(valid().windows(Some(60)).unwrap().0, 60);
    }
}
