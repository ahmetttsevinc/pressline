"""Unit tests of the alarm rules and of alarm de-duplication."""

from __future__ import annotations

import json
from collections.abc import Callable

import pytest

from pressline.domain import alarms
from pressline.domain.models import (
    AlarmCandidate,
    AlarmCode,
    Product,
    RevolutionRecord,
    Severity,
)
from pressline.domain.spc import ControlLimits

RecordFactory = Callable[..., RevolutionRecord]


def codes(candidates: list[AlarmCandidate]) -> list[AlarmCode]:
    return [c.code for c in candidates]


def make_limits() -> ControlLimits:
    """Center 500 mg, sigma of the mean 1 mg."""
    return ControlLimits(
        n=36,
        subgroup_count=25,
        center=500.0,
        s_bar=5.9,
        c4=0.993,
        ucl_x=503.0,
        lcl_x=497.0,
        ucl_s=8.0,
        lcl_s=3.8,
        sigma_within=6.0,
        sigma_mean=1.0,
    )


def test_every_alarm_code_has_the_documented_severity() -> None:
    assert set(alarms.SEVERITY) == set(AlarmCode)
    high = {code for code, severity in alarms.SEVERITY.items() if severity is Severity.HIGH}
    assert high == {AlarmCode.WEIGHT_OUT_OF_SPEC, AlarmCode.FORCE_LIMIT, AlarmCode.SPC_RULE_1}
    assert alarms.SEVERITY[AlarmCode.DATA_GAP] is Severity.LOW


class TestTabletLimitAlarms:
    def test_nominal_revolution_raises_nothing(
        self, make_record: RecordFactory, product: Product
    ) -> None:
        assert alarms.tablet_limit_alarms(make_record(), product) == []

    def test_values_exactly_on_the_limits_are_in_spec(
        self, make_record: RecordFactory, product: Product
    ) -> None:
        record = make_record(
            weight={1: 475.0, 2: 525.0}, main_force={3: 10.0, 4: 30.0}, ejection={5: 600.0}
        )
        assert alarms.tablet_limit_alarms(record, product) == []

    def test_single_underweight_tablet_raises_a_station_alarm(
        self, make_record: RecordFactory, product: Product
    ) -> None:
        [alarm] = alarms.tablet_limit_alarms(
            make_record(revolution_id=812, weight={7: 470.25}), product
        )
        assert alarm.code is AlarmCode.WEIGHT_OUT_OF_SPEC
        assert alarm.severity is Severity.HIGH
        assert alarm.station == 7
        assert alarm.message == (
            "Tablet weight out of spec at station 7: 470.2 mg (limits 475 to 525 mg), "
            "revolution 812"
        )
        assert alarm.details == {
            "revolution_id": 812,
            "unit": "mg",
            "low": 475.0,
            "high": 525.0,
            "value": 470.25,
        }

    def test_up_to_three_stations_raise_one_alarm_each(
        self, make_record: RecordFactory, product: Product
    ) -> None:
        record = make_record(main_force={9: 31.0, 2: 9.5, 30: 35.0})
        candidates = alarms.tablet_limit_alarms(record, product)
        assert codes(candidates) == [AlarmCode.FORCE_LIMIT] * 3
        assert [c.station for c in candidates] == [2, 9, 30]

    def test_more_than_three_stations_raise_one_turret_wide_alarm(
        self, make_record: RecordFactory, product: Product
    ) -> None:
        record = make_record(weight={s: 530.0 + s for s in range(1, 13)})
        [alarm] = alarms.tablet_limit_alarms(record, product)
        assert alarm.code is AlarmCode.WEIGHT_OUT_OF_SPEC
        assert alarm.station is None
        assert alarm.details["stations"] == list(range(1, 13))
        assert alarm.details["min_value"] == 531.0
        assert alarm.details["max_value"] == 542.0
        assert "at 12 stations: 531.0 to 542.0 mg" in alarm.message

    def test_ejection_force_has_only_an_upper_limit(
        self, make_record: RecordFactory, product: Product
    ) -> None:
        record = make_record(ejection={4: 0.0, 12: 650.0})
        [alarm] = alarms.tablet_limit_alarms(record, product)
        assert alarm.code is AlarmCode.EJECTION_HIGH
        assert alarm.severity is Severity.MEDIUM
        assert alarm.station == 12
        assert "(limit 600 N)" in alarm.message

    def test_each_rule_is_evaluated_independently(
        self, make_record: RecordFactory, product: Product
    ) -> None:
        record = make_record(weight={1: 400.0}, main_force={1: 5.0}, ejection={1: 900.0})
        assert codes(alarms.tablet_limit_alarms(record, product)) == [
            AlarmCode.WEIGHT_OUT_OF_SPEC,
            AlarmCode.FORCE_LIMIT,
            AlarmCode.EJECTION_HIGH,
        ]

    def test_details_are_json_serialisable(
        self, make_record: RecordFactory, product: Product
    ) -> None:
        record = make_record(weight=dict.fromkeys(range(1, 20), 400.0), ejection={3: 700.0})
        for candidate in alarms.tablet_limit_alarms(record, product):
            json.dumps(candidate.details, allow_nan=False)


