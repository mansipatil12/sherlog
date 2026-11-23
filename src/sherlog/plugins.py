"""Plugin discovery via entry points: groups `sherlog.providers` and `sherlog.notifiers`."""
from __future__ import annotations

from importlib.metadata import entry_points


def load_plugins(group: str) -> dict[str, type]:
    out: dict[str, type] = {}
    for ep in entry_points(group=group):
        try:
            out[ep.name] = ep.load()
        except Exception:  # a broken third-party plugin must not break sherlog
            continue
    return out


def _builtin(group: str) -> dict[str, type]:
    if group == "sherlog.providers":
        from .providers.github_actions import GitHubActionsProvider
        return {"github_actions": GitHubActionsProvider}
    from .notifiers.slack import SlackNotifier
    return {"slack": SlackNotifier}


def get_plugin(group: str, name: str) -> type:
    plugins = {**_builtin(group), **load_plugins(group)}
    if name not in plugins:
        raise KeyError(f"No plugin '{name}' in {group}. Available: {', '.join(sorted(plugins))}")
    return plugins[name]
