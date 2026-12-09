from __future__ import annotations

from datetime import UTC, datetime

from tests.conftest import load_fixture
from yellow_sleeper.analyze.pipelines import (
    analyze_trade_pipeline,
    get_player_value_output,
    league_power_map_output,
    list_my_picks_output,
)
from yellow_sleeper.analyze.value import (
    match_fantasycalc_pick,
    match_fantasycalc_pick_bands,
    pick_records_by_name,
    pick_value_source,
    resolve_pick_value,
)
from yellow_sleeper.config import DynamicPolicy
from yellow_sleeper.models import DataStatus, Pick

_VALUES_TS = datetime(2024, 1, 15, 12, 0, tzinfo=UTC)
_2028_SECOND_BAND_NOTE = (
    "2028 2nd FantasyCalc band range low=700 high=1800 "
    "(Early=1800, Mid=1100, Late=700); "
    "single-number omitted (no generic row, no slot picked)."
)


def _pick(season: int, round_number: int, orig: int = 11) -> Pick:
    return Pick(
        pick_token=f"pick_{season}_r{round_number}_orig{orig}",
        display_name=f"{season} round {round_number}",
        season=season,
        round=round_number,
        original_owner_roster_id=orig,
        original_owner_name="Casey",
        current_owner_roster_id=11,
        origin="native",
    )


def _values() -> list:
    return load_fixture("fantasycalc/values_current.json")


def _players() -> dict:
    return load_fixture("sleeper/players_nfl.json")


def _trade(
    snapshot: dict,
    send: list[str],
    receive: list[str],
    values: list | None = None,
):
    return analyze_trade_pipeline(
        my_send=send,
        my_receive=receive,
        policy=DynamicPolicy(),
        snapshot=snapshot,
        players=_players(),
        values=_values() if values is None else values,
        sleeper_username="casey",
        league_format="14-team SF PPR 0.5 TEP",
        values_timestamp=_VALUES_TS,
    )


def _with_known_slot(snapshot: dict, season: int) -> dict:
    extra = [
        draft
        for draft in load_fixture("sleeper/draft_order_known_slot.json")
        if int(draft["season"]) == season
    ]
    assert extra, f"missing synthetic draft order for {season}"
    return {**snapshot, "drafts": [*snapshot["drafts"], *extra]}


def _without_draft_order(snapshot: dict) -> dict:
    return {**snapshot, "drafts": []}


def _draft_for(snapshot: dict, season: int) -> dict:
    return next(draft for draft in snapshot["drafts"] if int(draft["season"]) == season)


def _assigned_pick(draft: dict, *, round_number: int, roster_id: int) -> dict:
    return next(
        pick
        for pick in draft["picks"]
        if pick["round"] == round_number and pick["roster_id"] == roster_id
    )


def _pick_asset(result, token_prefix: str) -> dict:
    assert result.value_math is not None
    return next(
        asset
        for asset in result.value_math.per_asset
        if str(asset["asset"]).startswith(token_prefix)
    )


def _band_explanation(result) -> str:
    return " ".join(
        note.explanation or ""
        for note in result.source_notes
        if note.field == "pick_band_range"
    )


def _drop_band_labels(values: list, pick_name: str, labels: frozenset[str]) -> list:
    banned = {f"{pick_name} ({label})" for label in labels}
    return [row for row in values if row["player"]["name"] not in banned]


def _drop_pick_prefix(values: list, prefix: str) -> list:
    return [
        row
        for row in values
        if not (
            row["player"]["position"] == "PICK"
            and str(row["player"]["name"]).startswith(prefix)
        )
    ]


def _replace_pick_value(values: list, name: str, value: float) -> list:
    replaced = False
    updated: list = []
    for row in values:
        if row["player"]["name"] == name and row["player"]["position"] == "PICK":
            updated.append({**row, "value": value})
            replaced = True
        else:
            updated.append(row)
    assert replaced, name
    return updated


def _pick_row(row_id: int, name: str, value: float) -> dict:
    return {
        "player": {
            "id": row_id,
            "name": name,
            "sleeperId": None,
            "position": "PICK",
        },
        "value": value,
        "overallRank": 1,
        "positionRank": 1,
        "redraftValue": None,
        "trend30Day": None,
    }


