#!/usr/bin/env python3
"""
Claude plugin & skill usage report  (READ-ONLY, no network, stdlib only)

Run on your Mac:
    python3 tools/claude_plugin_usage.py
    python3 tools/claude_plugin_usage.py --extra-dir "~/some/other/transcripts"

What it does
  1. Lists installed plugins  (~/.claude/plugins/installed_plugins.json + synced copies)
     and personal skills       (~/.claude/skills/*/SKILL.md)
  2. Scans every Claude Code transcript (~/.claude/projects/**/*.jsonl, plus any
     --extra-dir) for:
        - Skill tool calls            -> which skill was loaded
        - mcp__plugin_<plugin>_...    -> plugin MCP tools called
        - Agent/Task subagent_type    -> plugin agents used
        - <command-name>/x</...>      -> slash commands you typed
  3. Prints per plugin: how many times used, last-used date, and NEVER USED flags.

What it does NOT do
  - It never writes, deletes, uploads or changes anything.
  - It cannot see usage that left no transcript (e.g. claude.ai web chat,
    or Cowork if its transcripts live somewhere it doesn't scan -> use --extra-dir).
  - Hooks run automatically every session; a plugin with hooks can be
    "never invoked" by you and still be active. Those are flagged separately.
"""
import argparse
import json
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

HOME = Path.home()
CLAUDE = Path(os.environ.get("CLAUDE_CONFIG_DIR", HOME / ".claude"))
CMD_RE = re.compile(r"<command-name>/?([^<\s]+)</command-name>")
MCP_PLUGIN_RE = re.compile(r"^mcp__plugin_([^_]+(?:-[^_]+)*)_")


def load_installed():
    """Return {plugin_name: {"path": Path|None, "skills": set, "hooks": bool, "mcp": bool, "source": str}}"""
    plugins = {}

    def describe(name, path, source):
        info = plugins.setdefault(name, {"path": path, "skills": set(), "agents": set(),
                                          "commands": set(), "hooks": False, "mcp": False,
                                          "source": source})
        if path and path.is_dir():
            for sub, key in (("skills", "skills"), ("agents", "agents"), ("commands", "commands")):
                d = path / sub
                if d.is_dir():
                    for p in d.iterdir():
                        if p.is_dir() and (p / "SKILL.md").exists():
                            info[key].add(p.name)
                        elif p.suffix == ".md" and key != "skills":
                            info[key].add(p.stem)
            info["hooks"] = info["hooks"] or (path / "hooks" / "hooks.json").exists()
            info["mcp"] = info["mcp"] or (path / ".mcp.json").exists()

    ip = CLAUDE / "plugins" / "installed_plugins.json"
    if ip.exists():
        try:
            data = json.loads(ip.read_text())
            entries = data.get("plugins", data)
            for key, val in entries.items():
                name = key.split("@")[0]
                market = key.split("@")[1] if "@" in key else "?"
                recs = val if isinstance(val, list) else [val]
                for r in recs:
                    p = r.get("installPath") if isinstance(r, dict) else None
                    describe(name, Path(p) if p else None, f"marketplace:{market}")
        except Exception as e:
            print(f"! could not parse {ip}: {e}", file=sys.stderr)

    # Synced (account-level) plugins
    synced = CLAUDE / "plugins" / "synced"
    if synced.is_dir():
        for pj in synced.glob("*/*/.claude-plugin/plugin.json"):
            try:
                name = json.loads(pj.read_text()).get("name") or pj.parent.parent.name
            except Exception:
                name = pj.parent.parent.name
            describe(name, pj.parent.parent, "synced")

    user_skills = set()
    sk = CLAUDE / "skills"
    if sk.is_dir():
        for p in sk.rglob("SKILL.md"):
            user_skills.add(p.parent.name)
    return plugins, user_skills


