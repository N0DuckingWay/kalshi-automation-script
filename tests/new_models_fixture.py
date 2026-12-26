"""
File: new_models_fixture.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Runs one small full backtest for the tests of the rerun of changed models
    only (tests/test_new_models.py), and leaves in one folder everything a
    real one leaves: the pair database, the trained models with their
    forecasts file, the saved run, the backtest page with its folder of
    files, and the Models page. Nothing is stubbed between them: the markets
    the backtest trades are the made-up contracts of the pair database
    (tests/model_lab_fixture.py), so the models' forecasts are about the very
    pairs it finds, and the models buy and leave out real (made-up) trades.

Dependencies:
    Imports kalshi_betting.backtest, backtester, config, dashboard and
    model_lab (the parts of a full run, in the order backtest.main calls
    them) and tests/model_lab_fixture.py. tests/test_new_models.py imports it.

Notes:
    - It makes no request: the settled markets and their price history come
      from the made-up contracts, and the page's benchmark download fails.
    - The choices the page offers are cut to a few, so a page takes seconds.
"""
import contextlib
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from kalshi_betting import backtest, backtester, config, dashboard, model_lab
from kalshi_betting.treasury import SOURCE_CACHE, RiskFreeRates
from tests import model_lab_fixture as lab

# The first day of the backtest: the first month the small models are tested on
START = date(2026, 3, 1)
BALANCE = 10_000.0
# The moment the run believes it is: after the pair database's last day
NOW = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
# Two T-bill rates, so the page's return ratios have something to subtract
RATES = RiskFreeRates(((date(2026, 2, 2), 0.04), (date(2026, 6, 1), 0.035)), SOURCE_CACHE, None)
# Small models, trained in a second or two each. Every change to training is off
SMALL = {
    "MODEL_MIN_TRAIN_PAIRS": 20, "MODEL_MIN_TRAIN_EVENTS": 6,
    "MODEL_MIN_CALIBRATION_EVENTS": 3, "MODEL_MIN_ONEHOT_EVENTS": 3,
    "MODEL_TRAIN_MAX_ROWS": 2_000, "MODEL_BOOTSTRAP_RESAMPLES": 40,
    "MODEL_PERMUTATION_ROWS": 200, "MODEL_PERMUTATION_REPEATS": 1,
    "MODEL_ROW_WEIGHTS": "hour", "MODEL_PRICE_START": False,
    "MODEL_CALIBRATION": "newest_events", "MODEL_SIZED_TO_EVENTS": False,
    "MODEL_EQUAL_AVERAGE": False, "MODEL_RESHAPED_INPUTS": False,
    "MODEL_PARAMS": {
        "logit": {"C": 1.0, "max_iter": 300},
        "random_forest": {"n_estimators": 8, "max_depth": 4, "min_samples_leaf": 5, "n_jobs": 1},
        "xgboost": {"n_estimators": 8, "max_depth": 3, "learning_rate": 0.3, "n_jobs": 1,
                    "tree_method": "hist"},
        "neural_network": {"hidden_layer_sizes": [8], "alpha": 1e-3, "max_iter": 30}},
}
# Kalshi's /series listing of the made-up markets: each series' category and tags
LISTING = {"KXFIXCRY": ("Crypto", ("BTC",)), "KXFIXECO": ("Economics", ("CPI",)),
           "KXFIXPOL": ("Politics", ("Congress",)), "KXSOLO": ("Crypto", (lab.SOLO_TAG,)),
           "KXLONG": ("Economics", ("CPI",))}
# The run's families of results, all on, as a full backtest has them
FAMILIES = {"band_sweep": True, "tier_off_sweep": True, "cap_sweep": True, "sell_sweep": True,
            "rebalance_sweep": True, "move_sweep": True, "maturity_sweep": True,
            "close_sweep": True, "category_k_sweep": True, "compare_rankings": True,
            "measure_k_by_days": True}


class _AnyMoment(type):
    """Makes every moment count as one of the stand-in clock's, as it does of the real one's."""

    def __instancecheck__(cls, value) -> bool:
        """Whether a value is a moment."""
        return isinstance(value, datetime)


