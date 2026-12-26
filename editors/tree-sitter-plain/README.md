# Plain editor grammar

This Tree-sitter grammar describes the concrete text of an edition 2026 source
file: comments, phrase fragments, nested parentheses, quoted text, clock and
decimal literals, the Unicode multiplication operator, shared Unicode
whitespace, and punctuation. Parenthesized phrases and quoted literals
can follow physical-line continuation rules; skipped comment and blank lines
within a continued token are part of that token. Compiler normalization,
names, types and sentence meaning are not inferred by this parser. A successful parse is not a
successful Plain check. Use the compiler language server for semantic results.

Tree-sitter CLI 0.27.3 was used to generate the ABI 14 C parser. From this
directory, regenerate and test it with:

```sh
tree-sitter generate --abi 14
tree-sitter test -p .
tree-sitter test --wasm -p .
tree-sitter query -p . queries/highlights.scm ../../tests/fixtures/editor_preview/dispatch.eng
list=$(mktemp)
trap 'rm -f "$list"' EXIT
find ../../examples -type f -name '*.eng' | sort > "$list"
tree-sitter parse -q -p . --paths "$list" --stat
tree-sitter parse --wasm -q -p . --paths "$list" --stat
```

The Wasm commands require the Tree-sitter WASI toolchain. The generated C and
JSON files are parser source; the Wasm artifact and parser caches are not
tracked. These tests do not install an editor, extension, compiler or language
server. This grammar alone
does not register a language in Zed or provide completion and diagnostics.

The focused incremental/highlight smoke also runs the authored Unicode
fixture against the compiler and checks native and Wasm parse-tree agreement
after simulated edits. From the repository root, using already installed tools:

    python3 tests/editor_tree_sitter.py /absolute/path/to/tree-sitter --plain /absolute/path/to/plain --wasm

Omit --wasm if the Tree-sitter WASI toolchain is unavailable. This exercises
the real CLI parser and highlights, not the Zed editor.