def test_generic_pick_row_beats_static_table_and_ignores_bands() -> None:
    pick_index = pick_records_by_name(load_fixture("fantasycalc/values_current.json"))
    first = _pick(2027, 1)
    matched = match_fantasycalc_pick(first, pick_index)
    assert matched is not None
    assert matched.player.name == "2027 1st"
    assert matched.value == 4100
    source = pick_value_source(1, pick=first, pick_index=pick_index)
    assert source.source == "fantasycalc"
    assert source.value == 4100
    assert pick_index["2027 1st (early)"].value == 4500


def test_missing_pick_row_falls_back_to_labeled_static_table() -> None:
    pick_index = pick_records_by_name(load_fixture("fantasycalc/values_current.json"))
    fourth = _pick(2027, 4)
    source = pick_value_source(4, pick=fourth, pick_index=pick_index)
    assert source.source == "config_pick_table"
    assert source.value == 300.0
    empty = pick_value_source(1, pick=_pick(2027, 1), pick_index={})
    assert empty.source == "config_pick_table"
    assert empty.value == 3000.0


def test_band_rows_without_generic_are_a_range_not_a_slot() -> None:
    pick_index = pick_records_by_name(load_fixture("fantasycalc/values_current.json"))
    second = _pick(2028, 2)
    assert match_fantasycalc_pick(second, pick_index) is None
    bands = match_fantasycalc_pick_bands(second, pick_index)
    assert bands is not None
    assert bands.low == 700
    assert bands.high == 1800
    assert bands.bands == (("Early", 1800.0), ("Mid", 1100.0), ("Late", 700.0))
    resolved = resolve_pick_value(2, pick=second, pick_index=pick_index)
    assert resolved.source.source == "fantasycalc"
    assert resolved.source.value is None
    note = resolved.band_range.explanation(second) if resolved.band_range else ""
    assert "low=700" in note
    assert "high=1800" in note
    assert "Early=1800" in note
    assert "Mid=1100" in note
    assert "Late=700" in note
    assert "1200" not in note


def test_generic_row_still_wins_when_bands_also_exist() -> None:
    pick_index = pick_records_by_name(load_fixture("fantasycalc/values_current.json"))
    first = _pick(2027, 1)
    resolved = resolve_pick_value(1, pick=first, pick_index=pick_index)
    assert resolved.source.value == 4100
    assert resolved.band_range is None
    assert match_fantasycalc_pick_bands(first, pick_index) is not None


def test_trade_pick_uses_fantasycalc_generic_row(sleeper_snapshot: dict) -> None:
    result = analyze_trade_pipeline(
        my_send=["2027 1st (via Mike Johnson)"],
        my_receive=["Jaylen Wright"],
        policy=DynamicPolicy(),
        snapshot=sleeper_snapshot,
        players=load_fixture("sleeper/players_nfl.json"),
        values=load_fixture("fantasycalc/values_current.json"),
        sleeper_username="casey",
        league_format="14-team SF PPR 0.5 TEP",
        values_timestamp=datetime(2024, 1, 15, 12, 0, tzinfo=UTC),
    )
    assert result.value_math is not None
    pick_asset = next(
        asset
        for asset in result.value_math.per_asset
        if str(asset["asset"]).startswith("pick_2027_r1_")
    )
    assert pick_asset["value"] == 4100
    assert pick_asset["sources"][0].source == "fantasycalc"
    notes = " ".join(note.explanation or "" for note in result.source_notes)
    assert "PICK rows" in notes
    assert "fallback" in notes.lower()


def test_unsupported_format_does_not_use_mismatched_board() -> None:
    result = get_player_value_output(
        player="Drake London",
        players=load_fixture("sleeper/players_nfl.json"),
        values=load_fixture("fantasycalc/values_current.json"),
        league_format="16-team SF PPR 0.5 TEP",
    )
    assert result.value is None
    assert result.data_status == DataStatus.PARTIAL
    explanation = result.source_notes[0].explanation or ""
    assert "not fetched" in explanation.lower()
    assert "16-team" in explanation or "numTeams" in explanation


