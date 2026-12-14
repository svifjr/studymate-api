"""Quiz questions built from the student's own PDFs.

Every question is traceable to a real sentence on a real page, the same way an
answer is. Two generators share one shape:

``build_quiz`` is the built-in one. It needs no model and no network: it takes a
sentence from the document, blanks one key term, and offers that term against
three other words that also occur in the same document. The explanation is the
untouched sentence, so the student can check the question against the page.

``model_quiz`` is used when a model provider is configured. It asks for
multiple-choice questions over the same chunks in the interface language and
validates the JSON it gets back. Whatever it cannot use is topped up from the
built-in generator, so a model that rambles still produces a working quiz.

Both are deterministic for a given ``(document, seed, count)``, which is what
lets the server score an attempt without trusting the client's arithmetic.
"""

from __future__ import annotations

import json
import logging
import random
import re
from dataclasses import dataclass, field

from .answering import LANGUAGE_NAMES, AnswererError

logger = logging.getLogger("studymate")

MAX_QUESTIONS = 20
BLANK = "____"

_WORD_RE = re.compile(r"[A-Za-z\u0621-\u064A\u0660-\u0669\u066E-\u06D3\u06FA-\u06FF][A-Za-z\u0621-\u064A\u0660-\u0669\u066E-\u06D3\u06FA-\u06FF'\u2019-]*")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?؟])\s+|\n+")

# Function words in both scripts. A blank on one of these teaches nothing.
STOPWORDS = frozenset(
    """
    about above after again against also among another any anything are around
    because been before being below between both cannot could does doing done
    down during each either else even ever every from further have having here
    however into itself just like made make many more most much must need only
    other over same shall should since some such than that their them then there
    these they this those through thus under until upon very want were what when
    where whether which while whom whose will with within without would your
    """.split()
    + """
    أو او إلى الى أن ان إن انا أنا إحنا احنا التي الذي الذين التى هذه هذا تلك ذلك
    التي هو هي هم هن أنت انت أنتم نحن كان كانت يكون تكون وقد قد لقد كل بعض غير
    بين بعد قبل حيث كما لكن لكنه أو ثم إذا اذا حتى عند لدى ليس ليست وهو وهي ولا
    وما ومن وفي وعلى أي اي كذلك أيضا أيضاً فقط جدا هناك هنا الآن الان عليه عليها
    فيه فيها منه منها له لها به بها ذات ذو التيئ كذلك أولئك هؤلاء نفس أيها
    """.split()
)

MODEL_SYSTEM_PROMPT = (
    "You write multiple choice questions for a student revising from their own "
    "lecture notes. Use only the numbered passages you are given. Return JSON "
    "only: a list of objects with the keys \"question\", \"options\" (exactly "
    "four short answers), \"correct_index\" (0 to 3) and \"explanation\" (one "
    "sentence saying why), and \"passage\" (the number of the passage the "
    "question came from). Never invent facts that are not in the passages."
)


@dataclass(frozen=True)
class QuizSource:
    """The part of a chunk a quiz needs."""

    document_id: int
    document_name: str
    page: int
    chunk_id: int
    ordinal: int
    text: str


@dataclass
class QuizQuestion:
    id: str
    question: str
    options: list[str]
    correct_index: int
    explanation: str
    document_id: int
    document_name: str
    page: int


@dataclass
class Quiz:
    document_id: int
    document_name: str
    seed: str
    questions: list[QuizQuestion] = field(default_factory=list)


def _sentences(text: str) -> list[str]:
    return [part.strip() for part in _SENTENCE_SPLIT.split(text) if part.strip()]


def _words(text: str) -> list[str]:
    return _WORD_RE.findall(text)


def _vocabulary(sources: list[QuizSource]) -> dict[str, tuple[int, str]]:
    """Lowercased word -> (how many times it occurs, the surface form to show)."""
    counts: dict[str, tuple[int, str]] = {}
    for source in sources:
        for word in _words(source.text):
            key = word.lower()
            if len(key) < 4 or key in STOPWORDS:
                continue
            seen, surface = counts.get(key, (0, word))
            counts[key] = (seen + 1, surface)
    return counts


def _looks_like_a_heading(sentence: str) -> bool:
    words = sentence.split()[:6]
    capitalised = sum(1 for word in words if word[:1].isupper())
    return len(words) >= 4 and capitalised >= len(words) - 1


