#!/usr/bin/env python3
"""Apply the cape.ai WebUI glue to a CAPEv2 checkout (idempotent).

Copies canonical files from cape.ai/webui/ into the CAPEv2 tree and applies
the two minimal template/URL patches documented in docs/UI_INTEGRATION.md:

  - web/analysis/ai_views.py              (new file, copy)
  - web/templates/analysis/ai/panel.html  (new template, copy)
  - web/analysis/urls.py                  (patch: import + routes)
  - web/templates/analysis/report.html    (patch: nav pill + tab pane)
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

NAV_SNIPPET = """    <li class="nav-item">
        <a class="nav-link" id="ai-tab" href="#ai"
           hx-get="/analysis/ai/{{ analysis.info.id }}/"
           hx-target="#ai"
           hx-trigger="click once"
           data-bs-toggle="tab" role="tab" aria-controls="ai" aria-selected="false">
            <i class="fas fa-robot me-2"></i>AI Analysis
        </a>
    </li>
"""

TAB_PANE_SNIPPET = """    <div class="tab-pane fade" id="ai" role="tabpanel" aria-labelledby="ai-tab">
        <div class="text-muted p-3">Loading AI Analysis...</div>
    </div>
"""

ROUTES_SNIPPET = """    re_path(r"^ai/(?P<task_id>\\d+)/$", ai_views.ai_panel, name="ai_panel"),
    re_path(r"^ai/(?P<task_id>\\d+)/run/$", ai_views.ai_run, name="ai_run"),
    re_path(r"^ai/(?P<task_id>\\d+)/rea-approve/$", ai_views.ai_rea_approve, name="ai_rea_approve"),
    re_path(r"^ai/(?P<task_id>\\d+)/rea-reject/$", ai_views.ai_rea_reject, name="ai_rea_reject"),
"""


class PatchError(RuntimeError):
    pass


def _copy_file(src: Path, dst: Path, dry_run: bool, actions: list[str]) -> None:
    if not src.is_file():
        raise PatchError(f"canonical file missing: {src}")
    if dst.is_file() and dst.read_bytes() == src.read_bytes():
        actions.append(f"up-to-date: {dst}")
        return
    actions.append(f"copy: {src} -> {dst}")
    if dry_run:
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def patch_urls(path: Path, dry_run: bool, actions: list[str]) -> None:
    if not path.is_file():
        raise PatchError(f"missing {path}")
    text = path.read_text(encoding="utf-8")
    changed = False
    if "from analysis import ai_views" not in text:
        needle = "from analysis import views\n"
        if needle not in text:
            raise PatchError(f"anchor 'from analysis import views' not found in {path}")
        text = text.replace(needle, needle + "from analysis import ai_views\n", 1)
        changed = True
        actions.append(f"patch: add ai_views import in {path}")
    if "ai_views.ai_panel" not in text:
        needle = "urlpatterns = [\n"
        if needle not in text:
            raise PatchError(f"anchor 'urlpatterns = [' not found in {path}")
        text = text.replace(needle, needle + ROUTES_SNIPPET, 1)
        changed = True
        actions.append(f"patch: add ai routes in {path}")
    if changed:
        actions.append(f"write: {path}")
        if not dry_run:
            path.write_text(text, encoding="utf-8")


def patch_report_template(path: Path, dry_run: bool, actions: list[str]) -> None:
    if not path.is_file():
        raise PatchError(f"missing {path}")
    text = path.read_text(encoding="utf-8")
    changed = False
    if 'id="ai-tab"' not in text:
        anchor = '    {% if analysis.info.machine.platform == "linux" %}\n'
        if text.count(anchor) < 1:
            raise PatchError(f"nav anchor not found in {path}")
        text = text.replace(anchor, NAV_SNIPPET + anchor, 1)
        changed = True
        actions.append(f"patch: add AI nav tab in {path}")
    if 'id="ai"' not in text or 'tab-pane fade" id="ai"' not in text:
        anchor = "</div>\n{% endblock %}\n\n{% block extra_scripts %}"
        if text.count(anchor) != 1:
            raise PatchError(f"content anchor not found exactly once in {path}")
        text = text.replace(anchor, TAB_PANE_SNIPPET + anchor, 1)
        changed = True
        actions.append(f"patch: add AI tab pane in {path}")
    if changed:
        actions.append(f"write: {path}")
        if not dry_run:
            path.write_text(text, encoding="utf-8")


def apply_webui(cape_ai_root: Path, cape_root: Path, dry_run: bool = False) -> list[str]:
    actions: list[str] = []
    webui = cape_ai_root / "webui"
    _copy_file(
        webui / "analysis" / "ai_views.py",
        cape_root / "web" / "analysis" / "ai_views.py",
        dry_run,
        actions,
    )
    template_src_dir = webui / "templates" / "analysis" / "ai"
    template_dst_dir = cape_root / "web" / "templates" / "analysis" / "ai"
    for src in sorted(template_src_dir.glob("*")):
        if src.is_file() and src.name != ".gitkeep":
            _copy_file(src, template_dst_dir / src.name, dry_run, actions)
    patch_urls(cape_root / "web" / "analysis" / "urls.py", dry_run, actions)
    patch_report_template(cape_root / "web" / "templates" / "analysis" / "report.html", dry_run, actions)
    return actions


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Apply cape.ai WebUI glue to CAPEv2 (idempotent)")
    parser.add_argument("--cape-root", default=None, help="CAPEv2 root (default: parent of cape.ai)")
    parser.add_argument("--cape-ai-root", default=None, help="cape.ai root (default: script parent)")
    parser.add_argument("--dry-run", action="store_true", help="show actions without writing")
    args = parser.parse_args(argv)

    cape_ai_root = Path(args.cape_ai_root).resolve() if args.cape_ai_root else Path(__file__).resolve().parents[1]
    cape_root = Path(args.cape_root).resolve() if args.cape_root else cape_ai_root.parent
    try:
        actions = apply_webui(cape_ai_root, cape_root, dry_run=args.dry_run)
    except PatchError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    for action in actions:
        print(action)
    if not actions:
        print("nothing to do (already applied)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
