use alloc::{string::String, vec::Vec};
pub struct Status {
    pub chunks: Vec<Chunk>,
    pub runners: Vec<Runner>,
    pub questions: Vec<Question>,
    pub spend: Cost,
}

#[derive(Debug, PartialEq)]
pub struct Cost {
    pub total: f64,
    pub estimated: bool,
    pub partial: bool,
}

impl Cost {
    pub fn new(billed: f64, estimate: Option<f64>, partial: bool) -> Self {
        Self {
            total: billed + estimate.unwrap_or_default(),
            estimated: estimate.is_some(),
            partial,
        }
    }
}

pub struct Chunk {
    pub id: String,
    pub status: String,
    pub node: Option<String>,
    pub blocked_on: Option<String>,
    pub cost: Cost,
}

pub struct Question {
    pub id: String,
    pub chunk_id: String,
    pub text: String,
    pub options: Vec<String>,
}

pub struct Runner {
    pub id: String,
    pub name: String,
    pub workspace: Option<String>,
    pub connection: Connection,
    pub availability: Availability,
    pub retirement: Option<Retirement>,
}

pub struct Retirement {
    pub at: Option<String>,
    pub by: Option<String>,
}

#[derive(Debug, PartialEq, Eq, Clone, Copy)]
pub enum Connection {
    NeverConnected,
    Online,
    Offline,
}

impl Connection {
    pub fn new(never_connected: bool, online: bool) -> Self {
        match (never_connected, online) {
            (true, _) => Self::NeverConnected,
            (false, true) => Self::Online,
            (false, false) => Self::Offline,
        }
    }

    pub fn availability(
        self,
        hub_paused: bool,
        locally_paused: bool,
        reason: Option<String>,
        mut declines: impl Iterator<Item = Decline>,
    ) -> Availability {
        if hub_paused || locally_paused {
            return Availability::Paused {
                hub: hub_paused,
                local: locally_paused,
                reason: reason.filter(|s| locally_paused && !s.is_empty()),
            };
        }
        if self == Self::Online
            && let Some(decline) = declines.next()
        {
            return Availability::Declining(decline);
        }
        Availability::Unmarked
    }
}

#[derive(Debug, PartialEq, Eq)]
pub enum Availability {
    Unmarked,
    Paused {
        hub: bool,
        local: bool,
        reason: Option<String>,
    },
    Declining(Decline),
}

#[derive(Debug, PartialEq, Eq)]
pub struct Decline {
    pub kind: String,
    pub detail: String,
    pub subscription: Option<String>,
    pub until: Option<String>,
}

impl Decline {
    pub fn is_floor(&self) -> bool {
        self.kind == "floor"
    }
}

use crate::pagination::Cursor;
pub struct Page {
    pub chunks: Vec<Chunk>,
    pub next: Option<String>,
}

pub trait StatusSource {
    type Error;
    fn chunks(&mut self, project: Option<&str>, cursor: Option<&str>) -> Result<Page, Self::Error>;
    fn runners(&mut self) -> Result<Vec<Runner>, Self::Error>;
    fn questions(&mut self, project: Option<&str>) -> Result<Vec<Question>, Self::Error>;
    fn all_time_spend(&mut self, project: Option<&str>) -> Result<Cost, Self::Error>;
}

#[derive(Debug)]
pub enum Error<E> {
    Source(E),
    RepeatedCursor,
}

pub fn read<S: StatusSource>(
    source: &mut S,
    project: Option<&str>,
) -> Result<Status, Error<S::Error>> {
    let mut cursor = Cursor::<String>::new();
    let mut chunks = Vec::new();
    loop {
        let page = source
            .chunks(project, cursor.current().map(String::as_str))
            .map_err(Error::Source)?;
        chunks.extend(page.chunks);
        if !cursor.advance(page.next, || Error::RepeatedCursor)? {
            break;
        }
    }
    Ok(Status {
        chunks,
        runners: source.runners().map_err(Error::Source)?,
        questions: source.questions(project).map_err(Error::Source)?,
        spend: source.all_time_spend(project).map_err(Error::Source)?,
    })
}

