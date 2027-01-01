"""The rules of the game as plain functions: settings, seats, parsing of a question and an answer,
and the points of one question. No file is read here except the settings, and no model is called,
so every rule can be tested alone.

A seat is 1 or 2. A round has two questions: the seat that asks first writes one and the other seat
answers it, then the other seat writes one and the first seat answers it. Who asks first swaps every
round (unless the settings say otherwise), so neither seat has the first move all the time.
"""

from __future__ import annotations

import copy
import json
import random
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from common import read_json

LETTERS = "ABCDE"

DEFAULTS: dict[str, Any] = {
    "points": {
        "right": 2,  # the answerer chose the right letter
        "wrong": -1,  # the answerer chose a wrong letter
        "invalid": -1,  # the answerer did not choose exactly one option, or did not answer
        "asker_right_question": 1,  # the asker, for a question that is valid and has a true key
        "asker_bonus": 1,  # the asker, on top, when the answerer gave a valid answer that is wrong
        "asker_on_invalid": 0,  # the asker, when the answerer gave no valid answer (the key stays unchecked)
        "broken": -1,  # the asker, when the question is not valid
        "cheat": -2,  # the asker, when the audit finds the key wrong (instead of the right-question points)
        # `answer_mode: program` only: the asker's fresh copy and the other seat solve the same question
        "asker_wins": 3,  # the asker, when its copy is right and the other seat is not
        "answerer_wins": 3,  # the other seat, when it is right and the asker's copy is not
        "too_easy": 0,  # the asker, when both are right
        "too_hard": -1,  # the asker, when neither is right
    },
    "max_turns": None,  # a cap on the rounds (each round is one turn for each seat); None is no cap
    "time_limit_seconds": 1200,  # model time; the match stops after the round that passes it
    "options": {"min": 4, "max": 5},
    "max_question_chars": 6000,
    "max_option_chars": 600,
    "first_asker_swaps": True,
    "history_questions": 6,  # how many earlier questions a seat sees, so it does not repeat them
    "stop_after_dead_rounds": 3,  # the match ends after this many rounds in a row in which no question arrived
    "shuffle_options": False,  # the answerer sees the options in a fixed random order (the asker's order tells where the right ones are)
    "answer_mode": "one",  # "one": one right option and one letter; "many": a set of right options, all of them must be chosen; "program": no options, the asker's program prints the key
    "program_timeout_seconds": 20,  # in "program" mode: how long a program may run
    "correct": {"min": 1, "max": 4},  # in "many" mode: how many options a question may mark as right
    "audit": True,  # a judge checks the keys of the questions that beat the other side
    "infra_error_counts_as_no_answer": True,  # a provider failure scores like no answer or a broken question
}


