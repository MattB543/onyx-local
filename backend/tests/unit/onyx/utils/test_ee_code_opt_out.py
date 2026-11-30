"""Fork: `LICENSE_ENFORCEMENT_ENABLED=false` keeps a deployment on the MIT code
paths even though the build ships the Enterprise Edition code."""

from importlib.machinery import ModuleSpec
from unittest.mock import patch

import pytest

from onyx.utils import variable_functionality
from onyx.utils.variable_functionality import (
    global_version,
    is_ee_available,
    set_is_ee_if_available,
)

_REAL_EE_SPEC = ModuleSpec("ee.onyx", loader=None, origin="ee/onyx/__init__.py")


@pytest.mark.parametrize("opted_out", [True, False])
def test_opt_out_reports_the_ee_code_as_unavailable(opted_out: bool) -> None:
    with (
        patch.object(variable_functionality, "_EE_CODE_OPTED_OUT", opted_out),
        patch(
            "onyx.utils.variable_functionality.importlib.util.find_spec",
            return_value=_REAL_EE_SPEC,
        ),
    ):
        assert is_ee_available() is not opted_out


def test_opt_out_never_loads_the_ee_code() -> None:
    global_version.unset_ee()
    with (
        patch.object(variable_functionality, "_EE_CODE_OPTED_OUT", True),
        patch(
            "onyx.utils.variable_functionality.importlib.util.find_spec",
            return_value=_REAL_EE_SPEC,
        ),
    ):
        set_is_ee_if_available()
    try:
        assert not global_version.is_ee_version()
    finally:
        global_version.unset_ee()
