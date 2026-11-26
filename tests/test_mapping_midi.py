from handfx.config import Binding, ParamConfig, default_params
from handfx.mapping import cc_to_u, u_to_cc
from handfx.midi_in import Debouncer, InMsg, binding_from_learn, match_action, match_feedback
from handfx.midi_out import CCSender


# ---------------------------------------------------------------- mapping


def test_range_and_curve():
    p = ParamConfig(lo=10, hi=100, curve=2.0)
    assert u_to_cc(0.0, p) == 10
    assert u_to_cc(1.0, p) == 100
    assert u_to_cc(0.5, p) == round(10 + 90 * 0.25)
    assert u_to_cc(-1, p) == 10 and u_to_cc(2, p) == 100


def test_inverted_range():
    p = ParamConfig(lo=127, hi=0)
    assert u_to_cc(0.0, p) == 127 and u_to_cc(1.0, p) == 0


def test_cc_roundtrip_within_one_step():
    for curve in (0.5, 1.0, 1.4, 3.0):
        p = ParamConfig(lo=5, hi=110, curve=curve)
        for cc in range(5, 111):
            assert abs(u_to_cc(cc_to_u(cc, p), p) - cc) <= 0
    p = ParamConfig(lo=20, hi=100)
    assert cc_to_u(0, p) == 0.0 and cc_to_u(127, p) == 1.0  # outside range clamps


# ---------------------------------------------------------------- sender


class Port:
    def __init__(self):
        self.msgs = []

    def __call__(self, ch, cc, v):
        self.msgs.append((ch, cc, v))


def test_sender_dedupes_and_rate_limits():
    port = Port()
    s = CCSender(port, max_rate_hz=20)
    s.submit(0, 20, 64)
    assert s.flush(0.0) == 1
    s.submit(0, 20, 64)
    assert s.flush(0.1) == 0  # unchanged value: nothing sent
    for i in range(10):  # 10 changes inside 45 ms
        s.submit(0, 20, 65 + i)
        s.flush(0.1 + i * 0.005)
    assert len(port.msgs) == 2  # 64, then one more at most per 50 ms
    s.flush(0.2)  # trailing send delivers the final value
    assert port.msgs[-1] == (0, 20, 74)


def test_sender_independent_ccs_and_external():
    port = Port()
    s = CCSender(port, max_rate_hz=50)
    s.submit(0, 20, 1)
    s.submit(0, 21, 2)
    assert s.flush(0.0) == 2
    s.note_external(0, 21, 90)  # host moved it; we must not echo
    assert s.flush(1.0) == 0
    s.submit(0, 21, 91)
    s.flush(2.0)
    assert port.msgs[-1] == (0, 21, 91)


def test_sender_only_filter_and_send_now():
    port = Port()
    s = CCSender(port)
    s.submit(0, 20, 5)
    s.submit(0, 22, 6)
    s.flush(0.0, only={(0, 22)})
    assert port.msgs == [(0, 22, 6)]
    s.send_now(0, 20, 5, 0.0)
    s.send_now(0, 20, 5, 0.0)  # learn bursts bypass de-dup
    assert port.msgs.count((0, 20, 5)) == 2


def test_sender_survives_port_errors():
    def bad(*_):
        raise OSError("port gone")

    s = CCSender(bad)
    s.submit(0, 20, 5)
    s.flush(0.0)
    assert s.error == "port gone"
    assert s.pending() == {(0, 20): 5}  # still pending: retried later


# ---------------------------------------------------------------- input


def test_learned_cc_binding_matches_press_not_release():
    b = binding_from_learn("toggle_arm", InMsg("cc", 1, 30, 127))
    assert b == Binding("toggle_arm", "cc", 1, 30, 127)
    assert match_action([b], InMsg("cc", 1, 30, 127)) == "toggle_arm"
    assert match_action([b], InMsg("cc", 1, 30, 0)) is None
    assert match_action([b], InMsg("cc", 2, 30, 127)) is None


def test_pc_and_note_bindings():
    pc = binding_from_learn("mode_delay", InMsg("program_change", 3, 7, 0))
    note = binding_from_learn("arm", InMsg("note_on", 1, 60, 100))
    assert binding_from_learn("arm", InMsg("note_on", 1, 60, 0)) is None
    bs = [pc, note]
    assert match_action(bs, InMsg("program_change", 3, 7, 0)) == "mode_delay"
    assert match_action(bs, InMsg("note_on", 1, 60, 1)) == "arm"
    assert match_action(bs, InMsg("note_on", 1, 60, 0)) is None


def test_any_channel_any_value():
    b = Binding("mode_next", "cc", 0, 40, -1)
    assert match_action([b], InMsg("cc", 9, 40, 3)) == "mode_next"


def test_feedback_matches_output_assignment():
    params = default_params()
    assert match_feedback(params, InMsg("cc", 1, 21, 50)) == "reverb_decay"
    assert match_feedback(params, InMsg("cc", 2, 21, 50)) is None


def test_debounce():
    d = Debouncer(0.15)
    assert d.allow("arm", 0.0)
    assert not d.allow("arm", 0.1)
    assert d.allow("arm", 0.2)