def scan_transcripts(dirs):
    uses = defaultdict(lambda: {"count": 0, "last": ""})  # key -> stats
    files = 0
    for base in dirs:
        base = Path(os.path.expanduser(str(base)))
        if not base.exists():
            continue
        for f in base.rglob("*.jsonl"):
            files += 1
            try:
                fh = f.open(errors="replace")
            except OSError:
                continue
            with fh:
                for line in fh:
                    if '"tool_use"' not in line and "command-name" not in line:
                        continue
                    try:
                        d = json.loads(line)
                    except Exception:
                        continue
                    ts = (d.get("timestamp") or "")[:10]
                    msg = d.get("message") or {}
                    content = msg.get("content")
                    items = content if isinstance(content, list) else [content]
                    for c in items:
                        if isinstance(c, str):
                            for m in CMD_RE.findall(c):
                                hit(uses, f"cmd:{m}", ts)
                            continue
                        if not isinstance(c, dict):
                            continue
                        if c.get("type") == "text":
                            for m in CMD_RE.findall(c.get("text", "")):
                                hit(uses, f"cmd:{m}", ts)
                        if c.get("type") != "tool_use":
                            continue
                        name = c.get("name", "")
                        inp = c.get("input") or {}
                        if name == "Skill":
                            hit(uses, f"skill:{inp.get('skill', '?')}", ts)
                        elif name in ("Agent", "Task") and inp.get("subagent_type"):
                            hit(uses, f"agent:{inp['subagent_type']}", ts)
                        elif name.startswith("mcp__"):
                            hit(uses, f"mcp:{name}", ts)
    return uses, files


def hit(uses, key, ts):
    u = uses[key]
    u["count"] += 1
    if ts > u["last"]:
        u["last"] = ts


def plugin_of(key):
    kind, _, rest = key.partition(":")
    if kind == "mcp":
        m = MCP_PLUGIN_RE.match(rest)
        return m.group(1) if m else None
    if ":" in rest:  # skill:plugin:name, agent:plugin:name, cmd:plugin:name
        return rest.split(":")[0]
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--extra-dir", action="append", default=[],
                    help="additional folder(s) of .jsonl transcripts to scan")
    args = ap.parse_args()

    plugins, user_skills = load_installed()
    dirs = [CLAUDE / "projects"] + args.extra_dir
    uses, nfiles = scan_transcripts(dirs)

    by_plugin = defaultdict(list)
    unowned = []
    for key, st in uses.items():
        p = plugin_of(key)
        if p:
            by_plugin[p].append((key, st))
        else:
            unowned.append((key, st))

    print(f"Scanned {nfiles} transcript files in: {', '.join(str(d) for d in dirs)}\n")
    print("=" * 78)
    print("INSTALLED PLUGINS  (sorted: never-used first)")
    print("=" * 78)

    def sort_key(name):
        total = sum(s["count"] for _, s in by_plugin.get(name, []))
        return (total > 0, total, name)

    for name in sorted(plugins, key=sort_key):
        info = plugins[name]
        rows = by_plugin.get(name, [])
        total = sum(s["count"] for _, s in rows)
        last = max((s["last"] for _, s in rows), default="")
        flags = []
        if info["hooks"]:
            flags.append("HOOKS run every session")
        if info["mcp"]:
            flags.append("MCP server")
        status = "NEVER USED" if total == 0 else f"used {total}x, last {last or '?'}"
        print(f"\n[{status}]  {name}   ({info['source']})" + (f"  <- {'; '.join(flags)}" if flags else ""))
        used_skills = {k.split(':', 1)[1].split(':')[-1] for k, _ in rows if k.startswith(("skill:", "cmd:"))}
        never = sorted(info["skills"] - used_skills)
        for key, st in sorted(rows, key=lambda r: -r[1]["count"]):
            print(f"     {st['count']:>5}x  last {st['last'] or '?'}  {key}")
        if never and total:
            print(f"     never-used skills: {', '.join(never)}")

    # Usage that belongs to plugins not found as installed (e.g. removed or cloud-only)
    orphans = [p for p in by_plugin if p not in plugins]
    if orphans:
        print("\n" + "=" * 78)
        print("USED BUT NOT FOUND INSTALLED LOCALLY (cloud connectors, removed plugins)")
        print("=" * 78)
        for p in sorted(orphans):
            total = sum(s["count"] for _, s in by_plugin[p])
            print(f"  {p}: {total}x")

    print("\n" + "=" * 78)
    print("PERSONAL / ANTHROPIC SKILLS (no plugin prefix)")
    print("=" * 78)
    used_plain = {k.split(":", 1)[1]: st for k, st in unowned if k.startswith(("skill:", "cmd:"))}
    for s in sorted(user_skills):
        st = used_plain.get(s)
        print(f"  {'NEVER USED' if not st else str(st['count']) + 'x last ' + st['last']:<24} {s}")
    for s, st in sorted(used_plain.items()):
        if s not in user_skills:
            print(f"  {str(st['count']) + 'x last ' + st['last']:<24} {s}  (built-in / not in ~/.claude/skills)")


if __name__ == "__main__":
    main()
