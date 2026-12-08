"""Acceptance tests for the two-store long-handover rehearsal.

Covers the work-order requirements:

* 200 long handover questions over 4,000 pages (two stores x 2,000) must all
  return the description's own page as the first citation in the pre-release
  preview batch, within the 20 second budget;
* the device-number channel fixes the near-duplicate / page-order trap even
  on a tiny synthetic group;
* identifier extraction stays tolerant of common code layouts.
"""

import time
import unittest

from app.domain.contracts import POLICY
from app.domain.engine import evaluate
from app.domain.index import extract_signatures
from app.rehearsal import (
    BUDGET_SECONDS,
    generate_cases,
    generate_records,
    run_rehearsal,
)
from tests.support import CatalogCase


class RehearsalAcceptance(CatalogCase):
    def test_full_scale_two_hundred_long_questions_pass_within_budget(self):
        started = time.perf_counter()
        report = run_rehearsal(db_path=str(self.database), questions=200,
                               manuals_per_store=2000, seed=20261208)
        wall = time.perf_counter() - started
        self.assertTrue(report["ok"], msg=report)
        self.assertEqual(report["scenario"]["records"], 4000)
        self.assertEqual(report["preview"]["matched"], 200)
        self.assertEqual(report["preview"]["total"], 200)
        self.assertLessEqual(report["preview"]["seconds"], BUDGET_SECONDS)
        self.assertEqual(report["live_search"]["hits"], 200)
        self.assertEqual(report["live_search"]["total"], 200)
        self.assertLessEqual(report["live_search"]["seconds"], BUDGET_SECONDS)
        # The whole scenario (generation + strict publish + live batch) is
        # comfortably bounded in CI as well.
        self.assertLess(wall, BUDGET_SECONDS * 2)

    def test_preview_batch_supports_more_than_one_hundred_examples(self):
        records = generate_records(manuals_per_store=200, groups=20, seed=7)
        cases = generate_cases(records, count=200, seed=7)
        service = self.catalog
        from app.rehearsal import REHEARSAL_POLICY, EDITOR_ACTOR, install_catalog
        revision = install_catalog(service, records, REHEARSAL_POLICY)
        report = service.preview(
            EDITOR_ACTOR,
            {"revision": revision,
             "examples": [[{"branch": c["branch"], "text": c["text"]}, c["expected"]]
                          for c in cases]},
        )
        self.assertEqual((report["matched"], report["total"]), (200, 200))


class DeviceCodeRankingTests(unittest.TestCase):
    LEAD_POLICY = {**POLICY, "principals": {"lead": ["滨河"]}}

    def _trap_corpus(self):
        # Three same-template pages whose fault wording is identical; ids are
        # ordered by page number so the wrong sibling wins on a pure tie.
        common = ("绒屑盒内棉絮积聚，过滤网压差升高，干衣周期延长，"
                  "处置时停机断电并清理绒屑盒，登记机号与时间。")
        rows = []
        for n, code, rid, page in (
            (1, "BH-01-001", "PAGE-BH-0101", 101),
            (2, "BH-01-002", "PAGE-BH-0102", 102),
            (3, "BH-01-003", "PAGE-BH-0103", 103),
        ):
            rows.append({
                "id": rid, "kind": "manual", "branch": "滨河",
                "operators": ["lead"], "title": f"滨河手册 {code}",
                "section": "绒屑盒堵塞处置页", "page": page, "edition": "2026-12",
                "device_no": code, "tags": ["绒屑盒", "棉絮", "过滤网", "交接"],
                "text": f"机号 {code}：{common}",
            })
        return rows

    def test_long_description_with_device_code_ranks_target_first(self):
        rows = self._trap_corpus()
        target = rows[2]
        query = (
            "早班交接整段描述：现场设备编号 BH-01-003，滨河店，"
            "故障现象：绒屑盒内棉絮积聚，过滤网压差升高，干衣周期延长。"
            "同组多台机台现象相似，按页号装订，必须认回 BH-01-003 对应的原页。"
            "请给出章节页码与原文引用。"
        )
        result = evaluate({"branch": "滨河", "text": query}, rows, self.LEAD_POLICY,
                          {"actor": "lead"})
        self.assertEqual(result["abstention"], None)
        self.assertEqual(result["items"][0]["id"], target["id"])
        self.assertEqual(result["items"][0]["page"], 103)
        self.assertEqual(len(result["items"]), 3)

    def test_bare_device_number_still_works(self):
        rows = self._trap_corpus()
        result = evaluate({"branch": "滨河", "text": "BH-01-002"}, rows, self.LEAD_POLICY,
                          {"actor": "lead"})
        self.assertEqual(result["items"][0]["id"], "PAGE-BH-0102")

    def test_code_extraction_tolerates_layouts(self):
        canon = lambda text: {c for c, _ in extract_signatures(text)}
        digits = lambda text: {d for _, d in extract_signatures(text)}
        self.assertIn("bh07085", canon("设备编号：BH-07-085"))
        self.assertIn("td02095", canon("机号 TD-02-095"))
        self.assertIn("sbbh0001", canon("设备编号 SB.BH.0001"))
        self.assertIn("23001", digits("设备编号 23001"))
        self.assertIn("bh20260001", canon("设备编号 BH-2026-0001"))


if __name__ == "__main__":
    unittest.main()
