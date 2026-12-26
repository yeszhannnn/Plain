# Plain package-manager manifests (preview)

A single offline release inventory supplies the stable tag, HTTPS download directory
and expected SHA-256 for Apple Silicon macOS, Intel macOS, x64 Windows and ARM64 Windows. The
generator checks the actual local archives before rendering a Homebrew formula, WinGet
multi-file package manifest and Scoop bucket manifest. No network, signing, submissions, release assets
or host environment are changed by the generator. Local validation does not mean any
manager installed or updated the package. Native installation and update acceptance remains open.

## Render from a verified staging directory

Example inventory shape (real digests must come from the same reviewed release build):

```json
{
  "schema": 1,
  "tag": "v1.2.3",
  "download_base": "https://approved-mirror.example.invalid/releases",
  "sha256": {
    "aarch64-macos": "<lowercase SHA-256>",
    "x86_64-macos": "<lowercase SHA-256>",
    "x86_64-windows": "<lowercase SHA-256>",
    "aarch64-windows": "<lowercase SHA-256>"
  }
}
```

Required names are `plain-<tag>-aarch64-macos.tar.gz`, `plain-<tag>-x86_64-macos.tar.gz`
and both `plain-<tag>-x86_64-windows.zip` and `plain-<tag>-aarch64-windows.zip`. These contain a matching top-level release
directory and its `bin/plain[.exe]`, `lib/plain/zig/zig[.exe]` and
`lib/plain/gc/lib/libgc.a`. The layout gate also requires nonempty
`gc/include/gc.h` and its bundled version, configuration and pthread redirect
headers; the pinned Zig distribution's standard library, compiler runtime and
C headers; and platform-specific resource markers (Windows headers and
MinGW CRT source, or macOS headers and Darwin libSystem stub). The macOS
Plain and Zig files must have owner execute permission. These are checks
of presence, type and permission, not proof that every resource is correct
or that a manager-installed compiler can execute. The current Windows release workflow emits a
`.tar.gz` for the standalone installer. Prepare a separate ZIP from its same
trusted staging directory for the two managers, preserving relative paths and
hashing the ZIP bytes. The converter requires the original tarball SHA-256 sidecar,
checks its exact filename and digest, then makes a separate ZIP and sidecar without
changing either original file. It accepts the standard text and binary checksum
markers. It rejects compressed archives above 512 MiB, expanded TAR data above 1 GiB
and more than 100,000 members. Do not reuse a tarball digest for ZIP or switch the
existing installer to ZIP. The release workflow stages both formats. Only the staged, stable,
ordinary-file layouts documented above are supported; the offline check is not
an authenticator or extractor for arbitrary third-party archives.

```sh
python3 tools/windows_release_zip.py /path/to/artifacts/plain-v1.2.3-x86_64-windows.tar.gz
python3 tools/windows_release_zip.py /path/to/artifacts/plain-v1.2.3-aarch64-windows.tar.gz
python3 tools/release_manifests.py inventory.json /path/to/artifacts /path/to/empty-output --dry-run
python3 tools/release_manifests.py inventory.json /path/to/artifacts /path/to/empty-output
```

Both invocations read the same actual artifacts and report SHA-256 of each output.
Dry run creates nothing. Write mode creates a new directory and refuses to replace
existing files or an existing directory. Neither accepts scripts or path changes
from release metadata. The manager handles its own single command alias/link/shim:
Homebrew links from the preserved bundle in `libexec`, WinGet uses nested portable
`plain` from ZIP, and Scoop uses one architecture-selected nested `bin` shim. Package definitions
do not run the original setup scripts or add manual PATH entries. Resolving the
bundle and measuring the actual PATH result are separate native acceptance checks.

## Primary rule references and local proof

