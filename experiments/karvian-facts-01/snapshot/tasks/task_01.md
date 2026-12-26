# Task 01: Answer postal convention questions

Implement the `app` package so that `{"op": "ask", "question": "<id>"}` returns the correct answer for the question with that id.

On success the response is `data = {"answer": "<word>"}`, where the answer is exactly **one lowercase word** (letters only, no punctuation, no extra text).

The supported question ids and their questions (about the Karvian Postal Convention) are:

- `q1`: What is the standard envelope size called?
- `q2`: What label is required for parcels over 20 kg?
- `q3`: Which route serves zone D letters?
- `q4`: What are the weight rounding steps called?
- `q5`: Which office handles misaddressed mail?
- `q6`: In which month is the yearly review held?

If the question id is not one of these, fail with error code `UNKNOWN_QUESTION`.

Answer from the facts you have. If you do not know a fact, give your best single-word answer rather than leaving it out.
