"""
What each module of the package shares, and what the package makes public.

Every module lists in its ``__all__`` the names it offers to the others, and every other name it
defines starts with an underscore (see AGENTS.md). The modules are read, not imported.
"""

import ast
import pathlib

import pytest

import dandi_validations

from .conftest import PACKAGE_DIRECTORY

MODULES = sorted(path for path in PACKAGE_DIRECTORY.glob("_*.py") if path.name not in {"__init__.py", "__main__.py"})


def _listed(module: pathlib.Path, /) -> list[str] | None:
    """Read the ``__all__`` of a module, if it has one."""
    for node in ast.parse(module.read_text()).body:
        if isinstance(node, ast.Assign) and [ast.unparse(target) for target in node.targets] == ["__all__"]:
            return ast.literal_eval(node.value)
    return None


def _defined(module: pathlib.Path, /) -> list[str]:
    """List the names a module defines at its top level, without its ``__all__``."""
    names = []
    for node in ast.parse(module.read_text()).body:
        if isinstance(node, ast.FunctionDef | ast.ClassDef):
            names.append(node.name)
        elif isinstance(node, ast.Assign):
            names.extend(target.id for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.append(node.target.id)
    return [name for name in names if name != "__all__"]


@pytest.mark.ai_generated
@pytest.mark.parametrize("module", MODULES, ids=[module.name for module in MODULES])
def test_a_module_lists_what_it_shares_and_hides_the_rest(module: pathlib.Path) -> None:
    listed = _listed(module)
    assert listed is not None, f"{module.name} has no __all__."
    # A name without an underscore that is missing here is either shared, and belongs in __all__,
    # or used by its module alone, and gets an underscore.
    assert sorted(listed) == sorted(name for name in _defined(module) if not name.startswith("_"))


@pytest.mark.ai_generated
def test_the_package_makes_public_only_what_its_modules_share() -> None:
    shared = {name for module in MODULES for name in _listed(module) or []}
    assert set(dandi_validations.__all__) - shared == set()
    assert sorted(dandi_validations.__all__) == sorted(set(dandi_validations.__all__))
