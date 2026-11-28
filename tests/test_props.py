"""Property tests: no input string can escape the inbox; pair codes behave."""
import string

from hypothesis import given, settings
from hypothesis import strategies as st

from peerlink import store

ROOT = store.INBOX.resolve()
nasty = st.text(alphabet=string.printable + "∕⁄． \\:", max_size=60)
segments = st.lists(st.sampled_from(["..", ".", "a", "b.txt", "", "C:", "~", "con", "x y", "%2e%2e"]), max_size=6)


@settings(max_examples=500, deadline=None)
@given(nasty)
def test_inbox_path_never_escapes(name):
    try:
        p = store.inbox_path(name)
    except ValueError:
        return
    assert p == ROOT or p.is_relative_to(ROOT)


@settings(max_examples=300, deadline=None)
@given(segments)
def test_joined_segments_never_escape(parts):
    name = "/".join(parts)
    try:
        p = store.allowed_path(name)
    except ValueError:
        return
    assert p.is_relative_to(ROOT)


@given(st.text(max_size=64), st.text(max_size=64))
def test_pair_code_symmetric_six_digits(a, b):
    code = store.pair_code(a, b)
    assert code == store.pair_code(b, a)
    assert len(code) == 6 and code.isdigit()
