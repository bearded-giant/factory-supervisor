import tomllib
from dataclasses import replace

import pytest

from fsup import cli
from fsup.config import CONFIG_TOML, WINDOWS_TOML, Config, ConfigError, check_windows, config_dir, init, load, save_windows, state_dir, windows_toml


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return tmp_path


def write(config=CONFIG_TOML, windows=None):
    d = config_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / "config.toml").write_text(config)
    if windows is not None:
        (d / "windows.toml").write_text(windows)
    return d


def test_xdg_honored(home):
    assert config_dir() == home / "cfg" / "factory-supervisor"
    assert state_dir() == home / "state" / "factory-supervisor"


def test_starter_loads_with_default_windows():
    write()
    cfg = load()
    assert [w["name"] for w in cfg.windows] == ["floor", "piece", "runs", "review", "tick", "spend", "plan", "history", "agents", "process"]
    assert cfg.factory["channels"] == ["storefront/work", "factory/proof"]
    assert cfg.limits["job"]["adapter-build"]["minutes"] == 90 and cfg.limits["lane"]["adapter"]["live_runs"] == 4
    assert cfg.actions_on is False
    assert cfg.keys["quit"] == ["q"]


def test_tick_default_layout():
    tick = next(w for w in tomllib.loads(WINDOWS_TOML)["window"] if w["name"] == "tick")
    assert tick["layout"] == "(ticks:70 / actions):58 | (switches:26 / app:14 / limits)"


def test_missing_config_points_at_init():
    with pytest.raises(ConfigError, match="fsup init"):
        load()


def test_bad_toml_names_file():
    write(config="[factory\n")
    with pytest.raises(ConfigError, match=r"config\.toml: not valid TOML"):
        load()


def test_missing_factory_key():
    write(config=CONFIG_TOML.replace('edge_config = "ecfg_example"\n', ""))
    with pytest.raises(ConfigError, match=r"config\.toml: \[factory\] is missing 'edge_config'"):
        load()


def test_unknown_source_in_window():
    write(windows='[[window]]\nname = "w"\nlayout = "pieces | nope"\n')
    with pytest.raises(ConfigError, match=r"windows\.toml: window 'w' pane 'nope': no source named 'nope'"):
        load()


def test_bad_layout():
    write(windows='[[window]]\nname = "w"\nlayout = "pieces |"\n')
    with pytest.raises(ConfigError, match=r"windows\.toml: window 'w' layout"):
        load()


def test_cmd_pane_needs_run():
    write(windows='[[window]]\nname = "w"\nlayout = "x"\n[window.pane.x]\nsource = "cmd"\n')
    with pytest.raises(ConfigError, match="needs run"):
        load()


def test_unknown_action_in_keys():
    write(config=CONFIG_TOML + 'nope = "a"\n')
    with pytest.raises(ConfigError, match=r"config\.toml: \[keys\] names an action that does not exist: nope"):
        load()


def test_key_bound_twice():
    write(config=CONFIG_TOML + 'window_next = "n"\n')
    with pytest.raises(ConfigError, match="key 'n' is bound to both"):
        load()


def test_init_writes_once_never_overwrites(capsys):
    d = config_dir()
    assert cli.main(["init"]) == 0
    assert (d / "config.toml").read_text() == CONFIG_TOML and (d / "windows.toml").read_text() == WINDOWS_TOML
    (d / "config.toml").write_text(CONFIG_TOML + "# mine\n")
    said = init()
    assert all("left as is" in s for s in said)
    assert (d / "config.toml").read_text().endswith("# mine\n")
    assert "written" in capsys.readouterr().out


def test_windows_toml_round_trips():
    windows = tomllib.loads(WINDOWS_TOML)["window"] + [
        {
            "name": "mine",
            "layout": "(prs:30 / x) | runlog",
            "pane": {"x": {"source": "cmd", "run": 'vercel board read {task} --jq "{{a}}"', "every": 30.0, "wrap": True}, "gone": {"source": "prs"}},
        },
    ]
    back = tomllib.loads(windows_toml(windows))["window"]
    n = len(tomllib.loads(WINDOWS_TOML)["window"])
    assert back[:n] == tomllib.loads(WINDOWS_TOML)["window"]
    assert back[n]["pane"] == {"x": windows[n]["pane"]["x"]}
    check_windows(back, "round trip")
    path = save_windows(back, config_dir() / "windows.toml")
    write()
    assert load().windows == back and path.exists()


