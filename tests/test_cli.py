import json
from pathlib import Path

import pytest

from fsup import cli
from fsup.config import config_dir, init


@pytest.fixture
def home(tmp_path, monkeypatch, fake):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    init()
    path = config_dir() / "config.toml"
    path.write_text(path.read_text().replace('# checkout = "~/src/storefront"', f'checkout = "{tmp_path}"'))
    return fake


def test_pane_json_with_option(home, capsys):
    assert cli.main(["pane", "tasks", "--json", "-o", "state=blocked"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows and all(r["key"][0] == "task" for r in rows if r["key"])
    assert any(r["flag"] == "bad" for r in rows)
    assert "--state" in home.argvs()[0] and "blocked" in home.argvs()[0]


def test_pane_plain_stream(home, capsys):
    assert cli.main(["pane", "feed"]) == 0
    out = capsys.readouterr().out
    assert "gorgias-plan" in out and "\x1b[" not in out


def test_pane_waits_for_context_then_reads_it(home, capsys):
    assert cli.main(["pane", "runlog"]) == 0
    assert "pick a sandbox (--sandbox NAME)" in capsys.readouterr().err
    assert cli.main(["pane", "runlog", "--sandbox", "syn-running-otter-AAAAAA"]) == 0
    assert "task #msg_syn-klaviyo-build_1" in capsys.readouterr().out


def test_pane_takes_the_selected_process(home, capsys):
    assert cli.main(["pane", "cmd", "-o", "run=echo {process}"]) == 0
    assert "pick a process (--process NAME)" in capsys.readouterr().err
    assert cli.main(["pane", "cmd", "-o", "run=echo {process}", "--process", "shop/search"]) == 0
    assert capsys.readouterr().out.splitlines() == ["$ echo shop/search", "shop/search"]


def test_pane_runlog_on_a_stopped_sandbox_goes_through_the_gate(home, capsys):
    assert cli.main(["pane", "runlog", "--sandbox", "copper-allied-kingfisher-7LPoMQ"]) == 0
    assert "run ended: log gone with the sandbox" in capsys.readouterr().out
    assert not [a for a in home.argvs() if a[:3] == ["vercel", "sandbox", "read"]]


def test_pane_cmd_pretty_prints_json(home, capsys):
    assert cli.main(["pane", "cmd", "-o", "run=vercel board channels --json --name {board} --scope {scope}"]) == 0
    out = capsys.readouterr().out
    assert '"path": "storefront/work"' in out and out.startswith("$ vercel board channels --json --name factory --scope acme")


def test_pane_failure_exits_1(home, capsys, monkeypatch):
    monkeypatch.setenv("FSUP_FAKE_FAIL", "healthz")
    assert cli.main(["pane", "app"]) == 1
    assert "fsup: app: fake: failing on purpose" in capsys.readouterr().err


def test_pane_unknown_source(home, capsys):
    assert cli.main(["pane", "nope"]) == 1
    assert "no source named 'nope'" in capsys.readouterr().err


def test_sources_lists_every_source(capsys):
    assert cli.main(["sources"]) == 0
    out = capsys.readouterr().out
    for name in ("stages", "feed", "runlog", "switches", "threads", "budgets", "cmd", "actions", "processes"):
        assert f"\n{name} " in out
    assert "vercel board tail {channel} --last 50 --json" in out and "<run>" in out


def test_keys_marks_config_overrides(home, capsys):
    path = config_dir() / "config.toml"
    path.write_text(path.read_text() + 'quit = "ctrl+q"\npane_zoom = ["z", "m"]\nraw = ""\n')
    assert cli.main(["keys"]) == 0
    lines = {line.split()[0]: line for line in capsys.readouterr().out.splitlines()}
    assert lines["quit"].split()[1:] == ["ctrl+q", "config"]
    assert lines["pane_zoom"].split()[1:] == ["z", "m", "config"]
    assert lines["raw"].split()[1:] == ["unbound", "config"]
    assert lines["find"].split()[1:] == ["/", "ctrl+f", "default"]
    assert lines["task_reopen"].split()[1:] == ["U", "default"]


def test_keys_conflict_exits_1(home, capsys):
    path = config_dir() / "config.toml"
    path.write_text(path.read_text() + 'window_next = "n"\n')
    assert cli.main(["keys"]) == 1
    assert "bound to both" in capsys.readouterr().err


def test_doctor_all_ok(home, capsys):
    assert cli.main(["doctor"]) == 0
    out = capsys.readouterr().out
    for name in ("keys", "config", "vercel", "gh", "board", "channels", "status", "actions"):
        assert f"ok    {name}" in out, out
    assert "logged in as USER" in out


def test_doctor_reads_each_project_and_the_monitors(home, capsys, monkeypatch):
    path = config_dir() / "config.toml"
    whole = path.read_text()
    path.write_text(whole.replace("[keys]\n", '[[project]]\nname = "helpers"\nvercel = "helpers"\n\n[keys]\n'))
    assert cli.main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "ok    projects  every [[project]] answers crons list" in out and "ok    sentry    monitor list answers" in out
    assert ["sentry", "monitor", "list", "acme/*", "--json", "--fresh"] in home.argvs()
    monkeypatch.setenv("FSUP_FAKE_FAIL", "-p helpers")
    real = cli.shutil.which
    monkeypatch.setattr(cli.shutil, "which", lambda name: None if name == "sentry" else real(name))
    assert cli.main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert "FAIL  projects  helpers: fake: failing on purpose: -p helpers" in out and "FAIL  sentry    sentry is not on PATH" in out
    start, end = whole.index("# what every process row shares"), whole.index("[keys]\n")
    path.write_text(whole[:start] + whole[end:])
    assert cli.main(["doctor"]) == 0
    assert not {"projects", "sentry"} & {line.split()[1] for line in capsys.readouterr().out.splitlines()}


def test_doctor_fails_and_says_why(home, capsys, monkeypatch):
    monkeypatch.setenv("FSUP_FAKE_FAIL", "whoami")
    path = config_dir() / "config.toml"
    path.write_text(
        path.read_text()
        .replace('channels = ["storefront/work", "factory/proof"]', 'channels = ["storefront/work", "nope/x"]')
        .replace("enabled = false", "enabled = true")
    )
    assert cli.main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert "FAIL  vercel    fake: failing on purpose: whoami" in out
    assert "FAIL  channels  no channel 'nope/x' on board factory" in out
    assert "FAIL  hard_stop [actions] hard_stop (empty) is not an executable file" in out


def actions_on(stop: str) -> None:
    path = config_dir() / "config.toml"
    path.write_text(path.read_text().replace("enabled = false", "enabled = true").replace('hard_stop = ""', f'hard_stop = "{stop}"'))


def test_doctor_hard_stop_is_executable_and_node_is_on_path(home, capsys, monkeypatch):
    stop = Path(__file__).parent / "fake_bin" / "hard_stop.sh"
    actions_on(stop)
    real = cli.shutil.which
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/bin/node" if name == "node" else real(name))
    assert cli.main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert f"ok    hard_stop {stop} is executable" in out
    assert "ok    node      node is on PATH" in out


def test_doctor_fails_without_node_when_actions_are_on(home, capsys, monkeypatch):
    actions_on(Path(__file__).parent / "fake_bin" / "hard_stop.sh")
    real = cli.shutil.which
    monkeypatch.setattr(cli.shutil, "which", lambda name: None if name == "node" else real(name))
    assert cli.main(["doctor"]) == 1
    assert "FAIL  node      node is not on PATH; the hard stop script needs it" in capsys.readouterr().out


def test_doctor_skips_node_when_actions_are_off(home, capsys, monkeypatch):
    real = cli.shutil.which
    monkeypatch.setattr(cli.shutil, "which", lambda name: None if name == "node" else real(name))
    assert cli.main(["doctor"]) == 0
    assert "node" not in [line.split()[1] for line in capsys.readouterr().out.splitlines()]


def test_doctor_missing_cli(home, capsys, monkeypatch):
    real = cli.shutil.which
    monkeypatch.setattr(cli.shutil, "which", lambda name: None if name == "gh" else real(name))
    assert cli.main(["doctor"]) == 1
    assert "FAIL  gh        gh is not on PATH" in capsys.readouterr().out


def test_help_ends_with_license_and_credit():
    assert (
        cli.parser().format_help().rstrip().splitlines()[-1]
        == "MIT license, copyright (c) 2026 Bearded Giant. https://github.com/bearded-giant/factory-supervisor"
    )


def test_doctor_checks_the_status_checkout_when_a_window_shows_status(home, capsys, tmp_path):
    path = config_dir() / "config.toml"
    path.write_text(path.read_text().replace(f'checkout = "{tmp_path}"', 'checkout = "/no/such/dir"'))
    assert cli.main(["doctor"]) == 1
    assert "FAIL  status    [source.status] checkout /no/such/dir is not a directory" in capsys.readouterr().out
    windows = config_dir() / "windows.toml"
    windows.write_text(windows.read_text().split('[[window]]\nname = "plan"')[0])
    assert cli.main(["doctor"]) == 0
