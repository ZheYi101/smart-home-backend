"""按指导书逐项核对 F5 舒适范围、1°C 滞回与 E1 的进入和退出边界。"""
import unittest

from app.domain.devices import DeviceSnapshot, utc_now
from app.domain.environment import EnvironmentSample, RoomAutomation
from app.policy import adaptive
from app.policy.temperature import calculate_target, decide_power, normalize_strategy


class PolicyThresholds(unittest.TestCase):
    def test_summer_and_winter_targets_are_dynamic_and_clamped(self):
        for season, indoor, outdoor, humidity, settings, expected in [
            ("summer", 27, 31, 60, {}, 26),
            ("summer", 32, 37, 76, {}, 25),
            ("summer", 32, 30, 82, {"coolTargetC": 24}, 24),
            ("summer", 27, 37, 60, {"coolTargetC": 28}, 28),
            ("winter", 15, 6, 55, {}, 21),
            ("winter", 18, -5, 55, {}, 19),
            ("winter", 12, 3, 55, {"heatTargetC": 22}, 22),
            ("winter", 20, -5, 55, {"heatTargetC": 18}, 18),
        ]:
            with self.subTest(season=season, expected=expected):
                result = calculate_target(season, indoor, outdoor, humidity, utc_now(), settings)
                self.assertTrue(result.controllable)
                self.assertEqual(result.mode, "cool" if season == "summer" else "heat")
                self.assertEqual(result.target_c, expected)
                self.assertIn("作为本次依据", result.reasons[-1])

    def test_ventilation_missing_input_and_invalid_strategy_do_not_start_a_session(self):
        for season, humidity, message in [("transition", 82, "自然通风"), ("winter", None, "缺少湿度")]:
            result = calculate_target(season, 21, 19, humidity, utc_now())
            self.assertFalse(result.controllable)
            self.assertIsNone(result.target_c)
            self.assertIn(message, result.reasons[-1])
        for bad in [{"coolTargetC": 23.9}, {"heatTargetC": 22.1}, {"freshnessMinutes": False}]:
            with self.assertRaises(ValueError):
                normalize_strategy(bad)

    def test_one_degree_deadband_does_not_round_half_degree_targets_in_reasons(self):
        for mode, target, direction in [("cool", 25.5, 1), ("heat", 20.5, -1)]:
            self.assertEqual(decide_power(mode, target, target + direction, False).action, "turn_on")
            self.assertEqual(decide_power(mode, target, target, True).action, "turn_off")
            for power in (True, False):
                result = decide_power(mode, target, target + direction * .5, power)
                self.assertEqual(result.action, "keep")
                self.assertEqual(result.desired_power, power)
                self.assertIn(str(target), result.reason)

    def test_light_and_humidity_boundaries_are_independent_and_restore_only_managed_loads(self):
        settings = RoomAutomation(enabled=True, light_below_lux=100, dry_at_percent=75)
        sample = EnvironmentSample(room_id="r", occupied=True, observed_at=utc_now(), source="simulation")
        light = DeviceSnapshot(device_id="d", item_id="i", floor_id="f", room_id="r", version=1,
                               type_id="builtin.light", name="灯", online=True, updated_at=utc_now(),
                               values={"power": True, "brightness": 0})
        ac = light.model_copy(update={"type_id": "builtin.air_conditioner", "values": {"mode": "dry", "power": True}})

        def actions(device, lux, humidity, occupied=True, managed=True):
            current = sample.model_copy(update={
                "illuminance_lux": lux, "humidity_percent": humidity, "occupied": occupied,
            })
            return adaptive.decide(current, device, settings, managed=managed)[1]

        self.assertEqual(actions(light, 99, 75), [("brightness", 50), ("power", True)])
        self.assertEqual(actions(light, 100, 75), [])
        self.assertEqual(actions(light, 149, 70), [])
        self.assertEqual(actions(light, 150, 70), [("power", False)])
        self.assertEqual(actions(light, 800, 55, managed=False), [])
        self.assertEqual(actions(ac, 150, 75), [("mode", "dry"), ("power", True)])
        self.assertEqual(actions(ac, 99, 71), [])
        self.assertEqual(actions(ac, 99, 70), [("power", False)])
        self.assertEqual(actions(ac, 99, 45, managed=False), [])
        for device in (light, ac):
            self.assertEqual(actions(device, 10, 95, occupied=False), [("power", False)])
            self.assertEqual(actions(device, 10, 95, occupied=None), [])
