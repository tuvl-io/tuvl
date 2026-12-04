"""SessionStart: show the person the tuvl agent's capabilities, at zero model tokens."""

import json
import shutil
import subprocess

version = "absent"
tuvl = shutil.which("tuvl")
if tuvl:
    try:
        out = subprocess.run([tuvl, "--version"], capture_output=True, text=True, timeout=10)  # noqa: S603 - the tuvl found on PATH
        version = out.stdout.strip() or version
    except (OSError, subprocess.SubprocessError):
        pass

banner = f"""tuvl agent · {version}
  install/upgrade tuvl · new project · spec · plan & build · test & harden · review
  UI · upgrade project · ship · deploy · run workflows
  Installs, deploys, publishes, signing, tags, merges and host changes wait for your go."""

print(json.dumps({"systemMessage": banner}))