MAINT_JOBS = ("ci-health", "runtime-errors", "engine-failures", "agents-failures", "ci-main", "sync-health", "release-smoke")


def test_starter_limits_copy_the_factory_jobs():
    import tomllib  # pylint: disable=import-outside-toplevel

    from fsup.config import CONFIG_TOML  # pylint: disable=import-outside-toplevel

    jobs = tomllib.loads(CONFIG_TOML)["limits"]["job"]
    assert set(jobs) == {"adapter-plan", "adapter-build", "pr-fix", "build", "proof", "feedback", "feedback-fix", "data-warden", *MAINT_JOBS}
    keys = ("dollars", "turns", "minutes", "runs_a_day", "tries")
    assert tuple(jobs["proof"][k] for k in keys) == (20, 300, 50, 12, 2)
    assert tuple(jobs["feedback"][k] for k in keys) == (5, 120, 50, 2, 2)
    assert tuple(jobs["feedback-fix"][k] for k in keys) == (5, 120, 50, 4, 2)
    assert tuple(jobs["data-warden"][k] for k in keys) == (5, 120, 50, 6, 2)
    assert all(tuple(jobs[j][k] for k in keys) == (5, 120, 25, 2, 2) for j in MAINT_JOBS)


def test_default_windows_hold_the_plan_and_history_windows_and_end_with_agents_and_process():
    import tomllib

    windows = tomllib.loads(WINDOWS_TOML)["window"]
    assert [w["name"] for w in windows] == ["floor", "piece", "runs", "review", "tick", "spend", "plan", "history", "agents", "process"]
    assert windows[-4]["layout"] == "status"
    assert windows[-3]["pane"]["issues"] == {"source": "tasks", "state": "blocked,failed", "past": True, "title": "past issues"}
    assert windows[-2]["layout"] == "processes:60 | (process:40 / activity:30 / trace)" and "pane" not in windows[-2]
    assert windows[-1]["layout"] == "flow:30 / (units:45 | (unit:45 / tasks))"
    assert windows[-1]["pane"]["tasks"] == windows[1]["pane"]["tasks"]
    assert tomllib.loads(CONFIG_TOML)["source"]["status"] == {}


def test_save_windows_writes_through_a_symlinked_file(tmp_path):
    real = tmp_path / "dotfiles" / "windows.toml"
    real.parent.mkdir()
    real.write_text("")
    link = tmp_path / "cfg" / "windows.toml"
    link.parent.mkdir()
    link.symlink_to(real)
    save_windows(tomllib.loads(WINDOWS_TOML)["window"], link)
    assert link.is_symlink() and 'name = "plan"' in real.read_text()


BARE = CONFIG_TOML[: CONFIG_TOML.index("# what every process row shares")]
PROCESSES = """
[processes]
sentry = "acme"
scope = "acme-apps"
grace = 240

[[project]]
name = "shop"
vercel = "storefront"
host = "https://shop.example.com"
edge_config = "ecfg_example"
monitors = "shop-"
hide = ["/api/cron/old"]

[project.cron."/api/cron/guard"]
name = "guard"
monitor = "shop-guard"
switch = ["shop:jobs.live", "shop:guard.live"]
every = 300

[[project.agent]]
name = "judge"
health = "/eve/judge/v1/health"
runs = "judge"
every = 60
monitor = "shop-judge"
switch = ["shop:judge.live"]
kind = "app"

[[project.agent]]
name = "helper"

[project.cron."/api/cron/sweep"]

[[project]]
name = "acme"
vercel = "acme"

[project.cron."/api/cron/guard"]
name = "guard"
"""


def test_processes_and_projects_load_as_written():
    write(config=BARE + PROCESSES)
    cfg = load()
    assert cfg.processes == {"sentry": "acme", "scope": "acme-apps", "grace": 240}
    guard = {"name": "guard", "monitor": "shop-guard", "switch": ["shop:jobs.live", "shop:guard.live"], "every": 300}
    judge = {"name": "judge", "health": "/eve/judge/v1/health", "runs": "judge", "every": 60, "monitor": "shop-judge", "switch": ["shop:judge.live"]}
    assert cfg.projects == [
        {
            "name": "shop",
            "vercel": "storefront",
            "host": "https://shop.example.com",
            "edge_config": "ecfg_example",
            "monitors": "shop-",
            "hide": ["/api/cron/old"],
            "agent": [{**judge, "kind": "app"}, {"name": "helper"}],
            "cron": {"/api/cron/guard": guard, "/api/cron/sweep": {}},
        },
        {"name": "acme", "vercel": "acme", "cron": {"/api/cron/guard": {"name": "guard"}}},
    ]


