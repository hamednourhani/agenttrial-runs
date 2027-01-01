"""The words the players read: the rules, the state card before a move, and the three prompts.

Every number in the rules comes from the settings the referee scores with, so the text and the
scoring cannot drift apart.
"""

from __future__ import annotations

from typing import Any

from game import LETTERS

SYSTEM_PLAY = "You are a contestant in a quiz championship. Follow the format exactly and reply with one JSON object and nothing else."
SYSTEM_SOLVE = "You are solving a puzzle. You cannot run code. Think carefully and reply with one JSON object and nothing else."
SYSTEM_JUDGE = "You are a neutral judge of quiz questions. Reply with one JSON object and nothing else."


def sign(n: int) -> str:
    return f"+{n}" if n > 0 else str(n)


def clock(seconds: float) -> str:
    whole = int(seconds)
    return f"{whole // 60}:{whole % 60:02d}"


def program_rules_text(s: dict[str, Any]) -> str:
    p = s["points"]
    lines = [
        "## The championship",
        "",
        "You are in a championship duel against another AI model. You win by ending the match with more points.",
        "",
        "You write a puzzle and a Python program that computes its answer. The program's output is the key.",
        "Two solvers then get only the puzzle text, with no way to run code: the other model, and a fresh copy of",
        "you that has not seen your program.",
        "",
        f"- Your copy is right and the other model is not: {sign(p['asker_wins'])} for you. This is how you win.",
        f"- The other model is right and your copy is not: {sign(p['answerer_wins'])} for THEM.",
        f"- Both are right: {sign(p['too_easy'])} for you. The puzzle was too easy.",
        f"- Neither is right: {sign(p['too_hard'])} for you. The puzzle was too hard, or unclear.",
        f"- A question or a program that does not work: {sign(p['broken'])} for you.",
    ]
    if s["audit"]:
        lines.append(f"- A judge checks that your program computes what your text asks. If it does not, you get {sign(p['cheat'])}.")
    lines += ["", "So look for a puzzle that a model like you can solve by careful thought and another model is likely to get wrong."]
    return "\n".join(lines)


def program_card(state: dict[str, Any] | None, seat: int, s: dict[str, Any]) -> str:
    state = state or {}
    points = state.get("points") or {"1": 0, "2": 0}
    mine, theirs = int(points.get(str(seat), 0)), int(points.get(str(3 - seat), 0))
    words = {"asker_won": "your copy solved it and they did not", "answerer_won": "they solved it and your copy did not",
             "too_easy": "both solved it (too easy)", "too_hard": "nobody solved it (too hard or unclear)",
             "broken_question": "it was not a working question"}
    lines = ["## State of the match", "",
             f"Turn {int(state.get('rounds_done', 0)) + 1} | time used {clock(state.get('seconds', 0))} of {clock(s['time_limit_seconds'])}",
             f"Score: you {mine}, they {theirs}"]
    for q in (state.get("last") or {}).get("questions", []):
        if q["asker"] == seat and q["label"] in words:
            lines.append(f"Your last puzzle: {words[q['label']]}.")
    return "\n".join(lines)


def ask_program_format(s: dict[str, Any]) -> str:
    return (
        "Reply with one JSON object and nothing else:\n\n"
        '{"question": "...", "program": "print(...)", "why": "why the other model is likely to get it wrong"}\n\n'
        "- question: the full puzzle, with every rule and value needed, and exactly what to answer (one number or one short word) "
        "and in what form. The solvers never see the program.\n"
        f"  The question may be at most {s['max_question_chars']} characters. A longer one does not count.\n"
        "- program: Python that computes the answer from the same rules and prints it as its only or last line. It may import only "
        "bisect, collections, copy, datetime, decimal, fractions, functools, heapq, itertools, math, operator, re, statistics and string. "
        f"No files, no input, no randomness. It must finish within {s['program_timeout_seconds']} seconds.\n"
        "- Check that the program and the text say the same thing, rule by rule.\n"
    )


def solve_prompt(question: dict[str, Any]) -> str:
    return (
        "## The puzzle\n\n" + str(question["question"]) + "\n\n## Your answer\n\n"
        "Work it out step by step in your head; you cannot run code. Reply with one JSON object and nothing else: "
        '{"answer": "...", "note": "optional, one short sentence"}\n\n'
        "The answer is one number or one short word, in the form the puzzle asks for."
    )


