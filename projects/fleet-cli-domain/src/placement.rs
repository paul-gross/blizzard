//! Queue and backlog share placement semantics. Modern relative moves are
//! atomic; only the legacy numeric form requires reading the current order.
use alloc::{string::String, vec::Vec};
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Placement<'a> {
    Front,
    After(&'a str),
    Before(&'a str),
    Between(&'a str, &'a str),
    Gap {
        after: Option<&'a str>,
        before: Option<&'a str>,
    },
}

pub enum Move<'a> {
    Relative(Placement<'a>),
    Position(i64),
}

pub trait Ordering {
    type Error;
    type Receipt;
    fn ordered_ids(&self) -> Result<Vec<String>, Self::Error>;
    fn position(&self, id: &str, after: Option<&str>) -> Result<Self::Receipt, Self::Error>;
    fn place(&self, id: &str, placement: Placement<'_>) -> Result<Self::Receipt, Self::Error>;
}

pub fn move_chunk<O: Ordering>(
    order: &O,
    id: &str,
    target: Move<'_>,
) -> Result<O::Receipt, O::Error> {
    match target {
        Move::Relative(placement) => order.place(id, placement),
        Move::Position(position) => {
            let ids = order.ordered_ids()?;
            let anchor = ids
                .iter()
                .filter(|other| *other != id)
                .take(position.max(0) as usize)
                .last();
            order.position(id, anchor.map(String::as_str))
        }
    }
}

pub struct Location<'a> {
    pub position: u64,
    pub previous: Option<&'a str>,
    pub next: Option<&'a str>,
}

impl<'a> Location<'a> {
    pub fn find(id: &str, mut rows: impl Iterator<Item = (&'a str, i64)>) -> Option<Self> {
        let mut previous = None;
        while let Some((other, position)) = rows.next() {
            if id == other {
                return Some(Self {
                    position: position.try_into().ok()?,
                    previous,
                    next: rows.next().map(|(id, _)| id),
                });
            }
            previous = Some(other);
        }
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Board(bool);
    impl Ordering for Board {
        type Error = ();
        type Receipt = Option<String>;
        fn ordered_ids(&self) -> Result<Vec<String>, ()> {
            self.0
                .then(|| vec!["x".into(), "a".into(), "b".into()])
                .ok_or(())
        }
        fn position(&self, _: &str, after: Option<&str>) -> Result<Self::Receipt, ()> {
            Ok(after.map(String::from))
        }
        fn place(&self, _: &str, _: Placement<'_>) -> Result<Self::Receipt, ()> {
            Ok(Some("atomic".into()))
        }
    }

    #[test]
    fn numeric_move_excludes_self_clamps_and_requires_discovery() {
        let anchor = |n| move_chunk(&Board(true), "x", Move::Position(n)).unwrap();
        assert_eq!(anchor(-1), None);
        assert_eq!(anchor(1).as_deref(), Some("a"));
        assert_eq!(anchor(99).as_deref(), Some("b"));
        assert!(move_chunk(&Board(false), "x", Move::Position(1)).is_err());
        assert!(move_chunk(&Board(false), "x", Move::Relative(Placement::Front)).is_ok());
    }
}