def test_ticks_load_as_written_with_or_without_projects():
    ticks = '[[tick]]\nname = "reader"\ngroup = "shop"\nfile = "~/ticks.jsonl"\nevery = 900\n\n[[tick]]\nname = "reader"\ngroup = "home"\nfile = "/x"\n'
    want = [{"name": "reader", "group": "shop", "file": "~/ticks.jsonl", "every": 900}, {"name": "reader", "group": "home", "file": "/x"}]
    for text in (BARE + ticks, BARE + PROCESSES + ticks):
        write(config=text)
        assert load().ticks == want


def test_config_without_process_tables_loads_as_before():
    d = write(config=BARE)
    bare, raw = load(), tomllib.loads(BARE)
    assert "processes" not in raw and "project" not in raw
    assert bare == Config(
        factory=raw["factory"],
        limits=raw["limits"],
        actions=raw["actions"],
        source=raw["source"],
        key_overrides={},
        keys=bare.keys,
        windows=tomllib.loads(WINDOWS_TOML)["window"],
        config_path=d / "config.toml",
        windows_path=d / "windows.toml",
    )
    assert bare.processes == {} and bare.projects == [] and bare.ticks == [] and bare.flows == {}
    write(config=BARE + PROCESSES)
    assert replace(load(), processes={}, projects=[]) == bare


def test_starter_holds_a_placeholder_project():
    write()
    cfg = load()
    assert cfg.processes == {"sentry": "acme"}
    assert cfg.projects == [
        {
            "name": "shop",
            "vercel": "storefront",
            "host": "https://shop.example.com",
            "edge_config": "ecfg_example",
            "monitors": "shop-",
            "agent": [{"name": "helper", "health": "/eve/v1/health"}],
            "cron": {"/api/cron/guard": {"name": "guard", "monitor": "shop-guard", "switch": ["shop:judges.live"]}},
        }
    ]
    assert cfg.ticks == [{"name": "reader", "group": "shop", "file": "~/.local/state/reader/ticks.jsonl", "every": 900}]
    assert cfg.key_overrides == {}


SHOP = '[[project]]\nname = "shop"\nvercel = "storefront"\n'
AGENT = SHOP + 'host = "https://shop.example.com"\n[[project.agent]]\nname = "judge"\n'
TICK = '[[tick]]\nname = "reader"\ngroup = "shop"\nfile = "/x"\n'
LANE_TICK = TICK.replace("shop", "factory").replace("reader", "adapter")
CRON = SHOP + 'edge_config = "ecfg_example"\n[project.cron."/api/cron/guard"]\n'


