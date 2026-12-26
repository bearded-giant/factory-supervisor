# factory-supervisor

[![ci](https://github.com/bearded-giant/factory-supervisor/actions/workflows/ci.yml/badge.svg)](https://github.com/bearded-giant/factory-supervisor/actions/workflows/ci.yml)

![fsup moving between windows and panes, finding, zooming, splitting, and opening a switch's confirm dialog](docs/demo.gif)

`fsup` is a terminal app for watching a software factory that runs on Vercel: the board's tasks, the sandboxes, the cron tick, the pull requests and the gateway spend, side by side. It has windows like tmux windows and panes like tmux panes. Each pane is one read-only command on a timer, and picking a piece in one pane moves every other pane to it. Six actions can write to the factory, each behind a typed word, and they're off until you turn them on.

## Install

You need Python 3.11 or newer, [uv](https://docs.astral.sh/uv/), and the `vercel` and `gh` CLIs logged in. fsup has no API client of its own; every read goes through those two CLIs under your login.

1. From the checkout, run `uv tool install -e .` (or `pipx install -e .`). `fsup` lands on your PATH and follows the checkout, so a `git pull` is an upgrade.
2. Run `fsup init`. It writes a starter `config.toml` and `windows.toml` to `~/.config/factory-supervisor/` (or `$XDG_CONFIG_HOME/factory-supervisor/`) and never overwrites a file that's already there.
3. Check `[factory]` in `config.toml` matches the factory you watch.
4. Run `fsup doctor`. It checks the keys, the config, both logins, that the board answers and has every channel you listed, that `[source.status] checkout` is a directory when a window shows the `status` source, and, with actions on, that the stop script is executable and `node` is on your PATH. Each check is one line, and any failure exits 1.
5. Run `fsup`.

Every child runs with `VERCEL_TOKEN` and `BOARD_PROFILE` taken out of its environment. A stale token in your shell beats the CLI login, and a profile left in your shell makes `vercel board` write as that agent instead of you.

## Config

There are two files, and fsup only ever writes the second one.

| File | Written by | Holds |
| --- | --- | --- |
| `config.toml` | you | which factory to watch, the job and lane limits, keys, whether actions are on, and per-source overrides |
| `windows.toml` | you, or fsup on `ctrl+s` | the windows and their panes |

The parts of `config.toml`:

| Table | What goes in it |
| --- | --- |
| `[factory]` | `scope`, `board`, `channels` (a list; one read a channel, rows merged), `project`, `tag`, `repo`, `branch_prefix`, `edge_config`, `healthz`. All nine are required |
| `[limits.job.<job>]` | `dollars`, `turns`, `minutes`, `runs_a_day`, `tries`. A copy of the factory's own limits, kept by hand; the `limits` pane and the try-limit flag read it |
| `[limits.lane.<lane>]` | `live_runs`, `open_pulls`, and `branches`, the branch prefix, or a list of them, that puts a pull request in that lane (longest prefix wins) |
| `[source.<name>]` | defaults for one source, such as `every = 5` for `runlog`, `keys = [...]` for the gateway API keys whose budgets `budgets` shows, or `checkout` (and an optional `channel`) for `status` |
| `[actions]` | `enabled` and `hard_stop`, covered under Actions below |
| `[keys]` | rebinds, covered under Keys below |

A window is a name and a layout. The layout is one line: `a | b` puts panes side by side, `a / b` stacks them, `( )` groups, and `a:40` gives a pane 40 percent with the unsized ones sharing the rest. `|` binds tighter than `/`. A pane's name is its source's name unless the window gives it a table of options:

```toml
[[window]]
name = "floor"
layout = "stages:22 / (pieces:58 | (needs-you:28 / replies:44 / feed))"

[window.pane.needs-you]
source = "tasks"
state = "blocked,failed"
title = "needs you"
```

Pane options are `source`, `title`, `every`, `state` (one task state, or several joined by commas), `label`, `run` (for the `cmd` source), `past`, `wrap` and `follow`. Option values and titles can hold the selection: `{piece}`, `{task}`, `{sandbox}`, `{pr}` and `{branch}`. You can also build views without touching the file: `|` and `-` split the focused pane and ask what the new one shows, `tab` in that picker sets its options, `<` and `>` resize, `s` changes the source, `x` closes, `c`, `,` and `&` make, rename and close windows, and `ctrl+s` saves them. `ctrl+r` reloads both files and keeps the running state if either one is broken.

The `replies` pane shows the selected task's thread, newest first: what holds the task, each reply, and the brief last. Enter on a task row selects it. A reply that only repeats the block reason folds to one line. Task rows carry their reply count (`↳2`), and `needs you` puts the latest reply under the reason. A new event on the board's tail makes the board panes read again at once, so they don't wait for their timer.

`fsup sources` lists every source with its command and interval. The `cmd` source runs anything you name, which covers whatever nobody planned for:

```toml
[window.pane.files]
source = "cmd"
run = "gh pr diff {pr} -R {repo} --name-only"
every = 60
```

Keep `vercel sandbox read`, `exec`, `connect`, `copy` and `write` out of a `cmd` pane when the sandbox may be stopped. Each of those starts a new billed session on a stopped sandbox, and a pane runs it again on every refresh. The `runlog` source checks the sandbox list first and reads a sandbox only while it is running; a `cmd` pane has no such check.

The `plan` window holds the `status` source. Every 5 minutes it runs `pnpm factory:status --json` in the checkout named by `[source.status] checkout`, a checkout of the repo the factory builds, with your `[factory]` board, scope and repo. The first row is the factory's verdict, and `held` and `stuck` flag. Then comes one row a piece with its state, plan, pull request and detail: `blocked` and `failed` flag, and `parked` doesn't, since the tick set that piece aside on purpose. The last row is the next step for the whole factory. Enter on a piece selects it everywhere, and `C` copies that piece's next command.

## What needs you, and what is history

`needs you`, the `NEEDS YOU` column, the count on the second line and every red flag mean the same thing: a task that still holds something up. That is a blocked task, or a failed one whose piece hasn't landed or that another task waits on.

The rest is history, and it reads dim with no flag: a block on a piece that landed anyway, a failed try that a newer one replaced, a failed check nothing waits on. The `history` window lists those with why each is past, beside the log of what you did from fsup. `X` on one cancels it for good. A `tasks` pane shows them when it has `state = "blocked,failed"` and `past = true`.

A count beside a window's name is red when something in it needs you and yellow when it's only worth a look. A notice about a pull request stays yellow while that pull request is open; a notice that a plan is done never flags.

## A task that needs you, start to finish

1. The red count beside `floor` and the `NEEDS YOU` column in `stages` say something waits on a person. A `stages` row holds one piece a column, so it has a cell cursor: it starts on the row's flagged piece, and `h` and `l` move it.
2. Press Enter. The piece is selected and its window opens (the window named `piece`, when you have one). For a piece that waits on you the selected task is its blocked or failed one, and every pane's cursor moves to it. `replies` shows why: what holds the task, then each reply, newest first. The bottom line names the keys that act on it. Enter on a task row selects it and stays where you are.
3. Act from where you are. `u` answers and unblocks, `U` reopens a failed task, `a` replies and changes nothing else, `X` cancels a leftover, such as a fix task whose pull request merged anyway. Each works on a task row and on a piece that holds a task waiting on you.
4. `1` goes back to the floor. `3` has the runs, `4` the pull requests.
5. To stop work: `t` on a row in `switches` (window `5`) pauses one lane or job, `P` pauses the whole factory, and `ctrl+x` stops every live run.

## Keys

Every action is one key press, with no prefix and no chords, since fsup usually runs inside tmux and tmux's prefix stays tmux's. `?` shows the live key list in the app and `fsup keys` prints it with where each key came from. To change one, name the action in `[keys]`:

```toml
[keys]
quit = "ctrl+q"
pane_zoom = ["z", "m"]
window_next = "n"
find_next = "ctrl+n"
raw = ""
```

A string binds one key and a list binds several, replacing the default rather than adding to it. An empty string unbinds. An unknown action name, or a key bound to two actions, stops startup with a line that says which; that's why the example moves `find_next` off `n`. Letters are case sensitive, so `g` and `G` are two keys.

## Actions

fsup writes to the factory in exactly six ways, and only with `[actions] enabled = true` in `config.toml`. `fsup --read-only` turns them off for one session whatever the config says. With actions off, the keys below say so on the bottom line and do nothing.

| Key | Does | How |
| --- | --- | --- |
| `t` on a row in `switches`, or `P` for the whole factory | pause or resume a lane, a job, or the factory | reads the Edge Config item `factory`, flips that one value, and sends the whole item back with `vercel api ... -X PATCH` |
| `u` on a blocked task, or on a piece that holds one | unblock it, with an optional reply | `vercel board reply <task> -` when you type one (the text goes in on stdin), `vercel board label <task> runs=0` when the task sits at its job's tries, then `vercel board tasks unblock` |
| `U` on a failed task, or on a piece that holds one | reopen it, with an optional reply | `vercel board reply` when you type one, `vercel board label <task> runs=0` when the task sits at its job's tries, then `vercel board tasks reopen`. A failed task stays failed, and everything waiting on it keeps waiting, until someone reopens it. Reopening a task that carries the current period's `budget=` label also lifts that lane's budget rest |
| `a` on a task row, or on a piece with a task that waits on you | reply on the task's thread, and change nothing else | `vercel board reply <task> -`, with your text on stdin, so it can run to many lines |
| `X` on a task row, or on a piece with a task that waits on you | cancel a task that hasn't finished, with a one-line reason | `vercel board tasks cancel <task> <reason>`. Any claim on the task ends. fsup stops no run, so a sandbox already working on it goes on to its end or its time limit |
| `ctrl+x` | hard stop | runs the factory's own `apps/factory/scripts/hard_stop.sh`, from the path in `[actions] hard_stop`, and streams its lines into the dialog |

Each one opens a dialog that shows the value before and after and every command in full, and Enter does nothing until you type the word: `pause`, `resume`, `unblock`, `reopen`, `reply`, `cancel` or `hard stop`. The reply box takes many lines: Enter starts a new one and Tab moves to the word. Right before writing, fsup reads the target again and stops without writing if it changed since the dialog opened. A plain reply is the one exception, since it changes no state and has nothing to read again. A write runs once and is never retried; a failure shows the command's own error. Every action lands in the `actions` pane and in `~/.local/state/factory-supervisor/actions.log` (or under `$XDG_STATE_HOME`).

To turn them on, set this in `config.toml` and run `fsup doctor` to check the stop script and `node` are found:

```toml
[actions]
enabled = true
hard_stop = "<your factory checkout>/apps/factory/scripts/hard_stop.sh"
```

## Commands

| Command | Does |
| --- | --- |
| `fsup` | Opens the windows on the first one |
| `fsup -w piece -p omnisend` | Opens on a window, with a piece selected |
| `fsup --read-only` | Opens with every action off |
| `fsup init` | Writes a starter `config.toml` and `windows.toml` |
| `fsup doctor` | Checks keys, config, logins, the board and the stop script |
| `fsup keys` | Prints every action, its keys, and whether each is a default or yours |
| `fsup sources` | Lists every source with its command and interval |
| `fsup pane <source>` | Reads one source once and prints it. `--json` prints the rows, `--piece`, `--sandbox`, `--pr` and friends set the selection, and `-o state=blocked` sets a pane option |
| `fsup shots --out DIR` | Renders the default windows and dialogs to SVG on the recorded data |

## Development

`make test` runs the suite and `make lint` runs black, isort and pylint at the versions pinned in the `dev` extra; CI runs both on every push to `main` and every pull request. The tests never touch a real factory: `tests/fake_bin/` holds stand-in `vercel`, `gh` and `curl` scripts that replay the recordings in `tests/recorded/` and log every call they get, and the action tests assert on that log. The recordings are scrubbed copies of real output, made with `scripts/scrub_recorded.py <raw dir> tests/recorded --renames <file>`, which swaps the names listed in the renames file for the example factory's, replaces review text with short made-up text, and adds the hand-made rows (ids starting `msg_syn`) that every flag rule needs. `make shots` renders every default window and dialog to SVG on the recorded data. `make demo` records `docs/demo.gif` and `docs/demo.mp4` with [vhs](https://github.com/charmbracelet/vhs) from `docs/demo.tape`, in a throwaway config with the fake CLIs first on `PATH`.

## License

MIT, copyright (c) 2026 [Bearded Giant](https://github.com/bearded-giant). See `LICENSE`.