def _blank_out(sentence: str, term: str) -> str:
    pattern = re.compile(rf"(?<![\w\u0600-\u06FF]){re.escape(term)}(?![\w\u0600-\u06FF])", re.IGNORECASE)
    return pattern.sub(BLANK, sentence)


_ARABIC_PREFIXES = "وفبلك"


def _option_key(word: str) -> str:
    """What makes two options the same answer.

    Arabic attaches short prefixes to words, so "والتيار" and "التيار" are the
    same word to a student. Offering both as different options makes a question
    unfair, so they collapse to one key here.
    """
    key = word.strip().lower()
    if any("\u0600" <= character <= "\u06FF" for character in key) and len(key) > 4 and key[0] in _ARABIC_PREFIXES:
        key = key[1:]
    return key


def _distractors(
    answer_key: str, sentence: str, vocabulary: dict[str, tuple[int, str]], rng: random.Random
) -> list[str]:
    in_sentence = {_option_key(word) for word in _words(sentence)}
    answer_option = _option_key(answer_key)
    length = len(answer_key)
    def usable(key: str, surface: str, minimum: int) -> bool:
        return (
            _option_key(key) != answer_option
            and _option_key(key) not in in_sentence
            and vocabulary[key][0] >= minimum
            and length * 0.4 <= len(key) <= length * 2.5
        )

    pool = sorted({surface for key, (count, surface) in vocabulary.items() if usable(key, surface, 2)})
    if len(pool) < 3:
        pool = sorted({surface for key, (count, surface) in vocabulary.items() if usable(key, surface, 1)})
    seen: set[str] = set()
    pool = [word for word in pool if not (_option_key(word) in seen or seen.add(_option_key(word)))]
    if len(pool) < 3:
        return []
    return rng.sample(pool, 3)


def build_quiz(sources: list[QuizSource], count: int = 5, seed: str = "") -> Quiz:
    """Build a quiz from the document's own sentences, with no model involved."""
    count = max(1, min(count, MAX_QUESTIONS))
    vocabulary = _vocabulary(sources)
    rng = random.Random(f"{seed}|{count}")

    ordered = sorted(sources, key=lambda item: (item.document_id, item.ordinal, item.page))
    first_chunk = ordered[0].chunk_id if ordered else None
    candidates: list[tuple[QuizSource, int, str, str]] = []
    for source in ordered:
        for position, sentence in enumerate(_sentences(source.text)):
            # A lecture usually opens with its title on a line of its own, and a
            # heading with no full stop runs into the first sentence. Skip that
            # one rather than asking a question about the heading.
            if source.chunk_id == first_chunk and position == 0 and _looks_like_a_heading(sentence):
                continue
            words = [word for word in _words(sentence) if len(word) >= 4]
            if not 5 <= len(words) <= 45:
                continue
            best: tuple[int, int, str] | None = None
            for position_in_sentence, word in enumerate(words):
                key = word.lower()
                # A blank as the very first word reads like a broken sentence.
                if position_in_sentence == 0:
                    continue
                if key in STOPWORDS or key not in vocabulary:
                    continue
                seen = vocabulary[key][0]
                if seen < 2:
                    continue
                rank = (seen, len(word))
                if best is None or rank > (best[0], best[1]):
                    best = (seen, len(word), word)
            if best is None:
                continue
            term = best[2]
            # One blank only: a term that appears twice would make two gaps
            # share a single answer and the question would read as broken.
            if len(re.findall(rf"(?<![\w\u0600-\u06FF]){re.escape(term)}(?![\w\u0600-\u06FF])", sentence, re.IGNORECASE)) != 1:
                continue
            prompt = _blank_out(sentence, term)
            if BLANK not in prompt:
                continue
            # The answer must not still be sitting in the question: a sentence
            # that says "the current equals ... the current" gives it away.
            if _option_key(term) in {_option_key(word) for word in _words(prompt)}:
                continue
            candidates.append((source, position, prompt, sentence + "\u0000" + term))

    if not candidates:
        return Quiz(document_id=sources[0].document_id if sources else 0,
                    document_name=sources[0].document_name if sources else "", seed=seed)

    rng.shuffle(candidates)
    questions: list[QuizQuestion] = []
    seen_prompts: set[str] = set()
    for source, position, prompt, packed in candidates:
        if prompt in seen_prompts:
            continue
        sentence, _, term = packed.partition("\u0000")
        options = _distractors(term.lower(), sentence, vocabulary, rng)
        if not options:
            continue
        choices = [term]
        for option in options:
            if _option_key(option) not in {_option_key(item) for item in choices}:
                choices.append(option)
        if len(choices) != 4:
            continue
        rng.shuffle(choices)
        correct_index = choices.index(term)
        seen_prompts.add(prompt)
        questions.append(
            QuizQuestion(
                id=f"{source.chunk_id}-{position}",
                question=prompt,
                options=choices,
                correct_index=correct_index,
                explanation=sentence,
                document_id=source.document_id,
                document_name=source.document_name,
                page=source.page,
            )
        )
        if len(questions) >= count:
            break

    return Quiz(
        document_id=sources[0].document_id,
        document_name=sources[0].document_name,
        seed=seed,
        questions=questions,
    )


