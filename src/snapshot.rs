//! Reject malformed input before forwarding any bytes across the HTTP boundary.

use axum::http::StatusCode;
use nix::libc::{O_NOFOLLOW, O_NONBLOCK};
use serde::{
    Deserialize, Deserializer,
    de::{self, MapAccess, SeqAccess, Visitor},
};
use serde_json::{Value, json};
use std::{
    fmt,
    fs::{self, OpenOptions},
    io::Read,
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::{Path, PathBuf},
    sync::OnceLock,
    time::{SystemTime, UNIX_EPOCH},
};

const LIMIT: u64 = 256 * 1024;
const MAX_AGE: u64 = 120_000;
/// Base snapshot accepted by all clients.
pub(crate) const V1: &str = "usdbnode.snapshot.v1";
/// Snapshot with a bounded diagnostic code for clients that opt in.
pub(crate) const V2: &str = "usdbnode.snapshot.v2";
/// Optional progress and runtime evidence for clients supporting the activity panel.
pub(crate) const V3: &str = "usdbnode.snapshot.v3";
/// A resource conflict can be actionable even without a live progress sample.
pub(crate) const V4: &str = "usdbnode.snapshot.v4";
pub(crate) const V5: &str = "usdbnode.snapshot.v5";
pub(crate) const V6: &str = "usdbnode.snapshot.v6";

#[derive(Debug, Copy, Clone)]
pub(crate) enum Failure {
    Missing,
    Stale,
    Invalid,
    ExpiredClock,
    Unsupported,
    Binding,
    Timeout,
    Generation,
    Kit,
    Unsafe,
    Probe,
}
impl Failure {
    pub(crate) fn response(self) -> (StatusCode, &'static str, bool) {
        use StatusCode as S;
        match self {
            Self::Missing => (S::SERVICE_UNAVAILABLE, "OBSERVATION_UNAVAILABLE", true),
            Self::Stale => (S::SERVICE_UNAVAILABLE, "OBSERVATION_STALE", true),
            Self::ExpiredClock => (S::SERVICE_UNAVAILABLE, "INVALID_TIMESTAMP", false),
            Self::Unsupported => (S::CONFLICT, "UNSUPPORTED_VERSION", false),
            Self::Binding => (S::CONFLICT, "BINDING_MISMATCH", false),
            Self::Generation => (S::CONFLICT, "GENERATION_CHANGED", true),
            Self::Timeout => (S::GATEWAY_TIMEOUT, "PROBE_TIMEOUT", true),
            Self::Kit => (S::SERVICE_UNAVAILABLE, "KIT_UNAVAILABLE", true),
            Self::Unsafe => (S::SERVICE_UNAVAILABLE, "UNSAFE_SOURCE", false),
            Self::Probe => (S::BAD_GATEWAY, "PROBE_FAILED", true),
            Self::Invalid => (S::BAD_GATEWAY, "INVALID_OBSERVATION", false),
        }
    }
    fn from_code(code: &str) -> Self {
        match code {
            "OBSERVATION_UNAVAILABLE" => Self::Missing,
            "OBSERVATION_STALE" => Self::Stale,
            "INVALID_TIMESTAMP" => Self::ExpiredClock,
            "UNSUPPORTED_VERSION" => Self::Unsupported,
            "BINDING_MISMATCH" => Self::Binding,
            "GENERATION_CHANGED" => Self::Generation,
            "PROBE_TIMEOUT" => Self::Timeout,
            "KIT_UNAVAILABLE" => Self::Kit,
            "UNSAFE_SOURCE" => Self::Unsafe,
            "PROBE_FAILED" => Self::Probe,
            _ => Self::Invalid,
        }
    }
}