class _Clock(datetime, metaclass=_AnyMoment):
    """A clock that always reads NOW, for the full run's own reads of the time."""

    @classmethod
    def now(cls, tz=None):
        """The fixed moment."""
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


def markets() -> tuple[list[dict], dict[str, list[dict]]]:
    """
    Write the pair database's made-up contracts as settled markets with their price history.

    Returns:
        tuple[list[dict], dict[str, list[dict]]]: The markets, as Kalshi lists
            them, and each one's candles: one a day at 12:00 UTC while it is
            open.
    """
    def iso(moment: int) -> str:
        """A moment as Kalshi writes it."""
        return datetime.fromtimestamp(moment, UTC).isoformat()

    found, candles = [], {}
    for contract in lab._contracts(extra=False)[0]:
        when = f"{contract.deadline:%B} {contract.deadline.day}, {contract.deadline.year}"
        found.append({
            "ticker": contract.ticker, "event_ticker": contract.event_ticker, "event_title": "",
            "title": f"Will {contract.event_ticker} happen by {when}?", "subtitle": "",
            "result": "yes" if contract.yes else "no", "open_time": iso(contract.open_ts),
            "close_time": iso(contract.close_ts), "settlement_ts": iso(contract.settlement_ts)})
        prices = []
        for moment in range(contract.open_ts + 12 * 3_600, contract.close_ts, 24 * 3_600):
            # Three times as likely per day as the pair database's prices say,
            # so the two contracts' prices are far enough apart to be bought
            fair = 1 - (1 - lab._fair(contract, moment)) ** 3
            fair = min(max(fair, 0.02), 0.97)
            ask, bid = round(fair + lab.HALF_WIDTH, 3), round(fair - lab.HALF_WIDTH, 3)
            prices.append({"ts": moment, "yes_ask_close": ask, "no_ask_close": round(1 - bid, 3),
                           "yes_bid_close": bid, "no_bid_close": round(1 - ask, 3)})
        candles[contract.ticker] = prices
    return found, candles


def point_at(patcher: pytest.MonkeyPatch, folder: Path) -> None:
    """
    Make every path of a run point into one folder.

    Args:
        patcher (pytest.MonkeyPatch): Undoes it afterwards.
        folder (Path): The folder.
    """
    for module in (config, backtest, dashboard):
        patcher.setattr(module, "PROJECT_ROOT", folder)
    patcher.setattr(config, "PAIR_DATA_FILE", folder / config.PAIR_DATA_FILENAME)
    patcher.setattr(config, "MODELS_DIR", folder / config.MODELS_DIRNAME)
    patcher.setattr(config, "MODEL_LAB_LOG_FILE", folder / config.MODEL_LAB_LOG_FILENAME)


def small_constants(patcher: pytest.MonkeyPatch) -> None:
    """
    Make the models small, and the page's menus short.

    Args:
        patcher (pytest.MonkeyPatch): Undoes it afterwards.
    """
    for name, value in SMALL.items():
        patcher.setattr(config, name, value)
    patcher.setattr(backtester, "SPREAD_BAND_SWEEP_FLOORS", (0.0, 0.1))
    patcher.setattr(backtester, "SPREAD_BAND_SWEEP_CEILINGS", (1.0,))
    patcher.setattr(backtester, "INTERVAL_DISCOUNT_SWEEP", (0.75,))
    patcher.setattr(backtester, "SIZE_CAP_SWEEP", (0.1, 0.2))
    patcher.setattr(backtester, "TAKE_PROFIT_LEVELS", (0.5,))
    patcher.setattr(backtester, "TAKE_PROFIT_MIN_DAYS", (1,))
    patcher.setattr(backtester, "MIN_PRICE_MOVES", (0.05,))
    # The page's stock-market comparison: no download
    patcher.setattr(dashboard.yf, "download",
                    lambda *a, **k: (_ for _ in ()).throw(RuntimeError("offline")))