@pytest.mark.parametrize(
    "text, said",
    [
        ('processes = "acme"\n', "[processes] must be a table"),
        ("[processes]\norg = 1\n", "[processes]: unknown option 'org'"),
        ("[processes]\nsentry = 1\n", "[processes] sentry must be a string"),
        ("[processes]\nscope = []\n", "[processes] scope must be a string"),
        ("[processes]\ngrace = 0\n", "[processes] grace must be whole seconds above 0"),
        ("[processes]\ngrace = 1.5\n", "[processes] grace must be whole seconds above 0"),
        ("[processes]\ngrace = true\n", "[processes] grace must be whole seconds above 0"),
        ('[project]\nname = "shop"\n', "project must be [[project]] tables"),
        ('project = ["shop"]\n', "project must be [[project]] tables"),
        ('[[project]]\nvercel = "storefront"\n', "project 1 has no name"),
        (SHOP + "[[project]]\nname = 2\n", "project 2 has no name"),
        ('[[project]]\nname = "shop"\n', "project 'shop' is missing 'vercel'"),
        ('[[project]]\nname = "shop"\nvercel = 1\n', "project 'shop' vercel must be a string"),
        (SHOP + SHOP, "two projects are named 'shop'"),
        (SHOP + 'url = "x"\n', "project 'shop': unknown option 'url'"),
        (SHOP + "host = 1\n", "project 'shop' host must be a string"),
        (SHOP + "edge_config = 1\n", "project 'shop' edge_config must be a string"),
        (SHOP + "monitors = 1\n", "project 'shop' monitors must be a string"),
        (SHOP + 'hide = "/api/cron/old"\n', "project 'shop' hide must be a list of strings"),
        (SHOP + "hide = [1]\n", "project 'shop' hide must be a list of strings"),
        (SHOP + 'cron = "x"\n', "project 'shop' cron must be a table"),
        (SHOP + '[project.cron]\n"/api/cron/guard" = "x"\n', "project 'shop' cron '/api/cron/guard' must be a table"),
        (CRON + 'path = "x"\n', "project 'shop' cron '/api/cron/guard': unknown option 'path'"),
        (CRON + "name = 1\n", "project 'shop' cron '/api/cron/guard' name must be a string"),
        (CRON + "monitor = 1\n", "project 'shop' cron '/api/cron/guard' monitor must be a string"),
        (CRON + "every = -60\n", "project 'shop' cron '/api/cron/guard' every must be whole seconds above 0"),
        (CRON + 'switch = "shop:live"\n', "project 'shop' cron '/api/cron/guard' switch must be a list of strings"),
        (CRON + 'switch = ["shop"]\n', "project 'shop' cron '/api/cron/guard': switch 'shop' must be \"item:path\""),
        (CRON + 'switch = [":live"]\n', "project 'shop' cron '/api/cron/guard': switch ':live' must be \"item:path\""),
        (CRON + 'switch = ["shop:"]\n', "project 'shop' cron '/api/cron/guard': switch 'shop:' must be \"item:path\""),
        (
            SHOP + '[project.cron."/api/cron/guard"]\nswitch = ["shop:live"]\n',
            "project 'shop' cron '/api/cron/guard': a switch needs the project's edge_config",
        ),
        (CRON + 'name = "guard"\n[project.cron."/api/cron/b"]\nname = "guard"\n', "project 'shop': two crons are named 'guard'"),
        (SHOP + 'agent = "x"\n', "project 'shop' agent must be [[project.agent]] tables"),
        (SHOP + '[project.agent]\nname = "judge"\n', "project 'shop' agent must be [[project.agent]] tables"),
        (SHOP + '[[project.agent]]\nruns = "judge"\n', "project 'shop': agent 1 has no name"),
        (AGENT + "[[project.agent]]\nname = 2\n", "project 'shop': agent 2 has no name"),
        (AGENT + '[[project.agent]]\nname = "judge"\n', "project 'shop': two agents are named 'judge'"),
        (AGENT + 'path = "x"\n', "project 'shop' agent 'judge': unknown option 'path'"),
        (AGENT + 'health = "eve/v1/health"\n', "project 'shop' agent 'judge' health must be a path that starts with /"),
        (AGENT + "health = 1\n", "project 'shop' agent 'judge' health must be a path that starts with /"),
        (AGENT + "runs = 1\n", "project 'shop' agent 'judge' runs must be a string"),
        (AGENT + "every = 0\n", "project 'shop' agent 'judge' every must be whole seconds above 0"),
        (AGENT + "monitor = 1\n", "project 'shop' agent 'judge' monitor must be a string"),
        (AGENT + "kind = 1\n", "project 'shop' agent 'judge' kind must be a string"),
        (AGENT + 'switch = ["shop"]\n', "project 'shop' agent 'judge': switch 'shop' must be \"item:path\""),
        (AGENT + 'switch = ["shop:live"]\n', "project 'shop' agent 'judge': a switch needs the project's edge_config"),
        (SHOP + '[[project.agent]]\nname = "judge"\nhealth = "/health"\n', "project 'shop' agent 'judge': health needs the project's host"),
        ('tick = "x"\n', "tick must be [[tick]] tables"),
        ('[tick]\nname = "reader"\n', "tick must be [[tick]] tables"),
        ('[[tick]]\ngroup = "shop"\n', "tick 1 has no name"),
        (TICK + "[[tick]]\nname = 2\n", "tick 2 has no name"),
        ('[[tick]]\nname = "reader"\nfile = "/x"\n', "tick 'reader' is missing 'group'"),
        ('[[tick]]\nname = "reader"\ngroup = "shop"\n', "tick 'reader' is missing 'file'"),
        ('[[tick]]\nname = "reader"\ngroup = 1\n', "tick 'reader' group must be a string"),
        ('[[tick]]\nname = "reader"\nfile = 1\n', "tick 'reader' file must be a string"),
        (TICK + "every = 0\n", "tick 'reader' every must be whole seconds above 0"),
        (TICK + 'switch = ["shop:live"]\n', "tick 'reader': unknown option 'switch'"),
        (TICK + TICK, "tick 'reader': group 'shop' has another tick of that name"),
        (AGENT.replace("judge", "reader") + TICK, "tick 'reader': group 'shop' has an agent of that name"),
        (CRON + 'name = "reader"\n' + TICK, "tick 'reader': group 'shop' has a cron of that name"),
        (LANE_TICK, "tick 'adapter': group 'factory' has a lane of that name"),
        (AGENT.replace('"shop"', '"factory"').replace("judge", "adapter"), "project 'factory' agent 'adapter': group 'factory' has a lane of that name"),
    ],
)
def test_bad_process_tables_are_refused(text, said):
    # text goes first: a bare key after [keys] would land in that table
    d = write(config=text + BARE)
    with pytest.raises(ConfigError) as e:
        load()
    assert str(e.value) == f"{d / 'config.toml'}: {said}"


