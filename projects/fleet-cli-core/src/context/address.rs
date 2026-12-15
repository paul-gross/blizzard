/// Full-match topic address grammar: lowercase hyphenated ASCII segments joined by `/`,
/// with no normalization, decoding, extension, or leading or trailing slash.
pub fn valid_topic_path(s: &str) -> bool {
    fn word(s: &str) -> bool {
        !s.is_empty()
            && s.bytes()
                .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit())
    }
    !s.is_empty()
        && s.split('/').all(|segment| {
            segment.starts_with(|c: char| c.is_ascii_lowercase()) && segment.split('-').all(word)
        })
}
