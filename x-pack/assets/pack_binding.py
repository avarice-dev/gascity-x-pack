"""Resolve which import binding(s) mount this pack, by source provenance.

Manifest source strings cannot be compared with the pack directory (URL imports
resolve into the gc cache), and assuming a binding name risks acting on another
pack's routes.  Instead, match the skill paths gc reports to this pack's own
skill file, then cross-check the compiled agent inventory.  Anything ambiguous
raises BindingError; callers must fail closed.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

PROVENANCE_SKILL = "gascity-authoring"


class BindingError(Exception):
    pass


def _gc_list(gc_bin, city_dir, args, key):
    cmd = [gc_bin, *args, "--city", str(city_dir), "--json"]
    label = "gc " + " ".join(args)
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
        if res.returncode:
            raise BindingError(f"{label} exited {res.returncode}: {res.stderr.strip()}")
        rows = json.loads(res.stdout)[key]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as e:
        raise BindingError(f"{label} failed: {e}") from e
    if not isinstance(rows, list):
        raise BindingError(f"{label}: expected a list of {key}")
    return rows


def pack_agent_names(pack_dir):
    agents = Path(pack_dir) / "agents"
    if not agents.is_dir():
        return set()
    return {p.name for p in agents.iterdir() if p.is_dir() and not p.name.startswith((".", "_"))}


class PackBindings:
    """Binding names per scope; the key None is the city scope."""

    def __init__(self, by_scope, names):
        self.by_scope = by_scope
        self.agent_names = names

    def prefixes(self):
        return sorted({f"{b}." if b else "" for found in self.by_scope.values() for b in found})

    def command(self):
        """The city-level `gc <binding>` word to show in diagnostics."""
        city = sorted(b for b in self.by_scope.get(None, ()) if b)
        return f"gc {city[0]}" if city else "gc <binding>"

    def owns(self, target, scope=None):
        """True when a route such as `rig/demo.ce-work` names this pack's agent."""
        rig, _, leaf = target.rpartition("/")
        binding, _, name = leaf.rpartition(".")
        if rig:
            found = self.by_scope.get(rig, set())
        else:
            found = self.by_scope.get(None, set()) | self.by_scope.get(scope, set())
        return name in self.agent_names and binding in found


def resolve_bindings(city_dir, pack_dir, gc_bin="gc"):
    provenance = os.path.realpath(Path(pack_dir) / "skills" / PROVENANCE_SKILL / "SKILL.md")
    names = pack_agent_names(pack_dir)
    inventory = {}
    for agent in _gc_list(gc_bin, city_dir, ["agent", "list"], "agents"):
        rig, _, leaf = (agent.get("qualified_name") or "").rpartition("/")
        if leaf:
            inventory.setdefault(rig or None, set()).add(leaf)

    by_scope = {}
    for scope in [None, *sorted(r for r in inventory if r)]:
        args = ["skill", "list"] + (["--rig", scope] if scope else [])
        found = set()
        for entry in _gc_list(gc_bin, city_dir, args, "entries"):
            path, name = entry.get("path") or "", entry.get("name") or ""
            if not path or os.path.realpath(path) != provenance:
                continue
            binding, _, leaf = name.rpartition(".")
            if leaf == PROVENANCE_SKILL:
                found.add(binding)
        for binding in sorted(found):
            prefix = f"{binding}." if binding else ""
            mounted = {
                leaf[len(prefix):] for leaf in inventory.get(scope, ())
                if leaf.startswith(prefix) and (binding or "." not in leaf)
            }
            where = f"rig {scope}" if scope else "city scope"
            if not mounted & names:
                raise BindingError(f"binding '{binding}' in {where} has none of this pack's agents")
            foreign = sorted(mounted - names)
            if binding and foreign:
                raise BindingError(
                    f"binding '{binding}' in {where} is shared with agents this pack does not ship: "
                    + ", ".join(foreign[:3])
                )
        by_scope[scope] = found

    if not any(by_scope.values()):
        raise BindingError(f"no import binding resolves to {provenance}")
    return PackBindings(by_scope, names)


def pack_sessions(city_dir, pack_dir, agent, gc_bin="gc"):
    """Open sessions backed by this pack's `<binding>.<agent>` template."""
    bindings = resolve_bindings(city_dir, pack_dir, gc_bin)
    matches = []
    for session in _gc_list(gc_bin, city_dir, ["session", "list", "--state", "open"], "sessions"):
        template = session.get("template") or ""
        rig, _, leaf = template.rpartition("/")
        binding, _, name = leaf.rpartition(".")
        if name == agent and not session.get("closed") and binding in bindings.by_scope.get(rig or None, ()):
            matches.append(session)
    return bindings, matches


def mail_recipient(city_dir, pack_dir, agent="mayor", gc_bin="gc"):
    """Address of this pack's city-scoped `agent` session; never a guessed name."""
    bindings, matches = pack_sessions(city_dir, pack_dir, agent, gc_bin)
    matches = [s for s in matches if "/" not in (s.get("template") or "")]
    named = {f"{b}.{agent}" if b else agent for b in bindings.by_scope.get(None, ())}
    preferred = [s for s in matches if s.get("alias") in named] or matches
    if len(preferred) != 1:
        raise BindingError(f"expected one session for this pack's {agent}, found {len(preferred)}")
    address = preferred[0].get("alias") or preferred[0].get("id")
    if not address:
        raise BindingError(f"this pack's {agent} session has no alias or id")
    return address


def main(argv):
    """`mayor|rig-owners <city> <pack>` for the pack's shell orders."""
    mode, city_dir, pack_dir = argv
    gc_bin = os.environ.get("GC_BIN") or "gc"
    try:
        if mode == "mayor":
            print(mail_recipient(city_dir, pack_dir, "mayor", gc_bin))
        elif mode == "rig-owners":
            suspended_rigs = {
                r.get("name")
                for r in _gc_list(gc_bin, city_dir, ["rig", "list"], "rigs")
                if r.get("suspended") is True and r.get("name")
            }
            for session in pack_sessions(city_dir, pack_dir, "rig-owner", gc_bin)[1]:
                rig = (session.get("template") or "").rpartition("/")[0]
                if rig and rig in suspended_rigs:
                    continue
                # Only these states can receive a nudge.
                if session.get("state") in ("active", "asleep"):
                    print(session["id"])
        else:
            print(f"pack_binding: unknown lookup {mode!r}", file=sys.stderr)
            return 1
    except (BindingError, KeyError) as e:
        print(f"pack_binding: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