def test_power_map_pick_total_uses_provider_rows(sleeper_snapshot: dict) -> None:
    values = load_fixture("fantasycalc/values_current.json")
    players_only = [row for row in values if row["player"]["position"] != "PICK"]
    with_picks = league_power_map_output(
        snapshot=sleeper_snapshot,
        players=load_fixture("sleeper/players_nfl.json"),
        values=values,
        include_pick_value=True,
        league_format="14-team SF PPR 0.5 TEP",
    )
    without_picks = league_power_map_output(
        snapshot=sleeper_snapshot,
        players=load_fixture("sleeper/players_nfl.json"),
        values=players_only,
        include_pick_value=True,
        league_format="14-team SF PPR 0.5 TEP",
    )
    casey_with = next(team for team in with_picks.teams if team.username == "casey")
    casey_without = next(team for team in without_picks.teams if team.username == "casey")
    assert casey_with.pick_total is not None
    assert casey_without.pick_total is not None
    assert casey_with.pick_total != casey_without.pick_total


def test_trade_band_only_pick_is_partial_range_not_static_slot(
    sleeper_snapshot: dict,
) -> None:
    result = analyze_trade_pipeline(
        my_send=["2028 2nd"],
        my_receive=["Jaylen Wright"],
        policy=DynamicPolicy(),
        snapshot=sleeper_snapshot,
        players=load_fixture("sleeper/players_nfl.json"),
        values=load_fixture("fantasycalc/values_current.json"),
        sleeper_username="casey",
        league_format="14-team SF PPR 0.5 TEP",
        values_timestamp=datetime(2024, 1, 15, 12, 0, tzinfo=UTC),
    )
    assert result.value_math is not None
    pick_asset = next(
        asset
        for asset in result.value_math.per_asset
        if str(asset["asset"]).startswith("pick_2028_r2_")
    )
    assert pick_asset["value"] is None
    assert pick_asset["sources"][0].source == "fantasycalc"
    assert pick_asset["sources"][0].value is None
    assert result.data_status == DataStatus.PARTIAL
    notes = " ".join(note.explanation or "" for note in result.source_notes)
    assert "low=700" in notes
    assert "high=1800" in notes
    assert "Early=1800" in notes
    assert "Mid=1100" in notes
    assert "Late=700" in notes
    assert "no slot picked" in notes
    assert result.value_math.send_total == 0
    assert result.value_math.receive_total == 4500
    flag_reasons = " ".join(flag.reason for flag in result.policy_flags)
    assert "low=700" in flag_reasons


def test_power_map_band_only_pick_does_not_add_static_slot(sleeper_snapshot: dict) -> None:
    values = load_fixture("fantasycalc/values_current.json")
    without_2028_second_bands = [
        row
        for row in values
        if not str(row["player"]["name"]).startswith("2028 2nd (")
    ]
    with_bands = league_power_map_output(
        snapshot=sleeper_snapshot,
        players=load_fixture("sleeper/players_nfl.json"),
        values=values,
        include_pick_value=True,
        league_format="14-team SF PPR 0.5 TEP",
    )
    without_bands = league_power_map_output(
        snapshot=sleeper_snapshot,
        players=load_fixture("sleeper/players_nfl.json"),
        values=without_2028_second_bands,
        include_pick_value=True,
        league_format="14-team SF PPR 0.5 TEP",
    )
    casey_with = next(team for team in with_bands.teams if team.username == "casey")
    casey_without = next(team for team in without_bands.teams if team.username == "casey")
    assert casey_with.pick_total is not None
    assert casey_without.pick_total is not None
    # Band-only 2028 2nd must not contribute static R2=1200.
    assert casey_with.pick_total == casey_without.pick_total - 1200
    assert with_bands.data_status == DataStatus.PARTIAL
    notes = " ".join(note.explanation or "" for note in with_bands.source_notes)
    assert "low=700" in notes
    assert "Early=1800" in notes


