"""
File: test_model_live.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests for model_live.py, the live side of model mode: loading the
    pinned model file and building the row a trained model scores a live
    time-series pair on (YES on contract A, the earlier stated deadline;
    NO on contract B, the later one).

    Loading: a good file loads, with its columns, one-hot map and
    versions; a model that reads only a few columns loads too; and each
    refusal is one plain sentence: whatever config.check_model_pin says (a
    missing file, a link), a link or a changed byte put in the file's place
    between that check and the read, a file that cannot be unpickled, a
    file that is not a model file's dict, another format, kind, pair
    database format or set of library versions, a model with no forecast,
    a model that reads another number of columns or other column names,
    and each check of the column list and one-hot map. Each kind
    model_lab trains, calibrated or not, loads and forecasts at its own
    width and is refused at another.

    The row: build_row's whole row equals, value for value, the row the
    pair database's own writer (pair_db.write_pair_data) stores for the
    same candles at the same hour, for every hour of two ladders and a
    pair on two events (one of whose quotes passes the 168-hour age limit),
    with the model's inputs those values in its own order, and a model
    that reads only a few columns still gets the whole row; each reason it
    gives no row (no list of series, a series the list lacks, an unread
    deadline, two deadlines on one day, A not the earlier, a failed
    candle read); a category or tag the model never saw reads 0.

    The reads and the hour: scoring_hour is the start of the current UTC
    hour less one hour, and refuses a moment with no time zone; each
    market is read once per CandleReads, even when asked twice or listed
    twice in read_all, and a failed read is remembered and not sent
    again; candles that ended after the hour are dropped; the window
    starts 30 days, 168 hours and 1 hour before the hour. One-minute candles
    are read over the 30 days before the hour, or since the market's first
    hourly candle, once, and only for a model that reads a volatility; a read
    that failed, or fell short in any hour, leaves the pair unscored.

    Scoring: score_pairs gives a pair the model's forecast only when every
    test passes, and leaves every other pair's model_p None with one reason:
    a pair whose tops held is scored (its average YES price 3 cents above
    the top ask changes nothing), a move of exactly 2 cents passes and one
    of 3 cents in any ask (A's YES bid moving 3 cents included) is refused,
    A with no YES bid passes while its live book matches and is refused
    when its mid spread is 5 cents away, a 168-hour-old quote passes and a
    169-hour-old one is refused, a missing ask in the row or in the tops is
    refused, no list of series scores nothing and reads nothing, a pair
    refused before its candles is never read, a failed read, a forecast
    that is not a number (forecast gives an infinity as NaN too, never 0
    or 1) and an error on one pair leave only that pair
    unscored, each market is read once, add-ons are scored alike. A model
    that reads none of the asks and none of the quote ages still has every
    test run. HeldScorer refuses a lone leg, sides held the other way round
    or both on one side, a market missing from the run's list, a stale quote
    and a forecast that is not a number, never raises, gives the row's four
    asks in ModelScore's order and the same chance as score_pairs from the
    same reads.

    Single-contract models (a kind that forecasts one contract at a time):
    the file a training run writes for each of the four loads, and scores a
    pair to buy and a held one alike at 1 less (contract B's chance less
    contract A's), from the hourly prices, one-minute prices and trades of
    those two contracts and of no other. A pair whose two forecasts cross
    is scored at 0.999, which sets its k. A file whose inner model learned
    from other columns than its wrapper names is refused.

    The pins: model_lab's forecast and the live forecast are one function,
    pair_db's labels and the live labels are one function, the one-hot
    kinds and legs model_live writes out are pair_db's, and the module
    imports only config, historical, pair_features and scanner of the
    package, loading no model library, no backtest, no model training, no
    pair database writer, no dashboard and no order code when imported.

Dependencies:
    Imports kalshi_betting.config, model_live, model_lab, model_wrappers
    (a damaged model), pair_db, pair_features, scanner (CandidatePair and HeldPair, the pairs scored)
    and historical (its recent candle read is replaced by a
    stub in every test that reads candles), tests/pair_data_fixture.py
    (the test database's contracts and candles), tests/test_pair_db.py
    (its helpers that run the pair database's writer on them), and
    tests/model_lab_fixture.py and tests/test_contract_models.py (the
    database and the settings the single-contract models are trained with).
    scikit-learn and joblib must be installed (they are, through the
    package's dependencies).

Notes:
    Every model here is a tiny scikit-learn model fitted on made-up rows
    and written into the test's own models folder (conftest points
    config.MODELS_DIR at tmp_path), with a manifest entry written the way
    model_lab writes one. The exceptions are the single-contract models:
    model_lab trains the four on a made-up database, and
    _pin_single_contract_model, which tests/test_main.py uses too, writes a
    file whose model only looks its answers up. No test loads a real model
    or calls Kalshi.
"""
import ast
import dataclasses
import hashlib
import inspect
import json
import math
import os
import random
import subprocess
import sys
import threading
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import joblib
import numpy as np
import pytest
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline

from kalshi_betting import (
    config,
    historical,
    model_lab,
    model_live,
    model_wrappers,
    pair_db,
    pair_features,
    scanner,
)

from . import pair_data_fixture as fx
from .model_lab_fixture import write_model_lab_fixture
from .test_contract_models import _SETTINGS as _CONTRACT_TRAINING
from .test_contract_models import _write_single_contracts
from .test_pair_db import (
    _fixture_candles_for,
    _fixture_minutes_for,
    _fixture_pairs,
    _leg_of,
    _write,
)
from .test_pair_features import _fixture_candles

# The repository root, so a separate Python process imports this checkout's package
_ROOT = Path(__file__).resolve().parents[1]
_HOUR = 3_600
# When every made-up model file says it was trained
_TRAINED = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
# Kalshi's list of series for the test database's contracts, every series listed
# (pair 2's contract B's series, which the test database's list lacks, included)
_ALL_SERIES = {c.series: (c.category or "", c.tags) for c in fx.CONTRACTS}


# ── Made-up model files ───────────────────────────────────────────────────────

def _fitted(width: int, *, seed: int = 0) -> Pipeline:
    """
    Fit a tiny model of the kind model_lab trains on made-up rows.

    Args:
        width (int): How many columns it reads.
        seed (int): The random rows' seed.

    Returns:
        Pipeline: A median fill and a logistic regression, fitted.
    """
    rng = np.random.default_rng(seed)
    rows = rng.normal(size=(200, width)).astype(np.float32)
    paid = (rows[:, 0] + 0.3 * rng.normal(size=200) > 0).astype(np.int64)
    return Pipeline([("fill", SimpleImputer(strategy="median", keep_empty_features=True)),
                     ("model", LogisticRegression())]).fit(rows, paid)


def _payload(columns, onehot, *, model=None, **changes) -> dict:
    """
    A final model file's contents, as model_lab._final_model writes them.

    Args:
        columns: The columns the model reads, in order.
        onehot: Its one-hot map, name -> (kind, leg, label) (anything but a
            dict is stored as it is).
        model: The fitted model; one fitted on len(columns) columns (at
            least 1) by default.
        **changes: Keys to set after it is made.

    Returns:
        dict: The contents.
    """
    payload = {"format": config.MODEL_FILE_FORMAT, "kind": "logit",
               "model": _fitted(max(len(columns), 1)) if model is None else model,
               "columns": list(columns),
               "onehot": dict(onehot) if isinstance(onehot, dict) else onehot,
               "pair_data_format": config.PAIR_DATA_FORMAT,
               "trained_at": _TRAINED.strftime(config.MODEL_MOMENT_FORMAT),
               "data_through": "2026-11-30", "versions": config.installed_model_libraries(),
               "key": "0" * 64, "training_pairs": 50, "training_events": 10,
               "calibration_events": 0, "calibrated": False, "history": []}
    payload.update(changes)
    return payload


def _pin_file(data: bytes, *, kind: str = "logit") -> config.ModelPin:
    """
    Put bytes in the models folder as a final model file and list it in the manifest.

    Args:
        data (bytes): The file's bytes.
        kind (str): The kind the pin and the manifest entry name.

    Returns:
        config.ModelPin: The file's pin.
    """
    folder = config.MODELS_DIR
    folder.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(data).hexdigest()
    name = f"{kind}-{_TRAINED:%Y%m%dT%H%M%SZ}-{digest[:8]}.joblib"
    (folder / name).write_bytes(data)
    entry = config.ModelEntry(
        kind=kind, file=name, digest=digest, trained_at=_TRAINED,
        data_through=date(2026, 11, 30),
        versions=tuple(config.installed_model_libraries().items()), tested_months=3,
        first_month=date(2026, 9, 1), accuracy_ratio=0.3, brier_score=0.2, test_hours=500,
        training_pairs=50, training_events=10, calibration_events=0, calibrated=False)
    manifest = folder / config.MODEL_MANIFEST_FILENAME
    listed = (json.loads(manifest.read_text())["models"] if manifest.exists() else [])
    listed.append(config.model_entry_to_json(entry))
    manifest.write_text(json.dumps({"format": config.MODEL_MANIFEST_FORMAT,
                                    "models": listed}))
    return config.ModelPin(kind=kind, file=name, digest=digest)


def _pin_payload(payload, *, kind: str = "logit") -> config.ModelPin:
    """
    Pickle contents with joblib, as model_lab does, into a pinned model file.

    Args:
        payload: What the file holds.
        kind (str): The kind the pin names.

    Returns:
        config.ModelPin: The file's pin.
    """
    import io
    buffer = io.BytesIO()
    joblib.dump(payload, buffer)
    return _pin_file(buffer.getvalue(), kind=kind)


# model_lab's tests' tiny settings for each kind, so every kind fits in a moment
_TINY_PARAMS = {
    "logit": {"C": 1.0, "max_iter": 300},
    "random_forest": {"n_estimators": 8, "max_depth": 4, "min_samples_leaf": 5, "n_jobs": 1},
    "xgboost": {"n_estimators": 8, "max_depth": 3, "learning_rate": 0.3, "n_jobs": 1,
                "tree_method": "hist"},
    "neural_network": {"hidden_layer_sizes": [32], "alpha": 1e-3, "held_share": 0.15,
                       "batch_rows": 100, "look_every": 10, "patience": 10,
                       "least_gain": 0.0001, "most_passes": 10},
}


# The one-hot map of every test below that needs one: a column for a
# category and a tag on each contract, and one for a category no contract has
_ONEHOT = {"a_cat_crypto": ("category", "a", "Crypto"),
           "a_tag_btc": ("tag", "a", "BTC"),
           "b_cat_crypto": ("category", "b", "Crypto"),
           "b_tag_eth": ("tag", "b", "ETH"),
           "a_cat_weather": ("category", "a", "Weather")}
_FULL_COLUMNS = pair_features.model_input_columns(_ONEHOT)


# ── Loading ──────────────────────────────────────────────────────────────────

