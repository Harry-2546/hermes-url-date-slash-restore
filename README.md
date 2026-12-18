# url-date-slash-restore

Repairs links that the model breaks while copying them into its reply or
into a tool call.

## Why

I kept getting 404s from links the agent posted. The tool results always had
the right URL and the session store had the right bytes, but the final reply
contained paths like `/2026-11-17/` where the source said `/2026/11/17/`. The
model normalized a date-shaped path segment to an ISO date in the middle of
transcription. It happens inside the model: a URL arriving in a tool message is
enough to trigger it, and I reproduced the same rewrite with bare HTTP requests
against the model directly (qwen3.8-flash-next served by vLLM; other models
may do the same), so no pipeline-level check can catch it. Only date-shaped
segments are affected: ordinary multi-segment paths, version numbers and URLs
that natively use hyphenated dates came through intact in the same tests.

Seen with:

- **qwen3.8-flash-next** on vLLM (measured, 40 runs per case: 20 direct, 20 via
  the restore proxy, the proxy runs counted from its logged repairs): the hyphen
  form in 2 of 40 "repeat this URL" runs and in 4 of 40 agent turns that had to
  pass a search-result URL into a fetch tool.
- **Qwen4-35B-A3B** on Strata (GGUF UD-IQ4_XS) and SGLang (NVFP4), at temperatures
  1.0, 0.5 and 0, as
  [reported on r/LocalLLM](https://www.reddit.com/r/LocalLLM/comments/1yh2o74/qwen435ba3b_silently_turns_20261209_into_20261209/).

Not specific to Hermes: the same rules are available as an OpenAI-compatible
proxy for any agent, in
[url-date-slash-restore](https://github.com/Harry-2546/url-date-slash-restore).

## How it works

Four hooks, all documented Hermes surfaces:

- `pre_llm_call` runs once per turn and indexes the URLs in the user's message
  and in the user and tool messages of the conversation history, so tool
  results from before a process restart still count. Assistant messages are
  never indexed: they are where the broken spellings come from.
- `post_tool_call` adds the URLs of each tool result as it arrives. Tool
  results are not modified.
- `pre_tool_call` repairs URLs inside a tool call's arguments before the tool
  runs (a `web_fetch` URL, a `curl` inside a shell command, nested JSON), and
  hands only the changed top-level keys back to Hermes as a `modify`
  directive.
- `transform_llm_output` repairs the final reply just before it is delivered.

In both repair points the rule is the same: if a URL is not itself a trusted
source (see provenance below) but matches exactly one candidate source once
you treat `/` and `-` as the same character, it is swapped back
  to the source text, as long as the host is the same and at least one of the
  swapped separators is inside a date (`2026/11/17`, `2026-11`,
  `17/11/2026`).

Sources have a provenance. Tool results are trusted (so are system
messages, when Hermes includes one in the history): the model did not write
them and the user did not type them. Text the user typed is a source too, but
an untrusted one, because a pasted link may itself be the broken spelling.
A URL the user pasted does not stop the repair to a tool's spelling of the
same link. But whenever a user's spelling is involved, either as the only
candidate or as the URL the model wrote, a change is made only in the
direction models break links (a `-` back to a `/`), never the reverse. So a
broken paste never breaks a good URL, and a good link the user typed is
never turned into a tool's hyphenated spelling. A skipped reverse change is
logged as `wrong_direction`.

The exact-one-match condition is the point. A URL that matches no source, or
more than one, stays exactly as the model wrote it. The date condition keeps
it to the bug this plugin is for: without a date, two spellings that differ
only in `/` and `-` can be two real URLs (`github.com/foo/bar-baz` and
`github.com/foo-bar/baz` are repos of two different owners), so the reply is
left alone. The plugin only ever copies real source text back; it never edits
a URL toward a spelling it thinks is more likely. Non-URL text and prose dates
are untouched. Every replace, ambiguity (`ambiguous`) or skipped non-date
match (`not_date`) is appended as one JSON line to
`plugin-data/url-date-slash-restore/repairs.jsonl` so you can see what changed.

## Streaming

By default the reply streams as the model writes it, so a broken link can show
up while the reply is still being typed. When the turn ends, the plugin repairs
the final text and Hermes puts the repaired version in place: on chat platforms
it edits the streamed message, and the API server sends the repaired text after
the stream.

If you would rather never show the broken link, set
`URL_DATE_SLASH_RESTORE_HOLD_STREAM=1` before starting Hermes. The plugin then
registers its final-reply hook with `hold_stream=True`, and Hermes stops
streaming replies in that profile, URL or not: the user sees each reply only
once it is finished and repaired, and the short messages the model writes
between tool calls are not shown. If a reply-rewriting plugin times out or
fails in that mode, Hermes sends a "reply withheld" notice instead of the
reply. `URL_DATE_SLASH_RESTORE_DISABLE=1` also turns the hold off. A Hermes too
old to know `hold_stream` logs a warning and keeps streaming.

## Limits

Final replies and tool call arguments only. Mid-turn text and thinking
streams are not rewritten. Only the first 2,000,000 characters of each message
or tool result are indexed. Argument repair needs a Hermes whose
`pre_tool_call` accepts `{"action": "modify"}`; an older one ignores the
directive and the arguments run as the model wrote them.

## Install

```
hermes plugins install url-date-slash-restore
hermes plugins enable url-date-slash-restore
```

No host capabilities are needed: all four hooks are ordinary plugin hooks.
(0.1.x declared `tools.override`; current Hermes does not gate these hooks on
it, so 0.2.0 no longer asks for it.) To turn it off without uninstalling, set
`URL_DATE_SLASH_RESTORE_DISABLE=1`.

## Checking it works

Ask the agent to fetch a page whose URL has slash date segments (news
archives, blog posts) and to repeat the link. Then look at the audit log:

```
cat ~/.hermes/plugin-data/url-date-slash-restore/repairs.jsonl
```

Each line has `where`: `final_reply` or `tool_args` (with the `tool`
name). `repaired` events are corrections it applied; `ambiguous` events are URLs it
left alone on purpose.

## What it touches

- In-process, through the four hooks only. Nothing in Hermes core is patched.
- Reads user and tool message text and tool arguments in memory for URL
  extraction and repair; changes tool arguments only as described above. The index is capped at
  200 sessions and 20k URLs per session and is cleared on restart.
- Writes the local audit file described above (timestamps, session ids, URLs
  before and after). No telemetry, no network calls, no credentials.
- At most one INFO log line per hook call (tool name, session id and counts,
  never URL text).

## Tests

```
python tests/test_url_date_slash_restore.py   # or: pytest tests/
```

56 cases, no Hermes runtime needed.

## License

MIT
