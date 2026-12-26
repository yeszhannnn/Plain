//! Lists the reference tools' files so that `reference.rs` can carry them inside the compiler.

use std::{env, fs, path::{Path, PathBuf}};

fn collect(root: &Path, folder: &str, found: &mut Vec<PathBuf>) {
    println!("cargo:rerun-if-changed={}", root.join(folder).display());
    let mut entries: Vec<_> = fs::read_dir(root.join(folder)).expect(folder)
        .map(|entry| entry.expect(folder)).collect();
    entries.sort_by_key(|entry| entry.file_name());
    for entry in entries {
        let name = entry.file_name().into_string().expect("file names are plain text");
        let path = format!("{folder}/{name}");
        if entry.file_type().expect(folder).is_dir() {
            if name != "__pycache__" { collect(root, &path, found); }
        } else if !name.ends_with(".pyc") && !name.starts_with('.') {
            found.push(path.into());
        }
    }
}

fn main() {
    let root = Path::new(&env::var("CARGO_MANIFEST_DIR").unwrap()).parent().unwrap().to_path_buf();
    let mut found: Vec<PathBuf> = ["engc.py", "lexicon.json", "release-repository"].map(PathBuf::from).into();
    for folder in ["editions", "plainc", "runtime"] { collect(&root, folder, &mut found); }
    let mut list = String::from("&[\n");
    for path in found {
        println!("cargo:rerun-if-changed={}", root.join(&path).display());
        let name = path.to_str().unwrap();
        list += &format!("    ({name:?}, include_bytes!({:?})),\n", root.join(&path));
    }
    list += "]\n";
    fs::write(Path::new(&env::var("OUT_DIR").unwrap()).join("reference_files.rs"), list).unwrap();
}
