# factory-supervisor

[![ci](https://github.com/bearded-giant/factory-supervisor/actions/workflows/ci.yml/badge.svg)](https://github.com/bearded-giant/factory-supervisor/actions/workflows/ci.yml)

![fsup moving between windows and panes, finding, zooming, splitting, and opening a switch's confirm dialog](docs/demo.gif)

`fsup` is a terminal app for watching a software factory that runs on Vercel: the board's tasks, the sandboxes, the cron tick, the pull requests and the gateway spend, side by side. It also watches the other processes you host there, the crons and the agents, and the jobs on your own machine that belong with them: one row each, with a state that says whether it runs when it should. It has windows like tmux windows and panes like tmux panes. Each pane runs read-only commands on a timer, and picking a piece in one pane moves every other pane to it. Six actions can write to the factory, each behind a typed word, and they're off until you turn them on.

## Install

You need Python 3.11 or newer, [uv](https://docs.astral.sh/uv/), and the `vercel` and `gh` CLIs logged in. The `sentry` CLI, logged in, is optional: with it a cron or an agent that checks in with a Sentry monitor shows what the monitor says. Every read goes through those CLIs under your login, with `curl` for health pages and `tail` for files on your machine. The one HTTP client fsup has of its own is `fsup fetch`, a command a flow can use, covered under Flows below.

1. From the checkout, run `uv tool install -e .` (or `pipx install -e .`). `fsup` lands on your PATH and follows the checkout, so a `git pull` is an upgrade.
2. Run `fsup init`. It writes a starter `config.toml` and `windows.toml` to `~/.config/factory-supervisor/` (or `$XDG_CONFIG_HOME/factory-supervisor/`) and never overwrites a file that's already there.
3. Check `[factory]` in `config.toml` matches the factory you watch. The process tables near the end (`[processes]`, `[[project]]`, `[[tick]]`) hold made-up names: point them at your own projects, or delete them and fsup shows the factory alone.
4. Run `fsup doctor`. It checks the keys, the config, both logins, that the board answers and has every channel you listed, and that `[source.status] checkout` is a directory when a window shows the `status` source. With process tables it also checks that every `[[project]]` answers `vercel crons list`, that each flow names a cron, agent or tick that exists and its `read` answers in the shape the config describes, and, when `[processes] sentry` is set, that `sentry` is on your PATH and its monitor list answers. With actions on it checks that the stop script is executable and `node` is on your PATH. Each check is one line, and any failure exits 1.
5. Run `fsup`.

Every child runs with `VERCEL_TOKEN` and `BOARD_PROFILE` taken out of its environment. A stale token in your shell beats the CLI login, and a profile left in your shell makes `vercel board` write as that agent instead of you.

## Config

There are two files, and fsup only ever writes the second one.

| File | Written by | Holds |
| --- | --- | --- |
| `config.toml` | you | which factory to watch, the job and lane limits, the other processes and their flows, keys, whether actions are on, and per-source overrides |
| `windows.toml` | you, or fsup on `ctrl+s` | the windows and their panes |

The parts of `config.toml`:

| Table | What goes in it |
| --- | --- |
| `[factory]` | `scope`, `board`, `channels` (a list; one read a channel, rows merged), `project`, `tag`, `repo`, `branch_prefix`, `edge_config`, `healthz`. All nine are required |
| `[limits.job.<job>]` | `dollars`, `turns`, `minutes`, `runs_a_day`, `tries`. A copy of the factory's own limits, kept by hand; the `limits` pane and the try-limit flag read it |
| `[limits.lane.<lane>]` | `live_runs`, `open_pulls`, and `branches`, the branch prefix, or a list of them, that puts a pull request in that lane (longest prefix wins). Each lane is also a process row |
| `[source.<name>]` | defaults for one source, such as `every = 5` for `runlog`, `keys = [...]` for the gateway API keys whose budgets `budgets` shows, or `checkout` (and an optional `channel`) for `status` |
| `[processes]` | `sentry` (the org whose monitors to read), `scope` (the Vercel team, when it isn't the factory's) and `grace` (seconds, 120 when unset). All optional |
| `[[project]]` | one table a Vercel project: `name` (the group its rows sit in) and `vercel` (the project) are required. `host`, `edge_config`, `monitors` and `hide` are optional |
| `[project.cron."<path>"]` | what fsup can't find out about a cron by itself: `name`, `monitor`, `switch`, `every`. All optional, and so is the table |
| `[[project.agent]]` | an agent, or an app that runs on request: `name`, then any of `health`, `runs`, `every`, `monitor`, `switch` and `kind` |
| `[[tick]]` | a job on your machine that adds a line to a file: `name`, `group` and `file` are required, `every` is optional |
| `[flow.<name>]` | what moves through one process, and in which steps, covered under Flows below |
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

Pane options are `source`, `title`, `every`, `state` (one task state, or several joined by commas), `label`, `run` (for the `cmd` source), `past`, `wrap`, `follow` and `process` (covered under Pinned windows below). Option values and titles can hold the selection: `{piece}`, `{task}`, `{sandbox}`, `{pr}` and `{branch}`, and for processes `{process}`, `{run}` and `{unit}`. You can also build views without touching the file: `|` and `-` split the focused pane and ask what the new one shows, `tab` in that picker sets its options, `<` and `>` resize, `s` changes the source, `x` closes, `c`, `,` and `&` make, rename and close windows, and `ctrl+s` saves them. `ctrl+r` reloads both files and keeps the running state if either one is broken.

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

`needs you`, the `NEEDS YOU` column, the count on the second line and every red flag on a task mean the same thing: a task that still holds something up. That is a blocked task, or a failed one whose piece hasn't landed or that another task waits on.

The rest is history, and it reads dim with no flag: a block on a piece that landed anyway, a failed try that a newer one replaced, a failed check nothing waits on. The `history` window lists those with why each is past, beside the log of what you did from fsup. `X` on one cancels it for good. A `tasks` pane shows them when it has `state = "blocked,failed"` and `past = true`.

A count beside a window's name is red when something in it needs you and yellow when it's only worth a look. A notice about a pull request stays yellow while that pull request is open; a notice that a plan is done never flags. In the `agents` window red is a process that failed and yellow is one that's late.

## A task that needs you, start to finish

1. The red count beside `floor` and the `NEEDS YOU` column in `stages` say something waits on a person. A `stages` row holds one piece a column, so it has a cell cursor: it starts on the row's flagged piece, and `h` and `l` move it.
2. Press Enter. The piece is selected and its window opens (the window named `piece`, when you have one). For a piece that waits on you the selected task is its blocked or failed one, and every pane's cursor moves to it. `replies` shows why: what holds the task, then each reply, newest first. The bottom line names the keys that act on it. Enter on a task row selects it and stays where you are.
3. Act from where you are. `u` answers and unblocks, `U` reopens a failed task, `a` replies and changes nothing else, `X` cancels a leftover, such as a fix task whose pull request merged anyway. Each works on a task row and on a piece that holds a task waiting on you.
4. `1` goes back to the floor. `3` has the runs, `4` the pull requests.
5. To stop work: `t` on a row in `switches` (window `5`) pauses one lane or job, `P` pauses the whole factory, and `ctrl+x` stops every live run.

## Processes

The `agents` window (`9`) lists every hosted process, one row each, grouped by project. A failed or late row comes first in its group and a switched-off one last. A row is one of four kinds:

| Kind | Where the row comes from |
| --- | --- |
| `cron` | `vercel crons list` on each `[[project]]`. You don't list crons, fsup finds them; `hide` leaves some out |
| `agent` | a `[[project.agent]]` table. Set `kind = "app"`, or any word you like, for something that isn't an agent |
| `lane` | each `[limits.lane.<lane>]`, from the reads the factory panes make anyway, in the group `factory` |
| `tick` | a `[[tick]]` table |

```toml
[processes]
sentry = "acme"

[[project]]
name = "shop"
vercel = "storefront"
host = "https://shop.example.com"
edge_config = "ecfg_example"
monitors = "shop-"
hide = ["/api/cron/old"]

[project.cron."/api/cron/guard"]
name = "guard"
switch = ["shop:judges.live"]

[[project.agent]]
name = "judge"
health = "/eve/judge/v1/health"
runs = "judge"
every = 60
monitor = "shop-judge-agent"

[[tick]]
name = "reader"
group = "shop"
file = "~/.local/state/reader/ticks.jsonl"
every = 900
```

A cron is named after the last part of its path, so `/api/cron/sync` is `sync`. When two crons of a project end the same, the second goes by its whole path until you give one a `name`. In `[project.cron."<path>"]` and `hide` the path is the one `vercel crons list` prints, query string and all; a table for a path that isn't in that list does nothing. With `monitors = "shop-"` a cron's Sentry monitor is `shop-` plus the last part of its path, and `monitor` names one outright. An agent and a cron with the same name in one project are one row, since the cron is that agent's schedule.

Process rows are read only: no key on one starts, stops or changes anything. You still pause a lane from `switches`.

### What gives each signal

A state is worked out from signals, and each signal is one command. One that can't be read is left out and the rest still count.

| Signal | Command | Tells | Which rows |
| --- | --- | --- | --- |
| `calls` | `vercel metrics`, one read for every project | when the cron was last called, and the HTTP status it answered | every cron |
| `monitor` | `sentry monitor list` | the last check-in (ok, error, timeout or missed) and when the next is due | a cron or an agent with a monitor, when `[processes] sentry` is set. A disabled monitor counts as no signal |
| `health` | `curl` on `host` plus `health` | whether it's deployed and ready | an agent with `health` |
| `runs` | `vercel agent-runs list`, the last 24 hours | the newest run, how many there were, and their cost | an agent with `runs`, the trigger label its runs carry |
| `ticks` | `tail -n 50` on `file` | the newest row's start, `ok` and `result`, and the day's cost | every tick |
| `switch` | `vercel api` on an Edge Config item | whether it's switched off | a cron or an agent with `switch`, a list of `"<item>:<path>"` in the project's `edge_config` |
| `flow` | the flow's own `read` | how many units wait on a person, and when the process last wrote its mark | a process with a flow |

A tick's file holds one JSON object a line. Only `start` is required, in epoch seconds. `ok`, `secs`, `rc`, `cost`, `turns`, `events` and `result` show when they're there.

### The six states

The first line that's true wins:

| State | When |
| --- | --- |
| `off` | a switch the row names reads false |
| `unknown` | none of its signals answered |
| `failed` | the newest run ended badly: the last call answered 400 or above and nothing better in the same minute, the last check-in was an error or a timeout, the newest agent run failed, or the newest tick row has `ok` false. Health that isn't ready and a unit that fits the flow's `needs` fail the row whatever ran last |
| `late` | the monitor missed a check-in, or `every` is set and nothing has run for more than twice `every` plus `grace` |
| `idle` | there's no `every` and no run to see, as for an agent that answers on request. A row with an `every` that none of its signals can time reads `idle` too |
| `ok` | everything else |

`failed` flags red and `late` flags yellow. The rest don't flag.

`grace` is 120 seconds unless `[processes] grace` says otherwise. It's there because the newest call can be close to two minutes old by the time Vercel counts it. So a cron that runs every 5 minutes is late after 12 minutes without a call.

A cron's `every` comes from its schedule when that is every minute, every N minutes, once an hour or once a day. Any other schedule shows as it is in the `EVERY` column, and the clock never makes that row late unless you set `every`, in seconds. For calls fsup reads the last 30 minutes by the minute, then the last 3 days by the hour for a cron that is too slow to show there.

Health and agent runs never make a row late. A scheduled agent only makes a run when it has work, so a quiet day proves nothing. Give it a `monitor`, or a cron of the same name, if you want to know that its schedule stopped.

A tick's `every` is how often a row lands in its file, not how often the job starts. Say a job starts every 15 minutes, but writes a line only when it finds work, and once a day to show it's alive. All fsup can see is the lines, so its `every` is a day, `86400`. With `900` it would read `late` most of the day.

A lane has no schedule, so it goes by its own rule. It's `off` when the factory's switch or the lane's own is off, `unknown` when the board can't be read, `failed` when it holds a task that needs you, `late` when the factory's tick has been silent for over 10 minutes, `ok` with a live run or an open pull request, and `idle` with neither.

### Reading why

Press Enter on a row. It becomes the selected process, and what you had selected in the factory stays. A process with a flow opens the `process` window as well, and `9` brings you back. The `process` pane says `why` on one line, then what each signal said, with the command behind it. `C` on a signal copies that command, so you can run it yourself. Some of what `why` says:

| `why` | State | Read it as |
| --- | --- | --- |
| `answered 200, 1m ago` | `ok` | the last call went fine |
| `no call for 30m, in time for every 1h 0m` | `ok` | nothing in view yet, and nothing was due |
| `last call 503, 14h 0m ago` | `failed` | the newest call answered 503, and it stays failed until a later one doesn't |
| `health 503` | `failed` | the health page answered 503 |
| `2 held in its flow` | `failed` | two units wait on a person |
| `no call for 16m, expected every 5m` | `late` | it stopped being called |
| `switch shop:judges.live is off` | `off` | somebody turned it off |
| `no signal: calls, monitor` | `unknown` | both reads failed or had nothing; each one's error is in its block |

The `activity` pane beside it has the history: a cron's calls by minute and status, an agent's runs, or a tick's rows. One bad line there is a blip, a column of them isn't.

### From a run to its trace

1. In the `agents` window, press Enter on an agent that has `runs`. `activity` lists its runs of the last 24 hours, newest first, with turns, tokens and cost.
2. Press `tab` until `activity` has the focus, and Enter on a run.
3. `trace` shows that run: the agent and its model, then each turn with its status, time, tokens and cost, and each tool call under its turn. A failed one is red. Message text isn't shown.

From a shell, `fsup pane trace --process shop/judge --run <run id>` prints the same thing.

## Flows

A flow says what moves through one process and in which steps, the way pieces move through the factory. It's all config. `read` is any command that prints JSON:

```toml
[flow.orders]
process = "shop/guard"
unit = "order"
read = "shop-orders --json"
rows = "orders"
id = "id"
step = "status"
steps = ["new", "packing", "held", "sent"]
needs = ["held"]
done = ["sent"]
show = ["carrier", "boxes"]
task = "task_id"
pr = "pull"
marks = "worker"
last = "read_through"
```

And this is what `shop-orders --json` prints for it:

```json
{
  "orders": [
    {"id": 41, "status": "held", "carrier": "post", "boxes": 2, "task_id": "msg_ab12", "pull": 346},
    {"id": 42, "status": "packing", "carrier": "van", "boxes": 1}
  ],
  "worker": {"read_through": 1767603600, "reading": false}
}
```

| Option | Holds |
| --- | --- |
| `process` | the process it belongs to, `<group>/<name>`. A process has one flow at most, and a lane can't have one |
| `unit` | what one of them is called |
| `read` | the command. It runs without a shell, so no pipes and no `~`; put those in a script |
| `rows` | the path to the list in the answer, with dots for a deeper one |
| `id`, `step` | the fields that hold a unit's id and its step |
| `steps` | the steps in order, each a column. A step you didn't list goes to a last column, `other`, so nothing disappears |
| `needs` | what waits on a person: steps, or `field=value` for a unit in any step, a `done` one too. A unit that fits one entry is red and makes the process row `failed` |
| `done` | steps where a unit is finished. They sit on the right, dimmed |
| `show` | the fields to show beside the id |
| `task`, `pr` | the fields that hold the id of the board task and the number of the pull request a unit became. A unit with both goes by its task |
| `marks`, `last` | the path to what the process writes about itself, and the one of those that holds a time. `last` counts as a sign of life for `late`, never as proof that a run went well |
| `every` | seconds between reads, 30 when unset |

The first seven are required, up to `steps`. Three panes show a flow: `flow` has a column a step, `units` has a row a unit with the ones that need you first, and `unit` has the selected unit field by field.

Sometimes no step means "waits on a person", but the unit's fields do. Then `needs` can name those, on their own or next to steps:

```toml
needs = ["held", "carrier=none", "status=packing boxes=1", "status=new task_id="]
```

One entry that fits is enough, and an entry with several `field=value` words fits when all of them do. A value is the text the `unit` pane shows for that field, and nothing after the `=` means the field is empty or isn't there. Quote a value with a space: `'carrier="night van"'`. The process row then says `2 need you`, or `1 held, 2 more need you` when a step counts too.

When the answer sits behind a URL that wants a machine token, `fsup fetch` can be the `read`:

```toml
read = "fsup fetch https://app.example.com/api/state --token-url https://auth.example.com/oauth/token --audience https://app.example.com --client acme-reader --keychain acme-orders"
```

It gets a token with the OAuth client credentials grant, calls the URL with it and prints the JSON that comes back. The client's secret stays in the macOS Keychain: put it there once with `security add-generic-password -s acme-orders -a acme-reader -w`, which asks for it, where `-s` is what you pass as `--keychain` and `-a` is the client id. Both URLs have to be `https`, unless they're on `localhost` or `127.0.0.1`, and a redirect counts as a failure, so the token never travels to another host. When something goes wrong the pane says which step it was, say `token: HTTP 401 invalid_client` or `fetch: HTTP 403`.

The `process` window (`0`) puts the three together with the tasks on the selected branch. Enter on a process with a flow opens it. Enter on a unit selects the unit, and its task or pull request when it names one, so `tasks`, `replies`, `pr` and the other factory panes follow it from there. A unit that names neither leaves the factory's selection alone. Enter on a lane opens the `floor` window, where its work is.

### Pinned windows

The process panes follow the selection. The option `process` pins a `process`, `activity`, `flow` or `units` pane to one process instead, whatever is selected. A window of pinned panes is that process's own window:

```toml
[[window]]
name = "orders"
layout = "flow:35 / (units:50 | (process:50 / activity))"

[window.pane.flow]
process = "shop/guard"

[window.pane.units]
process = "shop/guard"

[window.pane.process]
process = "shop/guard"

[window.pane.activity]
process = "shop/guard"
```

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

`1` to `9` go to the first nine windows and `0` to the tenth, so `9` is `agents` and `0` is `process`. `[` and `]` step through every window and wrap around, which is how you reach an eleventh.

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
| `fsup doctor` | Checks keys, config, logins, the board, the projects, the flows, the Sentry monitors and the stop script |
| `fsup keys` | Prints every action, its keys, and whether each is a default or yours |
| `fsup sources` | Lists every source with its command and interval |
| `fsup pane <source>` | Reads one source once and prints it. `--json` prints the rows, `--piece`, `--sandbox`, `--pr`, `--process`, `--run`, `--unit` and friends set the selection, and `-o state=blocked` sets a pane option |
| `fsup fetch <url>` | Gets a machine token, reads a JSON URL with it and prints the answer, for a flow's `read`. Needs `--token-url`, `--audience`, `--client` and `--keychain` |
| `fsup shots --out DIR` | Renders the default windows and dialogs to SVG on the recorded data |

## Development

`make test` runs the suite and `make lint` runs black, isort and pylint at the versions pinned in the `dev` extra; CI runs both on every push to `main` and every pull request. The tests never touch a real factory: `tests/fake_bin/` holds stand-in `vercel`, `gh`, `curl`, `pnpm`, `sentry`, `security` and `tail` scripts that replay the recordings in `tests/recorded/`, or a made-up secret, and log every call they get, and the action tests assert on that log. For the process rows they answer the cron lists, the call counts, the monitors, the health pages, the agent runs and one trace, the Edge Config items and a tick file. A process's state depends on the clock, so they move the recorded times of the calls, check-ins, runs and ticks up to the last few minutes. The recordings are scrubbed copies of real output, made with `scripts/scrub_recorded.py <raw dir> tests/recorded --renames <file>`, which swaps the names listed in the renames file for the example factory's, replaces review text with short made-up text, and adds the hand-made rows (ids starting `msg_syn`) that every flag rule needs. `make shots` renders every default window and dialog to SVG on the recorded data. `make demo` records `docs/demo.gif` and `docs/demo.mp4` with [vhs](https://github.com/charmbracelet/vhs) from `docs/demo.tape`, in a throwaway config with the fake CLIs first on `PATH`.

## License

MIT, copyright (c) 2026 [Bearded Giant](https://github.com/bearded-giant). See `LICENSE`.
