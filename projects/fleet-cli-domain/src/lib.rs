//! Client-side identity, policies and use cases. This crate has no adapters or
//! third-party dependencies. The role binaries translate API and CLI values.
#![forbid(unsafe_code)]
#![no_std]

#[cfg_attr(test, macro_use)]
extern crate alloc;
use alloc::string::String;

pub mod artifact;
pub mod config;
pub mod enrollment;
pub mod hostfile;
pub mod membership;
pub mod pagination;
pub mod placement;
pub mod project;
pub mod replay;
pub mod selection;
pub mod session;
pub mod status;

// IDs are opaque: preserve spelling, even slashes and percent signs. Only
// adapters encode them, and never as the current or parent directory.
macro_rules! identity {
    ($name:ident) => {
        #[derive(Clone, Debug, Eq, Hash, PartialEq)]
        pub struct $name(String);

        impl $name {
            pub fn new(value: impl Into<String>) -> Option<Self> {
                let value = value.into();
                (!matches!(value.as_str(), "" | "." | "..")).then_some(Self(value))
            }

            pub fn as_str(&self) -> &str {
                &self.0
            }
        }
        impl core::fmt::Display for $name {
            fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
                f.write_str(&self.0)
            }
        }
    };
}
identity!(RunnerId);
identity!(HostId);
identity!(LeaseId);
identity!(ProjectId);
