def registry() -> dict:
    from fsup.sources import actions_log, board, cmd, flow, github, ops, process, processes, sandboxes, spend, status  # pylint: disable=import-outside-toplevel

    mods = (board, sandboxes, ops, github, spend, actions_log, cmd, status, processes, process, flow)
    return {name: source for mod in mods for name, source in mod.SOURCES.items()}
