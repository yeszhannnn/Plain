### Prewritten terminal input (not interactive prompts)

This optional offline preview accepts a user-authored, one-use stdin transcript.
Enter answers in the order the program will ask; one line per answer. A blank
answer needs an actual blank line. An empty transcript means end of input.
The editor does not prefill answers, infer them from examples, or echo them
except when the Plain program explicitly prints them. Run snapshots the text
and clears it immediately; switching examples or leaving the page clears it too. Check and Explain
do not consume input. Nothing is saved to storage or sent to a server.

The transcript is limited to 8192 UTF-8 bytes and 256 lines. Text, whole-number
and bounded finite decimal answers support normal terminal prompt and retry
behavior, with EOF reported as an input error. The synchronous preview returns
prompts and output on completion or authored error, not as interactive prompts.
Stop may discard output that has not yet returned. Live terminal prompts, files,
network and foreign code remain unavailable. A run has a fresh Worker and
Wasm instance, which can be terminated by Stop, and the next Run starts with
new input. This is not interactive terminal acceptance for the quiz example.