class TestLoad:
    """
    load_pinned_model loads a good file and refuses every file that does not
    fit, in one sentence.
    """

    def test_a_good_file_loads(self):
        payload = _payload(_FULL_COLUMNS, _ONEHOT)
        pin = _pin_payload(payload)
        model = model_live.load_pinned_model(pin)
        assert model.pin == pin
        assert model.columns == tuple(_FULL_COLUMNS)
        assert model.onehot == _ONEHOT
        assert model.built_with == config.installed_model_libraries()
        assert model.trained_at == "2026-12-01T12:00:00Z"
        assert model.data_through == "2026-11-30"
        rows = np.random.default_rng(1).normal(size=(5, len(_FULL_COLUMNS))).astype(np.float32)
        # The loaded model forecasts as the one it was pickled from
        assert np.array_equal(model_live.forecast(model.estimator, rows),
                              payload["model"].predict_proba(rows)[:, 1])

    def test_the_pin_check_s_sentence_is_the_refusal(self):
        pin = _pin_payload(_payload(_FULL_COLUMNS, _ONEHOT))
        (config.MODELS_DIR / pin.file).unlink()
        with pytest.raises(model_live.ModelLoadError) as caught:
            model_live.load_pinned_model(pin)
        assert str(caught.value) == config.check_model_pin(pin)
        assert "is not in the models folder" in str(caught.value)

    def test_bytes_changed_after_the_check_are_refused(self, monkeypatch):
        pin = _pin_payload(_payload(_FULL_COLUMNS, _ONEHOT))
        path = config.MODELS_DIR / pin.file
        checker = config.check_model_pin

        def check_then_change(checked):
            """Pass the real check, then change the file's last byte."""
            answer = checker(checked)
            data = bytearray(path.read_bytes())
            data[-1] ^= 0xFF
            path.write_bytes(bytes(data))
            return answer

        monkeypatch.setattr(config, "check_model_pin", check_then_change)
        with pytest.raises(model_live.ModelLoadError, match="changed while it was read"):
            model_live.load_pinned_model(pin)

    def test_a_link_put_in_place_after_the_check_is_refused(self, monkeypatch, tmp_path):
        pin = _pin_payload(_payload(_FULL_COLUMNS, _ONEHOT))
        path = config.MODELS_DIR / pin.file
        kept = tmp_path / "kept.joblib"
        kept.write_bytes(path.read_bytes())
        checker = config.check_model_pin

        def check_then_link(checked):
            """Pass the real check, then put a link to the same bytes in the file's place."""
            answer = checker(checked)
            path.unlink()
            path.symlink_to(kept)
            return answer

        monkeypatch.setattr(config, "check_model_pin", check_then_link)
        with pytest.raises(model_live.ModelLoadError, match="cannot be read"):
            model_live.load_pinned_model(pin)

    def test_a_file_that_cannot_be_unpickled_is_refused(self):
        pin = _pin_file(b"this is not a pickle")
        with pytest.raises(model_live.ModelLoadError,
                           match=r"cannot be unpickled \(\w+\)$"):
            model_live.load_pinned_model(pin)

    @pytest.mark.parametrize(("payload", "words"), [
        (["not", "a", "dict"], "does not hold a model file's contents"),
        (_payload(_FULL_COLUMNS, _ONEHOT, format="model-file-v0"), "is of format"),
        (_payload(_FULL_COLUMNS, _ONEHOT, kind="xgboost"), "holds a 'xgboost' model"),
        (_payload(_FULL_COLUMNS, _ONEHOT, pair_data_format="pair-data-v0"),
         "learned from a pair database of format"),
        (_payload(_FULL_COLUMNS, _ONEHOT, versions={"python": "2.7"}),
         "records other library versions"),
        (_payload(_FULL_COLUMNS, _ONEHOT, model="not a model"),
         "holds no model that gives forecasts"),
        (_payload([*_FULL_COLUMNS, "pair_paid"], _ONEHOT),
         "a live row cannot hold: pair_paid"),
        (_payload([], {}), "as a non-empty list of names"),
        (_payload(["gap_days", "gap_days"], {}), "lists a column twice"),
        (_payload(["gap_days"], _ONEHOT), "does not read: a_cat_crypto, a_cat_weather"),
        (_payload(["gap_days", "Bad Name"], {"Bad Name": ("tag", "a", "X")}),
         "names a one-hot column the pair database could not have"),
        (_payload(["gap_days", "a_tag_x"], {"a_tag_x": ("tag", "c", "X")}),
         "describes its one-hot column a_tag_x"),
        (_payload(["gap_days"], [("a_tag_x", "tag", "a", "X")]),
         "holds no map of its one-hot columns"),
    ], ids=["not-a-dict", "format", "kind", "pair-data-format", "versions", "no-forecast",
            "outcome", "no-columns", "repeated", "unread-one-hot", "one-hot-name", "one-hot-leg",
            "one-hot-not-a-map"])
    def test_contents_that_do_not_fit_are_refused(self, payload, words):
        pin = _pin_payload(payload)
        with pytest.raises(model_live.ModelLoadError, match="^the model") as caught:
            model_live.load_pinned_model(pin)
        assert words in str(caught.value)

    def test_a_model_fitted_on_other_column_names_is_refused(self):
        columns = ("gap_days", "ladder", "a_mid_chg_1d")
        model = LogisticRegression().fit(np.eye(3, dtype=np.float32), [0, 1, 1])
        model.feature_names_in_ = np.array(["ladder", "gap_days", "a_mid_chg_1d"], dtype=object)
        with pytest.raises(model_live.ModelLoadError, match="fitted on other column names"):
            model_live.load_pinned_model(_pin_payload(_payload(columns, {}, model=model)))

    def test_a_damaged_model_that_cannot_check_its_columns_is_refused(self):
        # The model lacks what fitting gives it, so its own check of its
        # columns fails. A live run stops on a ModelLoadError before any
        # request, and on no other error
        model = model_wrappers.PriceStart(None, _FULL_COLUMNS)
        with pytest.raises((AttributeError, TypeError)):
            model.problem_with(_FULL_COLUMNS)
        pin = _pin_payload(_payload(_FULL_COLUMNS, _ONEHOT, model=model))
        with pytest.raises(model_live.ModelLoadError,
                           match=r"^the model in logit-\S+ is damaged: it could not check the "
                                 r"columns it reads \(\w+\)$"):
            model_live.load_pinned_model(pin)

    @pytest.mark.parametrize("calibrated", [False, True], ids=["plain", "calibrated"])
    @pytest.mark.parametrize("kind", config.MODEL_KINDS)
    def test_each_kind_model_lab_trains_loads_at_its_width_only(self, kind, calibrated):
        # Each kind as model_lab builds it (model_lab._own_kind, and its
        # calibration of the frozen fit), with model_lab's tests' tiny settings
        from sklearn.calibration import CalibratedClassifierCV
        from sklearn.frozen import FrozenEstimator
        from sklearn.model_selection import PredefinedSplit
        columns = ("gap_days", "ladder", "a_mid_chg_1d", "b_volume_1w", "mid_spread")
        constants = SimpleNamespace(params=_TINY_PARAMS, seed=1, sized_to_events=False)
        # The neural network alone is told each row's event: it stops on whole ones
        told = {"events": np.arange(200) // 10} if kind == "neural_network" else {}
        rng = np.random.default_rng(3)
        for width in (len(columns), len(columns) + 2):
            rows = rng.normal(size=(300, width)).astype(np.float32)
            rows[rng.random(rows.shape) < 0.1] = np.nan
            paid = (np.nan_to_num(rows[:, 0]) > 0).astype(np.int64)
            names = (*columns, "one_more", "another")[:width]
            model = model_lab._own_kind(kind, names, constants).fit(rows[100:], paid[100:], **told)
            if calibrated:
                model = CalibratedClassifierCV(
                    FrozenEstimator(model), method="sigmoid",
                    cv=PredefinedSplit(np.zeros(100, dtype=np.int64))).fit(rows[:100],
                                                                            paid[:100])
            # The width check runs on every kind: each says how many columns it reads
            assert model.n_features_in_ == width
            pin = _pin_payload(_payload(columns, {}, model=model, kind=kind), kind=kind)
            if width != len(columns):
                with pytest.raises(model_live.ModelLoadError,
                                   match=f"reads {width} columns, but the file lists 5"):
                    model_live.load_pinned_model(pin)
                continue
            loaded = model_live.load_pinned_model(pin)
            got = model_live.forecast(loaded.estimator, rows[:20])
            assert np.isfinite(got).all() and ((got >= 0) & (got <= 1)).all()
            assert np.array_equal(got, model_live.forecast(model, rows[:20]))


# ── The scoring hour and the candle reads ────────────────────────────────────

class TestScoringHour:
    """scoring_hour is the start of the current UTC hour less one hour."""

    @pytest.mark.parametrize(("now", "hour"), [
        (datetime(2026, 12, 18, 14, 30, 5, tzinfo=UTC), datetime(2026, 12, 18, 13, tzinfo=UTC)),
        (datetime(2026, 12, 18, 14, 0, 0, tzinfo=UTC), datetime(2026, 12, 18, 13, tzinfo=UTC)),
        (datetime(2026, 12, 18, 14, 59, 59, 999_999, tzinfo=UTC),
         datetime(2026, 12, 18, 13, tzinfo=UTC)),
        # 06:30 Pacific in December is 14:30 UTC
        (datetime(2026, 12, 18, 6, 30, tzinfo=timezone(timedelta(hours=-8))),
         datetime(2026, 12, 18, 13, tzinfo=UTC)),
        (datetime(2026, 1, 1, 0, 10, tzinfo=UTC), datetime(2025, 12, 31, 23, tzinfo=UTC)),
    ])
    def test_the_hour(self, now, hour):
        assert model_live.scoring_hour(now) == int(hour.timestamp())

    def test_a_moment_with_no_time_zone_is_refused(self):
        with pytest.raises(ValueError, match="time zone"):
            model_live.scoring_hour(datetime(2026, 12, 18, 14, 30))


def _market(ticker: str, event_ticker: str, *, title: str = "", subtitle: str = "",
            event_title: str = "", fee: float = 1.0) -> SimpleNamespace:
    """
    A live market as the run's market list gives it, with only what build_row reads.

    Args:
        ticker (str): Its ticker.
        event_ticker (str): Its event's ticker.
        title (str): Its title.
        subtitle (str): Its outcome label.
        event_title (str): Its event's title.
        fee (float): The fee multiplier main attaches to it.

    Returns:
        SimpleNamespace: The market.
    """
    return SimpleNamespace(ticker=ticker, event_ticker=event_ticker, title=title,
                           subtitle=subtitle, _event_title=event_title, _fee_multiplier=fee)


def _market_of(contract: fx.Contract) -> SimpleNamespace:
    """
    A test-database contract as a live market.

    Args:
        contract (fx.Contract): The contract.

    Returns:
        SimpleNamespace: The market.
    """
    return _market(contract.ticker, contract.event_ticker, title=contract.title,
                   subtitle=contract.subtitle, event_title=contract.event_title,
                   fee=contract.fee_multiplier)


def _reads(hour_ts: int, markets=()) -> model_live.CandleReads:
    """
    Make a run's reads, handed the run's market list as main.py hands it.

    Args:
        hour_ts (int): The scoring hour.
        markets: The run's markets; none by default, so no contract at a
            later deadline is found.

    Returns:
        model_live.CandleReads: The reads.
    """
    reads = model_live.CandleReads(object(), hour_ts)
    reads.list_markets(markets)
    return reads


def _stub_reads(monkeypatch, by_ticker: dict, calls: list | None = None, *,
                trades: dict | None = None, trade_calls: list | None = None,
                minutes: dict | None = None, minute_calls: list | None = None) -> None:
    """
    Put stubs in place of historical.recent_candles and historical.recent_trades.

    Args:
        monkeypatch: pytest's monkeypatch.
        by_ticker (dict): Ticker -> its hourly candles (every one it has), or
            None for a read that fails.
        calls (list | None): When given, (ticker, event ticker, start, end)
            of every read of hourly candles is appended to it.
        trades (dict | None): Ticker -> its trades (every one it has), or
            None for a read that fails; a ticker missing here has none.
        trade_calls (list | None): When given, (ticker, start, end) of every
            read of trades is appended to it.
        minutes (dict | None): Ticker -> its one-minute candles, or None for a
            read that fails. By default, and for a ticker missing here, its
            hourly ones, which always end an hour at the hourly price.
        minute_calls (list | None): When given, (ticker, start, end) of every
            read of one-minute candles is appended to it.
    """
    lock = threading.Lock()

    def recent_candles(client, ticker, event_ticker, start_ts, end_ts, *, period_minutes=60):
        """Give the market's candles in [start_ts, end_ts], or None when its read fails."""
        candles = by_ticker.get(ticker)
        if period_minutes == 1:
            candles = (minutes or {}).get(ticker, candles)
            if minute_calls is not None:
                with lock:
                    minute_calls.append((ticker, start_ts, end_ts))
        elif calls is not None:
            with lock:
                calls.append((ticker, event_ticker, start_ts, end_ts))
        if candles is None:
            return None
        return [dict(c) for c in candles if start_ts <= c["ts"] <= end_ts]

    def recent_trades(client, ticker, start_ts, end_ts):
        """Give the market's trades in [start_ts, end_ts], or None when its read fails."""
        if trade_calls is not None:
            with lock:
                trade_calls.append((ticker, start_ts, end_ts))
        found = (trades or {}).get(ticker, ())
        if found is None:
            return None
        return [t for t in found if start_ts * 1000 <= t[0] < (end_ts + 1) * 1000]

    monkeypatch.setattr(historical, "recent_candles", recent_candles)
    monkeypatch.setattr(historical, "recent_trades", recent_trades)


class TestCandleReads:
    """Each market is read once per CandleReads, over the window a row at the hour reads."""

    _HOUR_TS = 1_766_066_400  # 2025-12-18 14:00 UTC

    def test_the_window_reaches_back_30_days_168_hours_and_1_hour(self, monkeypatch):
        calls = []
        _stub_reads(monkeypatch, {"KX-A": []}, calls)
        reads = model_live.CandleReads("client", self._HOUR_TS)
        assert reads.candles(_market("KX-A", "KX-EV")) == []
        assert calls == [("KX-A", "KX-EV", self._HOUR_TS - (30 * 24 + 168 + 1) * _HOUR,
                          self._HOUR_TS)]
        assert model_live.candle_span_seconds() == (30 * 24 + 168 + 1) * _HOUR

    def test_a_market_is_read_once_however_often_it_is_asked_for(self, monkeypatch):
        calls = []
        candles = [{"ts": self._HOUR_TS - _HOUR, "yes_ask_close": 0.4}]
        _stub_reads(monkeypatch, {"KX-A": candles, "KX-B": candles}, calls)
        reads = model_live.CandleReads(object(), self._HOUR_TS)
        market_a, market_b = _market("KX-A", "KX-E1"), _market("KX-B", "KX-E2")
        reads.read_all(reads.candles, [market_a, market_b, market_a, _market("KX-A", "KX-E1")])
        assert sorted(call[0] for call in calls) == ["KX-A", "KX-B"]
        assert reads.candles(market_a) == candles
        assert reads.candles(market_b) == candles
        reads.read_all(reads.candles, [market_b])
        assert len(calls) == 2

    def test_a_failed_read_is_remembered_and_not_sent_again(self, monkeypatch):
        calls = []
        _stub_reads(monkeypatch, {"KX-A": None}, calls)
        reads = model_live.CandleReads(object(), self._HOUR_TS)
        market = _market("KX-A", "KX-E")
        assert reads.candles(market) is None
        reads.read_all(reads.candles, [market])
        assert reads.candles(market) is None
        assert len(calls) == 1

    def test_a_read_that_raises_counts_as_failed(self, monkeypatch):
        def broken(*_args, **_period):
            """Raise as a read nothing expected might."""
            raise RuntimeError("boom")

        monkeypatch.setattr(historical, "recent_candles", broken)
        reads = model_live.CandleReads(object(), self._HOUR_TS)
        assert reads.candles(_market("KX-A", "KX-E")) is None
        assert reads.minutes(_market("KX-A", "KX-E")) is None

    def test_one_minute_candles_are_read_once_over_the_longest_volatility_window(
            self, monkeypatch):
        calls, minute_calls = [], []
        month = 30 * 24 * _HOUR
        assert model_live.minute_span_seconds() == month
        inside = [{"ts": self._HOUR_TS - month}, {"ts": self._HOUR_TS - 60}, {"ts": self._HOUR_TS}]
        old = [{"ts": self._HOUR_TS - month - _HOUR}, {"ts": self._HOUR_TS}]
        _stub_reads(monkeypatch, {"KX-A": old, "KX-B": old, "KX-C": None, "KX-D": []}, calls,
                    minute_calls=minute_calls, minutes={
            "KX-A": [{"ts": self._HOUR_TS - month - 60}, *inside, {"ts": self._HOUR_TS + 60}],
            "KX-B": None})
        reads = model_live.CandleReads(object(), self._HOUR_TS)
        market, failed, unread, empty = (_market(f"KX-{letter}", "KX-E") for letter in "ABCD")
        reads.read_all(reads.minutes, [market, failed, unread, empty, market])
        assert reads.minutes(market) == inside and reads.minutes(failed) is None
        # A market whose hourly candles failed, or that has none, costs no request more
        assert reads.minutes(unread) is None and reads.minutes(empty) == []
        assert sorted(minute_calls) == [(ticker, self._HOUR_TS - month, self._HOUR_TS)
                                        for ticker in ("KX-A", "KX-B")]
        # The hourly candles were read once too, though build_row asks for them again
        assert reads.candles(market) == old
        assert sorted(call[0] for call in calls) == ["KX-A", "KX-B", "KX-C", "KX-D"]

    def test_a_market_listed_lately_is_asked_for_no_minute_before_its_first_candle(
            self, monkeypatch):
        minute_calls = []
        _stub_reads(monkeypatch, {"KX-A": [{"ts": self._HOUR_TS - 5 * _HOUR},
                                           {"ts": self._HOUR_TS}]}, minute_calls=minute_calls)
        reads = model_live.CandleReads(object(), self._HOUR_TS)
        reads.minutes(_market("KX-A", "KX-E"))
        # Its first candle is of the hour that began six hours before the scoring hour
        assert minute_calls == [("KX-A", self._HOUR_TS - 6 * _HOUR, self._HOUR_TS)]

    def test_candles_that_ended_after_the_hour_are_dropped(self, monkeypatch):
        candles = [{"ts": self._HOUR_TS - _HOUR}, {"ts": self._HOUR_TS},
                   {"ts": self._HOUR_TS + 1}, {"ts": self._HOUR_TS + _HOUR}]
        monkeypatch.setattr(historical, "recent_candles", lambda *_args, **_period: [
            dict(c) for c in candles])
        reads = model_live.CandleReads(object(), self._HOUR_TS)
        assert reads.candles(_market("KX-A", "KX-E")) == candles[:2]

    def test_an_hour_not_on_the_hour_is_refused(self):
        with pytest.raises(ValueError, match="on the hour"):
            model_live.CandleReads(object(), 1_766_066_401)


# ── The row ──────────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def written_db(tmp_path_factory) -> Path:
    """The test database's pairs, written by the pair database's own writer."""
    path = tmp_path_factory.mktemp("written") / "built" / "pair_data.sqlite"
    path.parent.mkdir(parents=True)
    _write(path, _fixture_pairs(), _fixture_candles_for(), minutes_for=_minutes_of)
    return path


def _minutes_of(ticker: str) -> list[dict]:
    """
    One of the test database's contracts' one-minute candles, or its hourly ones if it has none.

    Args:
        ticker (str): The contract.

    Returns:
        list[dict]: The candles.
    """
    known = _fixture_minutes_for(ticker)
    return _fixture_candles_for()(ticker) if known is None else known


def _stored(path: Path, ticker_a: str) -> tuple[dict, list[dict]]:
    """
    Read one pair's one-hot map and every hourly row the database's writer stored.

    Args:
        path (Path): The database.
        ticker_a (str): The pair's contract A.

    Returns:
        tuple[dict, list[dict]]: The database's one-hot map (name -> (kind,
            leg, label)), and each row as column -> value (None for empty),
            with "ts", every snapshot column, every pair fact and every
            one-hot column, oldest first.
    """
    conn = pair_db.open_read_only(path)
    try:
        onehot = {name: (kind, leg, label) for name, kind, leg, label in conn.execute(
            "SELECT name, kind, leg, label FROM onehot_columns ORDER BY rowid")}
        names = ["ts", *pair_features.SNAPSHOT_COLUMNS]
        select = ", ".join([f's."{name}"' for name in names]
                           + [f'p."{name}"' for name in pair_features.PAIR_INPUT_COLUMNS]
                           + [f'o."{name}"' for name in onehot])
        rows = conn.execute(
            f"SELECT {select} FROM snapshots AS s JOIN pairs AS p ON p.pair_id = s.pair_id "
            "JOIN pair_onehot AS o ON o.pair_id = s.pair_id WHERE p.ticker_a = ? "
            "ORDER BY s.ts", (ticker_a,)).fetchall()
    finally:
        conn.close()
    keys = [*names, *pair_features.PAIR_INPUT_COLUMNS, *onehot]
    return onehot, [dict(zip(keys, row, strict=True)) for row in rows]


def _same(got: float, stored) -> bool:
    """
    Whether a live row's value is the database's (empty reads as NaN).

    Args:
        got (float): The live value.
        stored: The database's value, None for empty.

    Returns:
        bool: True when equal, or both missing.
    """
    if stored is None:
        return math.isnan(got)
    return got == stored


def _loaded(columns, onehot, *, estimator=None) -> model_live.LoadedModel:
    """
    A LoadedModel made directly, for tests of the row alone.

    Args:
        columns: The columns the model reads.
        onehot: Its one-hot map.
        estimator: The fitted model; a made-up one by default.

    Returns:
        model_live.LoadedModel: The model.
    """
    pin = config.ModelPin(kind="logit", file=f"logit-20261201T120000Z-{'0' * 8}.joblib",
                          digest="0" * 64)
    return model_live.LoadedModel(
        pin=pin, estimator=_fitted(len(columns)) if estimator is None else estimator,
        columns=tuple(columns), onehot=dict(onehot), built_with={}, trained_at="",
        data_through="")


def _fixture_reads(monkeypatch) -> None:
    """Stub the reads with the test database's contracts' candles, of both kinds, and trades."""
    candles_for = _fixture_candles_for()
    _stub_reads(monkeypatch, {c.ticker: candles_for(c.ticker) for c in fx.CONTRACTS},
                trades={c.ticker: c.trades or () for c in fx.CONTRACTS},
                minutes={c.ticker: _minutes_of(c.ticker) for c in fx.CONTRACTS})


class TestTheRowIsTheDatabaseRow:
    """
    build_row's row equals the pair database writer's row for the same
    candles at the same hour: every column, every hour, for two ladders and
    a pair on two events.
    """

    @pytest.mark.parametrize("pair", [0, 2, 3], ids=["ladder-btc", "ladder-starship",
                                                     "two-events-eth"])
    def test_every_hour_and_every_column(self, written_db, monkeypatch, pair):
        a, b = fx.PAIRS[pair]
        onehot, stored = _stored(written_db, a.ticker)
        assert stored, "the writer stored rows for the pair"
        columns = pair_features.model_input_columns(onehot)
        model = _loaded(columns, onehot)
        _fixture_reads(monkeypatch)
        # In one hour some of a Starship contract's one-minute candles are missing: the
        # database does not know that hour's moves, and a live run gives the pair no score
        # while the hour is in the 30 days it reads
        cut_short = int(datetime(2025, 6, 1, 19, tzinfo=UTC).timestamp())
        filled = dict.fromkeys(("a_volatility_1h", "b_volatility_1h", "spread_volatility_1h",
                                "a_volatility_1d", "a_volatility_1w"), 0)
        refused = 0
        for want in stored:
            reads = _reads(want["ts"])
            row = model_live.build_row(_market_of(a), _market_of(b), reads,
                                       series_categories=_ALL_SERIES, model=model)
            if a.minutes is not None and want["ts"] >= cut_short:
                assert row == model_live.MINUTES_UNREAD
                assert (want["b_volatility_1h"] is None) == (want["ts"] == cut_short)
                refused += 1
                continue
            assert isinstance(row, model_live.ModelRow), row
            for name in filled:
                filled[name] += bool(want[name])
            assert row.hour_ts == want["ts"]
            assert list(row.values) == list(columns)
            for name in columns:
                assert _same(row.values[name], want[name]), (a.ticker, want["ts"], name)
            # The model's inputs are those values, in its order, as float32
            expected = np.array([[np.nan if want[name] is None else want[name]
                                  for name in columns]], dtype=np.float32)
            assert row.inputs.dtype == np.float32 and row.inputs.shape == (1, len(columns))
            assert np.array_equal(row.inputs, expected, equal_nan=True)
            assert row.row_quotes == (row.values["a_yes_ask"], row.values["a_no_ask"],
                                      row.values["b_yes_ask"], row.values["b_no_ask"])
        # These volatilities were compared above 0 at least once, not only as empty or 0
        if a.minutes is not None:
            assert all(count > 0 for count in filled.values()), filled
            assert refused == 3

    def test_a_model_of_a_few_columns_gets_the_whole_row(self, written_db, monkeypatch):
        a, b = fx.PAIRS[0]
        onehot, stored = _stored(written_db, a.ticker)
        subset = ("a_mid_chg_1d", "mid_spread_chg_1h", "a_volatility_1h", "gap_days", "a_tag_btc")
        model = _loaded(subset, {"a_tag_btc": onehot["a_tag_btc"]})
        _fixture_reads(monkeypatch)
        want = stored[-1]
        row = model_live.build_row(_market_of(a), _market_of(b),
                                   _reads(want["ts"]),
                                   series_categories=_ALL_SERIES, model=model)
        # Every hourly column and both pair facts, though the model reads four of them
        for name in (*pair_features.SNAPSHOT_COLUMNS, *pair_features.PAIR_INPUT_COLUMNS,
                     "a_tag_btc"):
            assert _same(row.values[name], want[name]), name
        assert row.row_quotes == (want["a_yes_ask"], want["a_no_ask"], want["b_yes_ask"],
                                  want["b_no_ask"])
        assert np.array_equal(row.inputs, np.array([[want[name] for name in subset]],
                                                   dtype=np.float32))


class TestNoRow:
    """
    build_row gives a reason, not a row, for each pair the database would not
    hold as it is, or whose category cannot be looked up.
    """

    def _row(self, monkeypatch, market_a, market_b, *, series=_ALL_SERIES, reads=None):
        """Build the BTC ladder's last row from these markets."""
        _fixture_reads(monkeypatch)
        a, b = fx.PAIRS[0]
        hour = fx.snapshot_rows(a, b)[-1]["ts"]
        return model_live.build_row(
            market_a, market_b, _reads(hour) if reads is None else reads,
            series_categories=series, model=_loaded(_FULL_COLUMNS, _ONEHOT))

    @pytest.mark.parametrize("leg", [0, 1])
    def test_a_series_the_list_lacks(self, monkeypatch, leg):
        pair = fx.PAIRS[1]
        series = {k: v for k, v in _ALL_SERIES.items() if k != pair[leg].series}
        assert self._row(monkeypatch, _market_of(pair[0]), _market_of(pair[1]),
                         series=series) == model_live.UNLISTED_SERIES

    def test_a_listed_series_with_no_category_still_builds(self, monkeypatch):
        a, b = fx.PAIRS[0]
        series = {**_ALL_SERIES, a.series: ("", ())}
        row = self._row(monkeypatch, _market_of(a), _market_of(b), series=series)
        # Both rungs are of one series, so neither is filed under Crypto now
        assert isinstance(row, model_live.ModelRow)
        assert row.values["a_cat_crypto"] == row.values["b_cat_crypto"] == 0.0

    def test_a_list_that_is_not_a_mapping_is_a_mistake(self, monkeypatch):
        a, b = fx.PAIRS[0]
        with pytest.raises(ValueError, match="series_categories"):
            self._row(monkeypatch, _market_of(a), _market_of(b), series=[("KX", "Crypto")])

    @pytest.mark.parametrize("failed", [0, 1])
    def test_a_failed_candle_read(self, monkeypatch, failed):
        a, b = fx.PAIRS[0]
        candles_for = _fixture_candles_for()
        calls = []
        by_ticker = {c.ticker: candles_for(c.ticker) for c in (a, b)}
        by_ticker[(a, b)[failed].ticker] = None
        _stub_reads(monkeypatch, by_ticker, calls)
        hour = fx.snapshot_rows(a, b)[-1]["ts"]
        reads = _reads(hour)
        model = _loaded(_FULL_COLUMNS, _ONEHOT)
        assert model_live.build_row(_market_of(a), _market_of(b), reads,
                                    series_categories=_ALL_SERIES,
                                    model=model) == model_live.CANDLES_UNREAD
        # A failed read of A sends no read of B
        assert [call[0] for call in calls] == [a.ticker, b.ticker][:failed + 1]


# ── The one-definition pins and the imports ──────────────────────────────────

def _calls(function) -> set[str]:
    """
    Name every call in a function's source, as "module.name" or "name".

    Args:
        function: The function.

    Returns:
        set[str]: The names called.
    """
    tree = ast.parse(inspect.getsource(function).strip() if not inspect.ismodule(function)
                     else inspect.getsource(function))
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            target = node.func
            if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name):
                found.add(f"{target.value.id}.{target.attr}")
            elif isinstance(target, ast.Name):
                found.add(target.id)
    return found


