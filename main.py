#!/usr/bin/env python3
"""Write a three-word production outage alert to entry.txt.

The line is data, validated before anything touches disk: exactly three
words before the parenthesis, a brief parenthetical reason, one line,
1-140 characters, no invisible characters. A bad edit fails loudly
instead of producing a malformed entry. Standard library only.
"""

import hashlib
import os
import stat
import sys
import tempfile
from pathlib import Path

# The winning line. The alert itself is the setup -- the thing whose
# whole job is to notice outages is the outage -- and the parenthesis
# lands the reversal: the users became the pager, and they beat the
# tooling to it. "first" is the word that makes it a race we lost.
LINE = "Monitoring Is Down (users paged us first)"

MAX_CHARS = 140
ENTRY_NAME = "entry.txt"

# ---------------------------------------------------------------------------
# How the line was chosen: 36 candidates, scored 1-5 on the judging
# criteria in priority order --
#   F form: exactly three words + brief parenthetical, reads as an alert
#   L laugh: sharp and surprising, not a mild pun or stock meme
#   P parenthesis: brief, production-specific, adds laugh not explanation
#   N novelty: fresh angle, not a recycled outage meme
#   M memorable/shareable in a team chat mid-incident
# Round 1 scored all 36 and cut everything under 20. Round 2 rewrote the
# survivors (see REVISIONS) and re-scored; ties break to fewer bytes.
# ---------------------------------------------------------------------------
CANDIDATES = [
    # (line, F, L, P, N, M)
    ("Monitoring Is Down (users paged us first)", 5, 5, 5, 4, 5),
    ("Nobody Deployed Anything (git saw everything)", 4, 5, 5, 5, 5),
    ("Single Point Failed (we called it architecture)", 4, 5, 4, 5, 5),
    ("All Systems Operational (except the systems)", 4, 5, 3, 4, 5),
    ("Restore Test Failed (backups were just vibes)", 5, 5, 4, 4, 5),
    ("Prod Is Down (nobody deployed anything)", 5, 4, 5, 4, 5),
    ("Logs Ate Disk (documenting their own crime)", 5, 5, 4, 5, 4),
    ("Pager Found Me (vacation was a lie)", 5, 4, 5, 4, 5),
    ("Deploy Succeeded Perfectly (prod still down)", 5, 4, 4, 4, 5),
    ("Invoice Is Alerting (cloud bill paged us)", 5, 4, 4, 5, 4),
    ("Runbook Is Fiction (step one: panic)", 4, 5, 4, 4, 5),
    ("Staging Was Fine (prod disagrees violently)", 5, 4, 4, 3, 5),
    ("Users Found Out (before monitoring did)", 4, 5, 4, 4, 4),
    ("Pipeline Went Green (prod went dark)", 5, 4, 4, 4, 4),
    ("All Tests Passed (prod is improvising)", 5, 4, 3, 4, 5),
    ("Failover Failed Successfully (backup also down)", 5, 4, 4, 4, 4),
    ("Dashboard Says Fine (users say otherwise)", 5, 4, 3, 4, 4),
    ("Error Budget Spent (deploy ate it all)", 5, 4, 5, 3, 4),
    ("Pager Won't Stop (it missed me)", 5, 4, 4, 4, 4),
    ("Rollback Needs Rollback (deploy inception)", 5, 4, 4, 3, 4),
    ("Retry Storm Incoming (we paged ourselves)", 5, 4, 5, 3, 4),
    ("Queue Is Screaming (workers unionized)", 5, 4, 3, 4, 4),
    ("Cert Expired Again (auto-renew didn't)", 5, 4, 4, 3, 4),
    ("Cron Ran Twice (billing noticed first)", 5, 4, 4, 4, 3),
    ("Feature Flag Flipped (nobody touched it, allegedly)", 5, 4, 4, 3, 3),
    ("Kubernetes Ate Prod (yaml was confident)", 5, 4, 3, 3, 4),
    ("Regex Killed Prod (input was an email)", 5, 4, 3, 4, 3),
    ("Hotfix Needs Hotfix (rollback needs rollback)", 5, 3, 4, 3, 4),
    ("Friday Deploy Again (pager filed a complaint)", 5, 3, 5, 2, 4),
    ("Database Said No (connection pool exhausted, emotionally)", 5, 3, 4, 3, 3),
    ("Latency Ate Everything (p99 is lying)", 5, 3, 4, 3, 3),
    ("Cache Betrayed Us (stale since Tuesday)", 5, 3, 3, 3, 3),
    ("War Room Empty (bridge link expired)", 4, 4, 4, 3, 3),
    ("Blameless Postmortem Pending (we know who)", 4, 4, 3, 4, 3),
    ("Uptime Is Fiction (status page disagrees)", 4, 3, 3, 3, 4),
    ("On-Call Has Quit (pager still ringing)", 5, 3, 5, 2, 3),
]

