use alloc::collections::BTreeSet;

/// Opaque cursors can cycle through several pages before repeating.
pub struct Cursor<K> {
    current: Option<K>,
    seen: BTreeSet<K>,
}

impl<K: Ord + Clone> Default for Cursor<K> {
    fn default() -> Self {
        Self::new()
    }
}
impl<K: Ord + Clone> Cursor<K> {
    pub fn new() -> Self {
        Self {
            current: None,
            seen: BTreeSet::new(),
        }
    }

    pub fn current(&self) -> Option<&K> {
        self.current.as_ref()
    }

    /// Validate even the last token when a caller stops at its row limit.
    pub fn advance<E>(&mut self, next: Option<K>, invalid: impl FnOnce() -> E) -> Result<bool, E> {
        if let Some(key) = &next
            && !self.seen.insert(key.clone())
        {
            return Err(invalid());
        }
        self.current = next;
        Ok(self.current.is_some())
    }
}

#[cfg(test)]
mod tests {
    use super::Cursor;

    #[test]
    fn traversal_preserves_tokens_detects_cycles_and_clears_on_end() {
        let mut cursor = Cursor::new();
        assert_eq!(cursor.current(), None);
        for token in ["", "second"] {
            assert_eq!(cursor.advance(Some(token), || "cycle"), Ok(true));
            assert_eq!(cursor.current(), Some(&token));
        }
        assert_eq!(cursor.advance(Some(""), || "cycle"), Err("cycle"));

        let mut before = Cursor::new();
        assert_eq!(before.advance(Some(42), || ()), Ok(true));
        assert_eq!(before.advance(None, || ()), Ok(false));
        assert_eq!(before.current(), None);
    }
}
