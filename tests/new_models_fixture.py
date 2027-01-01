"""
File: new_models_fixture.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Runs one small full backtest for the tests of the rerun of changed models
    only (tests/test_new_models*.py), and leaves in one folder everything a
    real one leaves: the pair database, the trained models with their
    forecasts file, the saved run, the backtest page with its folder of
    files, and the Models page. Nothing is stubbed between them: the markets
    the backtest trades are the made-up contracts of the pair database
    (tests/model_lab_fixture.py), so the models' forecasts are about the very
    pairs it finds, and the models buy and leave out real (made-up) trades.
    It also holds what the tests of the whole command share, such as reading
    the page's results back.

Dependencies:
    Imports kalshi_betting.backtest, backtester, config, dashboard and
    model_lab (the parts of a full run, in the order backtest.main calls
    them), new_models (how it takes added names out of config.py, and the
    command itself) and tests/model_lab_fixture.py. tests/test_new_models.py,
    tests/test_new_models_update.py and tests/test_new_models_refusals.py
    import it, and tests/test_backtest_docs.py uses its check of config.py.

Notes:
    - It makes no request: the settled markets and their price history come
      from the made-up contracts, and the page's benchmark download fails.
    - The choices the page offers are cut to a few, so a page takes seconds.
"""
import ast
import contextlib
import functools
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kalshi_betting import backtest, backtester, config, dashboard, model_lab, new_models
from kalshi_betting.treasury import SOURCE_CACHE, RiskFreeRates
from tests import model_lab_fixture as lab
from tests.conftest import make_k_by_days, make_k_table, make_model_pin

# The first day of the backtest: the first month the small models are tested on, which
# SMALL's fewest pairs decides. The tests take their dates from here
START = date(2026, 7, 1)
BALANCE = 10_000.0
# The moment the run believes it is: after the pair database's last day
NOW = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
# Two T-bill rates, so the page's return ratios have something to subtract
RATES = RiskFreeRates(((date(2026, 6, 1), 0.04), (date(2026, 9, 7), 0.035)), SOURCE_CACHE, None)
# Small models, trained in a second or two each. Every change to training is off, no kind
# has settings to pick from, and only the models of pairs are trained. The fewest pairs to
# train on leaves five months to test, and each month adds to every training
SMALL = {
    "MODEL_MIN_TRAIN_PAIRS": 160, "MODEL_MIN_TRAIN_EVENTS": 6,
    "MODEL_MIN_CALIBRATION_EVENTS": 3, "MODEL_MIN_ONEHOT_EVENTS": 3,
    "MODEL_TRAIN_MAX_ROWS": 2_000, "MODEL_BOOTSTRAP_RESAMPLES": 40,
    "MODEL_PERMUTATION_ROWS": 200, "MODEL_PERMUTATION_REPEATS": 1,
    "MODEL_EFFECT_ROWS": 100, "MODEL_SHAP_ROWS": 10, "MODEL_SHAP_WALKS": 1,
    "MODEL_CONDITIONAL_HOURS": 60, "MODEL_CONDITIONAL_ALIKE": 2, "MODEL_CONDITIONAL_WALKS": 1,
    "MODEL_CONDITIONAL_GROUP": 10, "MODEL_CONDITIONAL_RIDGE": 0.01,
    "MODEL_ROW_WEIGHTS": "hour", "MODEL_PRICE_START": False,
    "MODEL_CALIBRATION": "newest_events", "MODEL_SIZED_TO_EVENTS": False,
    "MODEL_EQUAL_AVERAGE": False, "MODEL_RESHAPED_INPUTS": False,
    "MODEL_TUNING_GRIDS": {kind: {} for kind in config.MODEL_KINDS},
    "MODEL_CONTRACT_KINDS": (),
    "MODEL_PARAMS": {
        "logit": {"C": 1.0, "max_iter": 300},
        "random_forest": {"n_estimators": 8, "max_depth": 4, "min_samples_leaf": 5, "n_jobs": 1},
        "xgboost": {"n_estimators": 8, "max_depth": 3, "learning_rate": 0.3, "n_jobs": 1,
                    "tree_method": "hist"},
        "neural_network": {"hidden_layer_sizes": [32], "alpha": 1e-3, "held_share": 0.15,
                           "batch_rows": 100, "look_every": 10, "patience": 10,
                           "least_gain": 0.0001, "most_passes": 10}},
}
# Kalshi's /series listing of the made-up markets: each series' category and tags
LISTING = {"KXFIXCRY": ("Crypto", ("BTC",)), "KXFIXECO": ("Economics", ("CPI",)),
           "KXFIXPOL": ("Politics", ("Congress",)), "KXSOLO": ("Crypto", (lab.SOLO_TAG,)),
           "KXLONG": ("Economics", ("CPI",))}
