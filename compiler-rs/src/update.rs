//! Release lookup and updates for managed installations.
use std::env;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

pub(crate) const PUBLIC_REPOSITORY: &str = include_str!("../../release-repository");
#[cfg(not(windows))]
const INSTALLER: &str = include_str!("../../install.sh");

fn release_repository() -> Option<String> {
    env::var("PLAIN_REPO").ok().filter(|s| !s.is_empty())
        .or_else(|| (!PUBLIC_REPOSITORY.trim().is_empty()).then(|| PUBLIC_REPOSITORY.trim().to_owned()))
}

fn version_parts(version: &str) -> Option<[u64; 3]> {
    let mut parts = version.split('.');
    let mut result = [0; 3];
    for n in &mut result {
        let part = parts.next()?;
        if part.is_empty() || !part.bytes().all(|b| b.is_ascii_digit()) || (part.len() > 1 && part.starts_with('0')) {
            return None;
        }
        *n = part.parse().ok()?;
    }
    parts.next().is_none().then_some(result)
}

pub fn version() -> &'static str {
    option_env!("PLAIN_RELEASE_TAG")
        .and_then(|tag| tag.strip_prefix('v'))
        .filter(|s| version_parts(s).is_some())
        .unwrap_or(env!("CARGO_PKG_VERSION"))
}

fn home() -> Option<PathBuf> {
    env::var_os("HOME").filter(|p| !p.is_empty()).map(PathBuf::from).filter(|p| p.is_absolute())
}

#[cfg(not(windows))]
fn install_root() -> Option<PathBuf> {
    let exe = env::current_exe().ok()?.canonicalize().ok()?;
    let bin = exe.parent()?;
    let root = bin.parent()?;
    if !matches!(env::consts::OS, "linux" | "macos") || !exe.ends_with("bin/plain") {
        return None;
    }
    let configured = env::var_os("PLAIN_HOME").filter(|p| !p.is_empty()).map(PathBuf::from)
        .or_else(|| Some(home()?.join(".plain")));
    if !root.join(".plain-install").is_file() && configured.and_then(|p| p.canonicalize().ok()).as_deref() != Some(root) {
        return None;
    }
    if !root.join("lib/plain/zig/zig").is_file() || !root.join("lib/plain/gc/lib/libgc.a").is_file() {
        return None;
    }
    Some(root.to_path_buf())
}

#[cfg(windows)]
fn install_root() -> Option<PathBuf> {
    let exe = env::current_exe().ok()?.canonicalize().ok()?;
    // Canonicalization on Windows yields a verbatim path. The native
    // installer/toolchain expects an ordinary drive or UNC path.
    let text = exe.to_str()?;
    let ordinary = if let Some(unc) = text.strip_prefix(r"\\?\UNC\") {
        PathBuf::from(format!(r"\\{unc}"))
    } else if let Some(drive) = text.strip_prefix(r"\\?\") {
        let bytes = drive.as_bytes();
        if bytes.len() < 3 || !bytes[0].is_ascii_alphabetic()
            || bytes[1] != b':' || bytes[2] != b'\\'
        {
            return None;
        }
        PathBuf::from(drive)
    } else {
        exe
    };
    if !ordinary.ends_with("bin/plain.exe") {
        return None;
    }
    let root = ordinary.parent()?.parent()?;
    let marker = std::fs::read_to_string(root.join(".plain-install")).ok()?;
    if marker.trim() != format!("v{}", version())
        || !root.join("lib/plain/zig/zig.exe").is_file()
        || !root.join("lib/plain/gc/lib/libgc.a").is_file()
    {
        return None;
    }
    Some(root.to_path_buf())
}

// Encode a fixed script for PowerShell's -EncodedCommand. Nothing from the
// installation path, release repository, or tag is interpolated into the script.
#[cfg(any(windows, test))]
fn encode_powershell(source: &str) -> String {
    const ALPHABET: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let bytes: Vec<u8> = source.encode_utf16().flat_map(u16::to_le_bytes).collect();
    let mut out = String::new();
    for chunk in bytes.chunks(3) {
        let a = chunk[0];
        let b = chunk.get(1).copied().unwrap_or(0);
        let c = chunk.get(2).copied().unwrap_or(0);
        out.push(ALPHABET[(a >> 2) as usize] as char);
        out.push(ALPHABET[(((a & 3) << 4) | (b >> 4)) as usize] as char);
        out.push(if chunk.len() >= 2 { ALPHABET[(((b & 15) << 2) | (c >> 6)) as usize] as char } else { '=' });
        out.push(if chunk.len() == 3 { ALPHABET[(c & 63) as usize] as char } else { '=' });
    }
    out
}

