"""Duplicate machine numbers: suspicion reasons, verified merge, single issue."""
from concurrent.futures import ThreadPoolExecutor

from runtime.dispatch import invoke
from runtime.errors import BusinessError
from tests import WorkshopTest, MACHINE, STATION


class MergeTests(WorkshopTest):
    DUP = "MACHINE-27"

    def dup_ready(self, machine=DUP, *, station="HILL-BENCH", stamp="Mesa-17", **fit):
        self.intake(machine, station=station, stamp=stamp)
        self.gauge(machine, revision=0, **fit)

    def hill_stock(self):
        self.call("receive-lot", {"bin": "BIN-HN", "station": "HILL-BENCH", "sku": "N-FLAT-2",
                                  "usable": 2, "inspection": "approved", "evidence": "TAG-BIN-HN"})
        self.call("receive-lot", {"bin": "BIN-HF", "station": "HILL-BENCH", "sku": "F-LOW-6",
                                  "usable": 1, "inspection": "approved", "evidence": "TAG-BIN-HF"})

    def dup_reserved(self):
        self.hill_stock()
        self.shortlist(machine=self.DUP, recommendation="LOOK-27")
        self.witness("BENCH-27", "LOOK-27")
        return self.reserve("RES-27", "BENCH-27")

    def merge(self, surviving=MACHINE, retired=DUP,
              note="Same frame and stitch plate checked at both desks"):
        return self.call("merge-machines",
                         {"surviving": surviving, "retired": retired, "verify_note": note}, "operator")

    def test_suspicion_lists_reasons_for_a_cross_station_pair(self):
        self.dup_ready()
        result = self.call("suspect-duplicates", {"station": "HILL-BENCH"}, "viewer")
        self.assertEqual(len(result["suspected"]), 1)
        pair = result["suspected"][0]
        self.assertEqual(pair["machines"], [MACHINE, self.DUP])
        self.assertEqual(pair["stations"], [STATION, "HILL-BENCH"])
        self.assertEqual(pair["reasons"], ["similar_donor_slip", "same_maker_stamp",
                                           "same_stated_model", "matching_measurements"])
        self.assertEqual(pair["score"], 6)
        self.assertEqual(result["dismissed"], [])
        both = self.call("suspect-duplicates", {}, "viewer")
        self.assertEqual(both["suspected"][0]["machines"], pair["machines"])

    def test_same_plate_with_conflicting_measurements_is_dismissed(self):
        self.dup_ready(needle_system="round-16")
        result = self.call("suspect-duplicates", {}, "viewer")
        self.assertEqual(result["suspected"], [])
        dismissed = result["dismissed"][0]
        self.assertIn("same_maker_stamp", dismissed["reasons"])
        self.assertIn("conflicting_measurements", dismissed["reasons"])
        self.reject("merge-machines", {"surviving": MACHINE, "retired": self.DUP,
                                       "verify_note": "Plate matches but the clamp differs"},
                    role="operator", code="not_suspected")

    def test_measurements_alone_do_not_make_a_suspect(self):
        self.intake("MACHINE-31", stamp="Other-1")
        self.gauge("MACHINE-31", revision=0)
        result = self.call("suspect-duplicates", {}, "viewer")
        self.assertEqual(result["suspected"], [])
        self.assertEqual(result["dismissed"], [])
        self.reject("merge-machines", {"surviving": MACHINE, "retired": "MACHINE-31",
                                       "verify_note": "Only the fitting numbers happen to match"},
                    role="operator", code="not_suspected")

    def test_merge_keeps_lower_effort_kit_and_returns_the_other(self):
        self.prepare()
        self.dup_ready()
        self.dup_reserved()
        result = self.merge()
        self.assertFalse(result["already_merged"])
        self.assertEqual(result["surviving_status"], "reserved")
        merge = result["merge"]
        self.assertEqual(merge["kept_reservation"], "RES-17")
        self.assertEqual(merge["keep_reason"]["decision"], "kept")
        efforts = {c["reservation"]: c["effort_if_kept"] for c in merge["keep_reason"]["candidates"]}
        self.assertEqual(efforts, {"RES-17": 5, "RES-27": 8})
        released = merge["keep_reason"]["released"]
        self.assertEqual([r["reservation"] for r in released], ["RES-27"])
        self.assertEqual({(r["bin"], r["units"]) for r in released[0]["returned"]},
                         {("BIN-HN", 2), ("BIN-HF", 1)})
        self.assertEqual(self.call("reservation-note", {"reservation": "RES-27"})["reservation"]["phase"],
                         "released")
        self.assertEqual(self.call("reservation-note", {"reservation": "RES-17"})["reservation"]["phase"],
                         "held")
        hill = self.call("stock-report", {"station": "HILL-BENCH", "sku": "N-FLAT-2"}, "viewer")
        self.assertEqual(hill["eligible_totals"], {"N-FLAT-2": 2})
        trail = self.call("bin-trace", {"bin": "BIN-HN"})["trail"]
        self.assertEqual([r["action"] for r in trail], ["received", "picked", "returned"])

    def test_merge_keeps_remote_kit_when_returning_ours_is_costlier(self):
        self.call("open-guide", {"guide": "GUIDE-02", "parent": "GUIDE-01"})
        self.call("register-kit", {"kit": "KIT-BIG", "heading": "Cotton heavy pack", "textile": "cotton",
                                   "bench_note": "Eight needles for heavy mending", "needle": "N-FLAT-4",
                                   "foot": "F-LOW-9", "needle_units": 8})
        self.call("change-guide", {"guide": "GUIDE-02", "kit": "KIT-BIG", "action": "include"}, "operator")
        self.release_guide()
        self.shortlist()
        self.witness()
        self.reserve()
        self.dup_ready()
        self.call("receive-lot", {"bin": "BIN-H4", "station": "HILL-BENCH", "sku": "N-FLAT-4",
                                  "usable": 8, "inspection": "approved", "evidence": "TAG-BIN-H4"})
        self.call("receive-lot", {"bin": "BIN-HF9", "station": "HILL-BENCH", "sku": "F-LOW-9",
                                  "usable": 1, "inspection": "approved", "evidence": "TAG-BIN-HF9"})
        self.shortlist(machine=self.DUP, recommendation="LOOK-27")
        self.call("witness-fit", {"ref": "BENCH-27", "recommendation": "LOOK-27", "kit": "KIT-BIG",
                                  "needle_stamp": "N-FLAT-4", "foot_stamp": "F-LOW-9"}, "operator")
        self.reserve("RES-27", "BENCH-27")
        result = self.merge()
        merge = result["merge"]
        self.assertEqual(merge["kept_reservation"], "RES-27")
        efforts = {c["reservation"]: (c["effort_if_kept"], c["desk_change"])
                   for c in merge["keep_reason"]["candidates"]}
        self.assertEqual(efforts, {"RES-17": (11, 0), "RES-27": (8, 2)})
        self.assertIn("pickup-desk change", merge["keep_reason"]["detail"])
        self.assertEqual([r["reservation"] for r in merge["keep_reason"]["released"]], ["RES-17"])
        self.assertEqual(self.call("stock-report", {"station": STATION, "sku": "N-FLAT-2"}, "viewer")
                         ["eligible_totals"], {"N-FLAT-2": 4})
        note = self.call("reservation-note", {"reservation": "RES-27"})
        handed = self.call("handoff-kit", {
            "reservation": "RES-27", "signed_receipt": "HAND-27", "recipient_desk": "DESK-HILL",
            "picks": [{"bin": p["bin"], "units": p["units"]} for p in note["picks"]],
        }, "operator")
        self.assertEqual(handed["handoff"]["recipient_desk"], "DESK-HILL")
        self.assertEqual(self.call("machine-history", {"machine": self.DUP})["machine"]["status"], "handed")
        self.assertEqual(self.call("machine-history", {"machine": MACHINE})["machine"]["status"], "handed")
        followup = self.call("merge-note", {"machine": self.DUP}, "viewer")
        self.assertEqual(followup["merge"]["kept_reservation_phase"], "transferred")

    def test_merge_after_handoff_blocks_any_new_issue(self):
        granted = self.prepare()
        self.call("handoff-kit", self.actual(granted), "operator")
        self.dup_ready()
        self.dup_reserved()
        result = self.merge(surviving=self.DUP, retired=MACHINE)
        self.assertEqual(result["surviving_status"], "handed")
        merge = result["merge"]
        self.assertIsNone(merge["kept_reservation"])
        self.assertEqual(merge["keep_reason"]["decision"], "prior_handoff_blocks_issue")
        self.assertEqual([r["reservation"] for r in merge["keep_reason"]["released"]], ["RES-27"])
        old = self.call("machine-history", {"machine": MACHINE}, "viewer")
        self.assertEqual(old["merged_into"], self.DUP)
        self.assertEqual(old["reservations"][0]["signed_receipt"], "REPAIR-SIGN")
        self.assertEqual(self.call("machine-history", {"machine": self.DUP})["machine"]["status"], "handed")
        self.reject("recommend-kit", {"recommendation": "LOOK-NEW", "machine": self.DUP, "query": "cotton"},
                    role="viewer")
        self.assertEqual(self.call("stock-report", {"station": "HILL-BENCH", "sku": "N-FLAT-2"}, "viewer")
                         ["eligible_totals"], {"N-FLAT-2": 2})

    def test_merge_retry_does_not_return_stock_twice(self):
        self.prepare()
        self.dup_ready()
        self.dup_reserved()
        body = {"surviving": MACHINE, "retired": self.DUP,
                "verify_note": "Same frame and stitch plate checked at both desks"}
        first = invoke("merge-machines", body, "operator", self.path, request_key="MERGE-1")
        replayed = invoke("merge-machines", body, "operator", self.path, request_key="MERGE-1")
        self.assertEqual(first, replayed)
        again = invoke("merge-machines", body, "operator", self.path)
        self.assertTrue(again["already_merged"])
        self.assertEqual(again["merge"]["kept_reservation"], "RES-17")
        trail = self.call("bin-trace", {"bin": "BIN-HN"})["trail"]
        self.assertEqual([r["action"] for r in trail], ["received", "picked", "returned"])
        hill = self.call("stock-report", {"station": "HILL-BENCH", "sku": "N-FLAT-2"}, "viewer")
        self.assertEqual(hill["eligible_totals"], {"N-FLAT-2": 2})
        with self.assertRaises(BusinessError):
            invoke("merge-machines", {**body, "verify_note": "A different note under the same key"},
                   "operator", self.path, request_key="MERGE-1")

    def test_concurrent_pickup_after_merge_issues_one_kit(self):
        self.prepare()
        self.dup_ready()
        self.dup_reserved()
        self.merge()
        note = self.call("reservation-note", {"reservation": "RES-17"})
        props = {"reservation": "RES-17", "recipient_desk": "DESK-BANK",
                 "picks": [{"bin": p["bin"], "units": p["units"]} for p in note["picks"]]}

        def hand(item):
            reservation, receipt, desk = item
            try:
                body = {**props, "reservation": reservation, "signed_receipt": receipt,
                        "recipient_desk": desk}
                return self.call("handoff-kit", body, "operator")["handoff"]["signed_receipt"]
            except BusinessError:
                return "blocked"

        attempts = [("RES-17", "HAND-A", "DESK-BANK"), ("RES-17", "HAND-B", "DESK-BANK"),
                    ("RES-27", "HAND-C", "DESK-HILL")]
        with ThreadPoolExecutor(max_workers=3) as pool:
            replies = list(pool.map(hand, attempts))
        self.assertEqual(sorted(r for r in replies if r == "blocked"), ["blocked", "blocked"])
        self.assertEqual(sum(1 for r in replies if r.startswith("HAND-")), 1)
        done = self.call("reservation-note", {"reservation": "RES-17"})
        self.assertEqual(done["reservation"]["phase"], "transferred")
        self.assertIsNotNone(done["handoff"])

    def test_merged_number_rejects_new_work_but_stays_queryable(self):
        self.dup_ready()
        result = self.merge()
        self.assertEqual(result["surviving_status"], "ready")
        self.assertIsNone(result["merge"]["kept_reservation"])
        self.assertEqual(result["merge"]["keep_reason"]["decision"], "no_compliant_reservation")
        self.reject("recommend-kit", {"recommendation": "LOOK-27", "machine": self.DUP, "query": "cotton"},
                    role="viewer", code="merged_machine")
        self.reject("verify-interface", {"machine": self.DUP, "gauge_ticket": "GAUGE-LATE",
                                         "expected_revision": 1,
                                         **{k: v for k, v in self.call("machine-history",
                                                                       {"machine": self.DUP})
                                            ["measurements"][0].items()
                                            if k in {"needle_system", "min_shank", "max_shank",
                                                     "max_projection", "foot_mount", "max_foot_width"}}},
                    role="operator", code="merged_machine")
        old = self.call("machine-history", {"machine": self.DUP}, "viewer")
        self.assertEqual(old["merged_into"], MACHINE)
        self.assertEqual(old["measurements"][0]["revision"], 1)
        surviving = self.call("machine-history", {"machine": MACHINE}, "viewer")
        self.assertEqual(surviving["absorbed"], [self.DUP])
        self.assertEqual(self.shortlist()["machine"], MACHINE)
        note = self.call("merge-note", {"machine": self.DUP}, "viewer")
        self.assertEqual(note["merged_into"], MACHINE)
        self.assertEqual(note["merge"]["suspected"]["reasons"],
                         ["similar_donor_slip", "same_maker_stamp", "same_stated_model",
                          "matching_measurements"])
        self.assertEqual(note["merge"]["merged_by"], "operator")
        after = self.call("suspect-duplicates", {}, "viewer")
        self.assertEqual(after["suspected"], [])

    def test_merge_requires_repairman_and_a_real_pair(self):
        self.dup_ready()
        body = {"surviving": MACHINE, "retired": self.DUP, "verify_note": "Checked the same physical unit"}
        self.reject("merge-machines", body, role="viewer", status=403, code="forbidden")
        self.reject("merge-machines", body, role="admin", status=403, code="forbidden")
        self.reject("merge-machines", {**body, "verify_note": "x"}, role="operator", status=422)
        self.reject("merge-machines", {"surviving": MACHINE, "retired": MACHINE, "verify_note": "same"},
                    role="operator", status=422)
        self.reject("merge-machines", {"surviving": MACHINE, "retired": "MACHINE-99",
                                       "verify_note": "no such number"}, role="operator", status=404)
        self.merge()
        self.reject("merge-machines", {"surviving": self.DUP, "retired": MACHINE,
                                       "verify_note": "reverse direction"}, role="operator",
                    code="merge_conflict")
        self.intake("MACHINE-31", stamp="Other-1")
        self.reject("merge-machines", {"surviving": "MACHINE-31", "retired": self.DUP,
                                       "verify_note": "already merged elsewhere"}, role="operator",
                    code="merge_conflict")