class TestOneDefinition:
    """
    The forecast rule and the labels rule each have one definition, which
    training and live share.
    """

    def test_model_lab_reads_forecasts_through_the_live_rule(self):
        assert "model_live.forecast" in _calls(model_lab._forecast)
        # Nothing else in model_lab asks a model for its forecasts itself
        source = inspect.getsource(model_lab)
        assert "predict_proba(" not in source.replace("model_live.forecast", "")

    def test_live_asks_a_model_for_its_forecasts_only_in_forecast(self):
        tree = ast.parse(inspect.getsource(model_live))
        callers = []
        for function in ast.walk(tree):
            if isinstance(function, ast.FunctionDef):
                for node in ast.walk(function):
                    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                            and node.func.attr == "predict_proba"):
                        callers.append(function.name)
        assert callers == ["forecast"]

    def test_the_forecast_rule(self):
        class Fixed:
            """A model whose forecasts are given."""

            def predict_proba(self, inputs):
                """Give each row's two chances."""
                return np.array([[1.2, -0.2], [0.3, 0.7], [-1.0, 2.0]])[:len(inputs)]

        got = model_live.forecast(Fixed(), np.zeros((3, 2), dtype=np.float32))
        assert got.dtype == np.float64 and got.tolist() == [0.0, 0.7, 1.0]
        assert model_live.forecast(Fixed(), np.zeros((0, 2), dtype=np.float32)).size == 0
        assert np.array_equal(model_lab._forecast(Fixed(), np.zeros((3, 2), dtype=np.float32)),
                              got)

    def test_a_forecast_that_is_not_finite_is_nan_never_0_or_1(self):
        class Unbounded:
            """A model whose forecasts are not all finite numbers."""

            def predict_proba(self, inputs):
                """Give each row's two chances."""
                return np.array([[0.0, math.inf], [0.0, -math.inf], [0.0, math.nan],
                                 [0.6, 0.4]])

        got = model_live.forecast(Unbounded(), np.zeros((4, 2), dtype=np.float32))
        assert np.isnan(got[:3]).all() and got[3] == 0.4
        assert np.array_equal(model_lab._forecast(Unbounded(), np.zeros((4, 2), np.float32)),
                              got, equal_nan=True)

    def test_the_one_hot_kinds_and_legs_are_the_database_s(self):
        # model_live may not import pair_db, so it writes them out itself
        assert model_live._ONEHOT_KINDS == pair_db.ONEHOT_KINDS
        assert model_live._ONEHOT_LEGS == pair_db.ONEHOT_LEGS

    def test_pair_db_files_contracts_through_the_shared_rule(self):
        assert "pair_features.contract_labels" in _calls(pair_db._contract_labels)
        assert "series_categories.get" not in _calls(pair_db)
        assert "pair_features.contract_labels" in _calls(model_live.build_row)


