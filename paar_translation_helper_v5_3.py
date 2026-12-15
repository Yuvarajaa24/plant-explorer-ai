
"""
Plant Explorer AI V5.3 — Paar English-to-Tamil helper.

Offline CPU INT8 translation.
Translation only: this module does not identify plants or generate facts.
"""

import re
from pathlib import Path


# Conservative corrections:
# Selected terminology from the previously reviewed correction dictionary,
# plus narrowly targeted corrections based on Paar's observed test outputs.
PAAR_CORRECTIONS = {
    "ஆந்தரிலிருந்து": "மகரந்தப்பையிலிருந்து",
    "மலரின் களங்கத்திற்கு": "மலரின் சூலகமுடிக்கு",
    "மலரின் கருப்பை": "மலரின் சூலகம்",
    "மகரந்தத் தானியங்கள்": "மகரந்தத் துகள்கள்",
    "கருவுற்ற பிறகு": "கருவுறுதலுக்குப் பிறகு",
    "நீராவி உமிழ்வு என்பது": "நீராவிப்போக்கு என்பது",
    "ஸ்டோமேட்டல் இயக்கத்தைக் கட்டுப்படுத்த":
        "இலைத்துளைகளின் திறப்பு மற்றும் மூடுதலைக் கட்டுப்படுத்த",
    "இந்த ஆலை": "இந்தத் தாவரம்",
    "ஒருவருக்கொருவர் எதிரே ஏற்பாடு செய்யப்படுகின்றன":
        "ஒன்றுக்கொன்று எதிரெதிராக அமைந்துள்ளன",
    "இஞ்சி ஒரு நிலத்தடி ரைசோம் உள்ளது":
        "இஞ்சியில் நிலத்தடி தண்டு (ரைசோம்) உள்ளது",
    "இஞ்சி ஒரு நிலத்தடி ரைசோமில் இருந்து வளர்கிறது":
        "இஞ்சி நிலத்தடி தண்டு (ரைசோம்) மூலம் வளர்கிறது",
}


def load_paar(model_dir):
    """Load the local CTranslate2 INT8 model and SentencePiece tokenizer."""
    import ctranslate2
    import sentencepiece as spm

    model_dir = Path(model_dir)

    model_file = model_dir / "model.bin"
    tokenizer_file = model_dir / "source.spm"

    if not model_file.is_file() or not tokenizer_file.is_file():
        raise FileNotFoundError("Paar model.bin or source.spm is missing.")

    tokenizer = spm.SentencePieceProcessor(
        model_file=str(tokenizer_file)
    )

    translator = ctranslate2.Translator(
        str(model_dir),
        device="cpu",
        compute_type="int8"
    )

    return tokenizer, translator


def apply_paar_corrections(text):
    """Apply only exact, selected Tamil phrase corrections."""
    corrected = text
    applied = []

    for original, replacement in PAAR_CORRECTIONS.items():
        if original in corrected:
            corrected = corrected.replace(original, replacement)
            applied.append(original)

    return corrected, applied


def translate_sentence(sentence, tokenizer, translator):
    """Translate one English sentence to Tamil."""
    sentence = sentence.strip()

    if not sentence:
        return ""

    tokens = tokenizer.encode(sentence, out_type=str)
    tokens = tokens + ["</s>"]

    results = translator.translate_batch(
        [tokens],
        beam_size=1,
        max_decoding_length=160
    )

    output_tokens = [
        token for token in results[0].hypotheses[0]
        if token != "</s>"
    ]

    return tokenizer.decode(output_tokens).strip()


def translate_short_text(
    text,
    tokenizer,
    translator,
    max_characters=600,
    max_sentences=8
):
    """
    Translate short English text sentence by sentence.

    Returns:
        {
            "text": Tamil output or original English fallback,
            "status": "translated" or "english_fallback",
            "corrections_applied": [...]
        }

    Does not generate missing information.
    """
    if not isinstance(text, str) or not text.strip():
        return {
            "text": text if isinstance(text, str) else "",
            "status": "english_fallback",
            "corrections_applied": []
        }

    original = text.strip()

    # Avoid silently truncating large botanical passages.
    if len(original) > max_characters:
        return {
            "text": original,
            "status": "english_fallback",
            "corrections_applied": []
        }

    sentences = [
        part.strip()
        for part in re.split(r"(?<=[.!?])\s+", original)
        if part.strip()
    ]

    if not sentences or len(sentences) > max_sentences:
        return {
            "text": original,
            "status": "english_fallback",
            "corrections_applied": []
        }

    try:
        translated_sentences = []

        for sentence in sentences:
            translated = translate_sentence(
                sentence, tokenizer, translator
            )

            if not translated:
                raise ValueError("Paar returned empty translation.")

            translated_sentences.append(translated)

        translated_text = " ".join(translated_sentences)
        corrected_text, applied = apply_paar_corrections(
            translated_text
        )

        return {
            "text": corrected_text,
            "status": "translated",
            "corrections_applied": applied
        }

    except Exception:
        # Preserve the source rather than display a misleading result.
        return {
            "text": original,
            "status": "english_fallback",
            "corrections_applied": []
        }
