"""``tuvl upgrade project --to VERSION``: what a project needs to move to a newer tuvl.

``steps`` holds the upgrade items as data, ``project`` reads the project, ``apply`` makes the
automatic changes and verifies them with the project's own tuvl.
"""

from tuvl_insight.upgrade.project import Evidence, Finding, Project, parse_version
from tuvl_insight.upgrade.steps import STEPS, Item, Step, run_checks

__all__ = ["STEPS", "Evidence", "Finding", "Item", "Project", "Step", "parse_version", "run_checks"]