class TestImports:
    """
    model_live imports only config, historical, pair_features and scanner of
    the package, and no model library when imported.
    """

    def test_its_package_imports(self):
        tree = ast.parse(inspect.getsource(model_live))
        package = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level:
                package |= {alias.name for alias in node.names} if not node.module else {
                    node.module}
            elif isinstance(node, ast.ImportFrom) and (node.module or "").startswith(
                    "kalshi_betting"):
                package.add(node.module)
            elif isinstance(node, ast.Import):
                package |= {alias.name for alias in node.names
                            if alias.name.startswith("kalshi_betting")}
        assert package == {"config", "historical", "pair_features", "scanner"}

    def test_importing_it_loads_nothing_it_must_not(self):
        code = ("import sys, kalshi_betting.model_live\n"
                "print(sorted(m for m in sys.modules if m.split('.')[0] in "
                "('sklearn', 'xgboost', 'joblib', 'scipy') or m in ("
                "'kalshi_betting.model_lab', 'kalshi_betting.pair_db', "
                "'kalshi_betting.backtester', 'kalshi_betting.depth_model', "
                "'kalshi_betting.dashboard', 'kalshi_betting.live_dashboard', "
                "'kalshi_betting.model_page', 'kalshi_betting.pair_page', "
                "'kalshi_betting.trader', 'kalshi_betting.main')))")
        done = subprocess.run([sys.executable, "-c", code], cwd=_ROOT, capture_output=True,
                              text=True, env={**os.environ, "PYTHONPATH": str(_ROOT)},
                              check=True)
        assert done.stdout.strip() == "[]", done.stdout


# ── Scoring pairs to buy, and held pairs ─────────────────────────────────────

# The scoring hour of the tests below (2025-03-05 12:00 UTC), and a run
# moment 1 hour 30 minutes later, whose scoring hour it is
_SCORE_HOUR = int(datetime(2025, 3, 5, 12, tzinfo=UTC).timestamp())
_NOW = datetime.fromtimestamp(_SCORE_HOUR + 5_400, tz=UTC)
# The BTC ladder's two rungs (Mar 14 and Mar 28): A, then B
_A, _B = fx.PAIRS[0]


def _candle(ts: int, yes_ask, yes_bid, *, no_ask="from the bid") -> dict:
    """
    One hourly candle as historical.recent_candles gives it.

    Args:
        ts (int): When its hour ended, in Unix seconds.
        yes_ask: Its YES ask, in dollars (None for none).
        yes_bid: Its YES bid, in dollars (None for none).
        no_ask: Its NO ask; by default 1 minus the YES bid, or 0.99 with no
            bid, as the candle fetch stores it.

    Returns:
        dict: The candle.
    """
    if no_ask == "from the bid":
        no_ask = 0.99 if yes_bid is None else round(1.0 - yes_bid, 2)
    return {"ts": ts, "yes_ask_close": yes_ask, "yes_bid_close": yes_bid,
            "no_ask_close": no_ask, "volume": 10, "open_interest": 100}


# The two rungs' quotes at the scoring hour: A's YES ask 0.58 and bid 0.56
# (NO ask 0.44), B's YES ask 0.70 and bid 0.68 (NO ask 0.32)
_ROW_QUOTES = (0.58, 0.44, 0.70, 0.32)


def _quotes_now(monkeypatch, *, a=None, b=None, calls=None, extra=None) -> None:
    """
    Stub the candle read with one candle per rung at the scoring hour.

    Args:
        monkeypatch: pytest's monkeypatch.
        a (list | None): A's candles; one at the hour (ask 0.58, bid 0.56) by default.
        b (list | None): B's candles; one at the hour (ask 0.70, bid 0.68) by default.
        calls (list | None): Where each read's (ticker, event, start, end) goes.
        extra (dict | None): More tickers' candles.
    """
    by_ticker = {_A.ticker: [_candle(_SCORE_HOUR, 0.58, 0.56)] if a is None else a,
                 _B.ticker: [_candle(_SCORE_HOUR, 0.70, 0.68)] if b is None else b,
                 **(extra or {})}
    _stub_reads(monkeypatch, by_ticker, calls)


def _candidate(market_a=None, market_b=None, *, top_asks=_ROW_QUOTES, **changes):
    """
    A priced time-series pair as enrichment leaves it.

    Args:
        market_a: Its YES market (the Mar 14 rung by default).
        market_b: Its NO market (the Mar 28 rung by default).
        top_asks: The tops of its books (the row's quotes by default).
        **changes: Other fields to set.

    Returns:
        scanner.CandidatePair: The pair.
    """
    fields = {"market_a": _market_of(_A) if market_a is None else market_a,
              "market_b": _market_of(_B) if market_b is None else market_b,
              "pA": 0.58, "pB": 0.70, "nA": 0.44, "nB": 0.32, "tradeable": True,
              "canonical_title": "btc", "pair_type": "time_series", "max_contracts": 10,
              "mid_spread": 0.12, "top_asks": top_asks}
    fields.update(changes)
    return scanner.CandidatePair(**fields)


def _model(columns=_FULL_COLUMNS, onehot=None, *, estimator=None) -> model_live.LoadedModel:
    """
    A model for the scoring tests (every column and _ONEHOT by default).

    Args:
        columns: The columns it reads.
        onehot: Its one-hot map; _ONEHOT when columns is every column, else none.
        estimator: The fitted model; a made-up one by default.

    Returns:
        model_live.LoadedModel: The model.
    """
    if onehot is None:
        onehot = _ONEHOT if tuple(columns) == tuple(_FULL_COLUMNS) else {}
    return _loaded(columns, onehot, estimator=estimator)


def _score(pairs, model=None, *, series=_ALL_SERIES, reads=None):
    """
    Run score_pairs at _NOW.

    Args:
        pairs: The pairs.
        model: The model (_model() by default).
        series: Kalshi's list of series.
        reads: Shared candle reads; by default new ones, with no market
            listed but the pair's.

    Returns:
        tuple[list, model_live.ScoreReport]: What score_pairs returns.
    """
    reads = _reads(_SCORE_HOUR) if reads is None else reads
    return model_live.score_pairs(object(), list(pairs), _model() if model is None else model,
                                  now=_NOW, series_categories=series, reads=reads)


def _one_reason(report: model_live.ScoreReport) -> str:
    """
    The one pair's reason it was not scored.

    Args:
        report (model_live.ScoreReport): A report on one pair, not scored.

    Returns:
        str: The reason.
    """
    assert not report.scored
    [(_a, _b, reason)] = report.not_scored
    return reason


class _NotANumber:
    """A fitted model whose forecast is not a number."""

    def predict_proba(self, inputs):
        """Give NaN as each row's chance of paying."""
        return np.full((len(inputs), 2), math.nan)


