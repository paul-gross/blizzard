use serde::{Serialize, Serializer, ser::Error};
use serde_json::Value;

/// JSON's arbitrary-precision numbers serialize as a private struct outside
/// serde_json. Emit native scalars when transcoding a document to YAML or TOML.
pub struct Document<'a>(pub &'a Value);

impl Serialize for Document<'_> {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        match self.0 {
            Value::Array(items) => serializer.collect_seq(items.iter().map(Document)),
            Value::Object(map) => serializer.collect_map(map.iter().map(|(k, v)| (k, Document(v)))),
            Value::Number(n) => {
                if let Some(i) = n.as_i64() {
                    serializer.serialize_i64(i)
                } else if let Some(u) = n.as_u64() {
                    serializer.serialize_u64(u)
                } else if n.is_f64()
                    && let Some(x) = n.as_f64()
                {
                    serializer.serialize_f64(x)
                } else {
                    Err(S::Error::custom("number out of range for document export"))
                }
            }
            scalar => scalar.serialize(serializer),
        }
    }
}
