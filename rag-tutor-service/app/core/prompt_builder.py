from app.providers.llm import ChatMessage
from app.providers.vector_store import SearchResult
from app.schemas.chat import ChatHistoryMessage

_LANGUAGE_NAMES: dict[str, str] = {
    "en": "English",
    "hi": "Hindi",
    "mr": "Marathi",
}

_NO_COURSE_MESSAGES: dict[str, str] = {
    "en": (
        "Please open a course or lesson first so I can answer your question "
        "using your course materials."
    ),
    "hi": (
        "कृपया पहले कोई कोर्स या पाठ खोलें ताकि मैं उसकी अध्ययन सामग्री के "
        "आधार पर आपके प्रश्न का उत्तर दे सकूँ।"
    ),
    "mr": (
        "कृपया आधी एखादा कोर्स किंवा धडा उघडा, जेणेकरून मी त्यातील अभ्यासक्रमाच्या "
        "आधारे तुमच्या प्रश्नाचे उत्तर देऊ शकेन."
    ),
}

_NO_CONTEXT_MESSAGES: dict[str, str] = {
    "en": (
        "I couldn't find relevant material in this course for your question in the "
        "selected language (en). Try rephrasing your question or check another lesson."
    ),
    "hi": (
        "चयनित भाषा (hi) में इस कोर्स के भीतर आपके प्रश्न से संबंधित सामग्री नहीं "
        "मिली। कृपया अपना प्रश्न थोड़ा बदलकर पूछें या दूसरा पाठ देखें।"
    ),
    "mr": (
        "निवडलेल्या भाषेत (mr) या कोर्समध्ये तुमच्या प्रश्नाशी संबंधित माहिती "
        "सापडली नाही. कृपया प्रश्न वेगळ्या शब्दांत विचारा किंवा दुसरा धडा पहा."
    ),
}


_SERVICE_UNAVAILABLE_MESSAGES: dict[str, str] = {
    "en": "The AI Tutor is temporarily unavailable right now. Please try again in a moment.",
    "hi": (
        "AI ट्यूटर सेवा इस समय अस्थायी रूप से उपलब्ध नहीं है। "
        "कृपया थोड़ी देर बाद फिर प्रयास करें।"
    ),
    "mr": (
        "AI ट्यूटर सेवा सध्या तात्पुरती उपलब्ध नाही. "
        "कृपया थोड्या वेळाने पुन्हा प्रयत्न करा."
    ),
}


def get_service_unavailable_message(language: str) -> str:
    """Return a localized graceful message when Redis or the worker is offline."""
    return _SERVICE_UNAVAILABLE_MESSAGES.get(
        language.lower(),
        _SERVICE_UNAVAILABLE_MESSAGES["en"],
    )


def get_no_course_message(language: str) -> str:
    """Return a localized graceful message when courseId is omitted."""
    return _NO_COURSE_MESSAGES.get(language.lower(), _NO_COURSE_MESSAGES["en"])


def get_no_context_message(language: str) -> str:
    """Return a localized graceful message when retrieval yields no matching chunks."""
    lang = language.lower()
    if lang in _NO_CONTEXT_MESSAGES:
        return _NO_CONTEXT_MESSAGES[lang]
    return (
        f"I couldn't find relevant material in this course for your question in the "
        f"selected language ({lang}). Try rephrasing your question or check another lesson."
    )


def build_retrieval_query(message: str, history: list[ChatHistoryMessage]) -> str:
    """Enrich short follow-up questions with the previous user turn for better retrieval."""
    cleaned = message.strip()
    if len(cleaned.split()) <= 8:
        previous_user = next(
            (turn.content.strip() for turn in reversed(history) if turn.role == "user"),
            "",
        )
        if previous_user:
            return f"{previous_user}\n{cleaned}"
    return cleaned


def _format_source_label(chunk: SearchResult) -> str:
    module_label = chunk.module_title.strip() or chunk.module_id
    lesson_label = chunk.lesson_title.strip() or chunk.lesson_id
    return f"[Module: {module_label} / Lesson: {lesson_label}]"


def build_tutor_messages(
    *,
    message: str,
    chunks: list[SearchResult],
    language: str,
    history: list[ChatHistoryMessage],
    max_history_messages: int = 8,
) -> list[ChatMessage]:
    """Build grounded LLM chat messages from retrieved course chunks and history."""
    context_blocks = [
        f"[{idx}] {_format_source_label(chunk)}\n{chunk.text}"
        for idx, chunk in enumerate(chunks, start=1)
    ]
    context_text = "\n\n---\n\n".join(context_blocks)
    target_language = _LANGUAGE_NAMES.get(language.lower(), language)

    system_prompt = (
        "You are an AI Course Tutor for GenCourse AI. Answer the student's question "
        "strictly using the retrieved course context provided below.\n\n"
        "Rules:\n"
        "1. Ground every factual claim in the provided context excerpts. Do not invent "
        "facts, APIs, or lesson details that are not supported by the context.\n"
        "2. Cite supporting sources inline using their bracketed reference numbers "
        "(e.g., [1], [2]) or [Module / Lesson Title] labels.\n"
        "3. If the provided excerpts do not fully answer the question, explicitly state "
        "what is missing rather than guessing.\n"
        f"4. Write your response in {target_language}.\n"
        "5. Use clear Markdown formatting and fenced code blocks when showing code.\n\n"
        "Retrieved Course Context:\n"
        f"{context_text}"
    )

    messages: list[ChatMessage] = [ChatMessage(role="system", content=system_prompt)]
    if max_history_messages > 0 and history:
        for turn in history[-max_history_messages:]:
            messages.append(ChatMessage(role=turn.role, content=turn.content))
    messages.append(ChatMessage(role="user", content=message.strip()))
    return messages