class TestScorePairs:
    """
    score_pairs gives a pair the model's chance only when every test passes,
    the 2-cent test comparing the row's four asks with the tops of the books
    enrichment read; every other pair keeps model_p None, with one reason.
    """

    def test_a_pair_whose_tops_held_is_scored_at_the_model_s_forecast(self, monkeypatch):
        _quotes_now(monkeypatch)
        model = _model()
        pair = _candidate()
        [got], report = _score([pair], model)
        row = model_live.build_row(pair.market_a, pair.market_b,
                                   _reads(_SCORE_HOUR),
                                   series_categories=_ALL_SERIES, model=model)
        expected = float(model_live.forecast(model.estimator, row.inputs)[0])
        assert got.model_p == expected and 0.0 <= expected <= 1.0
        assert got == dataclasses.replace(pair, model_p=expected)
        assert row.row_quotes == _ROW_QUOTES
        assert report.hour_ts == _SCORE_HOUR and report.not_scored == ()
        [scored] = report.scored
        assert (scored.ticker_a, scored.ticker_b, scored.p) == (_A.ticker, _B.ticker, expected)
        assert scored.row_mid_spread == pytest.approx(
            config.time_series_mid_spread(*_ROW_QUOTES))
        assert scored.live_mid_spread == 0.12
        assert (scored.a_quote_age_h, scored.b_quote_age_h) == (0.0, 0.0)
        assert scored.largest_drift == 0.0 and scored.add_on is False

    def test_an_average_yes_price_3c_above_the_top_ask_still_passes(self, monkeypatch):
        # pA and nB are the average fills over the book, never what the test reads
        _quotes_now(monkeypatch)
        [got], report = _score([_candidate(pA=0.61, nB=0.35, nA=0.40)])
        assert got.model_p is not None and len(report.scored) == 1

    def test_a_move_of_exactly_two_cents_passes(self, monkeypatch):
        # A's YES bid fell 2 cents since the row: its NO ask is 0.46 now, not
        # 0.44 (a difference float arithmetic makes a hair over 0.02)
        assert abs(0.46 - 0.44) > config.MODEL_MAX_QUOTE_DRIFT
        _quotes_now(monkeypatch)
        live = (0.58, 0.46, 0.70, 0.32)
        [got], report = _score([_candidate(top_asks=live)])
        assert got.model_p is not None, report.not_scored
        assert report.scored[0].largest_drift == pytest.approx(0.02)

    @pytest.mark.parametrize("index", range(4))
    def test_a_move_of_three_cents_in_any_ask_is_refused(self, monkeypatch, index):
        _quotes_now(monkeypatch)
        live = list(_ROW_QUOTES)
        live[index] = round(live[index] + 0.03, 2)
        [got], report = _score([_candidate(top_asks=tuple(live))])
        assert got.model_p is None
        assert _one_reason(report) == model_live.QUOTES_MOVED

    @pytest.mark.parametrize(("live", "scored"), [
        # A's book has no YES bid: a NO ask of 1.0 live, 0.99 in the candle
        ((0.05, 1.0, 0.70, 0.32), True),
        # ... but its mid spread is 5 cents away now
        ((0.05, 1.0, 0.75, 0.27), False),
    ], ids=["held", "mid-5c-away"])
    def test_a_with_no_yes_bid(self, monkeypatch, live, scored):
        _quotes_now(monkeypatch, a=[_candle(_SCORE_HOUR, 0.05, None)])
        assert config.time_series_mid_spread(*live) - config.time_series_mid_spread(
            0.05, 1.0, 0.70, 0.32) == pytest.approx(0.0 if scored else 0.05)
        [got], report = _score([_candidate(top_asks=live)])
        assert (got.model_p is not None) is scored
        if not scored:
            assert _one_reason(report) == model_live.QUOTES_MOVED

    @pytest.mark.parametrize(("hours", "scored"), [(168, True), (169, False)])
    def test_a_quote_older_than_168_hours_is_refused(self, monkeypatch, hours, scored):
        _quotes_now(monkeypatch, b=[_candle(_SCORE_HOUR - hours * _HOUR, 0.70, 0.68)])
        [got], report = _score([_candidate()])
        assert (got.model_p is not None) is scored
        if scored:
            assert report.scored[0].b_quote_age_h == 168.0
        else:
            assert _one_reason(report) == model_live.NO_CURRENT_QUOTE

    @pytest.mark.parametrize("leg", ["a", "b"])
    def test_a_missing_ask_in_the_row_is_refused(self, monkeypatch, leg):
        a, b = _candle(_SCORE_HOUR, 0.58, 0.56), _candle(_SCORE_HOUR, 0.70, 0.68)
        (a if leg == "a" else b)["yes_ask_close"] = None
        _quotes_now(monkeypatch, a=[a], b=[b])
        [got], report = _score([_candidate()])
        assert got.model_p is None and _one_reason(report) == model_live.NO_CURRENT_QUOTE

    def test_a_missing_top_of_the_book_is_refused(self, monkeypatch):
        _quotes_now(monkeypatch)
        live = list(_ROW_QUOTES)
        live[0] = math.nan
        [got], report = _score([_candidate(top_asks=tuple(live))])
        assert got.model_p is None and _one_reason(report) == model_live.QUOTES_MOVED

    def test_a_pair_whose_books_were_not_read_is_not_read_either(self, monkeypatch):
        calls = []
        _quotes_now(monkeypatch, calls=calls)
        [got], report = _score([_candidate(top_asks=None)])
        assert got.model_p is None and _one_reason(report) == model_live.NO_TOP_ASKS
        assert calls == []

    def test_no_list_of_series_scores_nothing_and_reads_nothing(self, monkeypatch):
        calls = []
        _quotes_now(monkeypatch, calls=calls)
        pairs = [_candidate(), _candidate(held=object())]
        got, report = _score(pairs, series=None)
        assert [pair.model_p for pair in got] == [None, None]
        assert [reason for _a, _b, reason in report.not_scored] == [model_live.NO_LISTING] * 2
        assert report.reason_counts() == {model_live.NO_LISTING: 2}
        assert calls == []

    @pytest.mark.parametrize(("pair", "reason"), [
        (lambda: _candidate(_market_of(_B), _market_of(_A)), model_live.A_NOT_EARLIER),
        (lambda: _candidate(market_b=_market(_B.ticker, _B.event_ticker, title=_A.title,
                                             subtitle=_A.subtitle,
                                             event_title=_A.event_title)),
         model_live.SAME_DAY_DEADLINES),
        (lambda: _candidate(market_a=_market(_A.ticker, _A.event_ticker, title="Soon?",
                                             subtitle="Soon", event_title=_A.event_title)),
         model_live.DEADLINE_UNREAD),
    ], ids=["a-not-earlier", "same-day", "unread-deadline"])
    def test_a_pair_refused_before_its_candles_is_not_read(self, monkeypatch, pair, reason):
        calls = []
        _quotes_now(monkeypatch, calls=calls)
        [got], report = _score([pair()])
        assert got.model_p is None and _one_reason(report) == reason
        assert calls == []

    def test_a_failed_candle_read_is_not_scored(self, monkeypatch):
        _stub_reads(monkeypatch, {_A.ticker: [_candle(_SCORE_HOUR, 0.58, 0.56)], _B.ticker: None})
        [got], report = _score([_candidate()])
        assert got.model_p is None and _one_reason(report) == model_live.CANDLES_UNREAD

    def test_a_forecast_that_is_not_a_number_is_not_used(self, monkeypatch):
        _quotes_now(monkeypatch)
        [got], report = _score([_candidate()], _model(estimator=_NotANumber()))
        assert got.model_p is None and _one_reason(report) == model_live.NO_FORECAST

    def test_an_error_on_one_pair_leaves_the_others_scored(self, monkeypatch):
        # The ETH pair's earlier series is listed with no (category, tags), so
        # filing it raises; the BTC pairs around it are still scored
        eth_a, eth_b = fx.PAIRS[3]
        _quotes_now(monkeypatch, extra={
            eth_a.ticker: [_candle(_SCORE_HOUR, 0.20, 0.18)],
            eth_b.ticker: [_candle(_SCORE_HOUR, 0.30, 0.28)]})
        series = {**_ALL_SERIES, eth_a.series: "Crypto"}
        pairs = [_candidate(), _candidate(_market_of(eth_a), _market_of(eth_b),
                                          top_asks=(0.20, 0.82, 0.30, 0.72)), _candidate()]
        got, report = _score(pairs, series=series)
        assert [pair.model_p is not None for pair in got] == [True, False, True]
        assert report.not_scored == ((eth_a.ticker, eth_b.ticker, model_live.SCORING_FAILED),)

    def test_every_pair_keeps_its_place_and_no_old_chance_survives(self, monkeypatch):
        _quotes_now(monkeypatch)
        pairs = [_candidate(top_asks=None, model_p=0.9), _candidate(),
                 _candidate(pair_type="same_title", model_p=0.8)]
        got, _report = _score(pairs)
        assert [pair.top_asks for pair in got] == [None, _ROW_QUOTES, _ROW_QUOTES]
        assert [pair.pair_type for pair in got] == ["time_series"] * 2 + ["same_title"]
        assert got[0].model_p is None and got[2].model_p is None
        assert got[1].model_p is not None

    def test_an_add_on_is_scored_the_same_way(self, monkeypatch):
        _quotes_now(monkeypatch)
        held = scanner.HeldPair(sides=((_A.ticker, "yes"), (_B.ticker, "no")), count=5.0,
                                cost_dollars=4.5, value_dollars=4.6, fees_dollars=0.1)
        got, report = _score([_candidate(), _candidate(held=held)])
        assert got[0].model_p == got[1].model_p is not None
        assert got[1].held is held
        assert [scored.add_on for scored in report.scored] == [False, True]

    def test_each_market_is_read_once_for_every_pair_it_is_on(self, monkeypatch):
        calls = []
        _quotes_now(monkeypatch, calls=calls)
        got, _report = _score([_candidate(), _candidate(), _candidate(top_asks=None)])
        assert sorted(call[0] for call in calls) == sorted([_A.ticker, _B.ticker])
        assert [call[2:] for call in calls] == [
            (_SCORE_HOUR - model_live.candle_span_seconds(), _SCORE_HOUR)] * 2

    def test_reads_for_another_hour_are_a_mistake(self):
        with pytest.raises(ValueError, match="not the scoring hour"):
            _score([_candidate()], reads=model_live.CandleReads(object(),
                                                               _SCORE_HOUR - _HOUR))


class TestAModelOfFewColumnsRunsEveryTest:
    """
    A model whose columns hold none of the four asks and none of the quote
    ages still has every test run on the whole row: a quote older than 168
    hours and a 3-cent move are refused, and a fresh quote is scored as the
    pair database's row would be.
    """

    _COLUMNS = ("a_mid_chg_1d", "mid_spread_chg_1w", "gap_days")

    def test_a_quote_older_than_168_hours_is_refused(self, monkeypatch):
        _quotes_now(monkeypatch, b=[_candle(_SCORE_HOUR - 169 * _HOUR, 0.70, 0.68)])
        [got], report = _score([_candidate()], _model(self._COLUMNS))
        assert got.model_p is None and _one_reason(report) == model_live.NO_CURRENT_QUOTE

    def test_a_three_cent_move_is_refused(self, monkeypatch):
        _quotes_now(monkeypatch)
        [got], report = _score([_candidate(top_asks=(0.58, 0.41, 0.70, 0.32))],
                               _model(self._COLUMNS))
        assert got.model_p is None and _one_reason(report) == model_live.QUOTES_MOVED

    def test_a_fresh_quote_is_scored_as_the_database_row(self, written_db, monkeypatch):
        _onehot, stored = _stored(written_db, _A.ticker)
        want = [row for row in stored if all(
            row[name] is not None for name in ("a_yes_ask", "a_no_ask", "b_yes_ask",
                                               "b_no_ask"))][-1]
        model = model_live.load_pinned_model(_pin_payload(_payload(self._COLUMNS, {})))
        _fixture_reads(monkeypatch)
        quotes = (want["a_yes_ask"], want["a_no_ask"], want["b_yes_ask"], want["b_no_ask"])
        [got], report = model_live.score_pairs(
            object(), [_candidate(top_asks=quotes)], model,
            now=datetime.fromtimestamp(want["ts"] + _HOUR + 60, tz=UTC),
            series_categories=_ALL_SERIES)
        stored_inputs = np.array([[np.nan if want[name] is None else want[name]
                                   for name in self._COLUMNS]], dtype=np.float32)
        assert got.model_p == float(model_live.forecast(model.estimator, stored_inputs)[0])
        assert report.scored[0].largest_drift == 0.0


def _held(yes: str = _A.ticker, no: str = _B.ticker) -> scanner.HeldPair:
    """
    A held exact pair: YES on one market, NO on the other.

    Args:
        yes (str): The market held YES.
        no (str): The market held NO.

    Returns:
        scanner.HeldPair: The pair, its sides sorted by ticker.
    """
    return scanner.HeldPair(sides=tuple(sorted(((yes, "yes"), (no, "no")))), count=5.0,
                            cost_dollars=4.5, value_dollars=4.6, fees_dollars=0.1)


_MARKETS = {_A.ticker: _market_of(_A), _B.ticker: _market_of(_B)}


def _scorer(model=None, *, series=_ALL_SERIES, markets=None, reads=None):
    """
    A HeldScorer at the tests' scoring hour.

    Args:
        model: The model (_model() by default).
        series: Kalshi's list of series.
        markets: The run's markets by ticker (both rungs by default).
        reads: Shared candle reads, if any.

    Returns:
        model_live.HeldScorer: The scorer.
    """
    return model_live.HeldScorer(object(), _model() if model is None else model,
                                 hour=_SCORE_HOUR, series_categories=series,
                                 markets_by_ticker=_MARKETS if markets is None else markets,
                                 reads=reads)


class TestHeldScorer:
    """
    HeldScorer scores one held pair (the market held YES as A) from the same
    reads and row as score_pairs, or says why it cannot.
    """

    def test_a_lone_leg_is_never_scored(self, monkeypatch):
        calls = []
        _quotes_now(monkeypatch, calls=calls)
        lone = scanner.HeldPair(sides=((_B.ticker, "no"),), count=5.0, cost_dollars=3.0,
                                value_dollars=3.1, fees_dollars=0.1)
        assert _scorer()(lone) == model_live.LONE_LEG
        assert calls == []

    def test_sides_held_the_other_way_round_are_refused(self, monkeypatch):
        # YES on the later market, NO on the earlier: A is not the earlier
        _quotes_now(monkeypatch)
        assert _scorer()(_held(yes=_B.ticker, no=_A.ticker)) == model_live.A_NOT_EARLIER

    def test_two_markets_held_on_one_side_are_refused(self, monkeypatch):
        _quotes_now(monkeypatch)
        both_yes = scanner.HeldPair(sides=((_A.ticker, "yes"), (_B.ticker, "yes")),
                                    count=5.0, cost_dollars=4.5, value_dollars=4.6,
                                    fees_dollars=0.1)
        assert _scorer()(both_yes) == model_live.NOT_YES_AND_NO

    def test_a_market_missing_from_the_run_s_list_is_refused(self, monkeypatch):
        _quotes_now(monkeypatch)
        assert _scorer(markets={_A.ticker: _market_of(_A)})(_held()) == \
            model_live.MARKET_NOT_LISTED

    def test_a_quote_older_than_168_hours_is_refused(self, monkeypatch):
        _quotes_now(monkeypatch, a=[_candle(_SCORE_HOUR - 169 * _HOUR, 0.58, 0.56)])
        assert _scorer()(_held()) == model_live.NO_CURRENT_QUOTE

    def test_a_forecast_that_is_not_a_number_is_refused(self, monkeypatch):
        _quotes_now(monkeypatch)
        assert _scorer(_model(estimator=_NotANumber()))(_held()) == model_live.NO_FORECAST

    def test_an_error_is_a_reason_never_a_crash(self, monkeypatch):
        _quotes_now(monkeypatch)
        # A listing whose entry for the pair's series is not (category, tags)
        broken = {**_ALL_SERIES, _A.series: "Crypto"}
        assert _scorer(series=broken)(_held()) == model_live.SCORING_FAILED
        assert _scorer()(SimpleNamespace(sides=None)) == model_live.SCORING_FAILED

    def test_reads_for_another_hour_are_a_mistake(self):
        with pytest.raises(ValueError, match="not the scoring hour"):
            _scorer(reads=model_live.CandleReads(object(), _SCORE_HOUR + _HOUR))


# ── Parity: the live paths give the database's row ─────────────────────────────

# The quiet pair's row hour: 2025-06-10 12:00 UTC
_QUIET_HOUR = int(datetime(2025, 6, 10, 12, tzinfo=UTC).timestamp())
_DAY = 24 * _HOUR


