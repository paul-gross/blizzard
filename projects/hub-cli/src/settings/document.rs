use fleet_cli_core::Failure;
use fleet_cli_domain::config::Format;
use serde_json::Value;

pub(super) fn decode(bytes: &[u8], media: Format, file: &str) -> Result<Value, Failure> {
    let bad = |s: String| Failure::local(format!("{file}: {s}"));
    let doc = match media {
        Format::Json => {
            // Check duplicate keys before decoding numbers with serde_json's
            // arbitrary-precision representation.
            let bytes = bytes.strip_prefix(b"\xef\xbb\xbf").unwrap_or(bytes);
            serde_json::from_slice::<UniqueKeys>(bytes).map_err(|e| bad(e.to_string()))?;
            let value = serde_json::from_slice(bytes).map_err(|e| bad(e.to_string()))?;
            if !finite_json(&value) {
                return Err(Failure::local(format!(
                    "{file} contains a non-finite number, which JSON cannot represent"
                )));
            }
            value
        }
        Format::Toml => {
            let s = std::str::from_utf8(bytes).map_err(|e| bad(e.to_string()))?;
            let t = toml::from_str::<toml::Table>(s).map_err(|e| bad(e.to_string()))?;
            toml_json(toml::Value::Table(t), file)?
        }
        Format::Yaml => {
            let mut y = serde_yaml::from_slice::<serde_yaml::Value>(bytes)
                .map_err(|e| bad(e.to_string()))?;
            y.apply_merge().map_err(|e| bad(e.to_string()))?;
            validate_yaml(&y).map_err(|s| bad(s.into()))?;
            serde_json::to_value(y).map_err(|e| bad(e.to_string()))?
        }
    };
    if !doc.is_object() {
        return Err(bad("expected a settings document object".into()));
    }
    Ok(doc)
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

// Check source values before serialization can turn a date into a string or NaN into null.
pub(super) fn toml_json(v: toml::Value, what: &str) -> Result<Value, Failure> {
    use toml::Value as T;
    match v {
        T::Datetime(_) => Err(Failure::local(format!(
            "{what} contains a TOML date or time; quote it to use a string instead"
        ))),
        T::Float(x) if !x.is_finite() => Err(Failure::local(format!(
            "{what} contains a non-finite number, which JSON cannot represent"
        ))),
        T::Array(a) => a
            .into_iter()
            .map(|x| toml_json(x, what))
            .collect::<Result<_, _>>()
            .map(Value::Array),
        T::Table(t) => t
            .into_iter()
            .map(|(k, x)| Ok((k, toml_json(x, what)?)))
            .collect::<Result<_, Failure>>()
            .map(Value::Object),
        scalar => serde_json::to_value(scalar).map_err(|e| Failure::local(e.to_string())),
    }
}
fn validate_yaml(v: &serde_yaml::Value) -> Result<(), &'static str> {
    use serde_yaml::Value as Y;
    match v {
        Y::Number(n) if n.as_f64().is_some_and(|f| !f.is_finite()) => {
            return Err("contains a non-finite number, which JSON cannot represent");
        }
        Y::Mapping(m) => {
            for (k, v) in m {
                if !k.is_string() {
                    return Err("contains a non-string key, which JSON cannot represent");
                }
                validate_yaml(v)?;
            }
        }
        Y::Sequence(a) => {
            for x in a {
                validate_yaml(x)?;
            }
        }
        Y::Tagged(_) => return Err("contains a tagged value, which JSON cannot represent"),
        _ => {}
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use fleet_cli_core::Document;
    use serde_json::Value;
    use serde_json::json;

    #[test]
    fn exports_native_numbers_in_nested_documents() {
        let data = json!({"version":3, "settings":{"ratios":[-1, 0.125, 2]}});
        let yaml = serde_yaml::to_string(&Document(&data)).unwrap();
        assert_eq!(serde_yaml::from_str::<Value>(&yaml).unwrap(), data);
        let text = toml::to_string(&Document(&data)).unwrap();
        assert_eq!(
            super::decode(text.as_bytes(), super::Format::Toml, "config").unwrap(),
            data
        );
    }

    #[test]
    fn admin_json_limits_floats_without_rounding_large_integers() {
        let decode = |input: &[u8]| super::decode(input, super::Format::Json, "config");
        assert!(
            decode(br#"{"items":[1e999]}"#)
                .unwrap_err()
                .message()
                .contains("non-finite")
        );
        let input = r#"{"items":[18446744073709551617,0.2]}"#;
        assert_eq!(decode(input.as_bytes()).unwrap().to_string(), input);
    }
}