class TestSpcAlarms:
    def test_process_in_control_raises_nothing(self) -> None:
        means = [500.2, 499.7, 500.4, 499.9, 500.1, 499.6, 500.3, 499.8, 500.0]
        assert alarms.spc_alarms(means, make_limits(), revolution_id=60) == []

    def test_reports_every_rule_that_fires(self) -> None:
        means = [500.0] * 7 + [502.5, 503.5]
        candidates = alarms.spc_alarms(means, make_limits(), revolution_id=60)
        assert codes(candidates) == [AlarmCode.SPC_RULE_1, AlarmCode.SPC_RULE_5]
        assert [c.severity for c in candidates] == [Severity.HIGH, Severity.MEDIUM]
        assert all(c.station is None for c in candidates)
        assert candidates[0].message.startswith("Nelson rule 1:")
        assert "revolution 60, mean 503.50 mg" in candidates[0].message
        assert candidates[0].details["latest_mean"] == 503.5
        json.dumps(candidates[0].details, allow_nan=False)

    def test_trend_and_shift_rules(self) -> None:
        means = [500.1, 500.2, 500.3, 500.4, 500.5, 500.6, 500.7, 500.8, 500.9]
        candidates = alarms.spc_alarms(means, make_limits(), revolution_id=9)
        assert codes(candidates) == [AlarmCode.SPC_RULE_2, AlarmCode.SPC_RULE_3]

    def test_empty_history_raises_nothing(self) -> None:
        assert alarms.spc_alarms([], make_limits(), revolution_id=1) == []


class TestStationDeviationAlarms:
    def test_station_deviation_detects_punch_wear_after_window(self) -> None:
        # Punch wear at station 7: 10 % less main force than the other 35 stations.
        station_means = dict.fromkeys(range(1, 37), 20.0) | {7: 18.0}

        not_yet = alarms.station_deviation_alarms(station_means, revolution_count=9, window=10)
        [alarm] = alarms.station_deviation_alarms(station_means, revolution_count=10, window=10)

        assert not_yet == []
        assert alarm.code is AlarmCode.STATION_DEVIATION
        assert alarm.severity is Severity.MEDIUM
        assert alarm.station == 7
        assert alarm.details["deviation_pct"] == pytest.approx(-9.75, abs=0.01)
        assert alarm.message == (
            "Station 7 main force deviates -9.7 % from the turret mean "
            "(18.00 kN vs 19.94 kN over the last 10 revolutions)"
        )
        json.dumps(alarm.details, allow_nan=False)

    def test_uniform_turret_raises_nothing(self) -> None:
        station_means = {s: 20.0 + 0.01 * s for s in range(1, 37)}
        assert alarms.station_deviation_alarms(station_means, revolution_count=50) == []

    def test_threshold_is_configurable(self) -> None:
        station_means = dict.fromkeys(range(1, 37), 20.0) | {12: 20.8}
        assert alarms.station_deviation_alarms(station_means, revolution_count=10) == []
        [alarm] = alarms.station_deviation_alarms(
            station_means, revolution_count=10, threshold_pct=3.0
        )
        assert alarm.station == 12


class TestDataGapAlarm:
    @pytest.mark.parametrize(
        ("last_seen", "revolution_id"),
        [(None, 50), (49, 50), (50, 50), (60, 50)],
        ids=["first-revolution", "consecutive", "duplicate", "out-of-order"],
    )
    def test_no_gap(self, last_seen: int | None, revolution_id: int) -> None:
        assert alarms.data_gap_alarm(last_seen, revolution_id) is None

    def test_single_missing_revolution(self) -> None:
        alarm = alarms.data_gap_alarm(10, 12)
        assert alarm is not None
        assert alarm.message == "Data gap: revolution 11 is missing (1 in total)"

    def test_reports_missing_range(self) -> None:
        alarm = alarms.data_gap_alarm(10, 15)
        assert alarm is not None
        assert alarm.code is AlarmCode.DATA_GAP
        assert alarm.severity is Severity.LOW
        assert alarm.station is None
        assert alarm.details == {"first_missing": 11, "last_missing": 14, "missing_count": 4}
        assert alarm.message == "Data gap: revolutions 11 to 14 are missing (4 in total)"

    def test_jump_larger_than_max_gap_is_a_counter_discontinuity(self) -> None:
        assert alarms.data_gap_alarm(10, 16, max_gap=5) is not None
        assert alarms.data_gap_alarm(10, 17, max_gap=5) is None


class TestDeduplicate:
    def candidate(self, code: AlarmCode, station: int | None) -> AlarmCandidate:
        return AlarmCandidate(
            code=code, severity=alarms.SEVERITY[code], message=str(code), station=station
        )

    def test_alarm_not_reraised_while_open(self) -> None:
        open_keys = {(AlarmCode.WEIGHT_OUT_OF_SPEC, 7)}
        same = self.candidate(AlarmCode.WEIGHT_OUT_OF_SPEC, 7)
        other_station = self.candidate(AlarmCode.WEIGHT_OUT_OF_SPEC, 8)
        other_code = self.candidate(AlarmCode.FORCE_LIMIT, 7)
        turret_wide = self.candidate(AlarmCode.WEIGHT_OUT_OF_SPEC, None)

        kept = alarms.deduplicate([same, other_station, other_code, turret_wide], open_keys)

        assert kept == [other_station, other_code, turret_wide]

    def test_alarm_is_raised_again_once_acknowledged(self) -> None:
        same = self.candidate(AlarmCode.WEIGHT_OUT_OF_SPEC, 7)
        assert alarms.deduplicate([same], open_keys=set()) == [same]

    def test_repeated_key_within_one_evaluation_is_raised_once(self) -> None:
        first = self.candidate(AlarmCode.DATA_GAP, None)
        second = self.candidate(AlarmCode.DATA_GAP, None)
        assert alarms.deduplicate([first, second], open_keys=set()) == [first]

    def test_open_keys_are_not_modified(self) -> None:
        open_keys: set[alarms.AlarmKey] = set()
        alarms.deduplicate([self.candidate(AlarmCode.SPC_RULE_1, None)], open_keys)
        assert open_keys == set()