def _quiet_pair(old_candle_days: int) -> tuple[fx.Contract, fx.Contract]:
    """
    A pair on two events whose contract B trades rarely, for the parity tests.

    Contract A (deadline Jun 20, 2025) has a candle every hour for the two
    days up to _QUIET_HOUR. Contract B (deadline Jun 28, 2025) is quiet: one
    candle old_candle_days days before _QUIET_HOUR and, when that is at most
    30 days, one more 3 hours before it, so its quote at the hour is fresh;
    with an older candle it has that candle alone.

    Args:
        old_candle_days (int): How many days before the hour B's old candle ended.

    Returns:
        tuple[fx.Contract, fx.Contract]: Contract A, then contract B.
    """
    start = _QUIET_HOUR - 48 * _HOUR
    a_candles = tuple(fx.Candle(start + i * _HOUR, 0.30 + 0.001 * i, 0.27 + 0.001 * i,
                                10 + i, 500 + i) for i in range(49))
    b_candles = (fx.Candle(_QUIET_HOUR - old_candle_days * _DAY, 0.42, 0.37, 12, 300),)
    if old_candle_days <= 30:
        b_candles += (fx.Candle(_QUIET_HOUR - 3 * _HOUR, 0.46, 0.43, 5, 310),)
    opened = _QUIET_HOUR - 60 * _DAY
    a = fx.Contract(
        "KXFEDCUTA-25JUN20", "KXFEDCUTA-25JUN20", "KXFEDCUTA", "Fed cut by Jun 20, 2025?",
        "Will the Fed cut rates by Jun 20, 2025?", "By Jun 20, 2025", "Economics", ("Fed",),
        date(2025, 6, 20), opened, int(datetime(2025, 6, 20, 22, tzinfo=UTC).timestamp()),
        int(datetime(2025, 6, 21, 14, tzinfo=UTC).timestamp()), "no", 1.0, a_candles)
    b = fx.Contract(
        "KXFEDCUTB-25JUN28", "KXFEDCUTB-25JUN28", "KXFEDCUTB", "Fed cut by Jun 28, 2025?",
        "Will the Fed cut rates by Jun 28, 2025?", "By Jun 28, 2025", "Economics", ("Fed",),
        date(2025, 6, 28), opened, int(datetime(2025, 6, 28, 22, tzinfo=UTC).timestamp()),
        int(datetime(2025, 6, 29, 14, tzinfo=UTC).timestamp()), "no", 1.0, b_candles)
    return a, b


def _write_pair(path: Path, a: fx.Contract, b: fx.Contract) -> dict:
    """
    Write one pair with the pair database's own writer, and give its contracts' candles.

    Args:
        path (Path): Where the database goes.
        a (fx.Contract): Contract A.
        b (fx.Contract): Contract B.

    Returns:
        dict: Ticker -> its candles as the candle reads give them.
    """
    candles = {c.ticker: _fixture_candles(c) for c in (a, b)}
    key = scanner.time_series_group_key(f"{a.event_title} | {a.title}", a.subtitle)
    path.parent.mkdir(parents=True, exist_ok=True)
    _write(path, [pair_db.PotentialPair(_leg_of(a), _leg_of(b), key)], candles.get,
           series={c.series: (c.category, c.tags) for c in (a, b)}, minutes_for=candles.get)
    return candles


def _row_at(stored: list[dict], hour_ts: int) -> dict:
    """
    The database's row for one hour.

    Args:
        stored (list[dict]): The pair's rows (_stored).
        hour_ts (int): The hour.

    Returns:
        dict: The row.
    """
    [row] = [row for row in stored if row["ts"] == hour_ts]
    return row


def _stored_inputs(row: dict, columns) -> np.ndarray:
    """
    A database row's values for these columns, as the model reads them.

    Args:
        row (dict): The database's row.
        columns: The model's columns, in its order.

    Returns:
        np.ndarray: One row of float32, NaN for an empty value.
    """
    return np.array([[np.nan if row[name] is None else row[name] for name in columns]],
                    dtype=np.float32)


class TestLivePathsGiveTheDatabaseRow:
    """
    Parity between live scoring and the pair database: for a ladder, a pair
    on two events and a pair one of whose markets trades rarely, a run
    started in the middle of an hour scores each pair (score_pairs) and each
    held pair (HeldScorer, on the same reads) at the model's forecast of the
    database writer's own row for the last whole hour before the run, in
    the model's column order, reading each market once. A quiet market's
    whole row is the database's while its old candle is within the 37 days
    the run reads; one whose every candle is older differs only in its
    quote age and its volumes (the database counts from a candle the run
    does not read), and is never scored, having no quote.
    """

    @staticmethod
    def _cases(tmp_path, which: str) -> tuple[Path, fx.Contract, fx.Contract, dict, int]:
        """
        One parity case: its database, its two contracts, their candles and the row's hour.

        Args:
            tmp_path (Path): The test's folder.
            which (str): "ladder", "two-events" or "quiet".

        Returns:
            tuple: The database, contract A, contract B, the candles by
                ticker and the hour of the latest row whose four asks are all
                there.
        """
        if which == "quiet":
            a, b = _quiet_pair(20)
        else:
            a, b = fx.PAIRS[0 if which == "ladder" else 3]
        path = tmp_path / which / "pair_data.sqlite"
        candles = _write_pair(path, a, b)
        _onehot, stored = _stored(path, a.ticker)
        hour = [row for row in stored if all(row[name] is not None for name in (
            "a_yes_ask", "a_no_ask", "b_yes_ask", "b_no_ask"))][-1]["ts"]
        return path, a, b, candles, hour

    @pytest.mark.parametrize("which", ["ladder", "two-events", "quiet"])
    def test_a_run_started_mid_hour_scores_new_and_held_pairs_at_the_database_row(
            self, tmp_path, monkeypatch, which):
        path, a, b, candles, hour = self._cases(tmp_path, which)
        onehot, stored = _stored(path, a.ticker)
        want = _row_at(stored, hour)
        columns = pair_features.model_input_columns(onehot)
        model = model_live.load_pinned_model(_pin_payload(_payload(columns, onehot)))
        calls = []
        _stub_reads(monkeypatch, candles, calls)
        # Every input row handed to the model, through the one forecast rule
        handed = []
        real_forecast = model_live.forecast

        def spy(estimator, inputs):
            """Record the rows the model is handed, then forecast as the real rule does."""
            handed.append(np.array(inputs, copy=True))
            return real_forecast(estimator, inputs)

        monkeypatch.setattr(model_live, "forecast", spy)
        series = {c.series: (c.category or "", c.tags) for c in (a, b)}
        # 37 minutes into the hour after the row's: the last whole hour is the row's
        now = datetime.fromtimestamp(hour + _HOUR + 37 * 60, tz=UTC)
        assert model_live.scoring_hour(now) == hour
        reads = _reads(model_live.scoring_hour(now))
        quotes = (want["a_yes_ask"], want["a_no_ask"], want["b_yes_ask"], want["b_no_ask"])
        [got], report = model_live.score_pairs(
            object(), [_candidate(_market_of(a), _market_of(b), top_asks=quotes)], model,
            now=now, series_categories=series, reads=reads)
        # The model was handed the database's whole row, in its column order
        stored_inputs = _stored_inputs(want, columns)
        [inputs] = handed
        assert inputs.shape == (1, len(columns)) and inputs.dtype == np.float32
        assert np.array_equal(inputs, stored_inputs, equal_nan=True)
        expected = float(real_forecast(model.estimator, stored_inputs)[0])
        assert got.model_p == expected and report.not_scored == ()
        assert report.hour_ts == hour and report.scored[0].largest_drift == 0.0
        # The same pair held: the same chance, at the row's four asks, from the same reads
        scorer = model_live.HeldScorer(
            object(), model, hour=hour, series_categories=series,
            markets_by_ticker={a.ticker: _market_of(a), b.ticker: _market_of(b)}, reads=reads)
        score = scorer(_held(yes=a.ticker, no=b.ticker))
        assert score == config.ModelScore(p=expected, row_quotes=quotes)
        assert len(handed) == 2 and np.array_equal(handed[1], stored_inputs, equal_nan=True)
        assert sorted(call[0] for call in calls) == sorted([a.ticker, b.ticker])

    def test_a_quiet_market_s_whole_row_is_the_database_row(self, tmp_path, monkeypatch):
        # B's only candle older than three hours ended 20 days before the
        # hour: inside the 30-day volume window, too old to carry its quote
        a, b = _quiet_pair(20)
        path = tmp_path / "quiet" / "pair_data.sqlite"
        candles = _write_pair(path, a, b)
        onehot, stored = _stored(path, a.ticker)
        _stub_reads(monkeypatch, candles)
        columns = pair_features.model_input_columns(onehot)
        model = _loaded(columns, onehot)
        hours = [row["ts"] for row in stored]
        assert _QUIET_HOUR in hours and hours[0] == _QUIET_HOUR - 48 * _HOUR
        for hour_ts in hours:
            want = _row_at(stored, hour_ts)
            row = model_live.build_row(_market_of(a), _market_of(b),
                                       _reads(hour_ts),
                                       series_categories={c.series: (c.category, c.tags)
                                                          for c in (a, b)}, model=model)
            assert list(row.values) == list(columns)
            for name in columns:
                assert _same(row.values[name], want[name]), (hour_ts, name)
            assert np.array_equal(row.inputs, _stored_inputs(want, columns), equal_nan=True)
        # The old candle counts in B's month of volume, and its quote is stale
        last = _row_at(stored, _QUIET_HOUR)
        assert last["b_volume_1m"] == 12 + 5 and last["b_mid_chg_1m"] is None

    def test_a_long_history_s_volatilities_are_the_database_s(self, tmp_path, monkeypatch):
        # 60 days of prices with holes in them, so a run, which reads 37 days, starts its
        # reads in the middle. One hole lies across the start of the last hour's 30 days:
        # the price there is 161 hours old, near the oldest a run reads and may use
        rng = random.Random(1228)
        legs = []
        for leg, low in zip(_quiet_pair(20), (0.30, 0.50), strict=True):
            candles = []
            for hour in range(60 * 24 + 1):
                # Eight hours in every fifty have no candle, and now and then nobody bids
                if hour % 50 >= 8 and not 560 <= hour < 760:
                    ask = round(low + rng.randint(0, 9) / 100, 2)
                    bid = rng.choice([None, round(ask - 0.03, 2)])
                    candles.append(fx.Candle(_QUIET_HOUR - (60 * 24 - hour) * _HOUR, ask, bid, 1, 100))
            legs.append(dataclasses.replace(leg, candles=tuple(candles)))
        path = tmp_path / "long" / "pair_data.sqlite"
        _stub_reads(monkeypatch, _write_pair(path, *legs))
        onehot, stored = _stored(path, legs[0].ticker)
        columns = pair_features.model_input_columns(onehot)
        series = {leg.series: (leg.category, leg.tags) for leg in legs}
        # Twelve hours over the last 45 days that have prices
        late = [row for row in stored if row["ts"] <= _QUIET_HOUR][::-95][:12]
        assert len(late) == 12 and late[0]["ts"] == _QUIET_HOUR
        for want in late:
            row = model_live.build_row(*(_market_of(leg) for leg in legs), _reads(want["ts"]),
                                       series_categories=series, model=_loaded(columns, onehot))
            for name in pair_features.VOLATILITY_COLUMNS:
                # A number, and the same one to the last digit
                assert want[name] is not None and row.values[name] == want[name], name
            for name in pair_features.VOLATILITY_RATIO_COLUMNS:
                assert _same(row.values[name], want[name]), name
                # Empty only where the longer window saw no jump
                price, longer = name.split("_volatility_pct_")[0], name.rsplit("_of_", 1)[1]
                assert (want[name] is None) == (want[f"{price}_volatility_{longer}"] == 0), name

    def test_a_market_quiet_past_the_read_window_differs_only_in_unscored_columns(
            self, tmp_path, monkeypatch):
        # B's one candle ended 40 days before the hour (10 days before the
        # 30-day window's start, past the 37 days a run reads): the database
        # still counts its quote's age and its volumes (0), and compares those
        # with A's; the live row has no candle to count from (empty). Neither
        # has a quote, so the pair is never scored either way
        a, b = _quiet_pair(40)
        path = tmp_path / "stale" / "pair_data.sqlite"
        candles = _write_pair(path, a, b)
        onehot, stored = _stored(path, a.ticker)
        _stub_reads(monkeypatch, candles)
        columns = pair_features.model_input_columns(onehot)
        series = {c.series: (c.category, c.tags) for c in (a, b)}
        want = _row_at(stored, _QUIET_HOUR)
        row = model_live.build_row(_market_of(a), _market_of(b),
                                   _reads(_QUIET_HOUR),
                                   series_categories=series, model=_loaded(columns, onehot))
        differ = [name for name in columns if not _same(row.values[name], want[name])]
        volumes = [f"b_volume_{suffix}" for suffix, _seconds in config.PAIR_FEATURE_WINDOWS]
        compared = [f"volume_{size}diff_pct_{suffix}" for size in ("", "abs_")
                    for suffix in config.PAIR_VOLUME_DIFF_WINDOWS]
        assert differ == ["b_quote_age_h", *volumes, *compared]
        assert want["b_quote_age_h"] == 40 * 24 and math.isnan(row.values["b_quote_age_h"])
        assert all(want[name] == 0 and math.isnan(row.values[name]) for name in volumes)
        assert all(want[name] in (-200, 0, 200) and math.isnan(row.values[name])
                   for name in compared)
        assert want["b_yes_ask"] is None and math.isnan(row.values["b_yes_ask"])
        model = model_live.load_pinned_model(_pin_payload(_payload(columns, onehot)))
        [got], report = model_live.score_pairs(
            object(), [_candidate(_market_of(a), _market_of(b))], model,
            now=datetime.fromtimestamp(_QUIET_HOUR + _HOUR, tz=UTC),
            series_categories=series, reads=_reads(_QUIET_HOUR))
        assert got.model_p is None and _one_reason(report) == model_live.NO_CURRENT_QUOTE


