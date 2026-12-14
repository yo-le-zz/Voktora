"""1.1.7 : un PC appairé ne peut ni lire ni écrire les fichiers Git qui exécutent des commandes."""

from __future__ import annotations

import pytest
from sync.store import SyncPathError, clean_rel, is_git_sensitive


@pytest.mark.parametrize("rel", [
    ".git/config", ".git/hooks/pre-commit", ".GIT/Hooks/pre-commit", ".git/Config",
    "sub/.git/hooks/post-checkout", "a/b/.git/config", ".git./hooks/x", ".git /config", "git~1/hooks/x",
    ".git/modules/lib/hooks/pre-push", ".git/modules/lib/config", ".git/worktrees/w/config.worktree",
])
def test_executable_git_files_are_refused(rel):
    assert is_git_sensitive(rel)
    with pytest.raises(SyncPathError):
        clean_rel(rel)


@pytest.mark.parametrize("rel", [
    ".git/HEAD", ".git/refs/heads/hooks", ".git/objects/ab/cd", "src/hooks/use.ts", "config",
    ".gitignore", ".github/workflows/ci.yml", ".git/modules/lib/HEAD",
])
def test_normal_files_still_sync(rel):
    assert not is_git_sensitive(rel)
    assert clean_rel(rel) == rel
