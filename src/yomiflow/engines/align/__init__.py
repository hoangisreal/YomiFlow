"""Learn from a Vietnamese translation the user already owns (ADR-0017).

``reader`` reads the user's file (EPUB or TXT, from their own disk only), ``aligner`` pairs its
chapters and paragraphs with the English volume (length-based, deterministic, no model),
``store`` keeps the result as a JSON file in the data folder, and ``learn`` turns aligned pairs
into notebook proposals (one paid step) and style examples for the translate prompt.
"""