def without_kind(patcher: pytest.MonkeyPatch, kind: str) -> None:
    """
    Make the code as it was before a kind of model was added to it.

    Args:
        patcher (pytest.MonkeyPatch): Undoes it afterwards.
        kind (str): The kind.
    """
    values = {"MODEL_KINDS": tuple(one for one in config.MODEL_KINDS if one != kind),
              "MODEL_FILE_KINDS": tuple(one for one in config.MODEL_FILE_KINDS if one != kind),
              "MODEL_NAMES": {one: name for one, name in config.MODEL_NAMES.items()
                              if one != kind}}
    for name in ("MODEL_PARAMS", "MODEL_SIZED_PARAMS", "MODEL_TRAINING_VERSIONS"):
        patcher.setattr(config, name, {one: value for one, value in getattr(config, name).items()
                                       if one != kind})
    # backtester.py is the one module of the run that holds these under its own name
    for module in (config, backtester):
        for name, value in values.items():
            patcher.setattr(module, name, value)


@contextlib.contextmanager
def settled_markets(patcher: pytest.MonkeyPatch) -> Iterator[None]:
    """
    Hand the backtest the made-up markets in place of Kalshi's.

    Args:
        patcher (pytest.MonkeyPatch): Used in a context of its own.

    Yields:
        None: While the markets stand in.
    """
    found, candles = markets()
    with patcher.context() as inner:
        inner.setattr(backtester, "fetch_all_settled_markets", lambda *a, **k: found)
        inner.setattr(backtester, "fetch_candlesticks",
                      lambda _client, ticker, *a, **k: candles[ticker])
        yield


def train(folder: Path) -> model_lab.TrainingRun:
    """
    Write the pair database and train the small models on it.

    Args:
        folder (Path): The folder point_at was given.

    Returns:
        model_lab.TrainingRun: The training run.
    """
    lab.write_model_lab_fixture(folder / config.PAIR_DATA_FILENAME)
    return model_lab.train(config.PAIR_DATA_FILE, config.MODELS_DIR,
                           log_file=config.MODEL_LAB_LOG_FILE)


def simulate(live: config.LiveSettings | None, trained: model_lab.TrainingRun | None,
             patcher: pytest.MonkeyPatch, **options) -> tuple[dict, dict]:
    """
    Run the small backtest over the made-up markets.

    Args:
        live (config.LiveSettings | None): The live settings saved when it
            starts; None for none.
        trained (model_lab.TrainingRun | None): The trained models; None to
            leave the models out.
        patcher (pytest.MonkeyPatch): For the stand-in markets, settings and clock.
        **options: Changes to run_backtest_sweep's arguments (FAMILIES too).

    Returns:
        tuple[dict, dict]: The run's inputs, as backtest._dashboard_inputs
            gathers them, and what the run handed backtester._model_results.
    """
    handed: dict = {}
    real = backtester._model_results

    def note(run, **given):
        """Keep what the run hands the models' own function, then call it."""
        handed.update(given)
        return real(run, **given)

    with settled_markets(patcher), patcher.context() as inner:
        # The full run alone gets the stand-in clock: bringing it up to date
        # later must take every date from the saved run, never from the clock
        inner.setattr(backtester, "datetime", _Clock)
        inner.setattr(backtester, "_is_utc_moment",
                      lambda value: type(value) is datetime and value.tzinfo is UTC)
        inner.setattr(backtester, "_live_settings_for_report", lambda: live)
        inner.setattr(backtester, "_model_results", note)
        sweep = backtester.run_backtest_sweep(
            MagicMock(), MagicMock(), START, BALANCE, same_event_ladders=True,
            series_categories=LISTING, model_run=trained, **{**FAMILIES, **options})
    return backtest._dashboard_inputs(
        sweep, START, backtest.StartingBalance(BALANCE, "set by --balance"), LISTING,
        NOW.date()), handed


def publish(folder: Path, inputs: dict) -> None:
    """
    Save a run and build its two pages, as a full backtest ends.

    Args:
        folder (Path): The folder point_at was given.
        inputs (dict): The run's inputs (simulate).
    """
    assert backtest._save_dashboard_inputs(folder / config.BACKTEST_SWEEP_FILENAME, inputs,
                                           dict(backtest._loaded_simulator_fingerprint()))
    backtest._build_dashboard(inputs, risk_free=RATES, workers=1)
    backtest._build_models_page(inputs, risk_free=RATES)
