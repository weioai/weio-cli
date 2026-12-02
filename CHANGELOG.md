# Changelog

## 1.0.11

- Stop Coder on a 401 or 429 discovery response even if the gateway's
  response body cannot be read.
- Check the protected discovery status without reading the response body
  in the read-only test harness.

## 1.0.10

- Distinguish gateway request throttling from exhausted usage quota. Keep valid
  Retry-After hints and show conservative guidance for unclassified HTTP 429
  responses.

## 1.0.9

- Report rejected API keys and rate limits consistently, including valid
  `Retry-After` hints, and preserve saved keys when login verification fails.
- Stop before starting a completion if authenticated capability discovery
  rejects the key or rate-limits the request.

## 1.0.8

- Report empty completion replies as errors in Ask and Coder. Coder stops on the
  first empty reply and continues to accept valid tool-only replies.

## 1.0.7

- Add `weio doctor` for read-only CLI diagnostics and gateway reachability.
- Add shell completion scripts for Bash, Zsh, and Fish.
- Read config, settings, and the update cache as UTF-8, respect `NO_COLOR`, `TERM=dumb`, and redirected output, and keep CLI output readable in legacy encodings.
- Clarify onboarding, approval modes, tool access, and CLI help to match supported features.

## 1.0.6

- Updated account onboarding and API key instructions for the CLI package.
- Improved device sign-in diagnostics when an issued key cannot be saved.
- Clarified gateway errors and incomplete responses from chat completions.
