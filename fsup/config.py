import json
import os
import shlex
import tomllib
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

from fsup.keys import resolve_keys
from fsup.layout import pane_ids, parse_layout

SOURCE_NAMES = (
    "stages",
    "pieces",
    "tasks",
    "feed",
    "replies",
    "sandboxes",
    "runlog",
    "raw",
    "ticks",
    "switches",
    "app",
    "limits",
    "prs",
    "pr",
    "checks",
    "threads",
    "budgets",
    "requests",
    "rollup",
    "actions",
    "cmd",
    "status",
    "processes",
    "process",
    "activity",
    "trace",
    "flow",
    "units",
    "unit",
)
FACTORY_KEYS = ("scope", "board", "channels", "project", "tag", "repo", "branch_prefix", "edge_config", "healthz")
PANE_OPTIONS = {"source", "title", "every", "state", "label", "run", "wrap", "follow", "past", "process"}
# the sources a pane can pin to one process
PINNED = ("process", "activity", "flow", "units")
TEXT, TEXTS, SECONDS, TABLE = "a string", "a list of strings", "whole seconds above 0", "a table"
AGENTS, PATH = "[[project.agent]] tables", "a path that starts with /"
VALUE_CHECKS = {
    TEXT: lambda v: isinstance(v, str),
    TEXTS: lambda v: isinstance(v, list) and all(isinstance(x, str) for x in v),
    SECONDS: lambda v: isinstance(v, int) and not isinstance(v, bool) and v > 0,
    TABLE: lambda v: isinstance(v, dict),
    AGENTS: lambda v: isinstance(v, list) and all(isinstance(x, dict) for x in v),
    PATH: lambda v: isinstance(v, str) and v.startswith("/"),
}
PROCESSES_KEYS = {"sentry": TEXT, "scope": TEXT, "grace": SECONDS}
PROJECT_KEYS = {"name": TEXT, "vercel": TEXT, "host": TEXT, "edge_config": TEXT, "monitors": TEXT, "hide": TEXTS, "cron": TABLE, "agent": AGENTS}
CRON_KEYS = {"name": TEXT, "monitor": TEXT, "switch": TEXTS, "every": SECONDS}
AGENT_KEYS = {**CRON_KEYS, "health": PATH, "runs": TEXT, "kind": TEXT}
TICK_KEYS = {"name": TEXT, "group": TEXT, "file": TEXT, "every": SECONDS}
FLOW_NEEDS = {"process": TEXT, "unit": TEXT, "read": TEXT, "rows": TEXT, "id": TEXT, "step": TEXT, "steps": TEXTS}
FLOW_KEYS = {**FLOW_NEEDS, "needs": TEXTS, "done": TEXTS, "show": TEXTS, "task": TEXT, "pr": TEXT, "marks": TEXT, "last": TEXT, "every": SECONDS}
OTHER_STEP = "other"
# the group of the lane rows
FACTORY = "factory"

WINDOWS_TOML = """\
[[window]]
name = "floor"
layout = "stages:22 / (pieces:58 | (needs-you:28 / replies:44 / feed))"

[window.pane.needs-you]
source = "tasks"
state = "blocked,failed"
title = "needs you"

[window.pane.replies]
wrap = true

[[window]]
name = "piece"
layout = "(tasks:36 / feed):34 | (runlog:55 / replies) | (pr:40 / checks):30"

[window.pane.tasks]
label = "branch={branch}"
title = "tasks · {piece}"

[window.pane.feed]
label = "branch={branch}"
title = "feed · {piece}"

[window.pane.replies]
wrap = true

[[window]]
name = "runs"
layout = "sandboxes:36 / (runlog:62 | raw)"

[[window]]
name = "review"
layout = "prs:38 / (checks:42 | threads)"

[[window]]
name = "tick"
layout = "(ticks:70 / actions):58 | (switches:26 / app:14 / limits)"

[[window]]
name = "spend"
layout = "budgets:26 / (requests:62 | rollup)"

[[window]]
name = "plan"
layout = "status"

[[window]]
name = "history"
layout = "issues:60 / actions"

[window.pane.issues]
source = "tasks"
state = "blocked,failed"
past = true
title = "past issues"

[[window]]
name = "agents"
layout = "processes:60 | (process:40 / activity:30 / trace)"

[[window]]
name = "process"
layout = "flow:30 / (units:45 | (unit:45 / tasks))"

[window.pane.tasks]
label = "branch={branch}"
title = "tasks · {piece}"
"""

