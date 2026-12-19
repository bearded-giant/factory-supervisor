.PHONY: help test lint run shots demo install uninstall

help:
	@echo "make test       run the test suite"
	@echo "make lint       black, isort and pylint, as CI runs them"
	@echo "make run        open fsup from this checkout"
	@echo "make shots      render every default window to shots/ as SVG"
	@echo "make demo       record docs/demo.gif and docs/demo.mp4 with vhs, over the fake CLIs"
	@echo "make install    uv tool install -e . (fsup on PATH, follows this checkout)"
	@echo "make uninstall  uv tool uninstall factory-supervisor"

test:
	uv run --extra dev pytest -q

lint:
	uv run --extra dev black --check fsup scripts tests
	uv run --extra dev isort --check-only fsup scripts tests
	uv run --extra dev pylint fsup scripts

run:
	uv run fsup

shots:
	uv run fsup shots --out shots

demo:
	D=$$(mktemp -d) && export XDG_CONFIG_HOME=$$D/cfg XDG_STATE_HOME=$$D/state FSUP_FAKE_LOG=$$D/fake.log && \
	uv run fsup init >/dev/null && sed -i.bak 's/^enabled = false$$/enabled = true/' $$D/cfg/factory-supervisor/config.toml && \
	PATH=$(CURDIR)/tests/fake_bin:$(CURDIR)/.venv/bin:$$PATH vhs docs/demo.tape && \
	echo "fake calls: $$(wc -l < $$D/fake.log)" && rm -rf "$$D"

install:
	uv tool install --force -e .

uninstall:
	uv tool uninstall factory-supervisor
