use std::path::Path;

/// The media type an icon file's extension states, or `None` for a file that is no icon.
pub(crate) fn media_type(path: &Path) -> Option<&'static str> {
    match path.extension()?.to_str()?.to_lowercase().as_str() {
        "png" => Some("image/png"),
        "webp" => Some("image/webp"),
        _ => None,
    }
}
