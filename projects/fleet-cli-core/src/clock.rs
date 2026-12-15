//! The time a client waits against, injected at the composition root so a
//! deadline can be tested without waiting for it.
use std::{
    cell::Cell,
    thread,
    time::{Duration, Instant},
};

pub trait Clock {
    fn now(&self) -> Instant;
    fn sleep(&self, duration: Duration);
}

/// The process's monotonic clock; `sleep` blocks the thread.
pub struct Monotonic;

impl Clock for Monotonic {
    fn now(&self) -> Instant {
        Instant::now()
    }

    fn sleep(&self, duration: Duration) {
        thread::sleep(duration);
    }
}

/// A test clock frozen at one instant until something sleeps: `sleep`
/// advances it by the duration instead of blocking.
pub struct Frozen(Cell<Instant>);

impl Frozen {
    pub fn new() -> Self {
        Self(Cell::new(Instant::now()))
    }

    /// How far sleeping has advanced the clock since `start`.
    pub fn elapsed_since(&self, start: Instant) -> Duration {
        self.0.get() - start
    }
}

impl Default for Frozen {
    fn default() -> Self {
        Self::new()
    }
}

impl Clock for Frozen {
    fn now(&self) -> Instant {
        self.0.get()
    }

    fn sleep(&self, duration: Duration) {
        self.0.set(self.0.get() + duration);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_frozen_clock_moves_only_when_slept() {
        let clock = Frozen::new();
        let start = clock.now();
        assert_eq!(clock.now(), start);
        clock.sleep(Duration::from_secs(2));
        assert_eq!(clock.elapsed_since(start), Duration::from_secs(2));
    }
}
