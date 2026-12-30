"""Boards — generic dashboard board plugin.

Agent half: no tools or hooks. The dashboard router (dashboard/plugin_api.py)
serves /api/plugins/boards/* and the desktop half renders the boards.
"""


def register(ctx):
    return None
