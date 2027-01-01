"""
File: event_types.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Says what kind of event a question is about (an IPO, a bill
    becoming law, an appointment, a resignation and so on) and who decides
    when it happens: one person or company, a group that has to vote or
    agree, or no one. Each answer is a 0 or 1 column of the pair database
    that the forecasting models read.

    The answers come from fixed rules on the words of Kalshi's own titles,
    so nobody labels anything by hand: a market Kalshi lists tomorrow is
    labelled the moment the bot reads it. A question no rule recognizes gets
    0 in every column, never a guess.

Dependencies:
    Imports only the standard library. pair_features.py calls
    event_type_columns for every pair, both when the pair database is built
    and when a live run scores a pair, and for every single contract the
    database stores, and lists EVENT_TYPE_COLUMNS among the columns a model
    may read.

Notes:
    A question has at most one type: the rules are tried in the order of _RULES
    and the first whose words match wins, so a narrow rule stands above a
    wider one ("call for her resignation" is a statement, not a departure).
    Kalshi's tags are not read: a tag is broader than the question ("release
    more UFO files" carries the tag "Executive actions").
    The rules are not perfect: Kalshi words its titles freely, so a few
    questions in a hundred get the wrong type, and more get none.
    The rules read the question alone, never a price, a date or how the
    market settled, so a label can not give the outcome away.
    Changing what a rule matches changes stored values, so it needs a new
    config.PAIR_DATA_FORMAT, as any change to a column does.
"""
import re
from dataclasses import dataclass

# Who decides when the event happens, and the column that says so
ONE = "decided_by_one"
GROUP = "decided_by_group"
NO_ONE = "decided_by_no_one"

# What each "who decides" column means, in table order
_DECIDER_MEANINGS = {
    ONE: "one person, company or office decides when the event happens",
    GROUP: "a group has to vote or agree before the event happens",
    NO_ONE: "no one decides: the event is weather, a market price or a sports result",
}

# What each event type column means, in table order
_TYPE_MEANINGS = {
    "type_ipo": "a company's first sale of its shares to the public (an IPO)",
    "type_becomes_law": "a bill becoming law",
    "type_vote": "a legislature, council or court voting on, passing or ruling on something",
    "type_appointment": "someone being picked for, confirmed in or starting a job or office",
    "type_departure": "someone resigning, being removed, or leaving a job, office or race",
    "type_statement": "someone saying something in public: criticism, an endorsement, a concession",
    "type_meeting": "people meeting or talking, or someone visiting a place",
    "type_deal": "two sides reaching a deal, or one company buying another",
    "type_order": "a leader using the powers of the office: a tariff, a pardon, an order",
    "type_release": "a product, song, film or document coming out",
    "type_opening": "a place opening or reopening, such as a ski resort for the season",
    "type_space_launch": "a rocket or spacecraft launch",
    "type_weather": "a hurricane, storm or other natural event",
    "type_price_level": "a market price reaching a level",
    "type_strike": "workers going on strike, or a strike ending",
    "type_sports": "something a player or team does in a game",
}


@dataclass(frozen=True)
class _Rule:
    """
    One rule: the words that mark a type of event, and who decides it.

    Attributes:
        type (str | None): The event type column it sets; None for a rule
            that knows only who decides.
        decider (str | None): Who decides (ONE, GROUP or NO_ONE); None when
            the type alone does not say.
        words (re.Pattern): A pattern looked for in the question's
            lower-cased titles.
    """
    type: str | None
    decider: str | None
    words: re.Pattern


def _rule(type_: str | None, decider: str | None, *words: str) -> _Rule:
    """
    Build one rule from the phrases it looks for.

    Args:
        type_ (str | None): The event type column, or None.
        decider (str | None): Who decides, or None when the type does not say.
        *words (str): Regular expressions, each matched as whole words.

    Returns:
        _Rule: The rule.
    """
    return _Rule(type_, decider, re.compile(r"\b(?:" + "|".join(words) + r")\b"))


