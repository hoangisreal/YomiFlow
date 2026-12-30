# ADR-0027: Errors name the step, the model and the vendor's words; bad replies stay in the database

**Status:** accepted (2026-12-24, amended 2026-12-30)

## Context
A failed run said "HTTP 403: no permission" and nothing else: not the step, not which model of the route, not the
sentence in which the vendor names the fix ("Key limit exceeded"). `llm_call` kept only the error's class, a reply
the validator refused was thrown away, most job failures never reached the log file, and an unexpected 500 looked to
the app like a dead core. Vendor bodies were dropped on purpose: they can echo part of the key or the book's text.

## Decision
- **Vendor text:** only the message field of an error body is read, through `vendor_message` (`llm/vendor_text.py`),
  which masks keys, account ids and e-mail addresses and cuts at 240 characters. A 401 is never quoted. No HTML, no
  cut-off JSON, no chained cause.
- **Errors:** HTTP failures have codes (`llm_http_402`, …) with the status and the vendor's words. `LLMError.call`
  says which provider, model, step and attempt failed; a job copies them to `outcome_data` (`at_step`, `at_model`).
- **`llm_call`** also stores the error code, its masked text, the attempts, the chapter and the scene. The place
  comes from a context variable (`call_place`), not from another argument in every caller.
- **Calls the program did not wait for:** one still unanswered when the app ends gets a row with an estimated cost
  (`llm_unanswered`): the vendor bills it, and the volume's budget counts from these rows. A kill or a power cut
  still leaves none.
- **`bad_reply`** keeps replies the app could not use (missing lines, invalid JSON, cut off), newest 200 per volume,
  at most 20,000 characters each. They hold the book's text, so they stay in the database: never in a log file, an
  error message or anything exported for a bug report.
- **Log file:** every job logs its start and its end with code, step and model. Unexpected errors get a short
  reference, shown in the app and logged with the traceback.

## Consequences
- An error message can be acted on without opening the log, and the log is enough for a bug report.
- The database grows by at most about 4 MB of replies per volume.
- A new provider adapter must go through `http_error(…, vendor_message(body))`; quoting a body directly is a leak.