# Round 2 rewrites of the survivors, and why each lost or won:
REVISIONS = [
    # Winner: dropped "the" before users and kept "first" -- the race
    # against our own tooling is the joke, and every other word was fat.
    ("Monitoring Is Down (the users paged us first)",
     "Monitoring Is Down (users paged us first)"),
    # Runner-up: sharper personification, but it reads as a denial in
    # the incident channel, not as the alert itself -- criterion 1 is
    # weighted first, so it loses to a genuine alert.
    ("Nobody Deployed Anything (git log disagrees)",
     "Nobody Deployed Anything (git saw everything)"),
    # Witty, but the parenthesis is architecture commentary, not a
    # production-trouble reason (no deploy/pager/latency/rollback).
    ("Single Point Of Failure (we called it architecture)",
     "Single Point Failed (we called it architecture)"),
    # Very shareable, but the parenthesis names no production trouble
    # and the status-page gag is well-worn.
    ("All Systems Operational (except, uh, the systems)",
     "All Systems Operational (except the systems)"),
    # Strong, but "vibes" dates the joke and backups are one step
    # removed from the live outage the alert should be about.
    ("Restore Test Failed (backups were vibes, apparently)",
     "Restore Test Failed (backups were just vibes)"),
]


def check_line(text):
    """Return text unchanged if it is a legal alert, else raise."""
    if not isinstance(text, str):
        raise TypeError("entry must be a string")
    if not 1 <= len(text) <= MAX_CHARS:
        raise ValueError(
            f"entry must be 1..{MAX_CHARS} characters, got {len(text)}"
        )
    if text != text.strip():
        raise ValueError("entry must not have leading or trailing whitespace")
    for ch in text:
        code = ord(ch)
        if code < 0x20 or code == 0x7F:
            raise ValueError(f"entry contains a control character: U+{code:04X}")
        # Invisible characters (zero-width joiners, a byte-order mark,
        # non-breaking spaces) would make the counted length and the
        # word count disagree with what a reader sees.
        if code in (0x00A0, 0x200B, 0x200C, 0x200D, 0xFEFF):
            raise ValueError(f"entry contains an invisible character: U+{code:04X}")
    # Form: exactly three words, then a parenthetical reason that ends
    # the line, with no nested or stray parentheses.
    if text.count("(") != 1 or text.count(")") != 1:
        raise ValueError("entry must contain exactly one pair of parentheses")
    if not text.endswith(")"):
        raise ValueError("entry must end with the parenthetical reason")
    head, _, reason = text.partition(" (")
    if not reason.endswith(")") or len(reason) < 3:
        raise ValueError("parenthetical reason must be non-empty")
    words = head.split(" ")
    if len(words) != 3 or not all(words):
        raise ValueError(
            f"alert must be exactly three words before the parenthesis, "
            f"got {len(words)}: {head!r}"
        )
    # Encoding here proves the line can be written as UTF-8 later.
    text.encode("utf-8")
    return text