// serde_json::Value normally accepts repeated keys. The wire contract requires
// unique keys at every depth and does not use floats or negative quantities.
struct Strict(Value);
struct StrictVisitor;
impl<'de> Deserialize<'de> for Strict {
    fn deserialize<D: Deserializer<'de>>(d: D) -> Result<Self, D::Error> {
        d.deserialize_any(StrictVisitor)
    }
}
impl<'de> Visitor<'de> for StrictVisitor {
    type Value = Strict;
    fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
        f.write_str("unique JSON keys and unsigned quantities")
    }
    fn visit_str<E>(self, v: &str) -> Result<Strict, E> {
        Ok(Strict(Value::from(v)))
    }
    fn visit_bool<E>(self, v: bool) -> Result<Strict, E> {
        Ok(Strict(Value::from(v)))
    }
    fn visit_u64<E>(self, v: u64) -> Result<Strict, E> {
        Ok(Strict(Value::from(v)))
    }
    fn visit_unit<E>(self) -> Result<Strict, E> {
        Ok(Strict(Value::Null))
    }
    fn visit_seq<A: SeqAccess<'de>>(self, mut seq: A) -> Result<Strict, A::Error> {
        let mut values = Vec::new();
        while let Some(Strict(v)) = seq.next_element()? {
            values.push(v);
        }
        Ok(Strict(Value::Array(values)))
    }
    fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<Strict, A::Error> {
        let mut values = serde_json::Map::new();
        while let Some((key, Strict(v))) = map.next_entry::<String, Strict>()? {
            if values.insert(key, v).is_some() {
                return Err(de::Error::custom("duplicate key"));
            }
        }
        Ok(Strict(Value::Object(values)))
    }
}

pub(crate) struct Source {
    path: PathBuf,
    validator: jsonschema::Validator,
    mining: bool,
    binding: OnceLock<Value>,
}

impl Source {
    pub(crate) fn new(path: PathBuf, mining: bool) -> anyhow::Result<Self> {
        let schema: Value =
            serde_json::from_str(include_str!("../contracts/snapshot.schema.json"))?;
        let validator = jsonschema::validator_for(&schema)
            .map_err(|_| anyhow::anyhow!("Invalid embedded snapshot schema"))?;
        Ok(Self {
            path,
            validator,
            mining,
            binding: OnceLock::new(),
        })
    }

    pub(crate) fn read(&self) -> Result<Value, Failure> {
        let data = read_private(&self.path)?;
        let now = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_err(|_| Failure::ExpiredClock)?
            .as_millis() as u64;
        self.validate(&data, now)
    }

    fn validate(&self, data: &[u8], now: u64) -> Result<Value, Failure> {
        let Strict(mut value) = serde_json::from_slice(data).map_err(|_| Failure::Invalid)?;
        if let Some(code) = value["error"].as_str() {
            return Err(Failure::from_code(code));
        }
        if value["schema_version"] != V1
            && value["schema_version"] != V2
            && value["schema_version"] != V3
            && value["schema_version"] != V4
            && value["schema_version"] != V5
            && value["schema_version"] != V6
        {
            return Err(Failure::Unsupported);
        }
        if !self.validator.is_valid(&value) {
            return Err(Failure::Invalid);
        }
        // Cross-field ordering is outside the JSON Schema vocabulary.
        let index = &value["txindex"];
        if let Some(height) = index["index_height"].as_u64() {
            let tip = index["core_height"].as_u64().ok_or(Failure::Invalid)?;
            if height > tip || (index["state"] == "READY" && height != tip) {
                return Err(Failure::Invalid);
            }
        }
        let info = &value["recovery"];
        if info["reason"] == "RESOURCE_REBUDGET_REQUIRED"
            && info["current_bytes"].as_u64().ok_or(Failure::Invalid)?
                >= info["recorded_bytes"].as_u64().ok_or(Failure::Invalid)?
        {
            return Err(Failure::Invalid);
        }
        let observed = value["observed_at_ms"].as_u64().ok_or(Failure::Invalid)?;
        let published = value["served_at_ms"].as_u64().ok_or(Failure::Invalid)?;
        if observed > published || published > now {
            return Err(Failure::ExpiredClock);
        }
        if now - observed > MAX_AGE {
            return Err(Failure::Stale);
        }
        if let Some(at) = value["disk"]["at_ms"].as_u64()
            && (at > published || now - at > 180_000)
        {
            value["disk"] = json!({"status": "stale"});
        }
        // Replacing a collector directory must not silently retarget an open session.
        let binding = json!([value["node_id"], value["network"]]);
        if self.binding.get_or_init(|| binding.clone()) != &binding {
            return Err(Failure::Binding);
        }
        if !self.mining {
            value
                .as_object_mut()
                .ok_or(Failure::Invalid)?
                .remove("mining");
            value["scopes"] = json!(["node.read"]);
        }
        value["served_at_ms"] = Value::from(now);
        Ok(value)
    }
}

