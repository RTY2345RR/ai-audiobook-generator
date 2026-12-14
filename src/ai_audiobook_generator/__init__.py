"""ai-audiobook-generator: EPUB/TXT to a chaptered audiobook with a cloned voice per character.

    from ai_audiobook_generator import load_book, load_cast, render_book
"""

__version__ = "0.1.0"

from .audiobook import BookResult, load_cast, plan_book, render_book  # noqa: E402
from .book import Book, Chapter, chapter_lines, find_characters, load_book  # noqa: E402
from .client import MirageaError  # noqa: E402
from .script import ScriptError  # noqa: E402

__all__ = ["Book", "Chapter", "BookResult", "load_book", "load_cast", "render_book", "plan_book", "chapter_lines",
           "find_characters", "ScriptError", "MirageaError", "__version__"]
