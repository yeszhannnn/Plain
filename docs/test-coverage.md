# Test coverage

Add `--coverage` to a test run to see what the tests never reached:

```bash
plain test app.eng --coverage
```

```
PASS It adds a workout
PASS Home
2 tests, 2 passed, 0 failed.
Coverage: 18 of 20 lines, 4 of 6 branches.
  app.eng:7 the "if" was never false.
  app.eng:8 never ran.
  app.eng:30 the "if" was never true.
  helper.eng:2 never ran.
```

It works the same way for apps, for functions without screens and for a whole folder. `plain test --coverage`
tests every file under the current folder and gives one report for all of them.

## What counts

- **A line** counts when a sentence that does something starts on it: in a screen, a tap, a function, a rule or
  the program itself. The first line of a screen, a tap or a rule counts too: it is reached when the screen opens or
  the button is tapped. Declarations (`a workout has …`), the first line of a definition and `that's all.` don't. A line is reached when a sentence on it began, even if that sentence then failed.
- **A branch** is one side of an `if`, written before or after the sentence it guards. An `if` without
  `otherwise` still has two: it was true, and it was false. When several are on one line, they count together.
- Files brought in with `use "helpers.eng".` count. Packages in `plain-packages/` don't.
- A function nothing calls shows as never run.
- The checks the compiler adds (required boxes, who may open a screen) and the test sentences themselves don't count.
- When `--mock` replaces a file in a case, that case says nothing about the file.

What a test reached is kept at once, so a test that fails, times out or stops the program still counts.
Coverage doesn't change the results or the exit code. It can't be combined with `--property`.

## A file for editors and CI

```bash
plain test --coverage coverage.info
```

writes the same report in the LCOV format too, with paths relative to the folder the command runs in.
Editors, `genhtml` and most coverage services read it.