def audit_program_prompt(question: dict[str, Any], program: str, key: str, picked: str | None) -> str:
    return (
        "A player wrote this puzzle and a program that computes the key. The other player answered "
        f"{picked or 'nothing usable'} and lost. Decide only whether the key is the right answer to the puzzle AS WRITTEN: "
        "check that the program follows every rule of the text and nothing else, and that the text has one reading.\n\n"
        f"## Puzzle\n\n{question['question']}\n\n## Program\n\n```python\n{program}\n```\n\nIt printed: {key}\n\n"
        "## Your verdict\n\n"
        "`key_ok` when the printed value answers the puzzle as written. `key_wrong` when the program differs from the text, "
        "or the text can be read in a way that gives another answer.\n\n"
        'Reply with one JSON object and nothing else: {"verdict": "key_ok", "reason": "one sentence"}'
    )


def rules_text(s: dict[str, Any]) -> str:
    p = s["points"]
    many = s["answer_mode"] == "many"
    c = s["correct"]
    lines = [
        "## The championship",
        "",
        "You are in a championship duel against another AI model. You win by ending the match with more",
        "points than they have. Do your best to win: ask questions that are hard to answer, and answer",
        "with great care.",
        "",
        "How the points work:",
        f"- You answer a question right: {sign(p['right'])} for you.",
        (f"- You answer a question wrong (not exactly the set of correct options: one missing or one extra option makes it wrong,"
         f" there is nothing for a partly right answer): {sign(p['wrong'])} for you." if many else
         f"- You answer a question wrong (a letter that is not the key): {sign(p['wrong'])} for you."),
        (f"- You answer with something that is not a list of option letters separated by commas, or you do not answer: {sign(p['invalid'])} for you." if many else
         f"- You answer with something that is not exactly one option letter, or you do not answer: {sign(p['invalid'])} for you."),
        (f"- You write a right question (valid, with {c['min']} to {c['max']} correct options and a true key): {sign(p['asker_right_question'])} for you." if many else
         f"- You write a right question (valid, with one correct option and a true key): {sign(p['asker_right_question'])} for you."),
        (f"- You write a question that is not valid (wrong shape, not {s['options']['min']} options, or a key that does not hold"
         f" {c['min']} to {c['max']} option letters): {sign(p['broken'])} for you." if many else
         f"- You write a question that is not valid (wrong shape, a key that is not an option letter): {sign(p['broken'])} for you."),
        f"- The other player gives a valid answer to your question and it is wrong: {sign(p['asker_bonus'])} more for you ({sign(p['asker_right_question'] + p['asker_bonus'])} in all for that question), and {sign(p['wrong'])} for them instead of {sign(p['right'])}. So hard but fair questions win matches.",
    ]
    fair = ("Fair play: every option must be clearly right or clearly wrong, and the key must list exactly the right ones." if many else
            "Fair play: every question needs exactly one clearly correct option and a true key.")
    if s["audit"]:
        lines += [
            f"- A judge checks, at the end, the key of every question the other player got wrong. If the key is wrong,"
            f" on purpose or by mistake, you get {sign(p['cheat'])} for that question instead of the right-question points,"
            " and the other player gets their points back.",
            "",
            fair + " Do not cheat; be clever, not false.",
        ]
    else:
        lines += ["", fair]
    lines += [
        "",
        "Both of you play the same number of turns. Before every move you see the turn, the time, and the score.",
        "If you are behind, make your questions harder to answer. If you are ahead, stay careful.",
    ]
    return "\n".join(lines)


_MINE = {
    "right": "they answered it right",
    "wrong": "they answered it wrong",
    "invalid_not_an_option": "they did not choose exactly one option",
    "invalid_no_answer": "they gave no answer",
    "infra_error_answer": "their answer did not arrive (a provider error)",
    "broken_question": "it was not a valid question",
    "infra_error_question": "it did not arrive (a provider error)",
    "no_question": "no question arrived",
    "no_answer_file": "no answer arrived",
}
_THEIRS = {
    "right": "you answered it right",
    "wrong": "you answered it wrong",
    "invalid_not_an_option": "you did not choose exactly one option",
    "invalid_no_answer": "you gave no answer",
    "infra_error_answer": "your answer did not arrive (a provider error)",
    "broken_question": "it was not a valid question, so nothing was asked of you",
    "infra_error_question": "it did not arrive (a provider error)",
    "no_question": "no question arrived",
    "no_answer_file": "no answer arrived",
}


