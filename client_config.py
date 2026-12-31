"""Manage a single local Moosh MCP client entry. Invoked only after panel confirmation."""
import argparse
import json
import os
from pathlib import Path
import re
import tempfile
import tomllib
import uuid

ROOT = Path(__file__).resolve().parent
NAME = "moosh-mcp"
CLIENTS = ("codex", "claude-code", "claude-desktop")


class Refused(RuntimeError):
    pass


def config_path(client, home=None, environ=None, platform=None):
    home = Path.home() if home is None else Path(home)
    env = os.environ if environ is None else environ
    platform = os.name if platform is None else platform
    if client == "codex":
        return Path(env.get("CODEX_HOME", home / ".codex")) / "config.toml"
    if client == "claude-code":
        return home / ".claude.json"
    if client == "claude-desktop":
        directory = (Path(env.get("APPDATA", home / "AppData/Roaming")) / "Claude"
                     if platform == "nt" else home / "Library/Application Support/Claude")
        return directory / "claude_desktop_config.json"
    raise Refused("Unknown client")


def entry(python, root=ROOT):
    # Do not resolve an executable symlink: venv Python may point to the base interpreter.
    return {"command": os.path.abspath(python), "args": [str(Path(root).absolute() / "server.py")]}


def owned(existing, wanted):
    return isinstance(existing, dict) and existing.get("command") == wanted["command"] and existing.get("args") == wanted["args"] and existing.get("type", "stdio") == "stdio" and "url" not in existing


def toml_snippet(wanted):
    # JSON double-quoted strings and arrays work for these basic TOML values.
    return f"[mcp_servers.{NAME}]\ncommand = {json.dumps(wanted['command'], ensure_ascii=False)}\nargs = {json.dumps(wanted['args'], ensure_ascii=False)}\n"


def snippet(client, wanted):
    if client == "codex":
        return toml_snippet(wanted)
    value = {"type": "stdio", **wanted} if client == "claude-code" else wanted
    return json.dumps({"mcpServers": {NAME: value}}, indent=2, ensure_ascii=False)


def read_config(path, client):
    if path.is_symlink():
        raise Refused("Configuration is a symbolic link; edit it manually")
    original = path.read_bytes() if path.exists() else None
    try:
        text = original.decode("utf-8") if original else ""
        data = tomllib.loads(text) if client == "codex" else (json.loads(text) if text else {})
    except (UnicodeError, ValueError):
        raise Refused("Existing configuration is not valid UTF-8/TOML or JSON; no changes made") from None
    if not isinstance(data, dict):
        raise Refused("Existing configuration must be an object")
    field = "mcp_servers" if client == "codex" else "mcpServers"
    mapping = data.get(field, {})
    if not isinstance(mapping, dict):
        raise Refused("Existing MCP configuration has unexpected structure")
    return original, text, data, mapping, field


def remove_toml(text, data, field, name=NAME):
    """Remove only a simple, standalone server stanza; verify parsed unrelated data."""
    headers = list(re.finditer(r"(?m)^\s*\[(?!\[)[^\]\r\n]+\][^\r\n]*\r?$", text))
    match = [i for i, m in enumerate(headers) if re.fullmatch(r"\s*\[mcp_servers\.(?:%(n)s|\"%(n)s\"|'%(n)s')\]\s*(?:#[^\r\n]*)?\r?" % {"n": re.escape(name)}, m.group())]
    if len(match) != 1:
        raise Refused("This Codex entry is not a simple standalone table; remove it manually")
    i = match[0]
    end = headers[i+1].start() if i+1 < len(headers) else len(text)
    start = headers[i].start()
    # Preserve standalone comment lines as well as every unrelated table.
    stanza = text[start:end]
    comments = "".join(line for line in stanza.splitlines(keepends=True) if line.lstrip().startswith("#"))
    candidate = text[:start] + ("\n" + comments if comments else "") + text[end:]
    expected = dict(data)
    expected[field] = dict(data[field])
    del expected[field][name]
    if not expected[field]:
        expected.pop(field)
    try:
        parsed = tomllib.loads(candidate)
    except ValueError:
        raise Refused("Codex entry has a complex layout; remove it manually") from None
    if parsed != expected:
        raise Refused("Removing this table would affect other settings; remove it manually")
    return candidate