# The run's families of results, all on, as a full backtest has them
FAMILIES = {"band_sweep": True, "tier_off_sweep": True, "cap_sweep": True, "sell_sweep": True,
            "rebalance_sweep": True, "move_sweep": True, "maturity_sweep": True,
            "wait_sweep": True, "close_sweep": True, "weight_sweep": True, "category_k_sweep": True,
            "compare_rankings": True, "measure_k_by_days": True}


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
    patcher.setattr(backtester, "SPREAD_BAND_SWEEP_FLOORS", (0.0, 0.2))
    patcher.setattr(backtester, "SPREAD_BAND_SWEEP_CEILINGS", (1.0,))
    patcher.setattr(backtester, "INTERVAL_DISCOUNT_SWEEP", (0.75,))
    patcher.setattr(backtester, "SIZE_CAP_SWEEP", (0.1, 0.2))
    patcher.setattr(backtester, "TAKE_PROFIT_LEVELS", (0.5,))
    patcher.setattr(backtester, "TAKE_PROFIT_MIN_DAYS", (1,))
    patcher.setattr(backtester, "MIN_PRICE_MOVES", (0.05,))
    # Two choices are enough for a menu. 7 days is the run's own wait, so it has to stay
    patcher.setattr(backtester, "REBALANCE_MATURITY_DAYS", (0, 7))
    patcher.setattr(backtester, "REBALANCE_WAIT_DAYS_CHOICES", (1, 7))
    # So short a backtest settles 79 pairs, too few for the page's per-category k menu and
    # its K by days section, which then only says that nothing was measured
    patcher.setattr(backtester, "CATEGORY_K_MIN_TABLE_CANDIDATES", 40)
    patcher.setattr(backtester, "K_BY_DAYS_MIN_PAIRS", 30)
    # Room enough on the disk, however full this computer's is
    patcher.setattr(new_models.shutil, "disk_usage", lambda _path: SimpleNamespace(free=10 ** 12))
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
    def rest(kinds: tuple | dict) -> tuple | dict:
        """A list of kinds, or what is said of each, without this one."""
        if isinstance(kinds, dict):
            return {one: value for one, value in kinds.items() if one != kind}
        return tuple(one for one in kinds if one != kind)

    for name in ("MODEL_PARAMS", "MODEL_SIZED_PARAMS", "MODEL_TUNING_GRIDS",
                 "MODEL_TRAINING_VERSIONS", "MODEL_CONTRACT_BASE"):
        patcher.setattr(config, name, rest(getattr(config, name)))
    # backtester.py is the one module of the run that holds these under its own name
    for module in (config, backtester):
        for name in ("MODEL_KINDS", "MODEL_CONTRACT_KINDS", "MODEL_FILE_KINDS", "MODEL_NAMES"):
            patcher.setattr(module, name, rest(getattr(module, name)))


@functools.cache
def names_read() -> frozenset[str]:
    """
    List the names the simulator reads from config.py.

    Returns:
        frozenset[str]: The names.
    """
    folder = Path(backtest.__file__).parent
    return frozenset().union(*(
        backtest._config_names_read(ast.parse((folder / f"{name}.py").read_text("utf-8")))
        for name in backtest._SIMULATOR_MODULES))


def config_source() -> str:
    """
    Read config.py's text.

    Returns:
        str: The text.
    """
    return Path(config.__file__).read_text("utf-8")


def config_check(source: str) -> str:
    """
    Work out config.py's part of the check of the simulator's code, for one text of config.py.

    Args:
        source (str): The text.

    Returns:
        str: The check.
    """
    return backtest._config_fingerprint(ast.parse(source), names_read())


def check_before(kinds: tuple[str, ...] = (), changes: tuple[str, ...] = ()) -> dict[str, str]:
    """
    Work out the check of the simulator's code from before some names were added to config.py.

    Args:
        kinds (tuple[str, ...]): The kinds of model added since.
        changes (tuple[str, ...]): The changes to training added since.

    Returns:
        dict[str, str]: Each part of the check, as a run of that time saved it.
    """
    tree = new_models._without_names(ast.parse(config_source()), kinds, changes)
    return {**dict(backtest._loaded_simulator_fingerprint()),
            "config": backtest._config_fingerprint(tree, names_read())}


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


