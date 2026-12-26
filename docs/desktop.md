# Native desktop preview

This deliberately narrow optional backend checks the authored Plain source
and translates fixed screen markers into a bounded local model. The Qt 6
launcher uses PySide6 Essentials native widgets, not a browser, webview,
local HTTP listener or server. The existing Plain compiler commands and the
ordinary app runtime do not select this preview automatically.

The supported app has a title, 2–8 fixed screens, literal headings, local
links, one required bounded text box, one save tap assigning the draft and
jumping to a known screen, and a display of the saved value. Names and labels
come from the source. Imports, web access restrictions, accounts, unsupported
forms and arbitrary effects are refused rather than silently mapped.
The portable literal memory filename stays inside an explicit data directory.
QLockFile prevents two active writers and QSaveFile replaces a valid record
atomically with no direct-write fallback. Invalid input and unsuccessful
saves retain the draft and the previous record. Malformed existing data is
refused. If the record path becomes a nonregular file while the editor is
open, the next save is refused before Qt opens it. A changed, created or
deleted record also refuses a stale save; the user can reopen to see the new
state, then save a new draft. This is not protection against races in an
untrusted data directory. Use a trusted private data directory; saved text is not encrypted.

## Build and run locally

In a separate Python virtual environment, install the optional build tools:

```sh
python -m pip install PySide6-Essentials==6.11.3 PyInstaller==6.22.3
python tools/desktop_preview.py tests/desktop/notebook.eng --check
python tools/build_desktop_preview.py tests/desktop/notebook.eng --output preview-package
```

The builder checks the source, serializes a bounded model, verifies a
round trip, and packages the model and native widgets in a new one-directory
application for the current operating system. It refuses an existing output
directory. The packaged runtime does not need the Plain compiler, the
original `.eng` file or an HTTP service. Build separately on each target OS.
The output is a local development package, not a signed installer or release.

On Linux, inspect the packaged app without a display:

```sh
./preview-package/plain-desktop --check
```

On an actual graphical desktop, run the executable (the Windows build uses
`plain-desktop.exe`) with the data directory argument:

```sh
./preview-package/plain-desktop --data-dir notebook-data
```

Type a note, press **Save note**, close and relaunch, then select **View saved
note**. The launcher refuses a missing Linux graphical environment or an
offscreen platform rather than claiming a visible window.

## Verification and limitations

```sh
python -m unittest discover -s tests -p test_desktop_preview.py -v
```

The Qt offscreen unit tests drive native widgets through input events, check
navigation and validation, verify a second process reads the saved note, and
exercise a real save refusal. Offscreen tests are not a visible-window test.
A Linux x64 one-directory build and its packaged `--check` have been exercised;
real windows and native packages on Windows/macOS/Linux still require
acceptance. There is no Rust desktop lowering yet. Before distributing a
package, review and fulfill the applicable Qt/PySide and bundled third-party
license requirements, package/sign it through the release process, and test
on the target operating system. No publication is performed by the builder.
