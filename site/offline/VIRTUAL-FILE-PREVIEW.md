### One read-only virtual text file

The offline Run target has **no access to computer files**. By default any
file operation remains refused, even inside a Plain error handler.

A user can opt in for a single Run to an in-memory namespace with either one
neutral ASCII basename (up to 64 bytes) and UTF-8 text (up to 8192 bytes,
without NUL), or no file by leaving both fields empty. Names cannot contain
paths, separators, spaces, control characters, dot/dotdot components or
Windows reserved device names. Names are case-sensitive. In that namespace,
reading an absent valid name raises the normal Plain file error. An invalid
query name or operation outside this virtual capability is still refused.

Only a whole text read is supported, with the text bytes supplied to the
Worker preserved (no newline conversion in Wasm). The browser textarea follows
standard browser text handling. No file chooser, file existence query, file
write, deletion, copying, network, storage or persistence is provided. Run
clears the opt-in, filename and text; choosing another example or leaving the
page also clears them. No examples prefill a virtual file. Data is never
sent to a server, and appears in output only if the program prints it.

This is an explicit virtual-file preview, not ordinary Errors or actual
filesystem acceptance.