def test_trade_generic_first_ignores_same_season_slot(sleeper_snapshot: dict) -> None:
    snapshot = _with_known_slot(sleeper_snapshot, 2027)
    draft = _draft_for(snapshot, 2027)
    roster = next(item for item in snapshot["rosters"] if item["roster_id"] == 3)
    assert roster["owner_id"] == "u3"
    assert draft["draft_order"]["u11"] == 1
    assert draft["draft_order"]["u3"] == 2
    assert draft["draft_order"][roster["owner_id"]] != roster["roster_id"]
    assigned = _assigned_pick(draft, round_number=1, roster_id=3)
    assert assigned["draft_slot"] == 2
    assert assigned["pick_no"] == 2
    values = _values()
    names = {row["player"]["name"] for row in values}
    assert {
        "2027 1st",
        "2027 1st (Early)",
        "2027 1st (Mid)",
        "2027 1st (Late)",
    } <= names
    result = _trade(snapshot, ["2027 1st (via Mike Johnson)"], ["Jaylen Wright"], values)
    asset = _pick_asset(result, "pick_2027_r1_orig3")
    assert result.value_math is not None
    assert asset["value"] == 4100
    assert asset["sources"][0].source == "fantasycalc"
    assert result.value_math.send_total == 4100
    assert _band_explanation(result) == ""
    assert result.schema_version == "1.0"


def test_trade_band_only_pick_ignores_known_slot(sleeper_snapshot: dict) -> None:
    snapshot = _with_known_slot(sleeper_snapshot, 2028)
    draft = _draft_for(snapshot, 2028)
    roster = next(item for item in snapshot["rosters"] if item["roster_id"] == 11)
    assert roster["owner_id"] == "u11"
    assert draft["draft_order"]["u11"] == 1
    assert draft["draft_order"]["u3"] == 2
    assert draft["draft_order"][roster["owner_id"]] != roster["roster_id"]
    assigned = _assigned_pick(draft, round_number=2, roster_id=11)
    assert assigned["draft_slot"] == 1
    assert assigned["draft_slot"] != assigned["roster_id"]
    assert assigned["pick_no"] == 15
    assert assigned["pick_no"] != assigned["roster_id"]
    result = _trade(snapshot, ["2028 2nd"], ["Jaylen Wright"])
    asset = _pick_asset(result, "pick_2028_r2_orig11")
    assert result.value_math is not None
    assert asset["value"] is None
    assert asset["sources"][0].source == "fantasycalc"
    assert asset["sources"][0].value is None
    assert result.value_math.send_total == 0
    assert result.value_math.receive_total == 4500
    band = _band_explanation(result)
    assert band == _2028_SECOND_BAND_NOTE
    assert "roster" not in band
    assert "slot=" not in band
    assert result.data_status == DataStatus.PARTIAL
    assert result.schema_version == "1.0"


def test_known_slot_band_note_still_says_no_slot_was_picked(
    sleeper_snapshot: dict,
) -> None:
    snapshot = _with_known_slot(sleeper_snapshot, 2028)
    assigned = _assigned_pick(_draft_for(snapshot, 2028), round_number=2, roster_id=11)
    assert assigned["pick_no"] == 15
    result = _trade(snapshot, ["2028 2nd"], ["Jaylen Wright"])
    asset = _pick_asset(result, "pick_2028_r2_")
    band = _band_explanation(result)
    assert result.value_math is not None
    assert asset["value"] is None
    assert result.value_math.send_total == 0
    assert "no slot picked" in band
    assert band.count("slot") == 1


def test_trade_band_only_pick_without_draft_order_stays_a_range(
    sleeper_snapshot: dict,
) -> None:
    snapshot = _without_draft_order(sleeper_snapshot)
    assert snapshot["drafts"] == []
    assert snapshot["league"]["roster_positions"]
    assert any(roster["roster_id"] == 11 for roster in snapshot["rosters"])
    result = _trade(snapshot, ["2028 2nd"], ["Jaylen Wright"])
    asset = _pick_asset(result, "pick_2028_r2_orig11")
    assert result.value_math is not None
    assert asset["value"] is None
    assert asset["sources"][0].source == "fantasycalc"
    assert asset["sources"][0].value is None
    assert result.value_math.send_total == 0
    assert result.value_math.receive_total == 4500
    band = _band_explanation(result)
    assert band == _2028_SECOND_BAND_NOTE
    assert "roster" not in band
    assert "slot=" not in band
    assert result.data_status == DataStatus.PARTIAL


def test_trade_2026_first_stays_generic_beside_existing_draft_order(
    sleeper_snapshot: dict,
) -> None:
    draft = _draft_for(sleeper_snapshot, 2026)
    assert draft["draft_order"]["u11"] == 1
    assert draft["draft_order"]["u3"] == 2
    result = _trade(sleeper_snapshot, ["2026 1st"], ["Jaylen Wright"])
    asset = _pick_asset(result, "pick_2026_r1_orig11")
    assert result.value_math is not None
    assert asset["value"] == 4300
    assert asset["sources"][0].source == "fantasycalc"
    assert result.value_math.send_total == 4300
    assert _band_explanation(result) == ""


