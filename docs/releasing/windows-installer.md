# Windows MSI authoring preview

This tool prepares WiX 4 XML, not a signed installer. Start with a trusted
release ZIP, its matching SHA-256 sidecar, an independently trusted digest,
and the matching extracted files. The tool verifies the pinned digest, matching
PE architecture and exact payload bytes before producing XML.
Run `python tools/windows_msi_source.py --help` for arguments. Use a new output
path. The tool neither installs the payload nor publishes a release.

For offline schema checks, supply lxml and set PLAIN_WIX4_XSD to a local copy
of the official WiX 4 source schema at revision
75ac516c7b1122b46f606e83675a385a3c045561, SHA-256
4a06f3e09e9b5c2c33d18b080fc4f801d488b9577d1689fa61bf3db0fabca16a.
Run `python -m unittest discover -s tests -p test_windows_msi_source.py`.
The optional schema test performs no downloads.

The full generated v0.4.3 x64 XML validated against that schema. This checks
the document, not Windows Installer behavior. Two small unsigned x64 MSI
fixtures inspected separately used a WiX 3-compatible compiler; they are not
builds of this WiX 4 XML. Building the full package with WiX 4, signing it,
and demonstrating clean native install, upgrade and uninstall with preserved
projects and correct PATH remain separate release requirements.

Component, file and directory identifiers use case-insensitive Windows path
identity. A case-only rename preserves the component GUID and registry key
path across releases; the authored file and directory spelling is retained.
This source invariant is not a native upgrade acceptance test.

The generated File source paths are relative, not private machine paths. On a trusted
native build runner, regenerate against the exact verified extraction and invoke
WiX with that extraction as its only intended bind path (for example,
`wix build -arch x64 -bindpath VERIFIED_PAYLOAD installer.wxs -o plain.msi`). Use
an isolated build directory with no other payload files. Check the compiled
installer contents and signature before installation or publication.