#[cfg(test)]
mod application_tests {
    use super::*;

    struct Fleet {
        cycle: bool,
        calls: Vec<&'static str>,
    }

    impl StatusSource for Fleet {
        type Error = &'static str;

        fn chunks(
            &mut self,
            project: Option<&str>,
            cursor: Option<&str>,
        ) -> Result<Page, Self::Error> {
            assert_eq!(project, Some("my-project"));
            let (id, next) = match cursor {
                None => ("z", Some("one")),
                Some("one") => ("a", Some("two")),
                Some("two") => ("b", self.cycle.then_some("one")),
                _ => panic!("unexpected cursor"),
            };
            assert!(self.calls.len() < 3);
            self.calls.push(id);
            Ok(Page {
                chunks: vec![Chunk {
                    id: id.into(),
                    status: "running".into(),
                    node: None,
                    blocked_on: None,
                    cost: Cost::new(0.0, None, false),
                }],
                next: next.map(String::from),
            })
        }

        fn runners(&mut self) -> Result<Vec<Runner>, Self::Error> {
            self.calls.push("runners");
            Ok(vec![])
        }

        fn questions(&mut self, project: Option<&str>) -> Result<Vec<Question>, Self::Error> {
            assert_eq!(project, Some("my-project"));
            self.calls.push("questions");
            Ok(vec![])
        }

        fn all_time_spend(&mut self, project: Option<&str>) -> Result<Cost, Self::Error> {
            assert_eq!(project, Some("my-project"));
            self.calls.push("spend");
            Ok(Cost::new(9.0, None, false))
        }
    }

    #[test]
    fn pages_in_source_order_then_reads_global_runners_and_scoped_totals() {
        let mut fleet = Fleet {
            cycle: false,
            calls: vec![],
        };
        let status = read(&mut fleet, Some("my-project")).unwrap();
        assert_eq!(
            status
                .chunks
                .iter()
                .map(|c| c.id.as_str())
                .collect::<Vec<_>>(),
            ["z", "a", "b"]
        );
        assert_eq!(status.spend.total, 9.0);
        assert_eq!(
            fleet.calls,
            ["z", "a", "b", "runners", "questions", "spend"]
        );
    }

    #[test]
    fn cursor_cycle_stops_before_other_reads() {
        let mut fleet = Fleet {
            cycle: true,
            calls: vec![],
        };
        assert!(matches!(
            read(&mut fleet, Some("my-project")),
            Err(Error::RepeatedCursor)
        ));
        assert_eq!(fleet.calls, ["z", "a", "b"]);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn estimate_presence_and_incomplete_billing_are_independent() {
        assert_eq!(
            Cost::new(4.0, Some(0.0), true),
            Cost {
                total: 4.0,
                estimated: true,
                partial: true
            }
        );
        assert_eq!(Cost::new(4.0, Some(1.5), false).total, 5.5);
        assert!(!Cost::new(4.0, None, true).estimated);
    }

    fn declines() -> impl Iterator<Item = Decline> {
        ["floor", "other"].into_iter().map(|kind| Decline {
            kind: kind.into(),
            detail: String::new(),
            subscription: None,
            until: None,
        })
    }

    #[test]
    fn only_online_unpaused_runners_show_the_first_decline() {
        let never = Connection::new(true, true);
        assert_eq!(never, Connection::NeverConnected);
        for connection in [never, Connection::Offline] {
            assert_eq!(
                connection.availability(false, false, None, declines()),
                Availability::Unmarked
            );
        }
        let online = Connection::new(false, true);
        assert!(
            matches!(online.availability(false, false, None, declines()),
            Availability::Declining(d) if d.is_floor())
        );
        assert_eq!(
            online.availability(true, true, Some("maintenance".into()), declines()),
            Availability::Paused {
                hub: true,
                local: true,
                reason: Some("maintenance".into())
            }
        );
    }
}
