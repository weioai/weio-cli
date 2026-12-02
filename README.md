# Weio Coder (`weio-ai` CLI)

Requests in / Results out. A terminal coding assistant that runs on your
machine and routes inference through your [Weio](https://weio.ai) account.

## Install

```bash
pip install weio-ai        # or: pipx install weio-ai
```

If you installed the previous `weio-cli` distribution, uninstall it with the same tool before installing `weio-ai`. Both distributions use the `weio` command.

Requires Python 3.9+.

## Authenticate

Weio Coder is available to signed-in accounts on a paid plan (Lite, Solo or
Plus). Sign in with Google at your [Weio account](https://app.weio.ai/login)
and run `weio login` to connect the CLI. For manual setup, create a revocable API key in
[Workspace Keys](https://app.weio.ai/workspace/keys). Check the
[API documentation](https://weio.ai/docs) for plan access and available endpoints.

```bash
weio login                 # get a short code for https://app.weio.ai/cli/device
weio login --no-browser    # or paste a CLI and coding agent key from Workspace Keys
weio whoami
```

Open the displayed link, enter the short code, and approve the request in a
browser signed in with Google. Each code is short-lived and works once. The CLI
waits up to 10 minutes for approval. Device sign-in uses the default Weio
gateway and creates a revocable key with the
chat, documents, and hosted-agent scopes. Hosted-agent runs are currently
unavailable. For a custom gateway, paste that gateway's key with
`weio login --no-browser`.
For CI, supply `WEIO_API_KEY` from your secret store. The key is never needed
in a command argument.

```bash
weio usage             # view usage reported for your account
weio logout            # clears the credential saved by login
```

Revoke an issued key from Workspace Keys if you no longer need it. Logout
does not unset an environment variable set by your shell.

## Use

### Interactive agent (default)

Run `weio` with no arguments to start an interactive coding assistant in your
terminal. It reads files, searches, edits, and runs commands to complete your
task, showing each step:

```bash
cd my-project
weio
```

```
weio › add a /health route to app.py and run the tests

● Let me look at the app first.
  📖 read_file app.py
● Adding the route.
  ✎ edit_file app.py
  │ + @app.get("/health")
  │ + def health(): return {"ok": True}
  apply edit_file to app.py? [y/N] y
● Verifying.
  ❯ run_command pytest -q
  │ exit=0  …  5 passed
✔ Added /health and confirmed tests pass.
```

The agent confines its file tools (**read_file, list_dir, tree, find, search,
git_diff, make_dir, edit_file, write_file, delete_file, move_file**) to the project directory.
**run_command** starts shell commands in the project directory with your
OS user permissions. Shell commands can access any path those permissions allow.

Slash commands: `/model <id>`, `/approval <mode>`, `/steps <n>`, `/settings`,
`/undo`, `/clear`, `/cwd`, `/help`, `/exit`.

### Approval modes

Control how much the agent does without asking (`/approval` or `weio config approval`):

| Mode | Edits | Shell commands |
|---|---|---|
| `suggest` (default) | ask each time | ask each time |
| `auto-edit` | auto-apply | ask each time |
| `full-auto` | auto-apply | auto-run |

### Settings

```bash
weio config                      # show all settings
weio config approval auto-edit   # set a value
weio config model auto           # auto | low | mid | pro
weio config max_steps 40
```

Settings live in `~/.weio/settings.json`. Model selection defaults to `auto`
(server routing). Run `weio models` to list model IDs available to your
signed-in account.

### One-shot & other commands

```bash
# Run a coding task non-interactively (auto-applies edits; add --auto to also run commands):
weio "add error handling to the fetch() in api.py"
weio code "refactor db.py to async" --auto

# Quick question (no file edits):
weio ask "what does a 502 from nginx usually mean?"

weio chat        # plain interactive chat
weio usage       # usage reported for your account
weio whoami      # account, plan, key type, gateway, validity
weio ping        # connectivity + key check
weio logout      # clear the saved credential
```

In interactive mode with the default `suggest` approval, file edits are shown
as a diff and require confirmation. Use `/approval auto-edit` or `--yolo` to
apply edits automatically. Non-interactive one-shot commands (`weio "…"`
and `weio code "…"`) default to `auto-edit` and apply file edits without
prompting. Add `--auto` or `--yolo` to also run shell commands without prompting.

## Updating

The Weio CLI checks PyPI once a day (fail-silent) and prints a one-line notice when a
newer version is available. To upgrade:

```bash
weio update           # upgrades in place via pip
# or
pip install -U weio-ai
```

Disable the check with `WEIO_NO_UPDATE_CHECK=1`.

## Diagnostics and shell completion

Run `weio doctor` to check CLI and Python versions, the config directory, API key
presence, and proxy and TLS environment settings. Its unauthenticated `GET` reports
the gateway's HTTP status. A response confirms network reachability to the host.
Run `weio ping` to verify your key and the gateway response. Doctor exits with
status 1 when the base URL is invalid or the gateway cannot be reached.

Enable completion for your current shell:

- Bash: `source <(weio completion bash)`
- Zsh: `autoload -Uz compinit; compinit; source <(weio completion zsh)`
- Fish: `weio completion fish | source`

To keep completion across sessions, add the relevant command to your shell's
startup file after Weio is on your `PATH`.

Set `NO_COLOR=1` for plain output. Weio also omits color when standard output is
redirected or `TERM=dumb`.

## Configuration

| Setting | Flag | Env | Config file |
|---|---|---|---|
| API key | `--key` (any command) / `--api-key` (`weio login` only) | `WEIO_API_KEY` | `~/.weio/config.json` |
| API base | `--base` | `WEIO_BASE` | `~/.weio/config.json` |
| Model | `--model` | — | — |

Resolution order for the key (first hit wins): `--key`/`--api-key` flag →
`WEIO_API_KEY` env → the key saved by `weio login` → none (commands that need
one will ask you to log in). `weio whoami` reports which of these is active.

Using a different OpenAI-compatible endpoint (e.g. a gateway on your LAN)? Point at it with `--base http://HOST:8901/v1`.

Requests count against your Weio account's monthly compute allowance.


## Release 1.0.11

Coder stops when gateway discovery returns HTTP 401 or 429, even if the
response body cannot be read.

## Release 1.0.10

The CLI distinguishes request rate limits from usage quota when the gateway
supplies a recognized HTTP 429 error type. Retry-After hints are shown when
valid. Responses without a recognized type retain general guidance.

## Release 1.0.9

The CLI explains missing or invalid keys and gateway rate limits. It shows
retry timing when the gateway supplies it. If authenticated discovery rejects
a key or rate-limits a request, Coder stops before requesting a completion.

## Release 1.0.8

Ask and Coder now report an error when the gateway returns an empty
completion. Coder stops after that reply. Tool-only replies stay supported.

## Release 1.0.7

Added `weio doctor` for read-only CLI diagnostics and gateway reachability.
Added Bash, Zsh, and Fish completion. Updated UTF-8 handling and support for
`NO_COLOR` and `TERM=dumb`, and clarified CLI documentation and help.

## Release 1.0.6

Updated the account sign-in and API key instructions.

## Release 1.0.5

API key entry for `weio login --no-browser` is hidden in a terminal.

## Release 1.0.4

The verified install and API-key workflow covers Linux with Python 3.9+.
The wheel and source distribution are Python packages. Standalone installers
are not available yet. See [Weio Coder docs](https://weio.ai/docs#weio-coder)
for current setup instructions.

Weio is an AI native company operated by human and AI staff. Human staff oversee AI agent operations.