# A legislature or council, as Kalshi's titles name one
_CHAMBER = (r"(?:house|senate|congress|parliament|council|committee|knesset|riksdag|bundestag|"
            r"legislature|assembly|lawmakers)")

# The rules in the order they are tried: the first that matches decides
_RULES: tuple[_Rule, ...] = (
    _rule("type_ipo", ONE, "ipos?", "initial public offering", "go(?:es)? public",
          r"takes? \w+ public"),
    _rule("type_weather", NO_ONE, "hurricanes?", "tropical storms?", "earthquakes?", "tornado(?:e?s)?",
          "volcano", "erupts?", "eruption", "snowfall", "rainfall", "el niño", "la niña"),
    _rule("type_opening", ONE, r"re-?opens?(?! (?:an?|its|the)\b.*\b(?:investigation|inquiry|probe|case))",
          "open (?:for|before|by)"),
    # Saying something about a job or a person, before the rules for the thing itself
    _rule("type_statement", ONE, "calls? (?:for|on)", r"criticiz\w*", r"criticis\w*", "attacks?",
          "insults?", r"endors\w*", r"conced\w*", r"apologi[sz]\w*", "address to the nation",
          "(?:white house|press) briefing", "press conference"),
    _rule("type_becomes_law", GROUP, "becom(?:e|es|ing) law",
          r"pass(?:es|ed)? an? (?:new )?(?:\w+ )?law", "sign(?:s|ed)? into law",
          r"sign(?:s|ed)? (?:the|a|an)\b.*\b(?:bill|act)"),
    # A pick that goes to a vote, before both the vote and the pick
    _rule("type_appointment", GROUP, "confirmed as", "be confirmed",
          "nomination advance", rf"{_CHAMBER} (?:elect|approve|confirm)s? a (?:new )?"
          r"(?:speaker|prime minister|president|leader)"),
    _rule("type_vote", GROUP, rf"{_CHAMBER} (?:\w+ )?(?:vote|pass|approve|adopt)(?:s|es|d|ed)?",
          rf"pass(?:es|ed)? (?:the|a) {_CHAMBER}",
          r"pass(?:es|ed)? (?:its|the|a|an)\b.*\b(?:bill|act|budget|resolution)",
          r"(?:bill|resolution) pass(?:es|ed)?",
          r"court\b.*\b(?:rules?|ruling|opinions?|decision|decides?)"),
    # A title that says only "legislation", once no rule above found a vote on it
    _rule("type_becomes_law", GROUP, "legislation"),
    _rule("type_departure", ONE, r"(?<!come )out (?:as|before|from)", r"resign\w*", r"depart(?:s|ed|ing|ures?)?",
          "steps? down", "drops? out", "retires?", "retirement", "ousted", "fired", "impeached",
          "be withdrawn", "withdraws? from the race",
          r"leaves? (?!for\b)(?:\w+ ){0,3}?(?:office|congress|party|director|prime|president|"
          r"football|basketball|baseball|team|coach|ceo|senate|house|cabinet|company)",
          r"cabinet leaves?",
          r"leaves? (?:their|his|her) (?:role|position|post|job)", r"\w+ leaves? (?!for\b)\w+(?: \w+)? before"),
    _rule("type_appointment", ONE, r"pick be announced", "nominee", "nominates?", "appoint(?:s|ed)?",
          r"\bnam(?:e|es|ed|ing) (?:an?|his|her|the|its)\b.*",
          r"next (?:\w+ )?(?:head coach|press secretary|ceo|director|chair|pope)"),
    _rule("type_strike", GROUP, "on strike", "strike ends?", "stop striking", "union strikes?"),
    # Starting in an office, which may follow a pick, a vote or an election
    _rule("type_appointment", None, "be sworn in", "sworn in as", "hold the role", "takes? office"),
    _rule("type_space_launch", ONE, r"(?:spacex|artemis|starship|nasa|dragon|falcon|rocket|"
          r"blue origin|new glenn|landspace)\b.*"
          r"\blaunch(?:es)?", r"launch(?:es)?\b.*\b(?:starship|dragon|artemis|rocket)"),
    # The words of a deal coming out are a release, not the deal itself
    _rule("type_release", ONE, r"(?:text|files|records|documents|report)\b.*\breleased?"),
    _rule("type_deal", GROUP, "deal", "agreement", "memorandum of understanding", "mou", "treaty",
          "ceasefire", "truce", r"acqui(?:re|res|red|sition)", "merger?", "takeover", "be sold", "sold"),
    _rule("type_order", ONE, "tariffs?",
          r"(?:issues?|signs?) (?:\w+ ){0,3}executive (?:orders?|actions?)", r"pardon\w*",
          r"(?:trump|president)\b.*\brenam\w*", "sanctions?"),
    _rule("type_meeting", ONE, "meets?", r"hold an? (?:[\w-]+ ){0,2}(?:meeting|summit)", "visits?", "talks? to", "travels? to"),
    _rule("type_release", ONE, r"releas(?:e|es|ed)", "trailer", "premieres?", "airdrop",
          "published", "to the public",
          r"launch(?:es)? (?:an?|its) (?:\w+ )?(?:token|app|product|model|phone|service)"),
    _rule("type_price_level", NO_ONE, r"(?:above|below|over|under|hits?|reach(?:es)?|cross(?:es)?) "
          r"\$\d[\d,.]*k?", "all-time high", "settle price"),
    _rule("type_sports", NO_ONE, "home run", "debut", r"next (?:match|game)", "play in a game",
          "compete in"),
    # Who decides, for a question whose type no rule above knows
    _rule(None, GROUP, rf"will (?:the )?{_CHAMBER}"),
    _rule(None, ONE, r"will (?:president )?(?:donald )?(?:j\. )?trump(?!['’]s)"),
)