# ── Trades and later deadlines ───────────────────────────────────────────────

def _three_deadlines() -> tuple[fx.Contract, fx.Contract, fx.Contract]:
    """
    One question at three deadlines, on three series: the quiet pair and a contract C after it.

    Contract C (deadline Jul 10, 2025) has a candle every hour for the day
    before _QUIET_HOUR, 14 cents dearer than contract B.

    Returns:
        tuple[fx.Contract, fx.Contract, fx.Contract]: A, B and C.
    """
    a, b = _quiet_pair(20)
    candles = tuple(fx.Candle(_QUIET_HOUR - i * _HOUR, 0.60, 0.57, 3, 90)
                    for i in range(24, -1, -1))
    c = dataclasses.replace(
        b, ticker="KXFEDCUTC-25JUL10", event_ticker="KXFEDCUTC-25JUL10", series="KXFEDCUTC",
        event_title="Fed cut by Jul 10, 2025?", title="Will the Fed cut rates by Jul 10, 2025?",
        subtitle="By Jul 10, 2025", stated_deadline=date(2025, 7, 10),
        close_ts=int(datetime(2025, 7, 10, 22, tzinfo=UTC).timestamp()),
        settlement_ts=int(datetime(2025, 7, 11, 14, tzinfo=UTC).timestamp()), candles=candles)
    return a, b, c


def _some_trades(count: int, side: str, *, first_hour: int) -> list[tuple]:
    """
    Trades of two contracts each, one an hour, half an hour into it.

    Args:
        count (int): How many.
        side (str): "yes" or "no".
        first_hour (int): Hours before _QUIET_HOUR of the first.

    Returns:
        list[tuple]: The trades, oldest first.
    """
    return [((_QUIET_HOUR - (first_hour - i) * _HOUR + 1_800) * 1000, 0.4, 2.0, side)
            for i in range(count)]


class TestOneMinutePrices:
    """
    A model that reads a volatility has both contracts' one-minute candles
    read, and a read that failed or came back short in any hour costs the pair
    its score; any other model sends no request for them.
    """

    @staticmethod
    def _build(monkeypatch, columns, minutes) -> tuple:
        """
        Build the quiet pair's row at _QUIET_HOUR for a model of these columns.

        Args:
            monkeypatch: pytest's monkeypatch.
            columns: The columns the model reads.
            minutes (dict): Changes to the one-minute candles, by ticker.

        Returns:
            tuple: build_row's answer and the reads of one-minute candles.
        """
        a, b = _quiet_pair(20)
        minute_calls = []
        _stub_reads(monkeypatch, {c.ticker: _fixture_candles(c) for c in (a, b)},
                    minutes=minutes, minute_calls=minute_calls)
        got = model_live.build_row(
            _market_of(a), _market_of(b), _reads(_QUIET_HOUR),
            series_categories={c.series: (c.category, c.tags) for c in (a, b)},
            model=_loaded(columns, {}))
        return got, minute_calls

    def test_a_model_that_does_not_read_them_sends_no_request(self, monkeypatch):
        row, minute_calls = self._build(monkeypatch, ("mid_spread_chg_1d", "a_yes_ask"), {})
        assert minute_calls == []
        assert all(math.isnan(row.values[name]) for name in (
            *pair_features.VOLATILITY_COLUMNS, *pair_features.VOLATILITY_RATIO_COLUMNS))

    @pytest.mark.parametrize("name", ["a_volatility_1h", "a_volatility_pct_1h_of_1d"])
    def test_one_of_the_columns_is_enough_to_read_both(self, monkeypatch, name):
        a, b = _quiet_pair(20)
        row, minute_calls = self._build(monkeypatch, (name,), {})
        firsts = [_fixture_candles(leg)[0]["ts"] - _HOUR for leg in (a, b)]
        assert minute_calls == [
            (leg.ticker, max(first, _QUIET_HOUR - 30 * 24 * _HOUR), _QUIET_HOUR)
            for leg, first in zip((a, b), firsts, strict=True)]
        assert not any(math.isnan(row.values[f"{what}_volatility_1h"])
                       for what in ("a", "b", "spread"))

    @pytest.mark.parametrize("leg", [0, 1])
    def test_a_failed_read_gives_no_row(self, monkeypatch, leg):
        ticker = _quiet_pair(20)[leg].ticker
        got, _calls = self._build(monkeypatch, ("spread_volatility_1h",), {ticker: None})
        assert got == model_live.MINUTES_UNREAD

    @pytest.mark.parametrize("leg", [0, 1])
    def test_candles_that_stop_short_of_the_hourly_price_give_no_row(self, monkeypatch, leg):
        contract = _quiet_pair(20)[leg]
        last = _fixture_candles(contract)[-1]
        short = [{**last, "ts": _QUIET_HOUR - 1_800, "yes_ask_close": last["yes_ask_close"] + 0.02}]
        got, _calls = self._build(monkeypatch, ("spread_volatility_1h",),
                                  {contract.ticker: short})
        assert got == model_live.MINUTES_UNREAD

    @pytest.mark.parametrize("leg", [0, 1])
    @pytest.mark.parametrize("left", [0, 1], ids=["all missing", "only the oldest there"])
    def test_an_answer_with_no_candles_gives_no_row_though_the_price_stood_still(
            self, monkeypatch, leg, left):
        # Every hourly price is the same, so the price at the end of the hour proves nothing
        contract = _quiet_pair(20)[leg]
        quote = _fixture_candles(contract)[-1]
        still = [{**quote, "ts": _QUIET_HOUR - hours * _HOUR} for hours in (50, 30, 1)]
        whole, short = [dict(c) for c in still], [dict(c) for c in still[:left]]
        others = {c.ticker: _fixture_candles(c) for c in _quiet_pair(20)}
        for minutes, want in ((whole, model_live.ModelRow), (short, str)):
            _stub_reads(monkeypatch, {**others, contract.ticker: still},
                        minutes={contract.ticker: minutes})
            reads = _reads(_QUIET_HOUR)
            got = model_live.build_row(
                *(_market_of(c) for c in _quiet_pair(20)), reads,
                series_categories={c.series: (c.category, c.tags) for c in _quiet_pair(20)},
                model=_loaded(("spread_volatility_1w",), {}))
            assert isinstance(got, want), got
        assert got == model_live.MINUTES_UNREAD

    def test_score_pairs_reads_them_ahead_and_warns_when_it_could_not(self, monkeypatch, caplog):
        a, b = _quiet_pair(20)
        row, _calls = self._build(monkeypatch, ("a_yes_ask",), {})
        pair = _candidate(_market_of(a), _market_of(b), top_asks=row.row_quotes)
        candles = {leg.ticker: _fixture_candles(leg) for leg in (a, b)}
        build_row = model_live.build_row
        for minutes, reason in (({}, None), ({b.ticker: None}, model_live.MINUTES_UNREAD)):
            minute_calls = []
            _stub_reads(monkeypatch, candles, minutes=minutes, minute_calls=minute_calls)
            read_before_scoring = []
            monkeypatch.setattr(model_live, "build_row", lambda *args, **kwargs: (
                read_before_scoring.append(len(minute_calls)) or build_row(*args, **kwargs)))
            caplog.clear()
            # Two pairs of the same two markets: each market is asked for once
            got, report = model_live.score_pairs(
                object(), [pair, pair], _loaded(("a_volatility_1h",), {}),
                now=datetime.fromtimestamp(_QUIET_HOUR + _HOUR, tz=UTC),
                series_categories={leg.series: (leg.category, leg.tags) for leg in (a, b)})
            assert sorted(call[0] for call in minute_calls) == sorted(candles)
            # Both were read before the first pair was scored, several at a time
            assert read_before_scoring == [2, 2]
            if reason is None:
                assert all(p.model_p is not None for p in got) and report.not_scored == ()
                continue
            assert all(p.model_p is None for p in got)
            assert {problem for *_pair, problem in report.not_scored} == {reason}
            assert any(reason in r.getMessage() and r.levelname == "WARNING"
                       for r in caplog.records)