def replacement(path, original, updated):
    if updated == original:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if original is not None:
        backup = path.with_name(path.name + ".before-moosh-" + uuid.uuid4().hex + ".bak")
        with os.fdopen(os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(original)
    fd, tmp = tempfile.mkstemp(prefix=".moosh-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(updated)
            f.flush()
            os.fsync(f.fileno())
        if path.is_symlink() or (path.read_bytes() if path.exists() else None) != original:
            raise Refused("The client configuration changed concurrently; retry after closing its settings editor")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return backup


def manage(action, client, python, root=ROOT, path=None):
    path = config_path(client) if path is None else Path(path)
    desired = entry(python, root)
    if action == "copy":
        return {"text": snippet(client, desired)}
    if action == "preview":
        return {"path": str(path)}
    original, text, data, mapping, field = read_config(path, client)
    existing = mapping.get(NAME)
    if NAME in mapping and not owned(existing, desired):
        raise Refused("An entry with this name points somewhere else; it was left untouched")
    if action == "install" and NAME in mapping:
        return {"message": "Moosh MCP already configured. Reconnect the client if necessary."}
    if action == "remove" and NAME not in mapping:
        return {"message": "No Moosh MCP entry was found; nothing changed."}
    if action not in ("install", "remove"):
        raise Refused("Unknown action")
    if action == "install" and (not Path(desired["command"]).is_file() or not Path(desired["args"][0]).is_file()):
        raise Refused("The bridge interpreter or server script was not found. Run install.py from the clone first.")
    if client == "codex":
        if action == "install":
            candidate = text.rstrip("\r\n") + ("\n\n" if text else "") + toml_snippet(desired)
            # Fail closed if the existing config uses a conflicting inline table.
            expected = dict(data)
            expected[field] = {**mapping, NAME: desired}
            try:
                if tomllib.loads(candidate) != expected:
                    raise Refused("Adding a table would affect other settings")
            except ValueError:
                raise Refused("Codex uses a nonstandard MCP table; paste the copied config manually") from None
        else:
            candidate = remove_toml(text, data, field)
    else:
        data[field] = dict(mapping)
        if action == "install":
            data[field][NAME] = {"type": "stdio", **desired} if client == "claude-code" else desired
        else:
            del data[field][NAME]
        candidate = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    backup = replacement(path, original, candidate.encode("utf-8"))
    return {"message": f"Moosh MCP { 'installed' if action == 'install' else 'removed' }. Reopen the client. " +
            ("Previous configuration backed up." if backup else "No previous configuration existed."),
            "backup": str(backup) if backup else None}


def native(value):
    """An entry that Cinema 4D's own MCP page wrote: it runs the relay of that plugin."""
    parts = [value.get("command"), *(value.get("args") if isinstance(value.get("args"), list) else [])] if isinstance(value, dict) else []
    return any(isinstance(p, str) and re.search(r"[\\/]mcp_adapter[\\/]scripts[\\/]stdio_relay\.py$", p) for p in parts)


def take_over(client, python, root=ROOT, path=None):
    """Where Moosh MCP is registered, remove the native Cinema 4D entry, so the client does not see two of them."""
    path = config_path(client) if path is None else Path(path)
    if not path.is_file():
        return {"removed": [], "backup": None}
    original, text, data, mapping, field = read_config(path, client)
    names = [n for n, v in mapping.items() if n != NAME and native(v)]
    if not names or not owned(mapping.get(NAME), entry(python, root)):
        return {"removed": [], "backup": None}
    if client == "codex":
        for name in names:
            text = remove_toml(text, data, field, name)
            data = tomllib.loads(text)
    else:
        data[field] = {n: v for n, v in mapping.items() if n not in names}
        text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    return {"removed": names, "backup": str(replacement(path, original, text.encode("utf-8")))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("preview", "copy", "install", "remove", "takeover"))
    parser.add_argument("client", choices=CLIENTS)
    parser.add_argument("--python", required=True)
    args = parser.parse_args()
    try:
        answer = take_over(args.client, args.python) if args.action == "takeover" else manage(args.action, args.client, args.python)
    except (Refused, OSError, ValueError) as exc:
        answer = {"error": str(exc)}
    print(json.dumps(answer, ensure_ascii=True))
    return int("error" in answer)


if __name__ == "__main__":
    raise SystemExit(main())