CONFIG_TOML = """\
# fsup reads this file and never writes it. windows.toml beside it holds the windows.

[factory]
scope = "acme"
board = "factory"
channels = ["storefront/work", "factory/proof"]
project = "factory"
tag = "app=factory"
repo = "acme/storefront"
branch_prefix = "factory/"
edge_config = "ecfg_example"
healthz = "https://factory.example.com/healthz"

# a copy of the job and lane limits in the factory's apps/factory/src/config.ts, kept by hand
[limits.job.adapter-plan]
dollars = 10
turns = 150
minutes = 40
runs_a_day = 12
tries = 2

[limits.job.adapter-build]
dollars = 30
turns = 400
minutes = 90
runs_a_day = 12
tries = 2

[limits.job.pr-fix]
dollars = 5
turns = 120
minutes = 50
runs_a_day = 4
tries = 2

[limits.job.build]
dollars = 20
turns = 300
minutes = 50
runs_a_day = 3
tries = 2

[limits.job.proof]
dollars = 20
turns = 300
minutes = 50
runs_a_day = 12
tries = 2

[limits.job.ci-health]
dollars = 5
turns = 120
minutes = 25
runs_a_day = 2
tries = 2

[limits.job.runtime-errors]
dollars = 5
turns = 120
minutes = 25
runs_a_day = 2
tries = 2

[limits.job.engine-failures]
dollars = 5
turns = 120
minutes = 25
runs_a_day = 2
tries = 2

[limits.job.agents-failures]
dollars = 5
turns = 120
minutes = 25
runs_a_day = 2
tries = 2

[limits.job.ci-main]
dollars = 5
turns = 120
minutes = 25
runs_a_day = 2
tries = 2

[limits.job.sync-health]
dollars = 5
turns = 120
minutes = 25
runs_a_day = 2
tries = 2

[limits.job.release-smoke]
dollars = 5
turns = 120
minutes = 25
runs_a_day = 2
tries = 2

[limits.job.feedback]
dollars = 5
turns = 120
minutes = 50
runs_a_day = 2
tries = 2

[limits.job.feedback-fix]
dollars = 5
turns = 120
minutes = 50
runs_a_day = 4
tries = 2

[limits.job.data-warden]
dollars = 5
turns = 120
minutes = 50
runs_a_day = 6
tries = 2

[limits.lane.adapter]
live_runs = 4
open_pulls = 8
branches = "factory/build/adapters-"

[limits.lane.build]
live_runs = 4
open_pulls = 6
branches = "factory/build/"

[limits.lane.maint]
live_runs = 2
open_pulls = 5
branches = "factory/maint/"

[limits.lane.feedback]
live_runs = 2
open_pulls = 5
branches = ["factory/maint/feedback/", "factory/maint/ask/", "factory/maint/finding/"]

[limits.lane.proof]
live_runs = 2
open_pulls = 3
branches = "factory/proof/"

[source.budgets]
# gateway api keys whose budgets the budgets pane shows, beside the project and the team
keys = ["factory-storefront-build"]

[source.status]
# a checkout of the repo whose `pnpm factory:status` reports the plan; the plan window runs it there every 5 minutes
# checkout = "~/src/storefront"

[actions]
# true lets t, P, u, U, a, X and ctrl+x write to the factory, each behind a typed word
enabled = false
# path to apps/factory/scripts/hard_stop.sh in a checkout of the factory
hard_stop = ""

# what every process row shares: the sentry org that holds the cron monitors; scope = "..." when it is not the factory's
[processes]
sentry = "acme"

# a vercel project whose crons and agents are process rows, grouped under name; one [[project]] for each
[[project]]
name = "shop"
vercel = "storefront"
host = "https://shop.example.com"
edge_config = "ecfg_example"
monitors = "shop-"

# an agent of the project above, one [[project.agent]] for each: the path on host that says it is deployed.
# runs = "<trigger label>" adds its runs and their cost; an agent on a schedule takes every (seconds) and monitor
[[project.agent]]
name = "helper"
health = "/eve/v1/health"

# a cron of the project above, by its path: the row's name, the sentry monitor that watches it, and its switches,
# "<item>:<path>" in the edge_config store; the row reads off when one of them is false
[project.cron."/api/cron/guard"]
name = "guard"
monitor = "shop-guard"
switch = ["shop:judges.live"]

# a job on this machine that adds one JSON row a run to file; every is how often a row lands, not how often the job starts
[[tick]]
name = "reader"
group = "shop"
file = "~/.local/state/reader/ticks.jsonl"
every = 900

# what moves through one process, and in which steps: read is a command that prints JSON, run without a shell, and rows
# the path to its list. a unit in a needs step waits on a person; one in a done step is at its end
# [flow.orders]
# process = "shop/guard"
# unit = "order"
# read = "shop-orders --json"
# rows = "orders"
# id = "id"
# step = "status"
# steps = ["new", "packing", "held", "sent"]
# needs = ["held"]
# done = ["sent"]
# show = ["carrier", "boxes"]

[keys]
# action = "key" or ["key", "key"]; "" unbinds. fsup keys lists every action.
"""