def test_trade_partial_band_rows_stay_a_range_not_mid_or_static(
    sleeper_snapshot: dict,
) -> None:
    snapshot = _with_known_slot(sleeper_snapshot, 2028)
    cases = (
        (
            frozenset({"Late"}),
            1100,
            1800,
            ("Early=1800", "Mid=1100"),
            ("Late=700", "1200"),
        ),
        (
            frozenset({"Early", "Late"}),
            1100,
            1100,
            ("Mid=1100",),
            ("Early=1800", "Late=700", "1200"),
        ),
        (
            frozenset({"Mid"}),
            700,
            1800,
            ("Early=1800", "Late=700"),
            ("Mid=1100", "1200"),
        ),
    )
    values = _values()
    for drop_labels, low, high, present, absent in cases:
        case_values = _drop_band_labels(values, "2028 2nd", drop_labels)
        result = _trade(snapshot, ["2028 2nd"], ["Jaylen Wright"], case_values)
        asset = _pick_asset(result, "pick_2028_r2_")
        band = _band_explanation(result)
        assert result.value_math is not None
        assert asset["value"] is None
        assert asset["sources"][0].source == "fantasycalc"
        assert asset["sources"][0].value is None
        assert result.value_math.send_total == 0
        assert f"low={low:g}" in band
        assert f"high={high:g}" in band
        assert "no slot picked" in band
        for label in present:
            assert label in band
        for label in absent:
            assert label not in band


def test_trade_round_without_rows_uses_static_table_beside_draft_order(
    sleeper_snapshot: dict,
) -> None:
    draft = _draft_for(sleeper_snapshot, 2026)
    assert draft["draft_order"]["u11"] == 1
    assert draft["draft_order"]["u3"] == 2
    values = _drop_pick_prefix(_values(), "2026 ")
    assert all(
        not str(row["player"]["name"]).startswith("2026 ")
        for row in values
        if row["player"]["position"] == "PICK"
    )
    result = _trade(sleeper_snapshot, ["2026 2nd"], ["Jaylen Wright"], values)
    asset = _pick_asset(result, "pick_2026_r2_")
    assert result.value_math is not None
    assert asset["value"] == 1200
    assert asset["sources"][0].source == "config_pick_table"
    assert asset["sources"][0].value == 1200
    assert result.value_math.send_total == 1200
    assert result.value_math.receive_total == 4500
    assert _band_explanation(result) == ""
    assert result.schema_version == "1.0"


def test_noncanonical_pick_name_is_not_the_number_or_the_range(
    sleeper_snapshot: dict,
) -> None:
    values = [
        *_values(),
        _pick_row(900100, "2028 2nd (Super Early)", 9999),
        _pick_row(900101, "2028 2nd Early", 8888),
        _pick_row(900102, "2028 Second", 7777),
    ]
    index = pick_records_by_name(values)
    pick = _pick(2028, 2)
    assert match_fantasycalc_pick(pick, index) is None
    bands = match_fantasycalc_pick_bands(pick, index)
    assert bands is not None
    assert [value for _, value in bands.bands] == [1800.0, 1100.0, 700.0]
    result = _trade(
        _with_known_slot(sleeper_snapshot, 2028),
        ["2028 2nd"],
        ["Jaylen Wright"],
        values,
    )
    asset = _pick_asset(result, "pick_2028_r2_")
    band = _band_explanation(result)
    assert asset["value"] is None
    assert "low=700" in band
    assert "high=1800" in band
    assert "9999" not in band
    assert "8888" not in band
    assert "7777" not in band


def test_generic_row_wins_when_value_sits_between_mid_and_late(
    sleeper_snapshot: dict,
) -> None:
    values = _replace_pick_value(_values(), "2027 1st", 2700)
    by_name = {row["player"]["name"]: row["value"] for row in values}
    assert by_name["2027 1st (Late)"] < by_name["2027 1st"] < by_name["2027 1st (Mid)"]
    result = _trade(
        _with_known_slot(sleeper_snapshot, 2027),
        ["2027 1st (via Mike Johnson)"],
        ["Jaylen Wright"],
        values,
    )
    asset = _pick_asset(result, "pick_2027_r1_orig3")
    assert result.value_math is not None
    assert asset["value"] == 2700
    assert asset["sources"][0].source == "fantasycalc"
    assert result.value_math.send_total == 2700
    assert _band_explanation(result) == ""