fn read_private(path: &Path) -> Result<Vec<u8>, Failure> {
    let parent = path
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let dir = fs::symlink_metadata(parent).map_err(|_| Failure::Missing)?;
    if !dir.is_dir() || dir.mode() & 0o027 != 0 {
        return Err(Failure::Unsafe);
    }
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(O_NOFOLLOW | O_NONBLOCK)
        .open(path)
        .map_err(|e| {
            if e.kind() == std::io::ErrorKind::NotFound {
                Failure::Missing
            } else {
                Failure::Unsafe
            }
        })?;
    let meta = file.metadata().map_err(|_| Failure::Missing)?;
    if !meta.is_file() || meta.uid() != dir.uid() || meta.mode() & 0o027 != 0 || meta.len() > LIMIT
    {
        return Err(Failure::Unsafe);
    }
    let mut bytes = Vec::new();
    file.take(LIMIT + 1)
        .read_to_end(&mut bytes)
        .map_err(|_| Failure::Missing)?;
    if bytes.len() as u64 > LIMIT {
        return Err(Failure::Invalid);
    }
    Ok(bytes)
}

#[cfg(test)]
mod tests {
    use super::*;
    const MINER: &[u8] = include_bytes!("../contracts/examples/mining.json");
    const NOW: u64 = 1794292008000;
    #[test]
    fn strips_optional_data_and_rechecks_clock() {
        let source = Source::new(PathBuf::new(), false).unwrap();
        let value = source.validate(MINER, NOW + 1).unwrap();
        assert_eq!(value["observed_at_ms"], NOW - 8000);
        assert_eq!(value["served_at_ms"], NOW + 1);
        assert!(value.get("mining").is_none());
        assert_eq!(value["scopes"], json!(["node.read"]));
        assert!(matches!(
            source.validate(MINER, NOW - 1),
            Err(Failure::ExpiredClock)
        ));
        assert!(matches!(
            source.validate(MINER, NOW + MAX_AGE),
            Err(Failure::Stale)
        ));
    }
    #[test]
    fn pins_first_fresh_identity_across_requests() {
        let source = Source::new(PathBuf::new(), false).unwrap();
        let mut next: Value = serde_json::from_slice(MINER).unwrap();
        next["node_id"] = json!("node_00000000000000000000000000000000");
        let data = serde_json::to_vec(&next).unwrap();
        assert!(matches!(
            source.validate(&data, NOW + MAX_AGE),
            Err(Failure::Stale)
        ));
        source.validate(MINER, NOW).unwrap();
        assert!(matches!(source.validate(&data, NOW), Err(Failure::Binding)));
        next = serde_json::from_slice(MINER).unwrap();
        next["network"]["genesis_hash"] = json!(format!("0x{}", "b".repeat(64)));
        assert!(matches!(
            source.validate(&serde_json::to_vec(&next).unwrap(), NOW),
            Err(Failure::Binding)
        ));
        source.validate(MINER, NOW).unwrap();
    }
    #[test]
    fn fail_closed_at_file_boundary() {
        let source = Source::new(PathBuf::new(), true).unwrap();
        let input = String::from_utf8_lossy(MINER);
        for bad in ["\"token\":\"hidden\",", "\"bundle\":\"second\","] {
            let data = input.replacen("\"bundle\":", &format!("{bad}\"bundle\":"), 1);
            assert!(matches!(
                source.validate(data.as_bytes(), NOW),
                Err(Failure::Invalid)
            ));
        }
        assert!(source.validate(MINER, NOW).unwrap().get("mining").is_some());
    }
}
