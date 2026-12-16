#[path = "src/context/address.rs"]
mod address;
#[path = "src/context/source.rs"]
mod source;
use std::{env, fs, path::Path};

fn walk(root: &Path, rel: &str, sources: &mut Vec<source::Source>, dirs: &mut Vec<String>) {
    dirs.push(rel.to_owned());
    let dir = root.join(rel);
    let mut entries: Vec<_> = fs::read_dir(&dir)
        .unwrap_or_else(|e| panic!("{}: {e}", dir.display()))
        .map(|e| e.expect("directory entry"))
        .collect();
    entries.sort_by_key(|e| e.file_name());
    for entry in entries {
        let name = entry.file_name().into_string().expect("UTF-8 source name");
        let child = if rel.is_empty() {
            name.clone()
        } else {
            format!("{rel}/{name}")
        };
        let kind = entry.file_type().expect("file type");
        if kind.is_symlink() {
            panic!("context/topics/{child}: symlinked sources are not accepted");
        } else if kind.is_dir() {
            walk(root, &child, sources, dirs);
        } else {
            let text = fs::read_to_string(entry.path())
                .unwrap_or_else(|e| panic!("context/topics/{child}: {e}"));
            sources.push(source::Source { file: child, text });
        }
    }
}

fn main() {
    let root = Path::new("context/topics");
    println!("cargo::rerun-if-changed=context/topics");
    println!("cargo::rerun-if-changed=src/context/source.rs");
    println!("cargo::rerun-if-changed=src/context/address.rs");
    let (mut sources, mut dirs) = (Vec::new(), Vec::new());
    walk(root, "", &mut sources, &mut dirs);
    let compiled = source::compile(&sources, &dirs)
        .unwrap_or_else(|e| panic!("invalid context catalog: context/topics/{e}"));
    let out = Path::new(&env::var("OUT_DIR").expect("OUT_DIR")).join("context.rs");
    fs::write(out, source::emit(&compiled)).expect("write context catalog");
}