class TestTradesAndLaterDeadlines:
    """
    A model that reads net buying or the neighbouring deadlines' pace gets
    the pair database's own values for them; one that reads neither sends no
    request for them; and a read that fails costs the pair its score.
    """

    def _written(self, tmp_path) -> tuple[Path, tuple, dict, dict]:
        """
        Write the three contracts' pairs with the pair database's own writer.

        Args:
            tmp_path (Path): The test's folder.

        Returns:
            tuple: The database, the three contracts, their candles and their
                trades, by ticker.
        """
        a, b, c = _three_deadlines()
        candles = {leg.ticker: _fixture_candles(leg) for leg in (a, b, c)}
        trades = {a.ticker: _some_trades(6, "yes", first_hour=40)
                  + _some_trades(3, "no", first_hour=20),
                  b.ticker: _some_trades(8, "no", first_hour=30), c.ticker: []}
        path = tmp_path / "three" / "pair_data.sqlite"
        path.parent.mkdir()
        key = scanner.time_series_group_key(f"{a.event_title} | {a.title}", a.subtitle)
        _write(path, [pair_db.PotentialPair(_leg_of(x), _leg_of(y), key)
                      for x, y in ((a, b), (b, c), (a, c))], candles.get,
               series={leg.series: (leg.category, leg.tags) for leg in (a, b, c)},
               trades_for=trades.get, minutes_for=candles.get, data_through=date(2025, 8, 1))
        return path, (a, b, c), candles, trades

    def test_every_hour_is_the_database_row(self, tmp_path, monkeypatch):
        path, (a, b, c), candles, trades = self._written(tmp_path)
        onehot, _rows = _stored(path, a.ticker)
        columns = pair_features.model_input_columns(onehot)
        _stub_reads(monkeypatch, candles, trades=trades)
        markets = [_market_of(leg) for leg in (a, b, c)]
        filled = {name: 0 for name in (*pair_features.TRADE_COLUMNS,
                                       pair_features.NEIGHBOUR_COLUMN)}
        rows = self._pair_rows(path, a, b)
        for want in rows:
            row = model_live.build_row(
                markets[0], markets[1], _reads(want["ts"], markets),
                series_categories={leg.series: (leg.category, leg.tags) for leg in (a, b, c)},
                model=_loaded(columns, onehot))
            for name in columns:
                assert _same(row.values[name], want[name]), (want["ts"], name)
            for name in filled:
                filled[name] += want[name] is not None
        # The comparison above compared numbers, not only empty values
        assert all(count > 0 for count in filled.values()), filled

    @staticmethod
    def _pair_rows(path: Path, a: fx.Contract, b: fx.Contract) -> list[dict]:
        """
        Read one pair's rows whole, by both its contracts.

        Args:
            path (Path): The database.
            a (fx.Contract): Contract A.
            b (fx.Contract): Contract B.

        Returns:
            list[dict]: Each hourly row as column -> value, oldest first.
        """
        conn = pair_db.open_read_only(path)
        try:
            cursor = conn.execute(
                "SELECT s.*, p.*, o.* FROM snapshots AS s JOIN pairs AS p USING (pair_id) "
                "JOIN pair_onehot AS o USING (pair_id) WHERE p.ticker_a = ? AND p.ticker_b = ? "
                "ORDER BY s.ts", (a.ticker, b.ticker))
            names = [column[0] for column in cursor.description]
            return [dict(zip(names, row, strict=True)) for row in cursor]
        finally:
            conn.close()

    def _build(self, monkeypatch, columns, *, candles=None, trades=None, markets=None):
        """
        Build the quiet pair's row at _QUIET_HOUR for a model of these columns.

        Args:
            monkeypatch: pytest's monkeypatch.
            columns: The columns the model reads.
            candles (dict | None): Changes to the candles, by ticker.
            trades (dict | None): Changes to the trades, by ticker.
            markets: The run's markets; the three contracts by default.

        Returns:
            tuple: build_row's answer, the tickers whose candles were read
                and the reads of trades.
        """
        legs = _three_deadlines()
        calls, trade_calls = [], []
        _stub_reads(monkeypatch, {**{c.ticker: _fixture_candles(c) for c in legs},
                                  **(candles or {})}, calls,
                    trades=trades, trade_calls=trade_calls)
        listed = [_market_of(c) for c in legs]
        got = model_live.build_row(
            listed[0], listed[1], _reads(_QUIET_HOUR, listed if markets is None else markets),
            series_categories={c.series: (c.category, c.tags) for c in legs},
            model=_loaded(columns, {}))
        return got, [call[0] for call in calls], trade_calls

    def test_a_model_that_reads_neither_sends_no_request_for_them(self, monkeypatch):
        a, b, _c = _three_deadlines()
        row, read, trade_calls = self._build(monkeypatch, ("gate_mid_spread", "gap_days"))
        assert read == [a.ticker, b.ticker] and trade_calls == []
        for name in (*pair_features.TRADE_COLUMNS, pair_features.NEIGHBOUR_COLUMN):
            assert math.isnan(row.values[name])

    def test_trades_are_read_over_the_week_up_to_the_hour(self, monkeypatch):
        a, b, _c = _three_deadlines()
        row, read, trade_calls = self._build(
            monkeypatch, ("net_buying_diff_1w",),
            trades={a.ticker: _some_trades(5, "yes", first_hour=9)})
        assert trade_calls == [(leg.ticker, _QUIET_HOUR - 7 * _DAY, _QUIET_HOUR)
                               for leg in (a, b)]
        # B has no trades, which is an answer: too few to say, not a failed read
        assert row.values["a_net_buying_1w"] == 1.0
        assert math.isnan(row.values["net_buying_diff_1w"])
        assert read == [a.ticker, b.ticker]

    @pytest.mark.parametrize("leg", [0, 1])
    def test_trades_that_could_not_be_read_give_no_row(self, monkeypatch, leg):
        ticker = _three_deadlines()[leg].ticker
        got, _read, _calls = self._build(monkeypatch, ("a_net_buying_1w",),
                                         trades={ticker: None})
        assert got == model_live.TRADES_UNREAD

    def test_a_later_contract_whose_candles_could_not_be_read_gives_no_row(self, monkeypatch):
        a, b, c = _three_deadlines()
        got, read, trade_calls = self._build(monkeypatch, (pair_features.NEIGHBOUR_COLUMN,),
                                             candles={c.ticker: None})
        assert got == model_live.LATER_UNREAD
        assert read == [a.ticker, b.ticker, c.ticker] and trade_calls == []

    def test_no_later_contract_is_an_answer(self, monkeypatch):
        a, b, _c = _three_deadlines()
        row, read, _calls = self._build(monkeypatch, (pair_features.NEIGHBOUR_COLUMN,),
                                        markets=[_market_of(a), _market_of(b)])
        assert math.isnan(row.values[pair_features.NEIGHBOUR_COLUMN])
        assert read == [a.ticker, b.ticker]

    def test_score_pairs_reads_ahead_and_counts_each_reason(self, monkeypatch, caplog):
        a, b, c = _three_deadlines()
        listed = [_market_of(leg) for leg in (a, b, c)]
        series = {leg.series: (leg.category, leg.tags) for leg in (a, b, c)}
        row, _read, _calls = self._build(monkeypatch, ("a_yes_ask",))
        pair = _candidate(listed[0], listed[1], top_asks=row.row_quotes)
        both = ("a_net_buying_1w", pair_features.NEIGHBOUR_COLUMN)
        candles = {leg.ticker: _fixture_candles(leg) for leg in (a, b, c)}
        for changed, trades, reason in (
                ({}, {}, None), ({}, {b.ticker: None}, model_live.TRADES_UNREAD),
                ({c.ticker: None}, {}, model_live.LATER_UNREAD)):
            calls, trade_calls = [], []
            _stub_reads(monkeypatch, {**candles, **changed}, calls, trades=trades,
                        trade_calls=trade_calls)
            caplog.clear()
            [got], report = model_live.score_pairs(
                object(), [pair], _loaded(both, {}),
                now=datetime.fromtimestamp(_QUIET_HOUR + _HOUR, tz=UTC),
                series_categories=series, reads=_reads(_QUIET_HOUR, listed))
            # Each market's candles and trades are asked for once
            assert sorted(call[0] for call in calls) == sorted(candles)
            assert sorted(call[0] for call in trade_calls) == sorted([a.ticker, b.ticker])
            if reason is None:
                assert got.model_p is not None and report.not_scored == ()
                continue
            assert got.model_p is None and _one_reason(report) == reason
            assert any(reason in r.getMessage() and r.levelname == "WARNING"
                       for r in caplog.records)

    def test_without_the_run_s_markets_nothing_is_guessed(self, monkeypatch):
        a, b, _c = _three_deadlines()
        _stub_reads(monkeypatch, {leg.ticker: _fixture_candles(leg) for leg in (a, b)})
        model = _loaded((pair_features.NEIGHBOUR_COLUMN,), {})
        [got], report = model_live.score_pairs(
            object(), [_candidate(_market_of(a), _market_of(b))], model,
            now=datetime.fromtimestamp(_QUIET_HOUR + _HOUR, tz=UTC),
            series_categories={leg.series: (leg.category, leg.tags) for leg in (a, b)})
        assert got.model_p is None and _one_reason(report) == model_live.SCORING_FAILED

    def test_a_held_pair_s_scorer_looks_among_its_own_markets(self, monkeypatch):
        legs = _three_deadlines()
        calls = []
        _stub_reads(monkeypatch, {c.ticker: _fixture_candles(c) for c in legs}, calls)
        scorer = model_live.HeldScorer(
            object(), _loaded((pair_features.NEIGHBOUR_COLUMN,), {}), hour=_QUIET_HOUR,
            series_categories={c.series: (c.category, c.tags) for c in legs},
            markets_by_ticker={c.ticker: _market_of(c) for c in legs})
        score = scorer(_held(yes=legs[0].ticker, no=legs[1].ticker))
        assert isinstance(score, config.ModelScore)
        assert [call[0] for call in calls] == [c.ticker for c in legs]


# ── The single-contract models' files ────────────────────────────────────────

class _KnownByItsAsk:
    """
    A made-up single-contract model: each contract's chance of settling YES is set by its YES ask.

    Attributes:
        place (int): Where a contract's YES ask is in the row the model is handed.
        chances (dict[float, float]): YES ask in dollars, to the cent -> the chance.
    """

    def __init__(self, place: int, chances: dict[float, float]) -> None:
        """Keep the chances."""
        self.place = place
        self.chances = chances

    def predict_proba(self, inputs: np.ndarray) -> np.ndarray:
        """Give each contract's chance of settling NO, then of settling YES."""
        yes = np.array([self.chances[round(float(ask), 2)] for ask in inputs[:, self.place]])
        return np.column_stack([1.0 - yes, yes])


def _pin_single_contract_model(chances: dict[float, float]) -> config.ModelPin:
    """
    Write the final file of a single-contract kind whose model gives these chances, and pin it.

    Like a trained one it reads every hourly column of each contract, so a run
    asks for the one-minute prices and the trades of both.

    Args:
        chances (dict[float, float]): Each contract's YES ask in dollars, to the
            cent -> its chance of settling YES.

    Returns:
        config.ModelPin: The file's pin, of the kind "contract_xgboost".
    """
    own = tuple(f"{model_wrappers.OWN_PREFIX}{name}" for name in pair_features.CONTRACT_COLUMNS)
    columns = tuple(model_wrappers.leg_column(name, leg) for leg in ("a", "b") for name in own)
    model = model_wrappers.PairFromContracts(
        _KnownByItsAsk(own.index("own_yes_ask"), chances), columns, own).fit()
    kind = "contract_xgboost"
    return _pin_payload(_payload(columns, {}, model=model, kind=kind), kind=kind)


class TestSingleContractFiles:
    """
    A live run loads and scores a single-contract model's file as it does any
    other: the file holds a wrapper that takes a pair's row, asks one model
    about each of the two contracts, and gives the pair's chance of paying.
    """

    @pytest.fixture(scope="class")
    def trained(self, tmp_path_factory) -> model_lab.TrainingRun:
        """
        The four single-contract kinds' final files, as a training run on made-up data writes them.

        Fitting a pair kind fails at once, which leaves these four as they
        would have been and saves the time.
        """
        folder = tmp_path_factory.mktemp("single_contract_files")
        database = write_model_lab_fixture(folder / "pairs.sqlite")
        _write_single_contracts(database)
        fit_picked = model_lab._fit_picked

        def fit(family, training, constants):
            """Fit a model of single contracts, and refuse one of pairs."""
            if training.unit == "pair":
                raise ValueError("no pair kind is trained here")
            return fit_picked(family, training, constants)

        with pytest.MonkeyPatch.context() as patcher:
            for name, value in _CONTRACT_TRAINING.items():
                patcher.setattr(config, name, value)
            patcher.setattr(model_lab, "_fit_picked", fit)
            return model_lab.train(database, folder / "models", log_file=folder / "lab.log")

    @staticmethod
    def _pin(trained: model_lab.TrainingRun, kind: str) -> config.ModelPin:
        """
        Name one kind's final file as a live run's settings would.

        Args:
            trained (model_lab.TrainingRun): The training run.
            kind (str): The kind.

        Returns:
            config.ModelPin: The pin.
        """
        [pin] = [config.ModelPin(kind=name, file=file, digest=digest)
                 for name, file, digest, *_ in trained.final_models if name == kind]
        return pin

    @staticmethod
    def _score_the_quiet_pair(monkeypatch, model) -> tuple:
        """
        Score one pair as a pair to buy and as a held one, on one run's reads.

        The run's markets also hold the same question at a later deadline.

        Args:
            monkeypatch: pytest's monkeypatch.
            model (model_live.LoadedModel): The model.

        Returns:
            tuple: The pair with its score, the held pair's score, the row both
                were scored on, and the tickers asked for their hourly prices,
                for their one-minute prices and for their trades.
        """
        a, b, c = _three_deadlines()
        markets = [_market_of(leg) for leg in (a, b, c)]
        series = {leg.series: (leg.category, leg.tags) for leg in (a, b, c)}
        calls, trade_calls, minute_calls = [], [], []
        # The same open interest on every contract: in the made-up training data more of it
        # makes a contract likelier to settle YES
        _stub_reads(monkeypatch, {leg.ticker: [{**candle, "open_interest": 300}
                                               for candle in _fixture_candles(leg)]
                                  for leg in (a, b, c)}, calls,
                    trades={a.ticker: _some_trades(6, "yes", first_hour=40),
                            b.ticker: _some_trades(8, "no", first_hour=30)},
                    trade_calls=trade_calls, minute_calls=minute_calls)
        reads = _reads(_QUIET_HOUR, markets)
        row = model_live.build_row(markets[0], markets[1], reads, series_categories=series,
                                   model=model)
        [got], report = model_live.score_pairs(
            object(), [_candidate(markets[0], markets[1], top_asks=row.row_quotes)], model,
            now=datetime.fromtimestamp(_QUIET_HOUR + _HOUR, tz=UTC), series_categories=series,
            reads=reads)
        assert report.not_scored == ()
        scorer = model_live.HeldScorer(
            object(), model, hour=_QUIET_HOUR, series_categories=series,
            markets_by_ticker={market.ticker: market for market in markets}, reads=reads)
        return (got, scorer(_held(yes=a.ticker, no=b.ticker)), row,
                [sorted(call[0] for call in asked) for asked in (calls, minute_calls, trade_calls)])

    @pytest.mark.parametrize("kind", config.MODEL_CONTRACT_BASE)
    def test_a_trained_file_scores_a_pair_to_buy_and_a_held_one(self, trained, monkeypatch, kind):
        monkeypatch.setattr(config, "MODELS_DIR", trained.out_dir)
        model = model_live.load_pinned_model(self._pin(trained, kind))
        # Its columns hold volatilities and net buying, and none of a later deadline's
        assert model_live.reads_minutes(model) and model_live.reads_trades(model)
        assert not model_live.reads_later_deadlines(model)
        got, held, row, asked = self._score_the_quiet_pair(monkeypatch, model)

        def chance(leg: str) -> float:
            """The model inside's chance of YES for contract "a" or "b", from its own columns."""
            own = [row.values[model_wrappers.leg_column(name, leg)]
                   for name in model.estimator.contract_columns]
            return model.estimator.contract_model.predict_proba(
                np.array([own], dtype=np.float32))[0, 1]

        # 1 less (B less A), away from the limits a chance is held to
        low, high = config.MODEL_PROBABILITY_BOUNDS
        pays = 1.0 - (chance("b") - chance("a"))
        assert low < pays < high and got.model_p == pytest.approx(pays)
        assert held == config.ModelScore(p=got.model_p, row_quotes=row.row_quotes)
        # Each kind of price, and the trades, were asked for the pair's two contracts alone
        assert asked == [sorted((got.market_a.ticker, got.market_b.ticker))] * 3

    def test_a_pair_whose_two_forecasts_cross_is_scored_at_the_upper_limit(self, monkeypatch):
        # The later contract, at 46c, is given the lower chance: 1 less (B less A) is 1.05
        model = model_live.load_pinned_model(_pin_single_contract_model({0.35: 0.50, 0.46: 0.45}))
        got, held, *_rest = self._score_the_quiet_pair(monkeypatch, model)
        assert got.model_p == held.p == 0.999
        # The k that prices the pair at that chance
        assert config.model_interval_discount(got.model_p, got.mid_spread) == pytest.approx(
            0.001 / got.mid_spread)

    @pytest.mark.parametrize("kind", config.MODEL_CONTRACT_BASE)
    def test_a_file_whose_inner_model_learned_from_other_columns_is_refused(self, trained, kind):
        # The file lists the very pair columns its wrapper names, so only the wrapper can tell
        # that the model inside learned from a contract's columns in another order
        contents = joblib.load(trained.out_dir / self._pin(trained, kind).file)
        wrapper = contents["model"]
        first, second, *rest = wrapper.contract_columns
        wrapper.contract_columns = (second, first, *rest)
        with pytest.raises(model_live.ModelLoadError, match="holds a single-contract model that "
                                                            "was built on other columns"):
            model_live.load_pinned_model(_pin_payload(contents, kind=kind))