def destination_dir():
    """MAKEFUN_OUTPUT_DIR wins when set; otherwise the grader's /output."""
    override = os.environ.get("MAKEFUN_OUTPUT_DIR")
    return Path(override) if override else Path("/output")


def write_entry(folder, text=LINE):
    """Write text plus a newline to folder/entry.txt, atomically.

    A temporary file in the same folder is filled, made world-readable,
    and then renamed over the target, so readers never see a half-written
    file and reruns land on exactly the same bytes.
    """
    check_line(text)
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    payload = (text + "\n").encode("utf-8")

    fd, tmp_name = tempfile.mkstemp(
        dir=str(folder), prefix=".entry-", suffix=".tmp"
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        # mkstemp creates 0600 files; the grader runs as another user,
        # so widen the mode before the rename, not after.
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, folder / ENTRY_NAME)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return folder / ENTRY_NAME


def expect_rejected(text, label):
    try:
        check_line(text)
    except (TypeError, ValueError):
        print(f"PASS rejects {label}")
        return
    raise AssertionError(f"check_line accepted {label}: {text!r}")


def run_self_test():
    # Every scored candidate must itself satisfy the form, and the
    # shipped line must be the table's top scorer (bytes break ties).
    for line, *_scores in CANDIDATES:
        check_line(line)
    print(f"PASS all {len(CANDIDATES)} scored candidates satisfy the form")
    ranked = sorted(
        CANDIDATES, key=lambda c: (-sum(c[1:]), len(c[0].encode("utf-8")))
    )
    assert ranked[0][0] == LINE, f"top scorer is {ranked[0][0]!r}, not LINE"
    print(f"PASS shipped line is the top scorer ({sum(ranked[0][1:])}/25, "
          f"{len(LINE)} characters)")

    # Broken variants must all be rejected.
    expect_rejected("Prod Down (only two words)", "a two-word alert")
    expect_rejected("Prod Is Down Again (four words)", "a four-word alert")
    expect_rejected("Prod Is Down", "a missing parenthesis")
    expect_rejected("Prod Is Down ()", "an empty parenthesis")
    expect_rejected("Prod Is Down (reason) trailing", "text after the parenthesis")
    expect_rejected("Prod Is Down (nested (reason))", "nested parentheses")
    expect_rejected("Prod Is Down (x" + "y" * 130 + ")", "a line over 140 characters")
    expect_rejected("Prod Is\nDown (newline)", "a line containing a newline")
    expect_rejected("Prod Is Down (zero\u200bwidth)", "a zero-width character")
    expect_rejected("Prod\u00a0Is Down (nbsp)", "a non-breaking space")
    expect_rejected(" Prod Is Down (padded)", "leading whitespace")
    expect_rejected("", "an empty line")

    with tempfile.TemporaryDirectory() as scratch:
        target = write_entry(scratch)
        first = target.read_bytes()
        mode = stat.S_IMODE(target.stat().st_mode)
        assert mode == 0o644, f"expected mode 0644, got {mode:04o}"
        print("PASS output mode is 0644")

        assert first.decode("utf-8") == LINE + "\n"
        print("PASS output is the line plus one newline, as UTF-8")

        write_entry(scratch)
        second = target.read_bytes()
        assert hashlib.sha256(first).digest() == hashlib.sha256(second).digest()
        assert first == second
        print("PASS rerun is byte-identical")

        leftovers = [p.name for p in Path(scratch).iterdir() if p != target]
        assert not leftovers, f"temporary files left behind: {leftovers}"
        print("PASS no temporary files left behind")

    print("All self-tests passed.")


def main(argv):
    if argv == ["--print"]:
        print(check_line(LINE))
        return 0
    if argv == ["--self-test"]:
        run_self_test()
        return 0
    if argv:
        print("usage: python3 main.py [--print | --self-test]", file=sys.stderr)
        return 2
    write_entry(destination_dir())
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
