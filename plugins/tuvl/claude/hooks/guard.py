"""PreToolUse on Bash: deny destructive commands, ask the person before outward ones.

Commands matching neither list fall through to the session's normal permission rules.
"""

import json
import re
import sys

DENY = [
    (r"\bsudo\b.*\bpip3?\b", "installing Python packages with sudo"),
    (r"--break-system-packages", "installing into the system Python"),
    (r"\bdocker\s+(system|image|volume|builder|container)\s+prune\b", "pruning Docker data"),
    (
        r"\bgit\s+push\b.*(--force\b|-f\b|--force-with-lease\b).*\b(main|develop)\b",
        "force-pushing main or develop",
    ),
    (r"\brm\s+-[a-z]*r[a-z]*f?\s+(/|~|\$HOME)(\s|$)", "deleting a home or root folder"),
]

ASK = [
    (r"\buv\s+tool\s+(install|upgrade|uninstall)\b", "changes the tools installed on this machine"),
    (r"\b(pip3?|pipx)\s+install\b", "installs Python packages"),
    (r"\bbrew\s+(install|upgrade|uninstall)\b", "changes Homebrew packages"),
    (r"\bcurl\b[^|]*\|\s*(sh|bash|zsh)\b", "runs a script downloaded from the internet"),
    (r"\bdocker\s+(pull|load)\b", "downloads a Docker image (disk space)"),
    (r"\btuvl\s+approve\b", "records an approval: the person's decision"),
    (r"\btuvl\s+(deploy|register)\b", "publishes the project"),
    (r"\btuvl\s+ship\b.*--format[\s=]+bundle\b", "signs a plugin bundle with your private key"),
    (r"\btuvl\s+upgrade\s+self\b(?!.*--check)", "changes the installed tuvl"),
    (
        r"\bgh\s+api\b.*pending_deployments",
        "approves a protected deployment (e.g. the PyPI publish)",
    ),
    (r"\bgit\s+push\b.*(--tags\b|\bv\d+\.\d+)", "pushes a version tag (a tag publishes to PyPI)"),
    (r"\bgit\s+push\b", "pushes to a shared repository"),
    (r"\bgh\s+(pr\s+merge|release)\b", "merges or releases on GitHub"),
    (r"\b(uv\s+publish|twine\s+upload|npm\s+publish)\b", "publishes a package"),
    (r"^\s*(ssh|scp)\b|\brsync\b.*\S+:", "reaches another machine"),
]


#: Read-only checks the agent runs freely. Matched against the whole command, which must be a single
#: command: any shell operator or substitution sends it to the normal permission rules instead.
ALLOW = [
    r"tuvl (--version|-v)",
    r"tuvl check system( --json)?",
    r"tuvl upgrade self --check( --pre)?( --json)?( --pre)?",
    r"tuvl (lint|verify) [a-z-]+( [\w./-]+)*( --json| --strict)*",
    r"tuvl (list|show) [a-z-]+( [\w./-]+)*( --json)?",
    r"command -v (tuvl|uv|python3|docker)",
    r"(uv|docker|python3) --version",
    r"uv tool list",
    r"uv python list( --only-installed)?",
    r"df -h( ~)?",
    r"python3 -m pip index versions tuvl( --pre)?",
]
_OPERATORS = re.compile(r"[;&|<>`$()\n]")


def decide(command: str) -> tuple[str, str] | None:
    stripped = command.strip()
    if not _OPERATORS.search(stripped) and any(re.fullmatch(p, stripped) for p in ALLOW):
        return "allow", "tuvl guard: read-only check."
    for pattern, why in DENY:
        if re.search(pattern, command):
            return "deny", f"tuvl guard: blocked ({why})."
    for pattern, why in ASK:
        if re.search(pattern, command):
            return "ask", f"tuvl guard: this {why}. Approve only if you asked for it."
    return None


def main() -> None:
    event = json.load(sys.stdin)
    command = (event.get("tool_input") or {}).get("command", "")
    verdict = decide(command)
    if verdict:
        decision, reason = verdict
        print(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": decision,
                        "permissionDecisionReason": reason,
                    }
                }
            )
        )


if __name__ == "__main__":
    main()
