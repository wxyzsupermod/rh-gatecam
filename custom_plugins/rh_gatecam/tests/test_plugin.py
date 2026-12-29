"""Exercise the RH adapter against the documented public API shape."""
import copy
import importlib.util
import pathlib
import sys
import types
import unittest
from unittest.mock import Mock, patch

root = pathlib.Path(__file__).parents[1]
events = "RACE_STAGE RACE_START RACE_STOP LAPS_CLEAR LAPS_DISCARD LAPS_SAVE RACE_LAP_RECORDED SHUTDOWN".split()
stubs = {
    "gevent": types.SimpleNamespace(spawn=Mock(), sleep=Mock()),
    "requests": types.SimpleNamespace(get=Mock(), post=Mock()),
    "Database": types.SimpleNamespace(LapSource=types.SimpleNamespace(REALTIME=0)),
    "RHUI": types.SimpleNamespace(UIField=Mock(), UIFieldType=types.SimpleNamespace(CHECKBOX=1, TEXT=2, NUMBER=3)),
    "eventmanager": types.SimpleNamespace(Evt=types.SimpleNamespace(**{e:e for e in events})),
}
spec = importlib.util.spec_from_file_location("rh_gatecam_test", root / "__init__.py",
                                            submodule_search_locations=[str(root)])
plugin = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = plugin
with patch.dict(sys.modules, stubs):
    spec.loader.exec_module(plugin)


class Race:
    start_time_internal = 100.0
    status = 1
    pilots = {0: 1}

    def __init__(self):
        self.records = [[]]

    @property
    def laps_raw(self):
        return copy.deepcopy(self.records)

    def laps_replace(self, seat, records):
        self.records[seat] = records

    def lap_insert(self, seat, stamp, peak=None):
        self.records[seat].append(dict(lap_time_stamp=stamp, lap_time=stamp, peak_rssi=peak, source=2, deleted=False))


