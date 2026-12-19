def registry() -> dict:
    from fsup.sources import actions_log, board, cmd, github, ops, sandboxes, spend, status  # pylint: disable=import-outside-toplevel

    return {**board.SOURCES, **sandboxes.SOURCES, **ops.SOURCES, **github.SOURCES, **spend.SOURCES, **actions_log.SOURCES, **cmd.SOURCES, **status.SOURCES}
