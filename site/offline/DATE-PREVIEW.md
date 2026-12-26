### Offline date/time subset

The offline browser preview handles ISO dates, fixed numeric offsets and UTC,
calendar arithmetic (including leap-year/month-end clamping), elapsed time, and
the existing date read/format tokens. It never reads the host clock or filesystem.

The named-zone snapshot contains **Europe/Lisbon**, **Europe/Berlin** and
**America/New_York** only. UTC transitions are derived from public-domain IANA
tzdata 2026c, over 2000-01-01T00:00:00Z inclusive through
2037-01-01T00:00:00Z exclusive. The generator validates each pinned source
TZif file against its SHA-256, and emits every transition inside that interval
plus the initial offset. It does not extrapolate POSIX rules. A local date
whose conversion requires an instant outside the interval is refused.
Unbundled named zones are also refused by this limited Run target even when
they are valid on a native installation. Check/Explain remain available.

The native compiler uses system zone data. Exact agreement has only been
checked against the same version/bytes, and historical or changed future
rules can differ across installations. This offline snapshot is not a substitute
for a current full IANA time zone database.

Regenerate from the exact pinned data (IANA source: https://www.iana.org/time-zones). Use
`--tzdata-root` to supply another directory containing the same pinned files.
`python3 tools/generate_offline_zone_tables.py --zones Europe/Lisbon Europe/Berlin America/New_York`