class ConfigError(ValueError):
    pass


@dataclass
class Config:
    factory: dict
    limits: dict = field(default_factory=dict)
    actions: dict = field(default_factory=dict)
    source: dict = field(default_factory=dict)
    key_overrides: dict = field(default_factory=dict)
    keys: dict = field(default_factory=dict)
    windows: list = field(default_factory=list)
    processes: dict = field(default_factory=dict)
    projects: list = field(default_factory=list)
    ticks: list = field(default_factory=list)
    flows: dict = field(default_factory=dict)
    config_path: Path | None = None
    windows_path: Path | None = None

    @property
    def actions_on(self) -> bool:
        return self.actions.get("enabled") is True


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "factory-supervisor"


def state_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "factory-supervisor"


def _read(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: not valid TOML: {e}") from e


def pane_opts(win: dict, pid: str) -> dict:
    opts = dict(win.get("pane", {}).get(pid, {}))
    opts.setdefault("source", pid)
    if "process" in opts and not pin_error(opts["source"], opts["process"]):
        title = opts.get("title", f"{opts['source']} · {opts['process'].partition('/')[2]}")
        # the app fills a title from the selection, and this pane's process is not that one
        opts["title"] = str(title).replace("{process}", opts["process"])
    return opts


def pin_error(source: str, process) -> str | None:
    if source not in PINNED:
        return f"source {source!r} takes no process; {', '.join(PINNED)} do"
    group, _, name = process.partition("/") if isinstance(process, str) else ("", "", "")
    return None if group and name else f'process {process!r} must be "<group>/<name>"'


def check_pin(source: str, opts: dict, where: str) -> None:
    error = pin_error(source, opts["process"]) if "process" in opts else None
    if error:
        raise ConfigError(f"{where}: {error}")


def check_windows(windows: list, where: str) -> list:
    if not isinstance(windows, list) or not windows:
        raise ConfigError(f"{where}: no [[window]] tables")
    names = set()
    for i, win in enumerate(windows):
        name = win.get("name")
        if not isinstance(name, str) or not name:
            raise ConfigError(f"{where}: window {i + 1} has no name")
        if name in names:
            raise ConfigError(f"{where}: two windows are named {name!r}")
        names.add(name)
        try:
            pids = pane_ids(parse_layout(win.get("layout", "")))
        except ValueError as e:
            raise ConfigError(f"{where}: window {name!r} layout: {e}") from e
        if len(set(pids)) != len(pids):
            raise ConfigError(f"{where}: window {name!r} names a pane twice in its layout")
        for pid in pids:
            opts = pane_opts(win, pid)
            unknown = set(opts) - PANE_OPTIONS
            if unknown:
                raise ConfigError(f"{where}: window {name!r} pane {pid!r}: unknown option {sorted(unknown)[0]!r}")
            if opts["source"] not in SOURCE_NAMES:
                raise ConfigError(f"{where}: window {name!r} pane {pid!r}: no source named {opts['source']!r}")
            check_pin(opts["source"], opts, f"{where}: window {name!r} pane {pid!r}")
            if opts["source"] == "cmd" and not opts.get("run"):
                raise ConfigError(f'{where}: window {name!r} pane {pid!r}: a cmd pane needs run = "..."')
    return windows


def check_table(table: dict, keys: dict, where: str) -> dict:
    if not isinstance(table, dict):
        raise ConfigError(f"{where} must be {TABLE}")
    for key, value in table.items():
        if key not in keys:
            raise ConfigError(f"{where}: unknown option {key!r}")
        if not VALUE_CHECKS[keys[key]](value):
            raise ConfigError(f"{where} {key} must be {keys[key]}")
    return table


def check_switch(table: dict, project: dict, where: str) -> None:
    for entry in table.get("switch", []):
        item, _, key = entry.partition(":")
        if not item or not key:
            raise ConfigError(f'{where}: switch {entry!r} must be "item:path"')
    if table.get("switch") and not project.get("edge_config"):
        raise ConfigError(f"{where}: a switch needs the project's edge_config")


def check_agents(project: dict, where: str) -> None:
    names = set()
    for i, agent in enumerate(project.get("agent", [])):
        name = agent.get("name")
        if not isinstance(name, str) or not name:
            raise ConfigError(f"{where}: agent {i + 1} has no name")
        if name in names:
            raise ConfigError(f"{where}: two agents are named {name!r}")
        names.add(name)
        at = f"{where} agent {name!r}"
        check_table(agent, AGENT_KEYS, at)
        check_switch(agent, project, at)
        if "health" in agent and not project.get("host"):
            raise ConfigError(f"{at}: health needs the project's host")


def check_projects(projects: list, where: str) -> list:
    if not isinstance(projects, list) or not all(isinstance(p, dict) for p in projects):
        raise ConfigError(f"{where}: project must be [[project]] tables")
    names = set()
    for i, project in enumerate(projects):
        name = project.get("name")
        if not isinstance(name, str) or not name:
            raise ConfigError(f"{where}: project {i + 1} has no name")
        if name in names:
            raise ConfigError(f"{where}: two projects are named {name!r}")
        names.add(name)
        at = f"{where}: project {name!r}"
        check_table(project, PROJECT_KEYS, at)
        if not project.get("vercel"):
            raise ConfigError(f"{at} is missing 'vercel'")
        crons = set()
        for path, cron in project.get("cron", {}).items():
            check_table(cron, CRON_KEYS, f"{at} cron {path!r}")
            if "name" in cron and cron["name"] in crons:
                raise ConfigError(f"{at}: two crons are named {cron['name']!r}")
            crons.add(cron.get("name"))
            check_switch(cron, project, f"{at} cron {path!r}")
        check_agents(project, at)
    return projects


def check_ticks(ticks: list, projects: list, where: str) -> list:
    if not isinstance(ticks, list) or not all(isinstance(t, dict) for t in ticks):
        raise ConfigError(f"{where}: tick must be [[tick]] tables")
    taken = {f"{p['name']}/{a['name']}": "an agent" for p in projects for a in p.get("agent", [])}
    taken |= {f"{p['name']}/{c['name']}": "a cron" for p in projects for c in p.get("cron", {}).values() if c.get("name")}
    for i, tick in enumerate(ticks):
        name = tick.get("name")
        if not isinstance(name, str) or not name:
            raise ConfigError(f"{where}: tick {i + 1} has no name")
        at = f"{where}: tick {name!r}"
        check_table(tick, TICK_KEYS, at)
        for key in ("group", "file"):
            if not tick.get(key):
                raise ConfigError(f"{at} is missing {key!r}")
        own = f"{tick['group']}/{name}"
        if own in taken:
            raise ConfigError(f"{at}: group {tick['group']!r} has {taken[own]} of that name")
        taken[own] = "another tick"
    return ticks


def check_lanes(limits: dict, projects: list, ticks: list, where: str) -> None:
    lanes = {f"{FACTORY}/{name}" for name in limits.get("lane") or {}}
    named = [(f"project {p['name']!r} agent", p["name"], a["name"]) for p in projects for a in p.get("agent", [])]
    for what, group, name in named + [("tick", t["group"], t["name"]) for t in ticks]:
        if f"{group}/{name}" in lanes:
            raise ConfigError(f"{where}: {what} {name!r}: group {group!r} has a lane of that name")


@cache
def field_rule(entry: str) -> tuple:
    words = shlex.split(entry)
    for word in words:
        if word.find("=") < 1:
            raise ValueError(f"{word!r} is not field=value")
    return tuple(tuple(word.split("=", 1)) for word in words)


def check_flows(flows: dict, groups: list, where: str) -> dict:
    if not isinstance(flows, dict):
        raise ConfigError(f"{where}: flow must be [flow.<name>] tables")
    taken = {}
    for name, flow in flows.items():
        at = f"{where}: flow {name!r}"
        check_table(flow, FLOW_KEYS, at)
        for key in FLOW_NEEDS:
            if not flow.get(key):
                raise ConfigError(f"{at} is missing {key!r}")
        process, steps = flow["process"], flow["steps"]
        group, _, rest = process.partition("/")
        if not group or not rest:
            raise ConfigError(f'{at}: process {process!r} must be "<group>/<name>"')
        # a group's own name can hold a slash
        if not any(process.startswith(f"{known}/") for known in groups):
            raise ConfigError(f"{at}: process {process!r} is in no group of a project or a tick; there is {', '.join(map(repr, groups)) or 'none'}")
        if process in taken:
            raise ConfigError(f"{where}: flows {taken[process]!r} and {name!r} are both for process {process!r}")
        taken[process] = name
        try:
            words = shlex.split(flow["read"])
        except ValueError as e:
            raise ConfigError(f"{at}: read {flow['read']!r} does not split into words: {e}") from e
        if not words:
            raise ConfigError(f"{at}: read {flow['read']!r} names no command")
        if OTHER_STEP in steps:
            raise ConfigError(f"{at}: no step can be named {OTHER_STEP!r}, the column for steps the config does not list")
        twice = next((step for step in steps if steps.count(step) > 1), None)
        if twice is not None:
            raise ConfigError(f"{at}: two steps are named {twice!r}")
        for key in ("needs", "done"):
            for step in flow.get(key, []):
                if step in steps:
                    continue
                if key == "done" or "=" not in step:
                    raise ConfigError(f"{at}: {key} {step!r} is not one of its steps")
                try:
                    field_rule(step)
                except ValueError as e:
                    raise ConfigError(f"{at}: needs {step!r}: {e}") from e
        if "last" in flow and not flow.get("marks"):
            raise ConfigError(f"{at}: last needs the flow's marks")
    return flows


def load(config_path: Path | None = None, windows_path: Path | None = None) -> Config:
    config_path = config_path or config_dir() / "config.toml"
    windows_path = windows_path or config_path.parent / "windows.toml"
    if not config_path.exists():
        raise ConfigError(f"{config_path}: not found; fsup init writes a starter")
    raw = _read(config_path)
    factory = raw.get("factory")
    if not isinstance(factory, dict):
        raise ConfigError(f"{config_path}: [factory] is missing")
    for key in FACTORY_KEYS:
        if key not in factory:
            raise ConfigError(f"{config_path}: [factory] is missing {key!r}")
    if isinstance(factory["channels"], str):
        factory["channels"] = [factory["channels"]]
    if not factory["channels"] or not all(isinstance(c, str) for c in factory["channels"]):
        raise ConfigError(f"{config_path}: [factory] channels must be a list of channel names")
    for name, opts in raw.get("source", {}).items():
        if name not in SOURCE_NAMES:
            raise ConfigError(f"{config_path}: [source.{name}] names no source")
        check_pin(name, opts, f"{config_path}: [source.{name}]")
    actions = raw.get("actions", {})
    if "enabled" in actions and not isinstance(actions["enabled"], bool):
        raise ConfigError(f"{config_path}: [actions] enabled must be true or false")
    overrides = raw.get("keys", {})
    try:
        keys = resolve_keys(overrides)
    except ValueError as e:
        raise ConfigError(f"{config_path}: {e}") from e
    where = str(windows_path) if windows_path.exists() else "default windows"
    windows = _read(windows_path).get("window", []) if windows_path.exists() else tomllib.loads(WINDOWS_TOML)["window"]
    projects = check_projects(raw.get("project", []), str(config_path))
    ticks = check_ticks(raw.get("tick", []), projects, str(config_path))
    check_lanes(raw.get("limits", {}), projects, ticks, str(config_path))
    groups = list(dict.fromkeys([p["name"] for p in projects] + [t["group"] for t in ticks]))
    return Config(
        factory=factory,
        limits=raw.get("limits", {}),
        actions=actions,
        source=raw.get("source", {}),
        key_overrides=overrides,
        keys=keys,
        windows=check_windows(windows, where),
        processes=check_table(raw.get("processes", {}), PROCESSES_KEYS, f"{config_path}: [processes]"),
        projects=projects,
        ticks=ticks,
        flows=check_flows(raw.get("flow", {}), groups, str(config_path)),
        config_path=config_path,
        windows_path=windows_path,
    )


def init(directory: Path | None = None) -> list:
    directory = directory or config_dir()
    directory.mkdir(parents=True, exist_ok=True)
    said = []
    for name, text in (("config.toml", CONFIG_TOML), ("windows.toml", WINDOWS_TOML)):
        path = directory / name
        if path.exists():
            said.append(f"{path}: exists, left as is")
        else:
            path.write_text(text)
            said.append(f"{path}: written")
    return said


def toml_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, list):
        return "[" + ", ".join(toml_value(v) for v in value) + "]"
    return json.dumps(str(value), ensure_ascii=False)


def windows_toml(windows: list) -> str:
    out = []
    for win in windows:
        out += ["[[window]]", f"name = {toml_value(win['name'])}", f"layout = {toml_value(win['layout'])}", ""]
        pids = set(pane_ids(parse_layout(win["layout"])))
        for pid, opts in (win.get("pane") or {}).items():
            # the source dialog carries a pin over to a source that has no use for it
            if opts.get("source", pid) not in PINNED:
                opts = {k: v for k, v in opts.items() if k != "process"}
            if pid in pids and opts:
                out.append(f"[window.pane.{pid}]")
                out += [f"{k} = {toml_value(v)}" for k, v in opts.items()]
                out.append("")
    return "\n".join(out)


def save_windows(windows: list, path: Path) -> Path:
    text = windows_toml(windows)
    # what the next start would refuse is never written
    check_windows(tomllib.loads(text)["window"], path.name)
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".toml.tmp")
    tmp.write_text(text)
    tmp.replace(path)
    return path