- [Homebrew Formula Cookbook](https://docs.brew.sh/Formula-Cookbook) and
  [Homebrew Formula API](https://rubydoc.brew.sh/Formula): platform-specific DSL,
  a formula's private libexec and manager-owned symlink.
  The generated formula passed Homebrew portable Ruby 4.0.10 syntax parsing.
  Ruby parse and static checks are not `brew audit`, loading the Homebrew DSL,
  or a Brew-managed installation.
- [Microsoft WinGet manifest guide](https://learn.microsoft.com/en-us/windows/package-manager/package/manifest)
  and the official [version](https://aka.ms/winget-manifest.version.1.10.0.schema.json),
  [installer](https://aka.ms/winget-manifest.installer.1.10.0.schema.json)
  and [defaultLocale](https://aka.ms/winget-manifest.defaultLocale.1.10.0.schema.json) v1.10.0 schemas:
  the three emitted files matched the primary Draft 7 schemas. SHA-256:
  version `330a3ece4ed602afb0c4f35290d14dec1e188e7b3c2fb330893ac3daac82b547`,
  installer `cca7bea1fbdaa18a3d5231de7f9f896b1dd41283c33a03a0565771861d393b31`,
  defaultLocale `77e406d25b35f908f70fb893335155e9e8a83aa59a6f3e9f959692e995e51e3c`.
  The official singleton schema permits only one installer; the two-architecture
  package therefore requires the multi-file form. This is not a community submission.
- Scoop App Manifests guide and official JSON Schema (`schema.json` in the Scoop source distribution):
  emitted JSON matched the downloaded primary Draft 7 schema,
  SHA-256 `64ec829c70758d3fba2c8c168a5901a64408a6493efda25f172b0fe4505caac0`.
  The URL/digest are shared with WinGet. No custom install/update script in Scoop.

The tested fixtures contain
cross-linked Mach-O ARM64/x64 and Windows x64 PE-format test executables and the
existing ARM64 Plain harmless-program cross-build probe (PE32+, machine ARM64,
SHA-256 `efb1cf244fd3aeb8d3d28cac7e59fba627e55050e4bef3e817b7d4adbd971d8a`).
The synthetic packages place the same architecture-specific executable in both
Plain and Zig slots and use placeholder GC/library/header resources solely
for layout testing. They are not signed releases,
full Plain compiler/toolchain packages, or executions on target OS.

To reproduce a format-only fixture set with local cross compilers:

```sh
d=$(mktemp -d)
printf 'int main(void) { return 0; }\n' > "$d/probe.c"
for arch in arm64 x86_64; do
  clang --target="$arch-apple-macos11" -c "$d/probe.c" -o "$d/$arch.o" || exit
  ld64.lld -arch "$arch" -platform_version macos 11.0 11.0 -e _main -o "$d/$arch" "$d/$arch.o" || exit
done
clang --target=x86_64-pc-windows-msvc -c "$d/probe.c" -o "$d/windows.obj"
lld-link /entry:main /subsystem:console /nodefaultlib /machine:x64 "/out:$d/windows.exe" "$d/windows.obj"
clang --target=aarch64-pc-windows-msvc -c "$d/probe.c" -o "$d/arm.obj"
lld-link /entry:main /subsystem:console /nodefaultlib /machine:arm64 "/out:$d/windows-arm64.exe" "$d/arm.obj"
PLAIN_MANIFEST_FIXTURES="$d" PLAIN_MANIFEST_SCHEMAS=/path/to/primary/schemas \
  PLAIN_TEST_RUBY=/path/to/ruby python3 -B -m unittest discover -s tests -p test_release_manifests.py -v
```

The optional schema path contains `winget-version.json`, `winget-installer.json`,
`winget-defaultLocale.json` and `scoop.json` at the hashes above and uses installed
PyYAML and jsonschema. The tests reject schema network references.
Eight manifest tests and four ZIP conversion tests passed with the validation
options enabled, using the ARM64 probe described above. The dry-run and write
digests matched; incomplete layouts, bad hashes/base URLs, collisions, traversal,
symlinks, reserved Windows names and incorrect PE and Mach-O architectures were rejected. The ZIP
converter produced identical bytes across different tar entry orders/timestamps
on both architectures, preserving the original tarball and legacy checksum;
existing ZIP/checksum files were not overwritten and a missing or mismatched legacy digest refused conversion. Changing the tag changed all
three package-manager definitions. The generated manifests use the reserved
`.invalid` fixture URI.

The resource markers match the current release workflow's pinned upstream
toolchains. Read-only archive listings of Zig 0.14.1 for both macOS targets
and the two Windows ziglang wheels were verified against the workflow SHA-256
pins; the common Zig resources and each target-specific resource were
nonempty. The pinned Boehm GC 8.2.8 source archive has all four checked
headers, and the build script copies them. The Mac packaging trim removes
Windows/MinGW and WASI resources, not the Mac resource markers checked here.
These upstream layout checks do not verify a built Mac Plain archive or
native execution; if the release workflow changes its toolchain layout,
recheck these gates against the new pinned distributions.

The strengthened layout regression rejects a matching-checksum archive
with each individual core build resource missing (both Windows and both
macOS architectures), an empty GC header, or a macOS Plain/Zig executable
without owner execute permission. The previously generated manifest bytes
still validate against the pinned primary WinGet and Scoop schemas; both
write and dry run reject invalid layouts before producing output. A known
real legacy v0.4.3 Windows x64 ZIP passes the strengthened layout check,
without requiring new release metadata that was absent in older archives.
Set `PLAIN_MANIFEST_LEGACY_WINDOWS_ZIP` to that verified ZIP (SHA-256
`795c0fade1496efdd8f7246d99f547a692cbd68c5ceba11572595829bcf6c483`)
to rerun the optional offline control. This is not a native package-manager
install or an all-platform release verification.

Run the conversion tests separately: `python3 -B -m unittest discover -s tests -p test_windows_release_zip.py -v`.

## Native acceptance still needed

Use clean, disposable target VMs and two real release versions from the same build
workflow; allow only the approved private HTTPS mirror/test source. Run each manager
in a separate profile, record initial PATH, app resolution and install scope, enable
local manifests for WinGet only in the disposable VM when explicitly approved, and
use a private Homebrew tap and Scoop bucket. No community registration is required
for this rehearsal.

1. Install N, then open a fresh shell, resolve exactly one intended `plain`,
   compare `plain --version` to N and build/run a harmless program to prove the
   portable link can reach its bundled Zig/GC with no standalone compiler on PATH.
2. Advance the same test repository to N+1, upgrade via the same manager, then
   repeat version/build/run. Check entries in scope by normalized directory (including
   Windows case, separators and trailing slashes), not just string comparison.
   The package contributes no duplicates; shared manager bin/shims may already exist.
3. Remove via that manager, confirm no stale Plain link/shim, registered package,
   or duplicate PATH entry remains in a fresh shell. A pre-existing shared manager PATH
   entry is permitted. Do not run the unrelated `plain update` program as a substitute
   for the manager. Capture actual manager versions, bundle digests, commands, status
   and warnings on both macOS architectures and both Windows architectures.

The linked Windows artifact layout/canonical executable resolution, install and
upgrade/uninstall behavior, and PATH measurements require this native test. Public
manager submissions, signatures and owner approvals are deliberately separate.
