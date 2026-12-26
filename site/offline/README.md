# What the offline playground runs

Check and Explain are the real compiler. Run is an interpreter for single-file console programs, compiled to
WebAssembly: arithmetic, lists, record fields, functions, JSON, patterns, exact numbers, money and dates. It has no
computer files, network, foreign code or live prompts, and says so when a program asks for one.

- **Answers written before the run.** Type one line for each answer the program will ask for (up to 8192 bytes and 256
  lines); an empty line is an empty answer, and after the last line input has ended. They are used once and cleared.
- **One text file.** Give a name (up to 64 ASCII letters, without paths) and its text (up to 8192 bytes), or leave both
  empty for no file. A run can only read it whole; it is cleared afterwards. Nothing is stored or sent anywhere.
- **Dates.** ISO dates, UTC, fixed offsets and three time zones: Europe/Lisbon, Europe/Berlin and America/New_York, from
  2000 through 2036. Another zone or year is refused. The tables come from IANA tzdata 2026c, checked by their
  SHA-256; make them again with
  `python3 tools/generate_offline_zone_tables.py --zones Europe/Lisbon Europe/Berlin America/New_York`.
