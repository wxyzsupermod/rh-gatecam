import importlib.util
import pathlib
import sys
import unittest

path = pathlib.Path(__file__).parents[1] / "reconcile.py"
spec = importlib.util.spec_from_file_location("gatecam_reconcile", path)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
Reconciler = module.Reconciler


def trace(peak=100, center=10):
    return [(round(center+i*0.02, 4), peak- min(60, abs(i)*5)) for i in range(-30, 31)]


class ReconcileTest(unittest.TestCase):
    def test_verifies_once(self):
        core = Reconciler()
        args = (12.1, [(1, 10)], [(9, 11)], [(0, 10.1, True, False)], {})
        self.assertEqual([d.kind for d in core.step(*args)], ["verified"])
        self.assertEqual(core.step(*args), [])

    def test_removal_requires_coverage_and_grace(self):
        core = Reconciler()
        laps = [(0, 10, True, False)]
        self.assertEqual(core.step(11, [], [(9, 11)], laps, {}), [])
        self.assertEqual(core.step(12.1, [], [(9, 10), (10.1, 11)], laps, {}), [])
        self.assertEqual([d.kind for d in core.step(12.2, [], [(9, 11)], laps, {})], ["remove"])

    def test_outage_becomes_review(self):
        self.assertEqual(Reconciler().step(19, [], [], [(0, 10, True, False)], {})[0].kind, "review")

    def test_recovers_at_peak_once(self):
        core = Reconciler()
        samples = {0: trace(100, 10.04), 1: [(t, 25) for t, _ in trace()]}
        args = (12.1, [(1, 10)], [(9, 11)], [], samples)
        result = core.step(*args)
        self.assertEqual([(d.kind, d.seat) for d in result], [("add", 0)])
        self.assertAlmostEqual(result[0].timestamp, 10.04)
        self.assertEqual(result[0].peak, 100)
        self.assertEqual(core.step(*args), [])

    def test_two_plausible_pilots_even_with_large_strength_difference(self):
        result = Reconciler().step(12.1, [(1, 10)], [], [], {0: trace(140), 1: trace(70)})
        self.assertEqual(result[0].kind, "review")

    def test_missing_competing_trace_does_not_award_other_pilot(self):
        for other in ([], trace()[20:], [(t, float('nan')) for t, _ in trace()]):
            result = Reconciler().step(12.1, [(1, 10)], [], [], {0: trace(), 1: other})
            self.assertEqual(result[0].kind, "review")

    def test_strong_flat_competing_signal_blocks_recovery(self):
        result = Reconciler().step(12.1, [(1, 10)], [], [],
                                  {0: trace(), 1: [(t, 110) for t, _ in trace()]})
        self.assertEqual(result[0].kind, "review")

    def test_signal_must_fall_after_pass(self):
        samples = {0: [(t, r if t <= 10 else 100) for t, r in trace()]}
        self.assertEqual(Reconciler().step(12.1, [(1, 10)], [], [], samples)[0].kind, "review")

    def test_existing_pilots_lap_never_awards_another_pilot(self):
        result = Reconciler().step(12.1, [(1, 10)], [], [(0, 10.1, True, False)], {1: trace()})
        self.assertNotIn("add", [d.kind for d in result])

    def test_recent_lap_does_not_redirect_peak_to_other_pilot(self):
        result = Reconciler().step(12.1, [(1, 10)], [], [(0, 9, False, False)],
                                  {0: trace(120), 1: trace(70)})
        self.assertEqual(result[0].kind, "review")

    def test_ambiguous_rssi(self):
        result = Reconciler().step(12.1, [(1, 10)], [], [], {0: trace(100), 1: trace(98)})
        self.assertEqual(result[0].kind, "review")

    def test_flat_or_incomplete_rssi(self):
        for samples in ({0: [(t,100) for t, _ in trace()]}, {0: trace()[20:]}):
            self.assertEqual(Reconciler().step(12.1, [(1,10)], [], [], samples)[0].kind, "review")

    def test_one_crossing_cannot_verify_two_laps(self):
        result = Reconciler().step(12.1, [(1,10)], [(9,11)],
                                  [(0,10,True,False),(1,10.1,True,False)], {})
        self.assertEqual([d.kind for d in result], ["review", "review"])

    def test_manual_deleted_and_minimum_spacing(self):
        for lap in ((0,10,False,False),(0,10,False,True),(0,9,False,False)):
            result = Reconciler().step(12.1, [(1,10)], [(9,11)], [lap], {0:trace()})
            self.assertNotIn("add", [d.kind for d in result])
            self.assertNotIn("remove", [d.kind for d in result])

    def test_two_camera_crossings_do_not_reuse_peak(self):
        result = Reconciler().step(12.5, [(1,10),(2,10.2)], [(9,11)], [], {0:trace()})
        self.assertEqual([d.kind for d in result], ["review", "review"])

    def test_fresh_race_can_reuse_camera_id(self):
        args = (12.1, [(1,10)], [(9,11)], [], {0:trace()})
        self.assertEqual(Reconciler().step(*args)[0].kind, "add")
        self.assertEqual(Reconciler().step(*args)[0].kind, "add")


if __name__ == "__main__":
    unittest.main()
