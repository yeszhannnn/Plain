//! A few commands (the debug adapter, database and edition migrations) run the reference tools, which are written
//! in Python. Their files travel inside the compiler, so an installed `plain` needs only Python itself.

use std::{ffi::OsStr, fs, io, path::{Path, PathBuf}, process::{Command, ExitStatus}};

const FILES: &[(&str, &[u8])] = include!(concat!(env!("OUT_DIR"), "/reference_files.rs"));

/// A private folder with the reference tools, removed when it goes out of scope.
pub struct Tools(PathBuf);

impl Tools {
    pub fn unpack() -> io::Result<Tools> {
        let base = std::env::temp_dir();
        let mut tries = 0u32;
        let tools = loop {
            let stamp = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_nanos());
            let folder = base.join(format!("plain-tools-{}-{stamp:x}-{tries}", std::process::id()));
            let mut builder = fs::DirBuilder::new();
            #[cfg(unix)]
            std::os::unix::fs::DirBuilderExt::mode(&mut builder, 0o700);
            // `create` refuses a folder or a link that is already there, so nobody else can prepare it.
            match builder.create(&folder) {
                Ok(()) => break Tools(folder),
                Err(e) if e.kind() == io::ErrorKind::AlreadyExists && tries < 16 => tries += 1,
                Err(e) => return Err(e),
            }
        };
        for (name, bytes) in FILES {
            let path = tools.0.join(name);
            fs::create_dir_all(path.parent().unwrap())?;
            fs::write(path, bytes)?;
        }
        Ok(tools)
    }

    pub fn path(&self, name: &str) -> PathBuf { self.0.join(name) }
}

impl Drop for Tools {
    fn drop(&mut self) { let _ = fs::remove_dir_all(&self.0); }
}

/// Python 3: `PLAIN_PYTHON`, or `python3` (`python` on Windows, where that is its name).
pub fn python() -> Command {
    let chosen = std::env::var_os("PLAIN_PYTHON").filter(|name| !name.is_empty());
    let mut command = Command::new(chosen.unwrap_or_else(|| if cfg!(windows) { "python" } else { "python3" }.into()));
    command.env("PYTHONDONTWRITEBYTECODE", "1");
    command
}

/// Runs `engc.py` with these arguments: the one named by `variable` in the environment, or the one carried here.
pub fn engc<I: IntoIterator<Item = S>, S: AsRef<OsStr>>(variable: &str, args: I) -> io::Result<ExitStatus> {
    if let Some(own) = std::env::var_os(variable).filter(|path| !path.is_empty()) {
        return python().arg(Path::new(&own)).args(args).status();
    }
    let tools = Tools::unpack()?;
    python().arg(tools.path("engc.py")).args(args).status()
}
