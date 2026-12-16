//! The one reading of document bytes for the Rust clients: JSON, TOML and YAML
//! decode to the same top-level mapping under the same rules, and the
//! `Document` encoder is the way back out.

use fleet_cli_domain::config::Format;
use serde_json::Value;

pub use crate::document::Document;

/// Why a document's bytes were refused. The codec owns the rules; each caller
/// owns the wording of its own failure.
#[derive(Debug, PartialEq, Eq)]
pub enum CodecError {
    /// The bytes are not a document of the format. `message` is the parser's
    /// short reason, `located` the same with its source position.
    Syntax { message: String, located: String },
    /// A TOML date or time, which JSON cannot represent.
    Date,
    /// A NaN or infinity, which JSON cannot represent.
    NonFinite,
    /// A YAML mapping key that is not a string.
    NonStringKey,
    /// A YAML tagged value.
    Tagged(String),
    /// The document's root is not a mapping.
    NotMapping,
    /// A literal that is not exactly one value.
    NotSingle,
}

impl CodecError {
    fn syntax(message: String, located: String) -> Self {
        Self::Syntax { message, located }
    }
    fn parse(e: impl ToString) -> Self {
        let text = e.to_string();
        Self::syntax(text.clone(), text)
    }
}

/// Decode `bytes` as `format` into a JSON mapping.
pub fn decode(bytes: &[u8], format: Format) -> Result<Value, CodecError> {
    let doc = match format {
        Format::Json => {
            // Check duplicate keys before decoding numbers with serde_json's
            // arbitrary-precision representation.
            let bytes = bytes.strip_prefix(b"\xef\xbb\xbf").unwrap_or(bytes);
            serde_json::from_slice::<UniqueKeys>(bytes).map_err(CodecError::parse)?;
            let value = serde_json::from_slice(bytes).map_err(CodecError::parse)?;
            if !finite_json(&value) {
                return Err(CodecError::NonFinite);
            }
            value
        }
        Format::Toml => {
            let text = std::str::from_utf8(bytes).map_err(CodecError::parse)?;
            toml_table(text)?
        }
        Format::Yaml => {
            let mut y =
                serde_yaml::from_slice::<serde_yaml::Value>(bytes).map_err(CodecError::parse)?;
            y.apply_merge().map_err(CodecError::parse)?;
            validate_yaml(&y)?;
            serde_json::to_value(y).map_err(CodecError::parse)?
        }
    };
    if !doc.is_object() {
        return Err(CodecError::NotMapping);
    }
    Ok(doc)
}

/// Read a TOML file the client only inspects and never forwards, such as the
/// host file: any valid TOML is accepted, a date or non-finite float included.
/// Those values read as strings or null, so a caller looks only at keys it knows.
pub fn inspect_toml(bytes: &[u8]) -> Result<Value, CodecError> {
    let text = std::str::from_utf8(bytes).map_err(CodecError::parse)?;
    let table = toml::from_str::<toml::Table>(text)
        .map_err(|e| CodecError::syntax(e.message().to_owned(), e.to_string()))?;
    serde_json::to_value(table).map_err(CodecError::parse)
}

/// Decode one TOML literal, such as the `VALUE` of a `settings set`.
pub fn literal(text: &str) -> Result<Value, CodecError> {
    let Value::Object(mut table) = toml_table(&format!("value = {text}"))? else {
        unreachable!("a TOML document is a table");
    };
    if table.len() != 1 {
        return Err(CodecError::NotSingle);
    }
    table.remove("value").ok_or(CodecError::NotSingle)
}

fn toml_table(text: &str) -> Result<Value, CodecError> {
    let table = toml::from_str::<toml::Table>(text)
        .map_err(|e| CodecError::syntax(e.message().to_owned(), e.to_string()))?;
    toml_json(toml::Value::Table(table))
}

// Check source values before serialization can turn a date into a string or NaN into null.
fn toml_json(v: toml::Value) -> Result<Value, CodecError> {
    use toml::Value as T;
    match v {
        T::Datetime(_) => Err(CodecError::Date),
        T::Float(x) if !x.is_finite() => Err(CodecError::NonFinite),
        T::Array(a) => a
            .into_iter()
            .map(toml_json)
            .collect::<Result<_, _>>()
            .map(Value::Array),
        T::Table(t) => t
            .into_iter()
            .map(|(k, x)| Ok((k, toml_json(x)?)))
            .collect::<Result<_, CodecError>>()
            .map(Value::Object),
        scalar => serde_json::to_value(scalar).map_err(CodecError::parse),
    }
}