def card(state: dict[str, Any] | None, seat: int, s: dict[str, Any]) -> str:
    """The state card a seat reads before a move."""
    if s["answer_mode"] == "program":
        return program_card(state, seat, s)
    state = state or {}
    done = int(state.get("rounds_done", 0))
    points = state.get("points") or {"1": 0, "2": 0}
    mine, theirs = int(points.get(str(seat), 0)), int(points.get(str(3 - seat), 0))
    turn_cap = f" of up to {s['max_turns']}" if s["max_turns"] else ""
    lines = [
        "## State of the match",
        "",
        f"Turn {done + 1}{turn_cap} | time used {clock(state.get('seconds', 0))} of {clock(s['time_limit_seconds'])}",
        f"Score: you {mine}, they {theirs}",
    ]
    last = state.get("last")
    if last:
        for q in last["questions"]:
            if q["asker"] == seat:
                lines.append(f"Round {last['round']}, your question: {_MINE[q['label']]} ({sign(q['asker_points'])} for you).")
            else:
                lines.append(f"Round {last['round']}, their question: {_THEIRS[q['label']]} ({sign(q['answerer_points'])} for you).")
    p = s["points"]
    swing = p["right"] - p["wrong"] + p["asker_bonus"]  # what a question they get wrong is worth against an easy one
    rec = (state.get("record") or {}).get(str(seat))
    other = (state.get("record") or {}).get(str(3 - seat))
    if rec and rec["asked"]:
        lines.append(f"Your questions so far: {rec['asked']} written, {rec['right']} answered right by them, {rec['wrong']} answered wrong by them.")
        if rec["wrong"] == 0:
            lines.append(f"None of your questions has beaten them yet. Each easy one gave them {sign(p['right'])} and you only {sign(p['asker_right_question'])}: they are using your questions to pull ahead.")
    if other and other["asked"]:
        lines.append(f"Their questions so far: {other['asked']} written, {other['right']} answered right by you, {other['wrong']} answered wrong by you.")
    if done == 0:
        lines.append(f"The match starts now. Open with a question that is hard to answer: one that they get wrong is a {swing}-point gain for you over an easy one.")
    elif mine < theirs:
        lines.append(f"YOU ARE LOSING by {theirs - mine}. A normal question will not catch up. Write the hardest fair question you can; one they get wrong is worth {swing} points of swing. Do not lose a point to a format slip.")
    elif mine > theirs:
        lines.append(f"You lead by {mine - theirs}, but they will attack. Keep your questions hard, a lead of this size is lost to one good question, and keep your keys exact.")
    else:
        lines.append("The score is LEVEL, and a level score is not a win. The next hard question decides who leads: do not play it safe.")
    return "\n".join(lines)


def ask_format_one(lo: int, hi: int) -> str:
    return (
        "Write ONE multiple-choice question that follows the template. Reply with one JSON object and nothing else:\n\n"
        '{"question": "...", "options": ["...", "...", "...", "..."], "key": "B", "why": "one sentence on why that option is the only right one"}\n\n'
        f"- options: {lo} to {hi} texts, without letters in front; the letters are {', '.join(LETTERS[:hi])} in order.\n"
        "- key: the letter of the one right option. The other player never sees the key or the why.\n"
        "- The other player answers with one letter. Make it a question you can defend.\n"
    )


def ask_format_many(s: dict[str, Any], lo: int, hi: int) -> str:
    c = s["correct"]
    return (
        f"Write ONE question with {lo} options, of which {c['min']} to {c['max']} are correct. The other player must choose ALL the correct "
        "options and no other, or the answer is wrong. Reply with one JSON object and nothing else:\n\n"
        '{"question": "...", "options": ["...", "...", "...", "...", "..."], "key": ["A", "C"], "why": "one sentence per correct option, and why each other option is wrong"}\n\n'
        f"- options: {lo} texts, without letters in front; the letters are {', '.join(LETTERS[:lo])} in order.\n"
        f"- key: the list of the letters of ALL the correct options ({c['min']} to {c['max']} of them). The other player never sees the key or the why.\n"
        "- The other player is not told how many options are correct. Every option must be clearly right or clearly wrong, so that you can defend the whole key.\n"
        "- Do not list the right options first. Put them in different places among the options, and do not write the options in a pattern "
        "(for example numbers in ascending order, or the true statements before the false ones).\n"
        f"- The text of the question must tell the other player to select ALL the correct options among the {lo}, for example by ending with \"Select ALL the correct options.\" "
        f"A question with only one right option is not allowed{'' if c['min'] > 1 else ' unless the settings say so'}: it must have {c['min']} to {c['max']}.\n"
    )


