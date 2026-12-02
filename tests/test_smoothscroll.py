import pytest
import desktop.smoothscroll as mod

CASES = [
    ("ssc_device_step", (1,)),
    ("ssc_inertia_merge", (1,)),
    ("ssc_anim_takeover", (1,)),
    ("ssc_edge_bounce", (1,)),
    ("ssc_thumb_remeasure", (1,)),
    ("ssc_anchor_correct", (1,)),
    ("load_smoothscroll", (1,)),
    ("build_smoothscroll", (1,)),
    ("render_smoothscroll", (1,)),
    ("validate_smoothscroll", (1,)),
    ("metrics_smoothscroll", (1,)),
    ("audit_smoothscroll", (1,)),
    ("fallback_smoothscroll", (1,)),
    ("determinism_smoothscroll", (1,)),
    ("replay_smoothscroll", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
