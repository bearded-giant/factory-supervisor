import tomllib

import pytest

from fsup import cli
from fsup.config import CONFIG_TOML, WINDOWS_TOML, ConfigError, check_windows, config_dir, init, load, save_windows, state_dir, windows_toml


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
    assert [w["name"] for w in cfg.windows] == ["floor", "piece", "runs", "review", "tick", "spend", "plan", "history"]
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


def test_default_windows_hold_the_plan_window_and_end_with_history():
    import tomllib

    windows = tomllib.loads(WINDOWS_TOML)["window"]
    assert [w["name"] for w in windows] == ["floor", "piece", "runs", "review", "tick", "spend", "plan", "history"]
    assert windows[-2]["layout"] == "status"
    assert windows[-1]["pane"]["issues"] == {"source": "tasks", "state": "blocked,failed", "past": True, "title": "past issues"}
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