@functools.cache
def _pair_database() -> bytes:
    """
    Make the pair database once; the same call always makes the same one.

    Returns:
        bytes: The database file's content.
    """
    with tempfile.TemporaryDirectory() as folder:
        return lab.write_model_lab_fixture(Path(folder) / "made_up.sqlite").read_bytes()


def train(folder: Path, add: Callable[[Path], None] | None = None) -> model_lab.TrainingRun:
    """
    Write the pair database and train the small models on it.

    Args:
        folder (Path): The folder point_at was given.
        add (Callable[[Path], None] | None): Adds something to the database
            first, given its path; None (default) to leave it as it is.

    Returns:
        model_lab.TrainingRun: The training run.
    """
    database = folder / config.PAIR_DATA_FILENAME
    database.write_bytes(_pair_database())
    if add is not None:
        add(database)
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


def made_run(folder: Path, add: Callable[[Path], None] | None = None) -> SimpleNamespace:
    """
    Make one small full backtest, with one k saved as the live settings, and all its files.

    Args:
        folder (Path): An empty folder for it.
        add (Callable[[Path], None] | None): As for train.

    Returns:
        SimpleNamespace: The folder, the run's inputs, its live settings, its
            trained models and what it handed the models' own function.
    """
    live = replace(config.live_settings(), tier_floors=False, origin="saved for the test")
    with pytest.MonkeyPatch.context() as patcher:
        point_at(patcher, folder)
        trained = train(folder, add)
        inputs, handed = simulate(live, trained, patcher)
        publish(folder, inputs)
    return SimpleNamespace(folder=folder, inputs=inputs, live=live, trained=trained,
                           handed=handed)


def full_run(folder: Path) -> SimpleNamespace:
    """
    Make one small full backtest with the four pair models, and make sure each has something to show.

    Args:
        folder (Path): An empty folder for it.

    Returns:
        SimpleNamespace: As made_run.
    """
    made = made_run(folder)
    # The models buy, and each buys something else, so a mix-up would show
    bought = {kind: [trade.ticker_a for trade in point.trades]
              for (kind, cap, choice), point in made.inputs["sweep"].models.cap_replays.items()
              if (cap, choice) == (0.2, "no")}
    assert all(bought.values()) and len(set(map(tuple, bought.values()))) == len(bought) == 4
    return made


def whole_run(folder: Path, live: config.LiveSettings | None, patcher: pytest.MonkeyPatch,
              **options) -> dict:
    """
    Make a full run from the start with the settings in force, to compare an update with.

    Args:
        folder (Path): A folder for it, which must not exist yet.
        live (config.LiveSettings | None): As for simulate.
        patcher (pytest.MonkeyPatch): Used in a context of its own.
        **options: As for simulate.

    Returns:
        dict: The run's inputs.
    """
    folder.mkdir()
    with patcher.context() as inner:
        point_at(inner, folder)
        return simulate(live, train(folder), inner, **options)[0]


# For each kind, settings far enough from the small models' own to buy other pairs
OTHER_PARAMS = {
    "logit": {"C": 0.0005, "max_iter": 300},
    "random_forest": {"n_estimators": 3, "max_depth": 1, "min_samples_leaf": 200, "n_jobs": 1},
    "xgboost": {"n_estimators": 2, "max_depth": 1, "learning_rate": 0.05, "n_jobs": 1,
                "tree_method": "hist"},
    "neural_network": {"hidden_layer_sizes": [2], "alpha": 10.0, "held_share": 0.15,
                       "batch_rows": 100, "look_every": 10, "patience": 10,
                       "least_gain": 0.0001, "most_passes": 5},
}


def give(patcher: pytest.MonkeyPatch, *kinds: str) -> None:
    """
    Give some kinds of model other settings, as the user would in config.py.

    Args:
        patcher (pytest.MonkeyPatch): Undoes it afterwards.
        *kinds (str): The kinds; every other one keeps its small settings.
    """
    patcher.setattr(config, "MODEL_PARAMS", {**SMALL["MODEL_PARAMS"],
                                             **{kind: OTHER_PARAMS[kind] for kind in kinds}})