def test_conditional_band_only_pick_stays_out_of_totals_and_bounds(
    sleeper_snapshot: dict,
) -> None:
    snapshot = _with_known_slot(sleeper_snapshot, 2028)
    result = _trade(snapshot, ["2028 2nd if it conveys"], ["Jaylen Wright"])
    asset = _pick_asset(result, "pick_2028_r2_")
    assert result.value_math is not None
    assert asset["value"] is None
    assert result.value_math.send_total is None
    assert result.value_math.receive_total is None
    assert result.value_math.delta is None
    assert result.value_math.delta_min is None
    assert result.value_math.delta_max is None
    band = _band_explanation(result)
    assert "low=700" in band
    assert "high=1800" in band
    assert "no slot picked" in band


def test_swap_band_only_pick_stays_out_of_totals_and_bounds(
    sleeper_snapshot: dict,
) -> None:
    snapshot = _with_known_slot(sleeper_snapshot, 2028)
    result = _trade(snapshot, ["Jaylen Wright"], ["swap 2028 2nds"])
    assert result.value_math is not None
    swap = next(asset for asset in result.value_math.per_asset if asset["asset"] is None)
    assert swap["value"] is None
    assert swap["alternatives"]
    assert all(alternative["value"] is None for alternative in swap["alternatives"])
    assert all(
        str(alternative["asset"]).startswith("pick_2028_r2_")
        for alternative in swap["alternatives"]
    )
    assert result.value_math.send_total is None
    assert result.value_math.receive_total is None
    assert result.value_math.delta is None
    assert result.value_math.delta_min is None
    assert result.value_math.delta_max is None


def test_power_map_band_only_pick_adds_nothing_when_slot_is_known(
    sleeper_snapshot: dict,
) -> None:
    slotted = _with_known_slot(sleeper_snapshot, 2028)
    values = _values()
    players = _players()
    league_format = "14-team SF PPR 0.5 TEP"
    baseline = league_power_map_output(
        snapshot=sleeper_snapshot,
        players=players,
        values=values,
        include_pick_value=True,
        league_format=league_format,
    )
    with_slot = league_power_map_output(
        snapshot=slotted,
        players=players,
        values=values,
        include_pick_value=True,
        league_format=league_format,
    )
    without_bands = league_power_map_output(
        snapshot=slotted,
        players=players,
        values=_drop_pick_prefix(values, "2028 2nd ("),
        include_pick_value=True,
        league_format=league_format,
    )
    base_total = next(team for team in baseline.teams if team.username == "casey").pick_total
    slot_total = next(team for team in with_slot.teams if team.username == "casey").pick_total
    static_total = next(
        team for team in without_bands.teams if team.username == "casey"
    ).pick_total
    assert base_total is not None
    assert slot_total is not None
    assert static_total is not None
    assert slot_total == base_total
    assert slot_total == static_total - 1200
    assert with_slot.schema_version == "1.0"


def test_list_my_picks_band_only_pick_has_no_price(sleeper_snapshot: dict) -> None:
    snapshot = _with_known_slot(sleeper_snapshot, 2028)
    draft = _draft_for(snapshot, 2028)
    assert draft["draft_order"]["u11"] == 1
    assert _assigned_pick(draft, round_number=2, roster_id=11)["pick_no"] == 15
    result = list_my_picks_output(snapshot=snapshot, my_roster_id=11, seasons=[2028])
    pick = next(item for item in result.owned_picks if item.pick_token == "pick_2028_r2_orig11")
    payload = pick.model_dump()
    assert "value" not in payload
    assert "price" not in payload
    assert "band" not in payload
    assert "band_range" not in payload
    assert "Early" not in pick.display_name
    assert "700" not in pick.display_name
    notes = " ".join(note.explanation or "" for note in result.source_notes)
    assert "Early" not in notes
    assert "700" not in notes
    assert result.schema_version == "1.0"