#[cfg(test)]
#[test]
fn powershell_utf16_encoding() {
    assert_eq!(encode_powershell(""), "");
    assert_eq!(encode_powershell("a"), "YQA=");
    assert_eq!(encode_powershell("ab"), "YQBiAA==");
    assert_eq!(encode_powershell("abc"), "YQBiAGMA");
    assert_eq!(encode_powershell("café"), "YwBhAGYA6QA=");
}

#[cfg(any(windows, test))]
fn windows_update_source(installer: &str, helper: &str) -> String {
    // The helper writes only the readiness line to stdout; diagnostics stay
    // available after the initiating process exits. It pins the parent handle
    // while the parent is alive, then requires a second acknowledgement before
    // allowing the static installer block to run. EOF or a missing reply never
    // authorizes an install, even after PID reuse.
    // Keep this documentation here rather than in the encoded script to
    // preserve the safe Windows command-line budget.
    // Git may check out PowerShell files with CRLF on Windows. Normalize line
    // endings before UTF-16 encoding to preserve the command-line size budget.
    format!("$script:PlainUpdateInstaller = {{\n{}\n}}\n{}",
            installer.replace("\r\n", "\n"), helper.replace("\r\n", "\n"))
}

#[cfg(test)]
#[test]
fn windows_update_command_budget() {
    let installer = include_str!("../../install.ps1");
    let helper = include_str!("windows_update.ps1");
    let lf = windows_update_source(&installer.replace("\r\n", "\n"), &helper.replace("\r\n", "\n"));
    let crlf = windows_update_source(&with_crlf(installer), &with_crlf(helper));
    assert_eq!(lf, crlf);
    let encoded_len = encode_powershell(&lf).len();
    assert!(encoded_len <= 30000, "Windows update command length: {encoded_len}");
}

#[cfg(test)]
fn with_crlf(text: &str) -> String {
    text.replace("\r\n", "\n").replace('\n', "\r\n")
}

#[cfg(any(windows, test))]
#[cfg_attr(not(windows), allow(dead_code))]
fn launch_windows_update(root: &Path, repo: &str, tag: &str) -> Result<(), String> {
    use std::io::{BufRead, BufReader, Read, Write};
    use std::sync::mpsc;
    use std::time::Duration;

    let valid_repo = |part: &str| !part.is_empty()
        && part.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_' | b'.'));
    let Some((owner, repository)) = repo.split_once('/') else {
        return Err("Invalid release repository.".into());
    };
    if !valid_repo(owner) || !valid_repo(repository) {
        return Err("Invalid release repository.".into());
    }
    let system = env::var_os("SystemRoot").map(PathBuf::from)
        .filter(|path| path.is_absolute())
        .ok_or("Windows system directory is unavailable.")?;
    let powershell = system.join("System32/WindowsPowerShell/v1.0/powershell.exe");
    if !powershell.is_file() {
        return Err("Windows PowerShell is unavailable.".into());
    }
    let source = windows_update_source(include_str!("../../install.ps1"), include_str!("windows_update.ps1"));
    let encoded = encode_powershell(&source);
    // Windows CreateProcess limits the complete UTF-16 command line to 32767
    // code units. Keep headroom for the absolute PowerShell path and flags.
    if encoded.len() > 30000 {
        return Err("The Windows update helper is too large to start safely.".into());
    }
    let working_directory = root.parent().ok_or("Plain has no installation parent directory.")?;
    let mut child = Command::new(powershell)
        .current_dir(working_directory)
        .args(["-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", &encoded])
        .env("PLAIN_HOME", root)
        .env("PLAIN_REPO", repo)
        .env("PLAIN_VERSION", tag)
        .env("PLAIN_NO_MODIFY_PATH", "1")
        .env("PLAIN_UPDATE_PARENT_ID", std::process::id().to_string())
        .env("PLAIN_UPDATE_EXPECTED", version())
        .stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::inherit())
        .spawn().map_err(|_| "I couldn't start the Windows Plain installer.")?;
    let Some(stdout) = child.stdout.take() else {
        let _ = child.kill();
        let _ = child.wait();
        return Err("The Windows update helper has no readiness pipe.".into());
    };
    let (sender, receiver) = mpsc::channel();
    std::thread::spawn(move || {
        let mut line = String::new();
        let ready = BufReader::new(stdout.take(64)).read_line(&mut line).is_ok()
            && line.trim_end_matches(['\r', '\n']) == "PLAIN_UPDATE_READY";
        let _ = sender.send(ready);
    });
    if receiver.recv_timeout(Duration::from_secs(20)) != Ok(true) {
        let _ = child.kill();
        let _ = child.wait();
        return Err("The Windows update helper could not prepare safely.".into());
    }
    let acknowledged = child.stdin.take().is_some_and(|mut input| {
        input.write_all(b"PLAIN_UPDATE_GO\n").is_ok()
    });
    if !acknowledged {
        let _ = child.kill();
        let _ = child.wait();
        return Err("The Windows update helper could not be acknowledged.".into());
    }
    println!("The Windows update is ready and will start after Plain exits.");
    Ok(())
}