def files_of(folder: Path) -> dict[str, bytes]:
    """
    Read every file of a folder.

    Args:
        folder (Path): The folder.

    Returns:
        dict[str, bytes]: Each file's content, by its path in the folder.
    """
    return {str(path.relative_to(folder)): path.read_bytes()
            for path in sorted(folder.rglob("*")) if path.is_file()}


def same(one: object, two: object) -> bool:
    """
    Whether two whole pages, or folders of files, are the same.

    Compared in the assert itself, two that differ keep pytest busy for
    minutes writing the difference out, and the failure looks like a hang.

    Args:
        one (object): One of them, as text, bytes or a dict of them.
        two (object): The other.

    Returns:
        bool: Whether they are equal.
    """
    return one == two


def saved_settings() -> dict[str, config.LiveSettings | None]:
    """
    List the saved live settings of each kind a full backtest can start with.

    Returns:
        dict[str, config.LiveSettings | None]: By name; None for none saved.
    """
    base = replace(config.live_settings(), origin="saved for the test")
    model = {**config.MODEL_FIXED_TOGGLES, "model": make_model_pin("xgboost")}
    rules = {**config.model_fixed_toggles("my_rules"), "model": make_model_pin("logit"),
             "model_rules": "my_rules", "spread_band": (0.2, 1.0)}
    return {
        "none saved": None,
        "one k": base,
        "one k, a band": replace(base, spread_band=(0.2, 1.0), tier_floors=False),
        "one k, closing rule": replace(base, buy_min_days_to_close=3),
        "per-category k": replace(base, **config.CATEGORY_K_FIXED_TOGGLES,
                                  category_k=make_k_table(categories=("Crypto", "Politics"))),
        "K by days": replace(base, k_by_days=make_k_by_days(),
                             pair_choice=config.PAIR_CHOICE_EXPECTED),
        "a model, all pairs": replace(base, **model),
        "a model, my rules": replace(base, **rules),
        "the average": replace(base, **{**model,
                                        "model": make_model_pin(config.MODEL_AVERAGE_KIND)}),
    }


# ── The whole command, on a copy of the folder ────────────────────────────────

# The day the pages name after an update
DAY = date(2026, 12, 26)
# The three files an update replaces
SAVED, PAGE, MODELS_PAGE = new_models._SWAPPED


class Stopped(BaseException):
    """The computer stopping, which no handler in the code may take for an ordinary error."""


def stop(*_args, **_kwargs) -> None:
    """
    Stand in for a function of the command at which the computer stops.

    Raises:
        Stopped: Always.
    """
    raise Stopped


def saved_run(folder: Path) -> new_models.SavedRun:
    """
    Load a folder's saved run.

    Args:
        folder (Path): The full backtest's folder, or a copy of it.

    Returns:
        new_models.SavedRun: The run.
    """
    return new_models.load_saved_run(folder / SAVED)


def results_shown(folder: Path) -> dict:
    """
    Read every model menu choice of the page, with the whole content of the file it shows.

    Args:
        folder (Path): As for saved_run.

    Returns:
        dict: The results, by (kind, size cap, choice).
    """
    page = new_models.open_page(folder / PAGE)
    caps = [cap["value"] for cap in page.block["caps"]]
    return {(kind, cap, choice): new_models._page_chunk(page, number)
            for kind, rows in page.block["grid_model"].items()
            for cap, cell in zip(caps, rows, strict=True) for choice, number in cell.items()}


def changed_files(before: dict, after: dict) -> set[str]:
    """
    List the files that are new, gone or different, without the models folder and the log.

    Args:
        before (dict): Every file, as files_of gives them.
        after (dict): The same later.

    Returns:
        set[str]: Their paths in the folder.
    """
    return {name for name in before.keys() | after.keys()
            if before.get(name) != after.get(name)
            and not name.startswith(f"{config.MODELS_DIRNAME}/")
            and name != config.MODEL_LAB_LOG_FILENAME}


def refused(folder: Path) -> str:
    """
    Run the command, which must refuse and leave the run and its pages as they were.

    Args:
        folder (Path): As for saved_run, with every path pointed at it.

    Returns:
        str: The whole message.
    """
    before = files_of(folder)
    with pytest.raises(new_models.Refused) as raised:
        new_models.run(DAY)
    after = files_of(folder)
    work = f"{config.NEW_MODELS_DIRNAME}/"
    assert {name for name in changed_files(before, after) if not name.startswith(work)} == set()
    assert "No saved results or pages were changed." in str(raised.value)
    return str(raised.value)