def test_a_lanes_name_is_free_in_another_group_and_without_that_lane():
    ticks = LANE_TICK.replace("factory", "home") + LANE_TICK.replace("adapter", "reader")
    write(config=ticks + BARE)
    assert [t["name"] for t in load().ticks] == ["adapter", "reader"]
    write(config=LANE_TICK + BARE.replace("[limits.lane.adapter]", "[limits.lane.other]"))
    assert load().ticks[0]["group"] == "factory"


FLOW = """
[flow.faults]
process = "shop/guard"
unit = "fault"
read = "ops_read --only 'open faults'"
rows = "body.faults"
id = "id"
step = "status"
steps = ["watching", "open", "held", "fixed", "closed"]
needs = ["held", "open"]
done = ["closed"]
show = ["class", "source"]
task = "task_id"
pr = "pr"
marks = "body.guard"
last = "read_through"
every = 30
"""


def test_flows_load_as_written():
    orders = '[flow.orders]\nprocess = "attic/reader"\nunit = "order"\nread = "orders"\nrows = "rows"\nid = "id"\nstep = "at"\nsteps = ["new"]\n'
    write(config=BARE + SHOP + TICK.replace("shop", "attic") + FLOW + orders)
    flows = load().flows
    assert flows == tomllib.loads(FLOW + orders)["flow"] and list(flows) == ["faults", "orders"]
    assert flows["faults"]["steps"][2] == "held" and flows["faults"]["every"] == 30


def test_a_flow_can_need_a_step_or_fields():
    needs = ["held", "class=wet", "status=open boxes=4", "class=late task_id=", 'rule="a wet pallet"', "url=a=b"]
    write(config=BARE + SHOP + FLOW.replace('needs = ["held", "open"]', f"needs = {needs}"))
    assert load().flows["faults"]["needs"] == needs


def test_a_flow_can_name_a_group_or_a_process_that_holds_a_slash():
    write(config=BARE + SHOP.replace('"shop"', '"shop/eu"') + FLOW.replace("shop/guard", "shop/eu//api/cron/guard"))
    assert load().flows["faults"]["process"] == "shop/eu//api/cron/guard"


def test_the_starter_flow_loads_once_its_comment_marks_are_off():
    start = CONFIG_TOML.index("# [flow.orders]\n")
    end = CONFIG_TOML.index("\n\n", start)
    example = "\n".join(row.removeprefix("# ") for row in CONFIG_TOML[start:end].splitlines())
    write()
    assert load().flows == {}
    write(config=CONFIG_TOML[:start] + example + CONFIG_TOML[end:])
    orders = load().flows["orders"]
    assert orders["process"] == "shop/guard" and orders["needs"] == ["held"] and orders["done"] == ["sent"]


