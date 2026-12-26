# Local calendar component

This app draws a choice that saves at once as a calendar, with the real jQuery UI Datepicker 1.13.2 and
jQuery 3.6.1. The program decides which dates there are, which one is chosen and who may change it. If the
script is missing, the choice is an ordinary one.

Build the local bundle from installed distribution files whose bytes match the SHA-256s listed in
`prepare_assets.py`:

```sh
python examples/apps/calendar/prepare_assets.py /usr/share/javascript examples/apps/calendar/public
cd examples/apps/calendar
plain run calendar.eng
```

No remote script or dependency is loaded. The bundle is generated, not checked in, and includes the dependency
notice. Delete the generated `public/components/` folder to remove the bundle.

## The contract of a component

`the app uses the component script "calendar.js".` names one script, `/components/calendar.js`, in a folder the app
serves. The name is a lowercase ASCII letter, then up to 47 lowercase letters, digits or hyphens, then `.js`: no path
and no address. The page's content security policy stays the same (scripts only from the app itself). The script is
trusted code of the app, not a sandbox.

The script calls `PlainComponents.register(name, factory)` once for each choice it draws. The name is the choice's label
in lowercase with hyphens (`"Pick a date"` is `pick-a-date`). The factory runs for each such choice on the screen. It
gets an empty element, the read-only `{key, label, value, options}` of the choice, and `choose(value)`. Show those as
text, not as HTML. `choose` takes only one of the options and says whether it was passed on; saving, "Saving…", a
refusal and the token are Plain's, the same as without the component.

The factory returns `{update(props), focus(), dispose()}`:

- `update` gets the new values after a save.
- `focus` (optional) puts the focus where it belongs when the screen comes again after a save. Without it, the first
  link, button or box in the element gets it.
- `dispose` runs before the screen goes away: remove timers, listeners and anything outside the element.

After a change of screen the factory runs again with what the program shows now, and an old `choose` does nothing.

To check it in Chromium with the interpreter and both compilers, build the Rust compiler and run from the root:

```sh
python examples/apps/calendar/verify_calendar.py --chromium /path/to/chromium
```