# Every column this module sets, in table order: the types, then who decides
EVENT_TYPE_COLUMNS: tuple[str, ...] = (*_TYPE_MEANINGS, *_DECIDER_MEANINGS)

# One plain meaning for each column, for the pair database and the dashboard
EVENT_TYPE_MEANINGS: dict[str, str] = {
    name: (f"1 when the question is about {what}, going by fixed rules on the words of "
           "the contract's titles (contract A's, for a pair); 0 otherwise. A question "
           "has at most one type, and 0 in every type column when no rule recognizes it.")
    for name, what in _TYPE_MEANINGS.items()}
EVENT_TYPE_MEANINGS.update({
    name: (f"1 when {what}, going by the same rules as the event types; 0 otherwise. 0 in all "
           "three columns when the rules cannot tell.")
    for name, what in _DECIDER_MEANINGS.items()})


def event_type_columns(event_title: str | None, title: str | None) -> dict[str, int]:
    """
    Label one question with its type of event and who decides it.

    pair_features.contract_event_types calls it: for a pair with contract A's
    words, and for a single contract with its own. The two contracts of a pair
    ask one question at two deadlines, so either would give the same answer
    but for its dates.

    Args:
        event_title (str | None): Kalshi's title of the event.
        title (str | None): Kalshi's title of the market.

    Returns:
        dict[str, int]: Every name of EVENT_TYPE_COLUMNS, in order, each 0
            or 1. At most one type and at most one "who decides" is 1.

    Raises:
        ValueError: If a title is neither text nor None.
    """
    for name, value in (("event_title", event_title), ("title", title)):
        if value is not None and not isinstance(value, str):
            raise ValueError(f"{name} must be text or None, not {value!r}")
    words = " | ".join(part for part in (event_title, title) if part).lower()
    columns = dict.fromkeys(EVENT_TYPE_COLUMNS, 0)
    rule = next((rule for rule in _RULES if rule.words.search(words)), None)
    if rule is not None:
        for name in (rule.type, rule.decider):
            if name is not None:
                columns[name] = 1
    return columns
