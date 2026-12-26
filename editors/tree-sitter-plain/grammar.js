// Concrete editor syntax. Line fragments remain separate even when the
// compiler joins them; semantic phrases and diagnostics belong to plain lsp.
// A quoted literal may cross physical lines only at a Plain continuation.
// The quote scanner treats internal apostrophes as part of a single-quoted word.
// Unicode whitespace shared by the Python and Rust tokenizers, except LF:
// LF remains an authored physical-line boundary (including CRLF).
const horizontal = String.raw`[ \t\r\f\v\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]`;
const skipped = String.raw`(?:${horizontal}*(?:(?:note:|#)[^\r\n]*)?\r?\n)*`;
const join = (space) => String.raw`(?:(?:,|${space}(?:and(?:${horizontal}+then)?|or|with|of|to|by))${horizontal}*\r?\n${skipped}${horizontal}*|\r?\n${skipped}${horizontal}*(?:and[ \t]+then|followed[ \t]+by)[ \t]+)`;
// Parenthesized phrases can span physical lines under the same continuation rule.
const groupJoin = new RegExp(join(''), 'i');
const quoted = (marks, apostrophe) => {
  const internal = apostrophe ? String.raw`|[\p{L}\p{N}](?:['‘’][\p{L}\p{N}])+` : '';
  return new RegExp(String.raw`[${marks}](?:[^${marks}\\\r\n]|\\[^\r\n]|${join(horizontal + "+")}${internal})*[${marks}]`, 'i');
};

module.exports = grammar({
  name: 'plain',
  extras: _ => [new RegExp(horizontal + "+")],
  rules: {
    source_file: $ => seq(repeat(choice($._newline, seq($.line, $._newline))), optional($.line)),
    _newline: _ => /\n/,
    line: $ => choice($.comment, repeat1(choice($.phrase, $.stop))),
    comment: _ => token(prec(2, choice(/#[^\n]*/, /[nN][oO][tT][eE]:[^\n]*/))),
    phrase: $ => prec.right(repeat1($._part)),
    stop: _ => choice('.', ':'),
    _part: $ => choice($.group, $.string, $.word, $.number, $.clock, $.operator, $.comma),
    group: $ => seq('(', repeat(choice($._part, $.continuation)), ')'),
    continuation: _ => token(groupJoin),
    comma: _ => ',',
    clock: _ => /[0-9]{1,2}:[0-9]{2}(:[0-9]{2})?/,
    number: _ => /[0-9]+(\.[0-9]+)?/,
    word: _ => /[\p{L}_][\p{L}\p{N}_]*(['’‘-][\p{L}][\p{L}\p{N}_]*)*/,
    operator: _ => /[+*×\/<>!=&|%$@#?;\[\]{}~^\x60\\-]+/,
    string: _ => token(choice(quoted('"“”', false), quoted("'‘’", true)))
  }
});