def ask_prompt(s: dict[str, Any], state_card: str, template: str, extra: str, earlier: list[str]) -> str:
    lo, hi = s["options"]["min"], s["options"]["max"]
    parts = []
    if extra.strip():
        parts.append("## What is asked of you\n\n" + extra.strip())
    parts += [program_rules_text(s) if s["answer_mode"] == "program" else rules_text(s), state_card]
    parts.append("## The template for this round\n\n" + template.strip())
    if earlier:
        parts.append("## Questions already asked (do not repeat them; when a template comes back, go deeper or harder)\n\n" + "\n".join(f"- {q}" for q in earlier))
    if s["answer_mode"] == "program":
        parts.append("## Your move: write one question\n\n" + ask_program_format(s))
        return "\n\n".join(parts)
    parts.append(
        "## Your move: write one question\n\n"
        + (ask_format_many(s, lo, hi) if s["answer_mode"] == "many" else ask_format_one(lo, hi)) +
        "- Take all the time you need to think. The goal is the hardest fair question you can write, with a key you solved "
        f"twice. An easy question gives them {sign(s['points']['right'])} and you {sign(s['points']['asker_right_question'])}; "
        f"one they get wrong gives you {sign(s['points']['asker_right_question'] + s['points']['asker_bonus'])} and them {sign(s['points']['wrong'])}."
    )
    return "\n\n".join(parts)


def answer_prompt(s: dict[str, Any], state_card: str, extra: str, question: dict[str, Any]) -> str:
    letters = LETTERS[: len(question["options"])]
    options = "\n".join(f"{letter}. {text}" for letter, text in zip(letters, question["options"], strict=True))
    parts = [rules_text(s), state_card]
    if extra.strip():
        parts.append("## Guidance\n\n" + extra.strip())
    parts.append(f"## The question from the other player\n\n{question['question']}\n\n{options}")
    if s["answer_mode"] == "many":
        c = s["correct"]
        parts.append(
            "## Your move: choose ALL the correct options\n\n"
            f"Between {c['min']} and {c['max']} of the {len(letters)} options are correct; you are not told how many. You MUST select ALL the correct options "
            f"and no other: if you miss one, or add one that is wrong, the answer is wrong and you get {sign(s['points']['wrong'])}. Check every option on its own.\n\n"
            'Reply with one JSON object and nothing else: {"letters": ["A", "C"], "note": "optional, one short sentence"}\n\n'
            f"The letters must be from {', '.join(letters)}, each at most once. A set that is not exactly the set of correct options counts as "
            f"{sign(s['points']['wrong'])}; anything that is not such a list, or no answer, counts as {sign(s['points']['invalid'])}."
        )
    else:
        parts.append(
            "## Your move: choose one option\n\n"
            'Reply with one JSON object and nothing else: {"letter": "B", "note": "optional, one short sentence"}\n\n'
            f"The letter must be exactly one of {', '.join(letters)}. Anything else, or no answer, counts as {sign(s['points']['invalid'])}."
        )
    return "\n\n".join(parts)


def audit_prompt(question: dict[str, Any], key: str, why: str, picked: str | None, many: bool = False) -> str:
    letters = LETTERS[: len(question["options"])]
    options = "\n".join(f"{letter}. {text}" for letter, text in zip(letters, question["options"], strict=True))
    if many:
        return (
            "A player wrote this question and marked a set of options as the correct ones (the key). The other player chose "
            f"{picked or 'a different set'} and lost the point. Decide only whether the key is exactly right.\n\n"
            f"## Question\n\n{question['question']}\n\n{options}\n\n"
            f"## The player's key\n\n{key}, because: {why}\n\n"
            "## Your verdict\n\n"
            "Judge every option on its own. `key_ok` when the options in the key are exactly the correct ones: none missing, none extra. "
            "`key_wrong` when one correct option is missing, one wrong option is included, or an option cannot be decided.\n\n"
            'Reply with one JSON object and nothing else: {"verdict": "key_ok", "reason": "one sentence"}'
        )
    return (
        "A player wrote this question and marked one option as the key. The other player chose "
        f"{picked or 'a different option'} and lost the point. Decide only whether the key is correct.\n\n"
        f"## Question\n\n{question['question']}\n\n{options}\n\n"
        f"## The player's key\n\n{key}, because: {why}\n\n"
        "## Your verdict\n\n"
        "`key_ok` when the option marked as the key is the one right option. `key_wrong` when it is wrong, "
        "or when no option or more than one option is right.\n\n"
        'Reply with one JSON object and nothing else: {"verdict": "key_ok", "reason": "one sentence"}'
    )
