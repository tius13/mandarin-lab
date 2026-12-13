"""Penerjemah Mandarin -> Indonesia yang berjalan OFFLINE (Argos Translate).

Argos tidak menyediakan model langsung zh->id, jadi terjemahan dilakukan lewat bahasa Inggris:
    Mandarin (zh) -> Inggris (en) -> Indonesia (id)
Model diunduh satu kali (python -m app.setup_translator), setelah itu tidak butuh internet.
Hasil terjemahan TIDAK disimpan ke database atau file.
"""
from __future__ import annotations

import threading


class TranslatorUnavailable(RuntimeError):
    """Pustaka atau model terjemahan offline belum terpasang."""


_LOAD_LOCK = threading.Lock()
_RUN_LOCK = threading.Lock()
_pipeline = None


def _load():
    global _pipeline
    if _pipeline is not None:
        return _pipeline
    with _LOAD_LOCK:
        if _pipeline is not None:
            return _pipeline
        try:
            import argostranslate.translate as translate
        except ImportError as exc:
            raise TranslatorUnavailable(
                "Pustaka penerjemah offline belum terpasang. Jalankan: pip install argostranslate"
            ) from exc

        langs = {lang.code: lang for lang in translate.get_installed_languages()}
        missing = [code for code in ("zh", "en", "id") if code not in langs]
        if missing:
            raise TranslatorUnavailable(
                "Model terjemahan offline belum terpasang (bahasa: " + ", ".join(missing) + "). "
                "Jalankan sekali: python -m app.setup_translator (butuh internet hanya untuk unduhan awal)."
            )
        zh_en = langs["zh"].get_translation(langs["en"])
        en_id = langs["en"].get_translation(langs["id"])
        if zh_en is None or en_id is None:
            raise TranslatorUnavailable("Model zh->en atau en->id tidak lengkap. Jalankan ulang setup_translator.")
        _pipeline = (zh_en, en_id)
        return _pipeline


def translate_hanzi(text: str) -> dict:
    zh_en, en_id = _load()
    with _RUN_LOCK:
        english = (zh_en.translate(text) or "").strip()
        indonesian = (en_id.translate(english) or "").strip() if english else ""
    return {"inggris": english, "indonesia": indonesian}
