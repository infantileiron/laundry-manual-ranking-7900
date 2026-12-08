"""Version switch safety and concurrent query/publish snapshot consistency.

The manual catalog must satisfy:

* a failed version switch (strict release checks or a mid-publish failure)
  leaves the previous generation active and queryable with identical answers;
* while publishes and searches run concurrently, every answer is produced
  from exactly one published manual version -- every citation must reproduce
  the page text/page/edition stored in that response's generation snapshot.
"""

import time
import unittest
from threading import Event, Thread

from app import releases
from app.domain.contracts import POLICY
from app.errors import Conflict
from tests.support import CatalogCase, VIEWER, nonempty_example


class VersionSwitchSafetyTests(CatalogCase):
    def test_failed_strict_switch_keeps_old_version_queryable(self):
        generation = self.seed()
        query, expected = nonempty_example()
        before = self.catalog.search(VIEWER, query)
        self.assertEqual(before["generation"], generation)

        bad_payload = {
            "revision": 1,
            "expected_generation": generation,
            "require_match": True,
            "examples": [[query, "definitely-not-the-target-page"]],
        }
        with self.assertRaisesRegex(Conflict, "failed requested release checks"):
            self.edit("publish", bad_payload, "failed-strict-switch")

        self.assertEqual(self.catalog.status()["generation"], generation)
        after = self.catalog.search(VIEWER, query)
        self.assertEqual(after, before)
        self.assertEqual(after["generation"], generation)
        self.assertEqual(after["items"][0]["id"], expected)

    def test_mid_switch_failure_rolls_back_and_old_version_stays_queryable(self):
        generation = self.seed()
        query, expected = nonempty_example()
        before = self.catalog.search(VIEWER, query)

        staged = self.edit("stage", {"policy": {**POLICY, "injected_fault": True}},
                           "stage-before-fault")
        original_build = releases.build

        def failing_build(*args, **kwargs):
            raise RuntimeError("simulated index build failure during switch")

        releases.build = failing_build
        try:
            with self.assertRaises(RuntimeError):
                self.edit("publish",
                          {"revision": staged["revision"],
                           "expected_generation": generation},
                          "switch-that-fails-midway")
        finally:
            releases.build = original_build

        # The whole publish transaction rolled back: live pointer and history
        # are unchanged and the old version answers exactly as before.
        self.assertEqual(self.catalog.status()["generation"], generation)
        after = self.catalog.search(VIEWER, query)
        self.assertEqual(after["generation"], generation)
        self.assertEqual(after["snapshot"], before["snapshot"])
        self.assertEqual(after["items"][0]["id"], expected)

        # A subsequent healthy switch still works after the failed one.
        result = self.edit("publish",
                           {"revision": staged["revision"],
                            "expected_generation": generation},
                           "healthy-switch-after-failure")
        self.assertGreater(result["generation"], generation)
        self.assertEqual(self.catalog.status()["generation"], result["generation"])
        self.assertEqual(self.catalog.search(VIEWER, query)["items"][0]["id"], expected)


class ConcurrentSnapshotTests(CatalogCase):
    def test_concurrent_queries_and_publishes_stay_on_one_version(self):
        generation = self.seed()
        query, expected = nonempty_example()
        stop = Event()
        errors = []
        seen_generations = set()
        checks = {"count": 0}

        def reader():
            try:
                while not stop.is_set():
                    result = self.catalog.search(VIEWER, query)
                    gen = result["generation"]
                    seen_generations.add(gen)
                    # Independently reload the exact generation the answer claims.
                    with self.catalog.store.transaction() as db:
                        release = releases.get_release(db, gen)
                        snapshot_rows = releases.checked_snapshot(db, release)
                    snapshot = {key: body for key, _seq, body in snapshot_rows}
                    self.assertEqual(result["snapshot"], release["checksum"])
                    for item in result["items"]:
                        page = snapshot[item["id"]]
                        self.assertEqual(item["text"], page["text"])
                        self.assertEqual(item["page"], page["page"])
                        self.assertEqual(item["edition"], page["edition"])
                        self.assertEqual(item["section"], page["section"])
                    checks["count"] += 1
            except Exception as error:  # captured on the worker thread
                errors.append(error)

        readers = [Thread(target=reader, name=f"reader-{i}", daemon=True) for i in range(4)]
        for thread in readers:
            thread.start()

        current = generation
        try:
            for round_no in range(10):
                staged = self.edit("stage", {"policy": {**POLICY, "round": round_no}},
                                   f"concurrent-stage-{round_no}")
                published = self.edit(
                    "publish",
                    {"revision": staged["revision"], "expected_generation": current},
                    f"concurrent-publish-{round_no}",
                )
                current = published["generation"]
                time.sleep(0.01)
            time.sleep(0.4)
        finally:
            stop.set()
            for thread in readers:
                thread.join(5)

        self.assertEqual(errors, [], msg=[repr(e) for e in errors])
        self.assertGreater(len(seen_generations), 1,
                           msg=f"readers only saw {sorted(seen_generations)}")
        self.assertGreater(checks["count"], 20)
        self.assertEqual(self.catalog.status()["generation"], current)
        # The current version still answers the canonical query correctly.
        self.assertEqual(self.catalog.search(VIEWER, query)["items"][0]["id"], expected)


if __name__ == "__main__":
    unittest.main()