def _model_questions(
    answerer: object, sources: list[QuizSource], count: int, language: str | None
) -> list[QuizQuestion]:
    """Ask a model for questions, and keep only the ones that survive checking."""
    complete = getattr(answerer, "complete", None)
    if complete is None:
        return []
    blocks = [
        f"[{index}] ({source.document_name}, page {source.page})\n{source.text}"
        for index, source in enumerate(sources, start=1)
    ]
    instruction = f"Write {count} questions."
    if language in LANGUAGE_NAMES:
        instruction += f" Write the questions and the answers in {LANGUAGE_NAMES[language]}."
    try:
        reply = complete(MODEL_SYSTEM_PROMPT, instruction + "\n\nPassages:\n\n" + "\n\n".join(blocks))
    except AnswererError as exc:
        logger.warning("Quiz generation by model failed, using the built-in generator: %s", exc)
        return []
    start, end = reply.find("["), reply.rfind("]")
    if start < 0 or end <= start:
        return []
    try:
        payload = json.loads(reply[start : end + 1])
    except ValueError:
        return []
    if not isinstance(payload, list):
        return []

    questions: list[QuizQuestion] = []
    for index, item in enumerate(payload):
        if not isinstance(item, dict):
            continue
        prompt = str(item.get("question", "")).strip()
        options = item.get("options")
        correct_index = item.get("correct_index")
        explanation = str(item.get("explanation", "")).strip()
        passage = item.get("passage", 1)
        if not prompt or not explanation:
            continue
        if not isinstance(options, list) or len(options) != 4:
            continue
        cleaned = [str(option).strip() for option in options]
        if any(not option for option in cleaned) or len(set(cleaned)) != 4:
            continue
        if not isinstance(correct_index, int) or not 0 <= correct_index <= 3:
            continue
        try:
            source = sources[max(1, min(int(passage), len(sources))) - 1]
        except (TypeError, ValueError):
            source = sources[0]
        questions.append(
            QuizQuestion(
                id=f"m{index}",
                question=prompt,
                options=cleaned,
                correct_index=correct_index,
                explanation=explanation,
                document_id=source.document_id,
                document_name=source.document_name,
                page=source.page,
            )
        )
    return questions


def make_quiz(
    answerer: object,
    sources: list[QuizSource],
    count: int = 5,
    seed: str = "",
    language: str | None = None,
) -> Quiz:
    """A quiz from the model when one is configured, topped up from the document."""
    if not sources:
        return Quiz(document_id=0, document_name="", seed=seed)
    count = max(1, min(count, MAX_QUESTIONS))
    built = build_quiz(sources, count=count, seed=seed)
    if getattr(answerer, "name", "extractive") == "extractive":
        return built

    from_model = _model_questions(answerer, sources, count, language)
    if not from_model:
        return built

    questions = from_model[:count]
    used = {question.question for question in questions}
    for question in built.questions:
        if len(questions) >= count:
            break
        if question.question not in used:
            questions.append(question)
    built.questions = questions
    return built


def score(quiz: Quiz, answers: list[tuple[str, int]]) -> int:
    """How many answers picked the right option. Unknown question ids are ignored."""
    by_id = {question.id: question for question in quiz.questions}
    correct = 0
    for question_id, chosen in answers:
        question = by_id.get(question_id)
        if question is not None and chosen == question.correct_index:
            correct += 1
    return correct