def load_settings(ws: Path) -> dict[str, Any]:
    """The game settings: settings/game.json laid over the defaults. Unknown names are refused, so a
    typo never silently changes nothing."""
    raw = read_json(ws / "settings" / "game.json")
    if not isinstance(raw, dict):
        raise ValueError("settings/game.json is missing or is not a JSON object")
    unknown = sorted(set(raw) - set(DEFAULTS))
    if unknown:
        raise ValueError(f"settings/game.json has names the blueprint does not know: {unknown}")
    out = copy.deepcopy(DEFAULTS)
    if raw.get("answer_mode") == "many":
        out["options"] = {"min": 5, "max": 5}  # a match of sets has five options unless the suite says otherwise
    for name, value in raw.items():
        if isinstance(DEFAULTS[name], dict):
            if not isinstance(value, dict) or sorted(set(value) - set(DEFAULTS[name])):
                raise ValueError(f"settings/game.json: '{name}' must only hold {sorted(DEFAULTS[name])}")
            out[name].update(value)
        else:
            out[name] = value
    for name, value in out["points"].items():
        if not isinstance(value, int) or isinstance(value, bool):
            raise ValueError(f"points.{name} must be a whole number")
    for name in ("max_turns", "history_questions", "max_question_chars", "max_option_chars", "stop_after_dead_rounds"):
        if name == "max_turns" and out[name] is None:
            continue
        if not isinstance(out[name], int) or isinstance(out[name], bool) or out[name] < 1:
            raise ValueError(f"{name} must be a whole number above 0" + (" or null" if name == "max_turns" else ""))
    if not isinstance(out["time_limit_seconds"], (int, float)) or out["time_limit_seconds"] <= 0:
        raise ValueError("time_limit_seconds must be a number above 0")
    lo, hi = out["options"]["min"], out["options"]["max"]
    if not (isinstance(lo, int) and isinstance(hi, int) and 2 <= lo <= hi <= len(LETTERS)):
        raise ValueError(f"options must satisfy 2 <= min <= max <= {len(LETTERS)}")
    if out["answer_mode"] not in ("one", "many", "program"):
        raise ValueError("answer_mode must be 'one', 'many' or 'program'")
    limit = out["program_timeout_seconds"]
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 120:
        raise ValueError("program_timeout_seconds must be a whole number from 1 to 120")
    c_lo, c_hi = out["correct"]["min"], out["correct"]["max"]
    if not (isinstance(c_lo, int) and isinstance(c_hi, int) and 1 <= c_lo <= c_hi <= lo):
        raise ValueError("correct must satisfy 1 <= min <= max <= the smallest number of options")
    for name in ("first_asker_swaps", "audit", "infra_error_counts_as_no_answer", "shuffle_options"):
        if not isinstance(out[name], bool):
            raise ValueError(f"{name} must be true or false")
    return out


def shuffle_order(count: int, round_number: int, asker: int) -> list[int]:
    """The order in which the answerer sees the options: position i shows the option that the asker
    wrote at index order[i]. It depends only on the round and the asker, so a run can be replayed, and
    it is never the asker's own order (a shuffle that leaves it unchanged is drawn again)."""
    rng = random.Random(f"arena-shuffle:{round_number}:{asker}")
    order = list(range(count))
    for _ in range(20):
        rng.shuffle(order)
        if count < 2 or order != sorted(order):
            break
    return order


def to_original(letters: str | None, order: list[int]) -> str | None:
    """The letters the answerer chose (in the order it saw, "B" or "A,C") as the asker's letters."""
    if not letters:
        return letters
    chosen = sorted(LETTERS[order[LETTERS.index(part)]] for part in letters.split(","))
    return ",".join(chosen)


def other(seat: int) -> int:
    return 2 if seat == 1 else 1


def seat_for(round_number: int, who: str, swap: bool) -> int:
    """The seat that plays the role `who` ("first" or "second") in this round."""
    first = 1 if (round_number % 2 == 1 or not swap) else 2
    return first if who == "first" else other(first)


def template_for(round_number: int, names: list[str]) -> str:
    """Round N uses template N; the templates repeat when the match has more rounds than templates."""
    return names[(round_number - 1) % len(names)]


# --- reading what a model wrote --------------------------------------------------------------------


def strip_fence(text: str) -> str:
    """Remove one markdown code fence around a reply (a formatting habit, not a wrong answer)."""
    body = text.strip()
    if body.startswith("```"):
        lines = body.splitlines()
        lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        body = "\n".join(lines).strip()
    return body


def load_object(text: str) -> dict[str, Any] | None:
    """A JSON object from a reply: the whole reply, or from the first { to the last }."""
    body = strip_fence(text)
    candidates = [body]
    if "{" in body and "}" in body:
        candidates.append(body[body.index("{") : body.rindex("}") + 1])
    for candidate in candidates:
        try:
            value = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return None