fn validate_yaml(v: &serde_yaml::Value) -> Result<(), CodecError> {
    use serde_yaml::Value as Y;
    match v {
        Y::Number(n) if n.as_f64().is_some_and(|f| !f.is_finite()) => {
            return Err(CodecError::NonFinite);
        }
        Y::Mapping(m) => {
            for (k, v) in m {
                if !k.is_string() {
                    return Err(CodecError::NonStringKey);
                }
                validate_yaml(v)?;
            }
        }
        Y::Sequence(a) => a.iter().try_for_each(validate_yaml)?,
        Y::Tagged(tagged) => return Err(CodecError::Tagged(tagged.tag.to_string())),
        _ => {}
    }
    Ok(())
}

// JSON's arbitrary precision feature accepts e.g. 1e999. The hub would
// interpret this as infinity; keep arbitrary-size integers lossless.
fn finite_json(value: &Value) -> bool {
    match value {
        Value::Number(n) if n.as_str().contains(['.', 'e', 'E']) => {
            n.as_f64().is_some_and(f64::is_finite)
        }
        Value::Array(items) => items.iter().all(finite_json),
        Value::Object(map) => map.values().all(finite_json),
        _ => true,
    }
}

// A normal serde_json::Value silently keeps the last occurrence of a key.
// Visit each object before converting it, including objects nested in arrays.
struct UniqueKeys;

impl<'de> serde::Deserialize<'de> for UniqueKeys {
    fn deserialize<D: serde::Deserializer<'de>>(d: D) -> Result<Self, D::Error> {
        struct Document;
        impl<'de> serde::de::Visitor<'de> for Document {
            type Value = UniqueKeys;