class PluginTest(unittest.TestCase):
    def setUp(self):
        self.options = {"gatecam_enabled": True, "gatecam_url": "http://phone:18095"}
        self.api = types.SimpleNamespace(
            race=Race(), ui=Mock(), fields=Mock(), events=Mock(),
            db=types.SimpleNamespace(option=lambda key, default=False:self.options.get(key, default)))
        self.p = plugin.GateCamPlugin(self.api)
        self.p.epoch = 100.0
        self.p.floor = 100.0
        self.p.stream = "phone1"
        self.p.url = "http://phone:18095"
        self.p.offset = -1000.0
        self.p.sync_at = 110.0
        self.p.best_rtt = 0.02
        self.response = dict(streamId="phone1", sensorNowUs=1112010000, ready=True, reason="",
                             crossings=[], coverage=[dict(startUs=1109000000, endUs=1111000000)])
        self.get = Mock(return_value=types.SimpleNamespace(raise_for_status=lambda:None, json=lambda:self.response))

    def poll(self):
        with patch.object(plugin, "monotonic", side_effect=[112.0, 112.02]), patch.object(plugin.requests, "get", self.get):
            self.p.poll_once()

    def lap(self, stamp):
        self.api.race.records[0].append(dict(lap_time_stamp=stamp, lap_time=stamp, deleted=False, source=0))
        self.p.on_lap(dict(node_index=0, lap=types.SimpleNamespace(lap_time_stamp=stamp, source=0)))

    def test_heat_refresh_defaults_to_two_seconds(self):
        plugin.gevent.spawn.reset_mock()
        self.p.prepare_heat()
        plugin.gevent.spawn.assert_called_once_with(self.p.refresh_background, 2)

    def test_repeated_connection_errors_are_not_announced_again(self):
        self.p.poll_once = Mock(side_effect=[
            ValueError("ConnectTimeoutError(<HTTPConnection at 0x123ab>, timed out)"),
            ValueError("ConnectTimeoutError(<HTTPConnection at 0x456cd>, timed out)")])
        def stop_after_two(_seconds):
            if self.p.poll_once.call_count == 2:
                self.p.running = False
        with patch.object(plugin.gevent, 'sleep', side_effect=stop_after_two):
            self.p.poll_loop()
        self.api.ui.message_notify.assert_called_once()

    def test_heat_refresh_can_be_disabled(self):
        self.options['gatecam_refresh'] = 0
        plugin.gevent.spawn.reset_mock()
        self.p.prepare_heat()
        plugin.gevent.spawn.assert_not_called()

    def test_refresh_preserves_existing_background(self):
        plugin.requests.post.reset_mock()
        self.p.refresh_background(3)
        plugin.requests.post.assert_called_once_with('http://phone:18095/v1/gatecam/calibrate',
            json={'full': False, 'seconds': 3}, timeout=(0.4, 2))

    def test_removes_unconfirmed_lap_and_says_no_once(self):
        self.lap(10000)
        self.poll()
        self.assertTrue(self.api.race.records[0][0]["deleted"])
        self.api.ui.message_speak.assert_called_once_with("No")
        self.poll()
        self.api.ui.message_speak.assert_called_once()

    def test_confirms_using_phone_clock_offset(self):
        self.lap(10000)
        self.response["crossings"] = [dict(id=1, sensorUs=1110000000)]
        self.poll()
        self.assertFalse(self.api.race.records[0][0]["deleted"])
        self.api.ui.message_speak.assert_not_called()

    def test_camera_unavailable_never_removes(self):
        self.lap(10000)
        self.response["ready"] = False
        self.poll()
        self.assertFalse(self.api.race.records[0][0]["deleted"])

    def test_calibration_countdown_is_one_notice_then_ready(self):
        self.lap(10000)
        self.response['ready'] = False
        for reason in ['Settle phone: 5s', 'Settle phone: 1s',
                       'Learning background: 30s; keep gate empty, lights running',
                       'Learning background: 26s; keep gate empty, lights running',
                       'Learning background: 1s; keep gate empty, lights running']:
            self.response['reason'] = reason
            self.poll()
        self.api.ui.message_notify.assert_called_once()
        self.assertFalse(self.api.race.records[0][0]['deleted'])
        self.response['ready'] = True
        self.response['coverage'] = []
        self.poll()
        self.poll()
        self.assertEqual(self.api.ui.message_notify.call_count, 2)
        self.assertIn('Camera ready', self.api.ui.message_notify.call_args.args[0])

    def test_movement_notice_is_not_repeated(self):
        self.response['ready'] = False
        self.response['reason'] = 'Phone movement detected; hold still for calibration and scanning'
        self.poll()
        self.poll()
        self.api.ui.message_notify.assert_called_once()

    def test_race_restart_during_request_discards_response(self):
        self.lap(10000)
        self.get.side_effect = lambda *a, **k: (self.p.reset(), types.SimpleNamespace(
            raise_for_status=lambda:None, json=lambda:self.response))[1]
        with patch.object(plugin, "monotonic", return_value=112.0), patch.object(plugin.requests, "get", self.get):
            self.p.poll_once()
        self.assertFalse(self.api.race.records[0][0]["deleted"])

    def test_recovery_inserts_peak_timestamp(self):
        self.response["crossings"] = [dict(id=1, sensorUs=1110000000)]
        self.p.samples[0].extend((110+i*0.02, 100-min(60,abs(i)*5)) for i in range(-30,31))
        self.poll()
        self.assertEqual(len(self.api.race.records[0]), 1)
        self.assertAlmostEqual(self.api.race.records[0][0]["lap_time_stamp"], 10000)
        self.poll()
        self.assertEqual(len(self.api.race.records[0]), 1)

    def test_missing_active_pilot_samples_blocks_recovery(self):
        self.api.race.pilots = {0: 1, 1: 2}
        self.response["crossings"] = [dict(id=1, sensorUs=1110000000)]
        self.p.samples[0].extend((110+i*0.02, 100-min(60,abs(i)*5)) for i in range(-30,31))
        self.poll()
        self.assertEqual(self.api.race.records[0], [])

    def test_late_other_pilot_lap_blocks_insertion(self):
        self.api.race.pilots = {0: 1, 1: 2}
        self.api.race.records.append([dict(lap_time_stamp=10100, deleted=False)])
        self.p.apply(plugin.Reconciler().step(12.1, [(1,10)], [], [],
            {0: [(10+i*.02,100-min(60,abs(i)*5)) for i in range(-30,31)]})[0], 0)
        self.assertEqual(self.api.race.records[0], [])

    def test_stop_never_modifies_laps(self):
        self.lap(10000)
        self.api.race.status = 2
        self.poll()
        self.assertFalse(self.api.race.records[0][0]["deleted"])

    def test_stop_grace_finishes_pending_verification(self):
        self.lap(10000)
        self.p.stop_at = 111.0
        self.api.race.status = 2
        self.poll()
        self.assertTrue(self.api.race.records[0][0]["deleted"])

    def test_post_stop_flights_are_not_recovered(self):
        self.p.stop_at = 109.0
        self.api.race.status = 2
        self.response["crossings"] = [dict(id=1, sensorUs=1110000000)]
        self.p.samples[0].extend((110+i*0.02,100-min(60,abs(i)*5)) for i in range(-30,31))
        self.poll()
        self.assertEqual(self.api.race.records[0], [])

    def test_delete_recalculates_following_lap(self):
        self.lap(10000)
        self.lap(15000)
        self.poll()
        self.assertEqual(self.api.race.records[0][1]["lap_time"], 15000)


if __name__ == "__main__":
    unittest.main()