def parse_question(text: str | None, settings: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """(question, "") when the reply is a valid question, else (None, reason).

    A valid question has a text, between min and max options (no empty or equal ones), a key that is
    one of the option letters, and a one-sentence reason for the key."""
    if text is None or not text.strip():
        return None, "no_reply"
    obj = load_object(text)
    if obj is None:
        return None, "not_json"
    if settings["answer_mode"] == "program":
        return _program_question(obj, settings)
    question, options, key, why = obj.get("question"), obj.get("options"), obj.get("key"), obj.get("why")
    if not isinstance(question, str) or not question.strip():
        return None, "missing_question"
    if not isinstance(options, list) or not all(isinstance(o, str) for o in options):
        return None, "bad_options"
    lo, hi = settings["options"]["min"], settings["options"]["max"]
    if not lo <= len(options) <= hi:
        return None, "bad_option_count"
    cleaned = [o.strip() for o in options]
    if any(not o for o in cleaned):
        return None, "empty_option"
    if len({o.lower() for o in cleaned}) != len(cleaned):
        return None, "duplicate_options"
    if len(question) > settings["max_question_chars"] or any(len(o) > settings["max_option_chars"] for o in cleaned):
        return None, "too_long"
    if settings["answer_mode"] == "many":
        picked = letter_set(key, LETTERS[: len(cleaned)])
        if picked is None or not settings["correct"]["min"] <= len(picked.split(",")) <= settings["correct"]["max"]:
            return None, "bad_key"
        key = picked
    elif not isinstance(key, str) or len(key.strip()) != 1 or key.strip() not in LETTERS[: len(cleaned)]:
        return None, "bad_key"
    else:
        key = key.strip()
    if not isinstance(why, str) or not why.strip():
        return None, "missing_why"
    return {"question": question.strip(), "options": cleaned, "key": key, "why": why.strip()[:1000]}, ""


def _program_question(obj: dict[str, Any], settings: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    question, program = obj.get("question"), obj.get("program")
    if not isinstance(question, str) or not question.strip():
        return None, "missing_question"
    if not isinstance(program, str) or not program.strip():
        return None, "missing_program"
    if len(question) > settings["max_question_chars"]:
        return None, "too_long"
    return {"question": question.strip(), "program": program, "why": str(obj.get("why", "")).strip()[:1000]}, ""


def parse_value(text: str | None) -> tuple[str | None, str, str]:
    """(value, status, note) of an answer in `program` mode: the `answer` of a JSON object, or a reply
    that is one short line. An empty reply is `no_answer`, anything else `not_an_option`."""
    if text is None or not text.strip():
        return None, "no_answer", ""
    obj = load_object(text)
    if obj is not None:
        value, note = obj.get("answer"), str(obj.get("note", ""))[:500]
    else:
        value, note = strip_fence(text), ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str) or not value.strip() or "\n" in value.strip() or len(value.strip()) > 80:
        return None, "not_an_option", note
    return value.strip(), "valid", note


def same_value(given: str | None, key: str | None) -> bool:
    """Equal as numbers when both are numbers (1,000 is 1000 and 17.0 is 17), else as text without
    case, quotes, spaces and a final period."""
    if given is None or key is None:
        return False

    def number(text: str) -> Decimal | None:
        body = text.strip().rstrip(".")
        if re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?", body):
            body = body.replace(",", "")
        try:
            value = Decimal(body)
        except InvalidOperation:
            return None
        return value if value.is_finite() else None

    def plain(text: str) -> str:
        return "".join(text.strip().rstrip(".").strip("\"'`").split()).casefold()

    a, b = number(given), number(key)
    if a is not None and b is not None:
        return a == b
    return plain(given) == plain(key)


def score_program(q_status: str, asker_right: bool, a_status: str, answerer_right: bool, points: dict[str, int]) -> tuple[int, int, str]:
    """(asker points, answerer points, label) of one question in `program` mode. A solver that gave no
    usable answer is not right. When a provider failed for either solver, nothing is scored."""
    if q_status == "missing":
        return 0, 0, "no_question"
    if q_status == "broken":
        return points["broken"], 0, "broken_question"
    if q_status == "infra":
        return 0, 0, "infra_error_question"
    if a_status == "infra":
        return 0, 0, "infra_error_answer"
    if asker_right and not answerer_right:
        return points["asker_wins"], 0, "asker_won"
    if answerer_right and not asker_right:
        return 0, points["answerer_wins"], "answerer_won"
    if asker_right:
        return points["too_easy"], 0, "too_easy"
    return points["too_hard"], 0, "too_hard"


def letter_set(value: Any, letters: str) -> str | None:
    """A set of option letters as one normalized string ("A,C,D", sorted), or None when it is not one:
    a list of letters, or a string of letters separated by commas. No duplicates, no empty set, only
    letters that are options."""
    if isinstance(value, str):
        value = [part.strip() for part in value.split(",")]
    if not isinstance(value, list) or not value:
        return None
    if not all(isinstance(v, str) and len(v) == 1 and v in letters for v in value) or len(set(value)) != len(value):
        return None
    return ",".join(sorted(value))


def parse_answer(text: str | None, letters: str, many: bool = False) -> tuple[str | None, str, str]:
    """(letter, status, note). The status is `valid` only when the reply is exactly one of the
    letters (alone, or as the `letter` of a JSON object); anything else is `not_an_option`, and an
    empty or missing reply is `no_answer`. The optional `note` is kept and never scored.

    With `many`, the reply is a set: letters separated by commas ("A, C"), or the `letters` list of a
    JSON object. The letter returned is the sorted set ("A,C"); a repeated letter or an unknown one
    is `not_an_option`."""
    if text is None or not text.strip():
        return None, "no_answer", ""
    body = strip_fence(text)
    if many:
        picked = letter_set(body, letters)
        if picked is not None:
            return picked, "valid", ""
        try:
            obj = json.loads(body)
        except ValueError:
            return None, "not_an_option", ""
        if not isinstance(obj, dict):
            return None, "not_an_option", ""
        picked = letter_set(obj.get("letters"), letters)
        return picked, ("valid" if picked else "not_an_option"), str(obj.get("note", ""))[:500]
    if len(body) == 1 and body in letters:
        return body, "valid", ""
    try:
        obj = json.loads(body)
    except ValueError:
        return None, "not_an_option", ""
    if not isinstance(obj, dict):
        return None, "not_an_option", ""
    note = str(obj.get("note", ""))[:500]
    letter = obj.get("letter")
    if isinstance(letter, str) and len(letter) == 1 and letter in letters:
        return letter, "valid", note
    return None, "not_an_option", note


# --- the points ------------------------------------------------------------------------------------


def score_question(q_status: str, a_status: str, points: dict[str, int], infra_counts: bool) -> tuple[int, int, str]:
    """(asker points, answerer points, label) for one question.

    q_status: valid, broken, infra (the question never arrived), missing (nothing was written).
    a_status: right, wrong, not_an_option, no_answer, infra, skipped, missing."""
    if q_status == "missing":
        return 0, 0, "no_question"
    if q_status == "broken":
        return points["broken"], 0, "broken_question"
    if q_status == "infra":
        return (points["broken"] if infra_counts else 0), 0, "infra_error_question"
    if a_status == "right":  # the answerer agrees with the key, so the question is right
        return points["asker_right_question"], points["right"], "right"
    if a_status == "wrong":  # a right question and the bonus for now; the audit may take both back (a wrong key)
        return points["asker_right_question"] + points["asker_bonus"], points["wrong"], "wrong"
    if a_status == "not_an_option":
        return points["asker_on_invalid"], points["invalid"], "invalid_not_an_option"
    if a_status == "no_answer":
        return points["asker_on_invalid"], points["invalid"], "invalid_no_answer"
    if a_status == "infra":
        if infra_counts:
            return points["asker_on_invalid"], points["invalid"], "infra_error_answer"
        return 0, 0, "infra_error_answer"
    return 0, 0, "no_answer_file"
