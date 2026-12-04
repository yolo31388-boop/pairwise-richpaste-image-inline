import pytest
import web.richpaste as mod

CASES = [
    ("rpi_size_constrain", (1,)),
    ("rpi_caret_after", (1,)),
    ("rpi_emptyline_clean", (1,)),
    ("rpi_instance_copy", (1,)),
    ("rpi_fail_replace", (1,)),
    ("rpi_upload_fill", (1,)),
    ("load_richpaste", (1,)),
    ("build_richpaste", (1,)),
    ("render_richpaste", (1,)),
    ("validate_richpaste", (1,)),
    ("metrics_richpaste", (1,)),
    ("audit_richpaste", (1,)),
    ("fallback_richpaste", (1,)),
    ("determinism_richpaste", (1,)),
    ("replay_richpaste", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
