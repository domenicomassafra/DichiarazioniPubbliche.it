"""The health digest check must not keep the one-day default from `?create=1`.

On 11/12/2026 the digest timer stayed disabled for a day and the Healthchecks
check created by the first ping was born with period 1 day and grace 1 hour: the
alarm arrived 25 hours late. These tests hold the declared values, prove the
write is idempotent, and keep the period consistent with the timer itself.
"""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from deploy.ops.healthcheck_setup import (  # noqa: E402
    FIELDS, SPEC, differences, ensure,
)

TIMER = ROOT / "deploy" / "systemd" / "dichiarazioni-pubbliche-health.timer"


def timer_interval() -> int:
    """Cadence of the digest timer, in seconds.

    The timer must use OnCalendar: OnUnitActiveSec loses its base after a
    daemon-reload that follows a unit copy, and the timer stays "active" with no
    next event (this is how the digest went 25 hours without a ping).
    """
    text = TIMER.read_text(encoding="utf-8")
    match = re.search(r"^OnCalendar=\*:0/(\d+)$", text, re.M)
    if not match:
        raise AssertionError("OnCalendar=*:0/N assente dal timer del digest")
    minute = re.search(r"^OnUnitActiveSec=", text, re.M) or re.search(
        r"^OnBootSec=", text, re.M
    )
    if minute:
        raise AssertionError("il timer del digest non deve usare OnUnitActiveSec/OnBootSec")
    return int(match.group(1)) * 60


class StubApi:
    def __init__(self, checks):
        self.checks = [dict(check) for check in checks]
        self.patches = []

    def by_slug(self, slug):
        found = [check for check in self.checks if check["slug"] == slug]
        return found[0] if found else None

    def patch(self, uuid, payload):
        self.patches.append((uuid, payload))
        for check in self.checks:
            if check["uuid"] == uuid:
                check.update(payload)
        return payload


def live_check(**overrides):
    check = {
        "slug": SPEC["slug"],
        "uuid": "0f0f0f0f-0f0f-0f0f-0f0f-0f0f0f0f0f0f",
        "name": SPEC["name"],
        "timeout": SPEC["timeout"],
        "grace": SPEC["grace"],
        "status": "up",
        "last_ping": "2026-12-11T17:34:02+00:00",
    }
    check.update(overrides)
    return check


class DeclaredValuesTest(unittest.TestCase):
    def test_name_has_three_parts_and_fits_the_panel(self):
        parts = SPEC["name"].split(" · ")
        self.assertEqual(len(parts), 3)
        self.assertTrue(all(part.strip() for part in parts))
        self.assertLessEqual(len(SPEC["name"]), 100)

    def test_period_tolerates_one_missed_run_and_nothing_more(self):
        interval = timer_interval()
        self.assertEqual(interval, 15 * 60)
        self.assertGreater(SPEC["timeout"], interval)
        self.assertLessEqual(SPEC["timeout"], 2 * interval)
        self.assertGreaterEqual(SPEC["grace"], 60)
        self.assertLessEqual(SPEC["grace"], interval)

    def test_spec_touches_only_declared_fields(self):
        self.assertEqual(set(FIELDS), {"name", "timeout", "grace"})


class EnsureTest(unittest.TestCase):
    def test_matching_check_writes_nothing(self):
        api = StubApi([live_check()])
        check, changes = ensure(api)
        self.assertEqual(changes, [])
        self.assertEqual(api.patches, [])
        self.assertEqual(check["timeout"], SPEC["timeout"])

    def test_create_defaults_are_replaced_without_touching_other_fields(self):
        api = StubApi([live_check(name=SPEC["slug"], timeout=86400, grace=3600)])
        check, changes = ensure(api)
        self.assertEqual(changes, sorted(FIELDS))
        self.assertEqual(
            api.patches,
            [("0f0f0f0f-0f0f-0f0f-0f0f-0f0f0f0f0f0f",
              {"name": SPEC["name"], "timeout": SPEC["timeout"], "grace": SPEC["grace"]})],
        )
        self.assertEqual(check["timeout"], SPEC["timeout"])
        self.assertEqual(check["grace"], SPEC["grace"])

    def test_only_the_drifted_field_is_written(self):
        api = StubApi([live_check(grace=3600)])
        _, changes = ensure(api)
        self.assertEqual(changes, ["grace"])
        self.assertEqual(api.patches[0][1], {"grace": SPEC["grace"]})

    def test_missing_check_is_an_error_not_a_creation(self):
        api = StubApi([])
        with self.assertRaises(SystemExit) as raised:
            ensure(api)
        self.assertIn("assente", str(raised.exception))
        self.assertEqual(api.patches, [])

    def test_patch_that_does_not_stick_fails_closed(self):
        class Deaf(StubApi):
            def patch(self, uuid, payload):
                self.patches.append((uuid, payload))

        api = Deaf([live_check(timeout=86400)])
        with self.assertRaises(SystemExit) as raised:
            ensure(api)
        self.assertIn("non allineata", str(raised.exception))

    def test_differences_ignores_unrelated_fields(self):
        self.assertEqual(differences(live_check(status="down"), SPEC), {})


if __name__ == "__main__":
    unittest.main()
