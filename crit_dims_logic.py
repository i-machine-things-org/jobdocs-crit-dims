"""Pure logic for the Crit Dims plugin -- no JobDocs/Qt imports, so this
file can be unit tested standalone (same reasoning as the retired Report
Fixer plugin's jobboss_reports.py: keep the actual transform/matching logic
free of the host app so it's testable without a full JobDocs checkout on
the path). module.py is the thin BaseModule/Qt wrapper around this.
"""

import json
import os
import shutil
from pathlib import Path
from typing import Dict, List, Tuple

CONFIG_FILENAME = 'crit_dims_settings.json'


def normalize_term(term: str) -> str:
    return (term or '').strip().lower()


def config_path() -> Path:
    """Settings live next to this file, inside the plugin's own folder --
    simplest possible location for a single-user plugin, and keeps this
    module import-free of JobDocs' own shared.utils.get_config_dir().
    """
    return Path(__file__).resolve().parent / CONFIG_FILENAME


def load_config(path: Path = None) -> Dict:
    try:
        with open(path or config_path(), 'r', encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_config(config: Dict, path: Path = None) -> None:
    with open(path or config_path(), 'w', encoding='utf-8') as f:
        json.dump(config, f, indent=2)


def find_crit_dim_files(root: str, term: str) -> List[Path]:
    """Every file under root whose name contains term (case-insensitive).

    Skips symlinked subdirectories during the walk (os.path.islink(), not
    the full Windows-junction-aware check JobDocs itself uses for ITAR
    boundaries -- this tree is the user's own trusted share, not a
    multi-tenant boundary, so the stdlib-only check is enough here and
    keeps this file dependency-free).
    """
    norm = normalize_term(term)
    if not norm or not root or not os.path.isdir(root):
        return []
    matches: List[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not os.path.islink(os.path.join(dirpath, d))]
        for name in filenames:
            full = os.path.join(dirpath, name)
            if os.path.islink(full):
                continue
            if norm in name.lower():
                matches.append(Path(full))
    return matches


def plan_links(job_rows: List[Dict], crit_dim_files: List[Path]) -> List[Tuple[Dict, Path, Path]]:
    """(job_row, source, dest) for every job-row x crit-dim-file pair --
    every matching checklist goes into every matching open job's folder.
    """
    plan = []
    for row in job_rows:
        job_path = row.get('path')
        if not job_path or not os.path.isdir(job_path):
            continue
        for source in crit_dim_files:
            dest = Path(job_path) / source.name
            plan.append((row, source, dest))
    return plan


def link_one(source: Path, dest: Path, link_type: str = 'hard') -> str:
    """Link source at dest the way JobDocs itself already does elsewhere
    (shared.utils.create_file_link() -- add_to_job/job/quote all read the
    same 'link_type' setting, default 'hard'). Reimplemented here rather
    than imported so this file stays JobDocs-import-free and testable on
    its own; the semantics match.

    Returns:
    - 'already linked': dest already points at source -- same inode for a
      hard link (os.path.samefile()), same resolved target for a symlink.
    - 'exists (different file)': something else is already at dest -- never
      overwritten (including a prior plain copy, which this can't verify
      as "the same content" without re-reading both files, so it's always
      left alone rather than guessed at).
    - 'linked': created.
    - 'failed': the link/copy call raised -- e.g. hard link across
      drives/volumes, or (symbolic) no privilege on Windows without
      Developer Mode / admin. See this plugin's README.
    """
    if dest.exists() or dest.is_symlink():
        try:
            if link_type == 'hard' and dest.is_file() and os.path.samefile(source, dest):
                return 'already linked'
            if link_type == 'symbolic' and dest.is_symlink() and os.path.realpath(dest) == os.path.realpath(source):
                return 'already linked'
        except OSError:
            pass
        return 'exists (different file)'
    try:
        if link_type == 'symbolic':
            os.symlink(source, dest)
        elif link_type == 'copy':
            shutil.copy2(source, dest)
        else:
            os.link(source, dest)
        return 'linked'
    except OSError:
        return 'failed'
