// Some external Windows C compiler arguments do not accept Win32's verbatim
// path prefix, even though the OS accepts it for file operations. Translate
// only a short directory whose ordinary Win32 spelling has the same meaning.
// Reserve room for a separator, bundled GC headers/library name and NUL.
const CHILD_HEADROOM: usize = 32;
const MAX_PATH: usize = 260;

fn valid_component(component: &str) -> bool {
    if component.is_empty() || component.starts_with(' ') || component.ends_with(' ') || component.ends_with('.')
        || component.chars().any(|c| c < '\u{20}' || matches!(c, '<' | '>' | ':' | '"' | '/' | '|' | '?' | '*')) {
        return false;
    }
    // Ordinary paths recognize DOS device names, including before a suffix.
    let base = component.split('.').next().unwrap_or("").trim_end_matches(' ').to_uppercase();
    if matches!(base.as_str(), "CON" | "PRN" | "AUX" | "NUL" | "CLOCK$" | "CONIN$" | "CONOUT$") {
        return false;
    }
    if let Some(digit) = base.strip_prefix("COM").or_else(|| base.strip_prefix("LPT")) {
        if matches!(digit, "0" | "1" | "2" | "3" | "4" | "5" | "6" | "7" | "8" | "9" | "¹" | "²" | "³") {
            return false;
        }
    }
    true
}

fn valid_components(path: &str, minimum: usize) -> bool {
    let trimmed = path.strip_suffix('\\').unwrap_or(path);
    if trimmed.is_empty() { return minimum == 0 && path.is_empty(); }
    let mut count = 0;
    for part in trimmed.split('\\') {
        if !valid_component(part) { return false; }
        count += 1;
    }
    count >= minimum
}

pub(super) fn ordinary_directory(path: &str) -> Option<String> {
    let rest = path.strip_prefix(r"\\?\")?;
    let ordinary = if let Some(unc) = rest.strip_prefix(r"UNC\") {
        if !valid_components(unc, 2) { return None; }
        format!(r"\\{unc}")
    } else {
        let bytes = rest.as_bytes();
        if bytes.len() < 3 || !bytes[0].is_ascii_alphabetic() || bytes[1] != b':' || bytes[2] != b'\\'
            || !valid_components(&rest[3..], 0) {
            return None;
        }
        rest.to_owned()
    };
    // Do not drop the long-path prefix when the C driver may append a child.
    if ordinary.encode_utf16().count().checked_add(CHILD_HEADROOM)? >= MAX_PATH {
        return None;
    }
    Some(ordinary)
}

#[cfg(test)]
mod tests {
    use super::*;

    // Synthetic Windows drive spellings, never a path from the test host.
    const DRIVE: &str = concat!("C:", r"\");
    const VERBATIM: &str = concat!(r"\\?\", "C:", r"\");

    #[test]
    fn ordinary_equivalent_drive_and_unc() {
        for relative in [r"Program Files\Plain\gc\include", r"plain\gc\lib", "", r"café 📦\gc\include"] {
            let input = format!("{VERBATIM}{relative}");
            assert_eq!(ordinary_directory(&input), Some(format!("{DRIVE}{relative}")));
        }
        for (input, expected) in [
            (r"\\?\UNC\server\share\Plain\gc\include", r"\\server\share\Plain\gc\include"),
            (r"\\?\UNC\server\share\", r"\\server\share\"),
        ] {
            assert_eq!(ordinary_directory(input).as_deref(), Some(expected));
        }
    }

    #[test]
    fn preserve_namespaces_ambiguous_paths_and_devices() {
        for relative in [
            r"Plain.\gc", r"Plain \gc", r" Plain\gc", r"a\..\gc", r"a\.\gc",
            r"a\\gc", r"a/gc", r"NUL.txt\gc", r"COM¹\gc", r"LPT9\gc",
            r"\", r"file:stream\gc",
        ] {
            let input = format!("{VERBATIM}{relative}");
            assert_eq!(ordinary_directory(&input), None, "{input}");
        }
        for input in [
            concat!("C:", r"\Plain\gc\include"), r"\\server\share\gc\include",
            r"\\?\Volume{GUID}\gc\include", r"\\?\GLOBALROOT\Device\Harddisk0",
            concat!(r"\\.\", "C:", r"\Plain"), r"\\?\C:relative", r"\\?\UNC\server",
            r"\\?\UNC\server\share.\gc",
        ] {
            assert_eq!(ordinary_directory(input), None, "{input}");
        }
    }

    #[test]
    fn utf16_limit_reserves_room_for_bundled_header_name() {
        let short = format!("{VERBATIM}{}", "a".repeat(224));
        assert!(ordinary_directory(&short).is_some()); // 3 + 224 + 32 = 259
        let long = format!("{VERBATIM}{}", "a".repeat(225));
        assert!(ordinary_directory(&long).is_none());
        // Count UTF-16 units, not Unicode scalar values or UTF-8 bytes.
        let emoji_short = format!("{VERBATIM}{}", "📦".repeat(112));
        let emoji_long = format!("{VERBATIM}{}", "📦".repeat(113));
        assert!(ordinary_directory(&emoji_short).is_some());
        assert!(ordinary_directory(&emoji_long).is_none());
        assert!(ordinary_directory(&format!(r"\\?\UNC\server\share\{}", "a".repeat(250))).is_none());
    }
}