fn latest(timeout: &str, repo: &str) -> Result<String, String> {
    let endpoint = format!("https://api.github.com/repos/{repo}/releases/latest");
    let response = Command::new("curl")
        .args(["--fail", "--silent", "--proto", "=https", "--connect-timeout", timeout, "--max-time", timeout,
               "--max-filesize", "4194304", &endpoint])
        .output().map_err(|_| "Plain needs curl to look up releases.")?;
    if !response.status.success() {
        return Err("I couldn't check for a Plain release. Try again when GitHub is reachable.".into());
    }
    let release: serde_json::Value = serde_json::from_slice(&response.stdout)
        .map_err(|_| "GitHub didn't return a Plain release.")?;
    let tag = release["tag_name"].as_str().filter(|tag| {
        tag.strip_prefix('v').and_then(version_parts).is_some()
            && release["draft"] != true && release["prerelease"] != true
    }).ok_or("GitHub didn't return a stable Plain release.")?;
    Ok(tag.to_owned())
}

fn newer(tag: &str) -> bool {
    tag.strip_prefix('v').and_then(version_parts) > version_parts(version())
}

pub fn update() -> Result<(), String> {
    #[cfg(windows)]
    let root = install_root().ok_or("plain update works with a managed Windows release installed by install.ps1. Use your original installation method to update this copy.")?;
    #[cfg(not(windows))]
    let root = install_root().ok_or("plain update works with a release installed by install.sh. Use your original installation method to update this copy.")?;
    let repo = release_repository().ok_or("This copy of Plain has no configured release repository.")?;
    let tag = latest("15", &repo)?;
    if !newer(&tag) {
        println!("Plain {} is up to date.", version());
        return Ok(());
    }
    #[cfg(windows)]
    return launch_windows_update(&root, &repo, &tag);
    #[cfg(not(windows))]
    let status = Command::new("sh")
        .args(["-c", INSTALLER, "plain update", "--update", &tag])
        .env("PLAIN_REPO", &repo)
        .arg(&root)
        .arg(version())
        .stdin(Stdio::null())
        .status().map_err(|_| "I couldn't start the Plain installer.")?;
    #[cfg(not(windows))]
    if status.success() { Ok(()) } else { Err("Plain could not finish the update.".into()) }
}

fn cache_path() -> Option<PathBuf> {
    let cache = env::var_os("XDG_CACHE_HOME").map(PathBuf::from).filter(|p| p.is_absolute())
        .or_else(|| Some(home()?.join(".cache")))?;
    Some(cache.join("plain").join("release-check"))
}

#[cfg(unix)]
fn claim_check(path: &Path) -> Option<()> {
    use std::fs::{self, OpenOptions};
    use std::io::{Read, Seek, SeekFrom, Write};
    use std::os::fd::AsRawFd;
    use std::time::{SystemTime, UNIX_EPOCH};

    extern "C" {
        fn flock(fd: std::ffi::c_int, operation: std::ffi::c_int) -> std::ffi::c_int;
    }
    fs::create_dir_all(path.parent()?).ok()?;
    let mut file = OpenOptions::new().create(true).truncate(false).read(true).write(true).open(path).ok()?;
    // Both Linux and Darwin use 2 for an exclusive lock and 4 for non-blocking.
    if unsafe { flock(file.as_raw_fd(), 2 | 4) } != 0 {
        return None;
    }
    let now = SystemTime::now().duration_since(UNIX_EPOCH).ok()?.as_secs();
    let mut timestamp = String::new();
    (&mut file).take(64).read_to_string(&mut timestamp).ok()?;
    if timestamp.trim().parse::<u64>().is_ok_and(|last| now >= last && now - last < 86_400) {
        return None;
    }
    file.seek(SeekFrom::Start(0)).ok()?;
    file.set_len(0).ok()?;
    writeln!(file, "{now}").ok()
}

#[cfg(not(unix))]
fn claim_check(_: &Path) -> Option<()> { None }

pub fn notify() {
    if env::var_os("PLAIN_NO_UPDATE_CHECK").is_some_and(|v| !v.is_empty()) || install_root().is_none() {
        return;
    }
    let Some(repo) = release_repository() else { return };
    if cache_path().and_then(|path| claim_check(&path)).is_none() {
        return;
    }
    if let Ok(tag) = latest("2", &repo) {
        if newer(&tag) {
            eprintln!("Plain {tag} is available. Update with plain update.");
        }
    }
}
