# Voice trial review

`tools/voice_trial_review.py` summarizes a local Grounder Voice trial log. Use it after saying random things to see
what was ignored, what failed, what completed, what was corrected while the agent was acting, and how long actions
took. It reads the engine's own session logs; it does not run the engine or change anything.

## Run it

```sh
# latest session under the platform GrounderVoice data directory
python3 tools/voice_trial_review.py

# a specific session file (or a directory, which picks its latest session)
python3 tools/voice_trial_review.py \
  "$HOME/Library/Application Support/GrounderVoice/logs/sessions/session-20270101-120000-123.jsonl"

# opt-in: print recorded words and summaries to this terminal for troubleshooting
python3 tools/voice_trial_review.py --show-transcripts
```

Default log directory:

- macOS: `~/Library/Application Support/GrounderVoice/logs/sessions`
- Windows: `%LOCALAPPDATA%\GrounderVoice\logs\sessions`
- Linux: `${XDG_DATA_HOME:-~/.local/share}/GrounderVoice/logs/sessions`

`GROUNDER_VOICE_DATA_DIR` (and `GROUNDER_VOICE_STATE_DIR` on macOS/Linux) move the default, matching the engine.
The tool reads `session-*.jsonl` directly. A rotated session (`session-NAME.jsonl`, `.1.jsonl`, `.2.jsonl`, ...)
is read in chronological order when the tool selects a session itself; an explicit file is read by itself.

## What the report shows

All counts are labelled **recorded** counts. When the log records traffic into the engine's listener as failed
(`event` type `error`, code `listener`), the report also prints a warning: listener exceptions can lose records, so
zero recorded corrections does not prove that none occurred.

- **Ignored speech (recorded)**: count of `listen` records with `ev: ignored`, grouped only by an allowlisted
  `reason` (`not a request`, `no words`, `filler`, `background`, `too short`, `ambiguous choice`, `classifier error`,
  `stop with nothing running`). Any other or missing value appears as `other` or `unknown`. **Dropped speech
  (recorded)** covers `ev: dropped` with allowlisted reasons (`busy`, `not listening`).
- **Interrupts while acting (recorded)**: all `listen` records with `ev: interrupt`, grouped only by an allowlisted
  turn kind (`correction`, `addition`, `stop`, `hold`, `resume`, `other`, `request`, `answer`). **Actions corrected
  while acting (recorded)** counts only `correction` events, never `stop`, `hold`, `resume` or other interrupts.
  **Follow-up correction requests (recorded)** counts request turns whose recorded verdict reason says it is a
  correction. These are counts of recorded signals, not guesses from words.
- **Actions (recorded outcomes)**: one row per request id, using an allowlisted outcome (`done-verified`,
  `done-unverified`, `done`, `blocked`, `error`, `stopped`, `failed`, `asked`); anything else is `other`, except
  other `done...` variants, which are grouped as verification unknown. Only `done-verified` counts as
  **completed verified**; `done-unverified` and **completed verification unknown** (`done` or another `done...`
  status, or a `done` fallback event) are shown separately and never inflate verified completions. Requests with no
  outcome record are shown as `no outcome recorded`; this is normal for a partial log, not an inferred failure. A
  `done` event is used as a fallback when its `outcome` record is missing.
- **Failed steps / timeout stops / engine errors**: recorded step failures (`ok: false`) by allowlisted step type
  (others become `other`), total watchdog `timeout` records, and engine `error` events by allowlisted code.
- **Latency**: recorded outcome `ms` grouped by outcome status: count, median, mean and max.
- **Log lines**: total lines, parsed records, malformed lines skipped, blank lines.

If the latest session has rotated parts they are listed as `Session parts`. Unknown record kinds and missing fields
are ignored safely.

## Privacy and safety

- Local only: no network calls, no audio access or storage, no action replay, no writing of files or personal data.
- No intent inference: the tool only counts fields already in the log. It never turns words into a guessed request.
- **The default report prints only safe allowlisted enum/category labels and the session file name, never its parent
  directories.** Freeform values are never printed by
  default, including ignored `detail`, failed step `error` or type, timeout step labels, engine error messages,
  arbitrary reason/kind/status/event-code strings and recorded words (`heard`, `text`, `summary`, `evidence`,
  `question`). Unknown values collapse to `other`/`unknown`.
- `--show-transcripts` opts in locally to those freeform details and recorded words. Output is sanitized first:
  terminal control characters (ESC, C0/C1 controls, DEL), line breaks and bidi controls are replaced, and only
  printable single-line text goes to the local terminal. The tool still writes nothing.
- The tool does not add logs to git. Keep `session-*.jsonl`, copied logs and opt-in output out of commits, issues and
  shared reports; review before pasting output anywhere.

## Tests

The tests use synthetic fixtures only and run offline:

```sh
uv run pytest -q tests/test_voice_trial_review.py
```