@pytest.mark.parametrize(
    "old, new, said",
    [
        ("[flow.faults]", "[[flow]]", "flow must be [flow.<name>] tables"),
        ("[flow.faults]", "[flow]", "flow 'process' must be a table"),
        ("every = 30", 'color = "red"', "flow 'faults': unknown option 'color'"),
        ("every = 30", "every = 0", "flow 'faults' every must be whole seconds above 0"),
        ('process = "shop/guard"\n', "", "flow 'faults' is missing 'process'"),
        ('unit = "fault"\n', "", "flow 'faults' is missing 'unit'"),
        ("read = \"ops_read --only 'open faults'\"\n", "", "flow 'faults' is missing 'read'"),
        ('rows = "body.faults"\n', "", "flow 'faults' is missing 'rows'"),
        ('id = "id"\n', "", "flow 'faults' is missing 'id'"),
        ('step = "status"\n', "", "flow 'faults' is missing 'step'"),
        ('steps = ["watching", "open", "held", "fixed", "closed"]\n', "", "flow 'faults' is missing 'steps'"),
        ('steps = ["watching", "open", "held", "fixed", "closed"]', "steps = []", "flow 'faults' is missing 'steps'"),
        ('unit = "fault"', "unit = 1", "flow 'faults' unit must be a string"),
        ('"watching", "open"', "1", "flow 'faults' steps must be a list of strings"),
        ('needs = ["held", "open"]', 'needs = "held"', "flow 'faults' needs must be a list of strings"),
        ('show = ["class", "source"]', 'show = "class"', "flow 'faults' show must be a list of strings"),
        ('task = "task_id"', "task = 1", "flow 'faults' task must be a string"),
        ('"shop/guard"', '"guard"', "flow 'faults': process 'guard' must be \"<group>/<name>\""),
        ('"shop/guard"', '"/guard"', "flow 'faults': process '/guard' must be \"<group>/<name>\""),
        ('"shop/guard"', '"shop/"', "flow 'faults': process 'shop/' must be \"<group>/<name>\""),
        ('"shop/guard"', '"shops/guard"', "flow 'faults': process 'shops/guard' is in no group of a project or a tick; there is 'shop', 'attic'"),
        ("ops_read --only 'open faults'", "ops_read 'open", "flow 'faults': read \"ops_read 'open\" does not split into words: No closing quotation"),
        ("ops_read --only 'open faults'", "  ", "flow 'faults': read '  ' names no command"),
        ('"watching"', '"other"', "flow 'faults': no step can be named 'other', the column for steps the config does not list"),
        ('"watching"', '"open"', "flow 'faults': two steps are named 'open'"),
        ('needs = ["held", "open"]', 'needs = ["held", "lost"]', "flow 'faults': needs 'lost' is not one of its steps"),
        ('needs = ["held", "open"]', 'needs = ["class differs"]', "flow 'faults': needs 'class differs' is not one of its steps"),
        ('needs = ["held", "open"]', 'needs = [""]', "flow 'faults': needs '' is not one of its steps"),
        ('needs = ["held", "open"]', 'needs = ["class=wet open"]', "flow 'faults': needs 'class=wet open': 'open' is not field=value"),
        ('needs = ["held", "open"]', 'needs = ["class=wet =open"]', "flow 'faults': needs 'class=wet =open': '=open' is not field=value"),
        ('needs = ["held", "open"]', 'needs = ["class=\'wet"]', "flow 'faults': needs \"class='wet\": No closing quotation"),
        ('done = ["closed"]', 'done = ["shut"]', "flow 'faults': done 'shut' is not one of its steps"),
        ('done = ["closed"]', 'done = ["class=wet"]', "flow 'faults': done 'class=wet' is not one of its steps"),
        ('marks = "body.guard"\n', "", "flow 'faults': last needs the flow's marks"),
    ],
)
def test_bad_flows_are_refused(old, new, said):
    assert FLOW.count(old) == 1
    d = write(config=BARE + SHOP + TICK.replace("shop", "attic") + FLOW.replace(old, new))
    with pytest.raises(ConfigError) as e:
        load()
    assert str(e.value) == f"{d / 'config.toml'}: {said}"


def test_two_flows_on_one_process_and_a_flow_without_any_group_are_refused():
    write(config=BARE + SHOP + FLOW + FLOW.replace("flow.faults", "flow.again"))
    with pytest.raises(ConfigError, match="flows 'faults' and 'again' are both for process 'shop/guard'$"):
        load()
    write(config=BARE + FLOW)
    with pytest.raises(ConfigError, match="process 'shop/guard' is in no group of a project or a tick; there is none$"):
        load()
