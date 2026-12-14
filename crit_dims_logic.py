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


def list_crit_dim_files(root: str) -> List[Path]:
    """Every file under root, for matching against every open job's own
    job number/drawings (see suggest_links()) -- a full scan rather than a
    term-filtered one, since the suggestions panel covers every open job
    at once, not one typed term at a time.

    Skips symlinked subdirectories during the walk (os.path.islink(), not
    the full Windows-junction-aware check JobDocs itself uses for ITAR
    boundaries -- this tree is the user's own trusted share, not a
    multi-tenant boundary, so the stdlib-only check is enough here and
    keeps this file dependency-free).
    """
    if not root or not os.path.isdir(root):
        return []
    matches: List[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not os.path.islink(os.path.join(dirpath, d))]
        for name in filenames:
            full = os.path.join(dirpath, name)
            if os.path.islink(full):
                continue
            matches.append(Path(full))
    return matches


def job_identifiers(row: Dict) -> List[str]:
    """A job row's own job number plus every drawing on it -- anything a
    Crit Dim checklist filename might be named after.
    """
    ids = []
    job_number = (row.get('job_number') or '').strip()
    if job_number:
        ids.append(job_number)
    for drawing in row.get('drawings') or []:
        drawing = (drawing or '').strip()
        if drawing:
            ids.append(drawing)
    return ids


def suggest_links(job_rows: List[Dict], crit_dim_files: List[Path]) -> List[Tuple[Dict, Path]]:
    """(job_row, source) for every job whose OWN job number or a drawing on
    it appears (case-insensitive substring) in a checklist file's name.
    Every open job is checked against every checklist file -- this is the
    "scan everything, suggest matches" pass; nothing is linked yet (see
    link_status()/link_one()).
    """
    suggestions = []
    named = [(source, source.name.lower()) for source in crit_dim_files]
    for row in job_rows:
        job_path = row.get('path')
        if not job_path or not os.path.isdir(job_path):
            continue
        ids = [i.lower() for i in job_identifiers(row)]
        if not ids:
            continue
        for source, name_lower in named:
            if any(i in name_lower for i in ids):
                suggestions.append((row, source))
    return suggestions


def link_status(source: Path, dest: Path, link_type: str = 'hard') -> str:
    """Current state of dest relative to source/link_type, without creating
    or changing anything -- used to show the suggestions panel's Status
    column before the user commits to linking anything.

    - 'not linked': nothing at dest yet -- link_one() would create it.
    - 'already linked': dest already points at source -- same inode for a
      hard link (os.path.samefile()), same resolved target for a symlink.
    - 'exists (different file)': something else is already at dest -- never
      overwritten (including a prior plain copy, which this can't verify as
      "the same content" without re-reading both files, so it's always
      reported as a conflict rather than guessed at).
    """
    if not (dest.exists() or dest.is_symlink()):
        return 'not linked'
    try:
        if link_type == 'hard' and dest.is_file() and os.path.samefile(source, dest):
            return 'already linked'
        if link_type == 'symbolic' and dest.is_symlink() and os.path.realpath(dest) == os.path.realpath(source):
            return 'already linked'
    except OSError:
        pass
    return 'exists (different file)'


def link_one(source: Path, dest: Path, link_type: str = 'hard') -> str:
    """Link source at dest the way JobDocs itself already does elsewhere
    (shared.utils.create_file_link() -- add_to_job/job/quote all read the
    same 'link_type' setting, default 'hard'). Reimplemented here rather
    than imported so this file stays JobDocs-import-free and testable on
    its own; the semantics match.

    Returns link_status()'s result if it's anything other than 'not
    linked' (nothing is overwritten); otherwise attempts the link/copy and
    returns 'linked', or 'failed' if that call raised (e.g. a hard link
    across drives/volumes, or (symbolic) no privilege on Windows without
    Developer Mode / admin -- see this plugin's README).
    """
    status = link_status(source, dest, link_type)
    if status != 'not linked':
        return status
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