            fn expecting(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
                f.write_str("a JSON value")
            }
            fn visit_map<A: serde::de::MapAccess<'de>>(
                self,
                mut map: A,
            ) -> Result<UniqueKeys, A::Error> {
                let mut fields = std::collections::HashSet::new();
                while let Some(key) = map.next_key::<String>()? {
                    if fields.contains(&key) {
                        return Err(serde::de::Error::custom(format!(
                            "duplicate key '{}'",
                            key.escape_debug()
                        )));
                    }
                    fields.insert(key);
                    map.next_value::<UniqueKeys>()?;
                }
                Ok(UniqueKeys)
            }
            fn visit_seq<A: serde::de::SeqAccess<'de>>(
                self,
                mut seq: A,
            ) -> Result<UniqueKeys, A::Error> {
                while seq.next_element::<UniqueKeys>()?.is_some() {}
                Ok(UniqueKeys)
            }
            fn visit_unit<E>(self) -> Result<UniqueKeys, E> {
                Ok(UniqueKeys)
            }
            fn visit_bool<E>(self, _: bool) -> Result<UniqueKeys, E> {
                Ok(UniqueKeys)
            }
            fn visit_str<E>(self, _: &str) -> Result<UniqueKeys, E> {
                Ok(UniqueKeys)
            }
            fn visit_i64<E>(self, _: i64) -> Result<UniqueKeys, E> {
                Ok(UniqueKeys)
            }
            fn visit_u64<E>(self, _: u64) -> Result<UniqueKeys, E> {
                Ok(UniqueKeys)
            }
            fn visit_f64<E>(self, _: f64) -> Result<UniqueKeys, E> {
                Ok(UniqueKeys)
            }
        }
        d.deserialize_any(Document)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn decode_as(text: &str, format: Format) -> Result<Value, CodecError> {
        decode(text.as_bytes(), format)
    }

    #[test]
    fn equivalent_documents_decode_to_one_mapping() {
        let want = json!({"a": 1, "b": {"c": [true, "x"]}});
        for (format, text) in [
            (Format::Json, r#"{"a":1,"b":{"c":[true,"x"]}}"#),
            (Format::Toml, "a = 1\n[b]\nc = [true, \"x\"]\n"),
            (Format::Yaml, "a: 1\nb:\n  c: [true, x]\n"),
        ] {
            assert_eq!(decode_as(text, format).unwrap(), want, "{format:?}");
        }
    }

    #[test]
    fn each_format_refuses_a_duplicate_key() {
        for (format, text) in [
            (Format::Json, r#"{"a":1,"a":2}"#),
            (Format::Toml, "a = 1\na = 2\n"),
            (Format::Yaml, "a: 1\na: 2\n"),
        ] {
            assert!(
                matches!(decode_as(text, format), Err(CodecError::Syntax { .. })),
                "{format:?}"
            );
        }
        let CodecError::Syntax { message, .. } =
            decode_as(r#"{"x":[{"a":1,"a":2}]}"#, Format::Json).unwrap_err()
        else {
            panic!("expected a syntax error");
        };
        assert!(message.contains("duplicate key 'a'"), "{message}");
    }

    #[test]
    fn each_format_refuses_a_non_finite_number() {
        for (format, text) in [
            (Format::Json, r#"{"a":1e999}"#),
            (Format::Toml, "a = nan\n"),
            (Format::Toml, "a = [inf]\n"),
            (Format::Yaml, "a: .nan\n"),
            (Format::Yaml, "a: [.inf]\n"),
        ] {
            assert_eq!(
                decode_as(text, format),
                Err(CodecError::NonFinite),
                "{format:?} {text}"
            );
        }
    }

    #[test]
    fn out_of_range_integers_and_floats_stay_lossless() {
        let input = r#"{"items":[18446744073709551617,0.2,0.5]}"#;
        assert_eq!(decode_as(input, Format::Json).unwrap().to_string(), input);
    }

    #[test]
    fn an_inspected_toml_file_may_hold_dates_and_non_finite_floats() {
        let doc = inspect_toml(b"a = 2026-01-01\nb = nan\nc = 1\n").unwrap();
        assert_eq!(doc["c"], json!(1));
        assert!(matches!(
            inspect_toml(b"a = "),
            Err(CodecError::Syntax { .. })
        ));
    }

    #[test]
    fn a_toml_date_is_refused() {
        assert_eq!(
            decode_as("a = 2026-01-01\n", Format::Toml),
            Err(CodecError::Date)
        );
        assert_eq!(literal("2026-01-01"), Err(CodecError::Date));
    }

    #[test]
    fn a_yaml_merge_key_is_applied() {
        let doc = decode_as("base: &b {x: 1}\nuse:\n  <<: *b\n  y: 2\n", Format::Yaml).unwrap();
        assert_eq!(doc["use"], json!({"x": 1, "y": 2}));
    }

    #[test]
    fn tagged_yaml_and_non_string_keys_are_refused() {
        assert!(matches!(
            decode_as("a: !thing 1\n", Format::Yaml),
            Err(CodecError::Tagged(_))
        ));
        assert_eq!(
            decode_as("1: a\n", Format::Yaml),
            Err(CodecError::NonStringKey)
        );
    }

    #[test]
    fn a_root_that_is_not_a_mapping_is_refused() {
        assert_eq!(decode_as("[1]", Format::Json), Err(CodecError::NotMapping));
        assert_eq!(
            decode_as("- 1\n", Format::Yaml),
            Err(CodecError::NotMapping)
        );
    }

    #[test]
    fn a_literal_is_exactly_one_value() {
        assert_eq!(literal("[1, 2]").unwrap(), json!([1, 2]));
        assert_eq!(literal("\"x\"").unwrap(), json!("x"));
        assert_eq!(literal("1\nb = 2"), Err(CodecError::NotSingle));
        assert!(matches!(literal("[nope"), Err(CodecError::Syntax { .. })));
        assert_eq!(literal("nan"), Err(CodecError::NonFinite));
    }

    #[test]
    fn exports_native_numbers_in_nested_documents() {
        let data = json!({"version":3, "settings":{"ratios":[-1, 0.125, 2]}});
        let yaml = serde_yaml::to_string(&Document(&data)).unwrap();
        assert_eq!(serde_yaml::from_str::<Value>(&yaml).unwrap(), data);
        let text = toml::to_string(&Document(&data)).unwrap();
        assert_eq!(decode_as(&text, Format::Toml).unwrap(), data);
    }
}
