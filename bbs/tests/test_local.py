import os
import pty
import select
import termios
import threading
import time

from ssharg import bbs
from ssharg.local import LocalChannel, run_local
from ssharg.probe import DA1_QUERY, probe_sixel


def _pipes(stdin: bytes):
    """A LocalChannel reading `stdin` from a pipe and writing to pipes. Returns (chan, collect)."""
    in_r, in_w = os.pipe()
    out_r, out_w = os.pipe()
    err_r, err_w = os.pipe()
    os.write(in_w, stdin)
    os.close(in_w)

    def collect() -> str:
        for fd in (in_r, out_w, err_w):
            os.close(fd)
        os.close(err_r)
        with os.fdopen(out_r, "rb") as o:
            return o.read().decode()
    return LocalChannel(in_r, out_w, err_w), collect


def test_run_local_piped_session(world, store):
    chan, collect = _pipes(b"bob\npw\nF\ntype readme.txt\nexit\nG\n")
    assert run_local(world, store, channel=chan, pace=False) == 0
    out = collect()
    assert "Welcome to the KATOIKIA-7" in out and "NO CARRIER" in out
    assert store.load("bob").session_count == 1


def _play_terminal(master: int, reply: list[bytes]) -> None:
    """Answer the DA1 query with `reply`'s chunks 0.2 s apart, then press Ctrl-D at the login.

    The second Ctrl-D ends input on a tty left cooked, where the first only flushes the held reply.
    """
    seen, answered, deadline = bytearray(), False, time.monotonic() + 5
    while time.monotonic() < deadline:
        if select.select([master], [], [], 0.05)[0]:
            try:
                seen += os.read(master, 4096)
            except OSError:
                break
        if not answered and DA1_QUERY in seen:
            for i, chunk in enumerate(reply):
                time.sleep(0.2 if i else 0)
                os.write(master, chunk)
            answered = True
        if answered and b"USER NAME" in seen:
            os.write(master, b"\x04\x04")
            break
    while select.select([master], [], [], 0.5)[0]:  # drain the goodbye so the board never blocks
        try:
            if not os.read(master, 4096):
                break
        except OSError:
            break


def test_local_tty_honours_a_reply_without_newline(world, store, monkeypatch):
    # A cooked tty holds the reply until a newline that never comes, so raw mode must precede the probe.
    answers = []
    monkeypatch.setattr(bbs, "probe_sixel", lambda *a, **k: answers.append(probe_sixel(*a, **k)) or answers[-1])
    master, slave = pty.openpty()
    assert termios.tcgetattr(slave)[3] & termios.ICANON
    terminal = threading.Thread(target=_play_terminal, args=(master, [b"\x1b[?63;1;2;", b"4;6;9c"]))
    terminal.start()
    try:
        assert run_local(world, store, channel=LocalChannel(slave, slave, slave), pace=False) == 0
    finally:
        terminal.join(10)
        os.close(slave)
        os.close(master)
    assert answers == [True]
